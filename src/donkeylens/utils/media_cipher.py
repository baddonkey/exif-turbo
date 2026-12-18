"""Streaming AES-256-GCM encryption for Recycle Bin media files.

Stored layout::

    MAGIC (8 B) || nonce prefix (8 B) || record*

Each record encrypts at most :data:`CHUNK_SIZE` plaintext bytes and carries a
16-byte GCM tag.  The nonce is ``prefix || record index``; the header and a
final-record flag are authenticated as associated data, so reordering,
truncation and appended data are all rejected.

Files without :data:`MAGIC` are legacy plaintext copies.  Readers accept them
so older Recycle Bin entries stay restorable until they are migrated.
"""
from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"\x89ETRB1\r\n"
KEY_LEN = 32
CHUNK_SIZE = 1024 * 1024
_PREFIX_LEN = 8
_TAG_LEN = 16
HEADER_LEN = len(MAGIC) + _PREFIX_LEN
_RECORD_LEN = CHUNK_SIZE + _TAG_LEN
_FINAL = b"\x01"
_NOT_FINAL = b"\x00"


class MediaCipherError(ValueError):
    """Raised when stored ciphertext is malformed or fails authentication."""


def _check_cancel(cancel_check: Callable[[], bool] | None) -> None:
    if cancel_check is not None and cancel_check():
        raise InterruptedError("File operation canceled")


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    parts: list[bytes] = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            break
        parts.append(chunk)
        remaining -= len(chunk)
    return b"".join(parts)


class MediaCipher:
    """Encrypt and decrypt Recycle Bin files with a database-held key."""

    def __init__(self, key: bytes) -> None:
        if len(key) != KEY_LEN:
            raise ValueError("Media key must be 32 bytes")
        self._aesgcm = AESGCM(key)

    @staticmethod
    def new_key() -> bytes:
        return os.urandom(KEY_LEN)

    @staticmethod
    def is_encrypted(path: Path) -> bool:
        with path.open("rb") as stream:
            return _read_exact(stream, len(MAGIC)) == MAGIC

    @staticmethod
    def encrypted_size(plain_size: int) -> int:
        records = max(1, -(-plain_size // CHUNK_SIZE))
        return HEADER_LEN + plain_size + records * _TAG_LEN

    @staticmethod
    def plaintext_size(path: Path) -> int:
        """Return the logical size of a stored file (approximate for partial files)."""
        size = path.lstat().st_size
        with path.open("rb") as stream:
            if _read_exact(stream, len(MAGIC)) != MAGIC:
                return size
        body = max(0, size - HEADER_LEN)
        records = -(-body // _RECORD_LEN)
        return max(0, body - records * _TAG_LEN)

    def encrypt_stream(
        self, source: BinaryIO, target: BinaryIO,
        cancel_check: Callable[[], bool] | None = None,
    ) -> tuple[str, int]:
        """Encrypt *source* into *target*; return the plaintext SHA-256 and size."""
        prefix = os.urandom(_PREFIX_LEN)
        header = MAGIC + prefix
        target.write(header)
        digest = hashlib.sha256()
        total = 0
        index = 0
        _check_cancel(cancel_check)
        chunk = _read_exact(source, CHUNK_SIZE)
        while True:
            _check_cancel(cancel_check)
            following = _read_exact(source, CHUNK_SIZE) if len(chunk) == CHUNK_SIZE else b""
            final = not following
            digest.update(chunk)
            total += len(chunk)
            target.write(self._seal(header, index, chunk, final))
            if final:
                return digest.hexdigest(), total
            chunk = following
            index += 1

    def iter_plaintext(
        self, source: BinaryIO, cancel_check: Callable[[], bool] | None = None,
        *, tolerate_truncation: bool = False,
    ) -> Iterator[bytes]:
        """Yield plaintext chunks from an encrypted or legacy plaintext stream.

        With *tolerate_truncation* an interrupted ciphertext yields only its
        authenticated complete records instead of raising.
        """
        magic = _read_exact(source, len(MAGIC))
        if magic != MAGIC:
            if magic:
                yield magic
            while True:
                _check_cancel(cancel_check)
                chunk = source.read(CHUNK_SIZE)
                if not chunk:
                    return
                yield chunk
        prefix = _read_exact(source, _PREFIX_LEN)
        if len(prefix) != _PREFIX_LEN:
            if tolerate_truncation:
                return
            raise MediaCipherError("Encrypted file header is truncated")
        header = magic + prefix
        record = _read_exact(source, _RECORD_LEN)
        index = 0
        while True:
            _check_cancel(cancel_check)
            if len(record) < _TAG_LEN:
                if tolerate_truncation:
                    return
                raise MediaCipherError("Encrypted file is truncated")
            following = _read_exact(source, _RECORD_LEN) if len(record) == _RECORD_LEN else b""
            final = not following
            try:
                yield self._open(header, index, record, final)
            except InvalidTag as exc:
                if tolerate_truncation:
                    return
                raise MediaCipherError("Encrypted file failed authentication") from exc
            if final:
                return
            record = following
            index += 1

    def decrypt_stream(
        self, source: BinaryIO, target: BinaryIO,
        cancel_check: Callable[[], bool] | None = None,
    ) -> tuple[str, int]:
        digest = hashlib.sha256()
        total = 0
        for chunk in self.iter_plaintext(source, cancel_check):
            digest.update(chunk)
            total += len(chunk)
            target.write(chunk)
        return digest.hexdigest(), total

    def digest(self, path: Path, cancel_check: Callable[[], bool] | None = None) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in self.iter_plaintext(stream, cancel_check):
                digest.update(chunk)
        return digest.hexdigest()

    def read_bytes(self, path: Path) -> bytes:
        with path.open("rb") as stream:
            return b"".join(self.iter_plaintext(stream))

    def is_plaintext_prefix(self, partial: Path, reference: Path) -> bool:
        """Return whether *partial*'s recoverable plaintext prefixes *reference*'s."""
        with partial.open("rb") as left, reference.open("rb") as right:
            expected = self.iter_plaintext(right)
            buffer = b""
            for chunk in self.iter_plaintext(left, tolerate_truncation=True):
                while len(buffer) < len(chunk):
                    following = next(expected, None)
                    if following is None:
                        return False
                    buffer += following
                if buffer[: len(chunk)] != chunk:
                    return False
                buffer = buffer[len(chunk):]
        return True

    def _seal(self, header: bytes, index: int, chunk: bytes, final: bool) -> bytes:
        nonce = header[len(MAGIC):] + index.to_bytes(4, "big")
        return self._aesgcm.encrypt(nonce, chunk, header + (_FINAL if final else _NOT_FINAL))

    def _open(self, header: bytes, index: int, record: bytes, final: bool) -> bytes:
        nonce = header[len(MAGIC):] + index.to_bytes(4, "big")
        return self._aesgcm.decrypt(nonce, record, header + (_FINAL if final else _NOT_FINAL))
