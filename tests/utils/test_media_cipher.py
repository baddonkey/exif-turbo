from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path

import pytest

from exif_turbo.utils import media_cipher
from exif_turbo.utils.media_cipher import MediaCipher, MediaCipherError


@pytest.fixture()
def small_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(media_cipher, "CHUNK_SIZE", 4)
    monkeypatch.setattr(media_cipher, "_RECORD_LEN", 4 + 16)


@pytest.mark.parametrize("plaintext", [b"", b"abcd", b"abcdefghij", b"abcdefgh"])
def test_media_cipher_roundtrip_multiple_chunks_restores_plaintext(
    small_chunks: None, plaintext: bytes,
) -> None:
    # Arrange
    cipher = MediaCipher(MediaCipher.new_key())
    encrypted = BytesIO()

    # Act
    digest, size = cipher.encrypt_stream(BytesIO(plaintext), encrypted)
    restored = BytesIO()
    restored_digest, restored_size = cipher.decrypt_stream(BytesIO(encrypted.getvalue()), restored)

    # Assert
    assert restored.getvalue() == plaintext
    assert digest == restored_digest == hashlib.sha256(plaintext).hexdigest()
    assert size == restored_size == len(plaintext)
    assert len(encrypted.getvalue()) == MediaCipher.encrypted_size(len(plaintext))


def test_media_cipher_truncated_ciphertext_is_rejected(small_chunks: None) -> None:
    # Arrange
    cipher = MediaCipher(MediaCipher.new_key())
    encrypted = BytesIO()
    cipher.encrypt_stream(BytesIO(b"abcdefghij"), encrypted)
    truncated = encrypted.getvalue()[: media_cipher.HEADER_LEN + 20]

    # Act / Assert
    with pytest.raises(MediaCipherError):
        cipher.decrypt_stream(BytesIO(truncated), BytesIO())


def test_media_cipher_wrong_key_is_rejected() -> None:
    # Arrange
    encrypted = BytesIO()
    MediaCipher(MediaCipher.new_key()).encrypt_stream(BytesIO(b"secret"), encrypted)

    # Act / Assert
    with pytest.raises(MediaCipherError):
        MediaCipher(MediaCipher.new_key()).decrypt_stream(BytesIO(encrypted.getvalue()), BytesIO())


def test_media_cipher_partial_copy_is_prefix_of_complete_copy(
    small_chunks: None, tmp_path: Path,
) -> None:
    # Arrange
    cipher = MediaCipher(MediaCipher.new_key())
    reference = tmp_path / "reference"
    partial = tmp_path / "partial"
    with reference.open("wb") as target:
        cipher.encrypt_stream(BytesIO(b"abcdefghij"), target)
    with partial.open("wb") as target:
        cipher.encrypt_stream(BytesIO(b"abcdefghij"), target)
    partial.write_bytes(partial.read_bytes()[: media_cipher.HEADER_LEN + 25])
    other = tmp_path / "other"
    with other.open("wb") as target:
        cipher.encrypt_stream(BytesIO(b"zzzz"), target)

    # Act / Assert
    assert cipher.is_plaintext_prefix(partial, reference)
    assert not cipher.is_plaintext_prefix(other, reference)
