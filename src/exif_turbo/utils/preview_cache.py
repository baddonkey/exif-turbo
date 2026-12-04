"""On-disk cache for full-resolution-ish image previews.

Sibling of :mod:`thumb_cache` — same content-hash scheme, but the rendered
artefact is a JPEG sized for the on-screen preview pane (configurable in
settings) rather than a fixed 144×144 thumbnail.  Lives in a separate
``previews/`` subdirectory so the two caches can be cleared independently.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
from pathlib import Path

from PIL import Image

from .thumb_cache import thumb_cache_name_from_stamp
from .thumb_crypto import ThumbCrypto

_log = logging.getLogger(__name__)

# Directory name (relative to the per-DB cache dir) where rendered previews live.
PREVIEW_SUBDIR = "previews"


def preview_dir(cache_dir: Path) -> Path:
    """Return the previews directory under *cache_dir*."""
    return cache_dir / PREVIEW_SUBDIR


def preview_cache_name_from_stamp(path: str, mtime: float, size: int) -> str:
    """Return the cache filename (no directory) using pre-known mtime/size.

    Avoids hitting the filesystem to stat the source file — use DB-stored
    stamps instead of a live os.stat call.
    """
    key = f"{path}|{mtime}|{size}"
    digest = hashlib.sha1(key.encode("utf-8", errors="ignore")).hexdigest()
    return f"{digest}.jpg"


def preview_cache_path(path: str, cache_dir: Path) -> Path:
    """Return the full preview cache path, computed from a live ``os.stat``."""
    try:
        stat = os.stat(path)
        key = f"{path}|{stat.st_mtime}|{stat.st_size}"
    except OSError:
        key = path
    digest = hashlib.sha1(key.encode("utf-8", errors="ignore")).hexdigest()
    return preview_dir(cache_dir) / f"{digest}.jpg"


def expected_preview_filenames(
    stamps: dict[str, tuple[float, int]],
    *,
    encrypted: bool,
) -> set[str]:
    """Return the set of cache basenames the given stamps would produce."""
    suffix = ".jpg.enc" if encrypted else ".jpg"
    out: set[str] = set()
    for path, (mtime, size) in stamps.items():
        base = preview_cache_name_from_stamp(path, mtime, size)
        out.add(base[:-4] + suffix)
    return out


def list_existing_previews(cache_dir: Path, *, encrypted: bool) -> set[str]:
    """Return the set of preview filenames currently on disk."""
    suffix = ".jpg.enc" if encrypted else ".jpg"
    out: set[str] = set()
    pdir = preview_dir(cache_dir)
    try:
        with os.scandir(pdir) as it:
            for entry in it:
                if entry.name.endswith(suffix):
                    out.add(entry.name)
    except OSError:
        pass
    return out


def count_cached_previews(
    cache_dir: Path,
    stamps: dict[str, tuple[float, int]],
    *,
    encrypted: bool,
    existing: set[str] | None = None,
) -> int:
    """Count how many of *stamps*' images already have a preview cached."""
    if not stamps:
        return 0
    expected = expected_preview_filenames(stamps, encrypted=encrypted)
    if existing is None:
        existing = list_existing_previews(cache_dir, encrypted=encrypted)
    return len(expected & existing)


def clear_cached_previews_for(
    cache_dir: Path,
    stamps: dict[str, tuple[float, int]],
    *,
    encrypted: bool,
) -> int:
    """Delete every preview file that belongs to one of *stamps*.

    Returns the number of files removed.  Files belonging to other folders
    are left untouched.
    """
    if not stamps:
        return 0
    expected = expected_preview_filenames(stamps, encrypted=encrypted)
    pdir = preview_dir(cache_dir)
    removed = 0
    for name in expected:
        try:
            (pdir / name).unlink()
            removed += 1
        except FileNotFoundError:
            pass
        except OSError:
            pass
    return removed

class CachedPreviewReader:
    """Read previews written by the preview builder, if one exists for a stamp."""

    def __init__(self, cache_dir: Path, key: str) -> None:
        self._dir = preview_dir(cache_dir)
        self._cache_dir = cache_dir
        self._key = key
        self._crypto: ThumbCrypto | None = None

    def load(
        self, path: str, mtime: float, size: int, *, draft_edge: int = 0,
    ) -> Image.Image | None:
        """Return the cached preview for *path* at (*mtime*, *size*), or ``None``.

        The result is already oriented. Missing, undecryptable, or corrupt
        files return ``None`` so callers can fall back to the original.
        """
        name = preview_cache_name_from_stamp(path, mtime, size)
        target = self._dir / (name[:-4] + ".jpg.enc" if self._key else name)
        try:
            data = target.read_bytes()
        except OSError:
            return None
        try:
            if self._key:
                if self._crypto is None:
                    self._crypto = ThumbCrypto(self._key, self._cache_dir)
                data = self._crypto.decrypt(data)
            image = Image.open(io.BytesIO(data))
            if draft_edge > 0:
                image.draft("RGB", (draft_edge, draft_edge))
            image.load()
            return image
        except Exception as exc:  # noqa: BLE001 — any unreadable preview means "use the original"
            _log.debug("Cached preview unusable for %s: %s", path, exc)
            return None

    def load_thumb(self, path: str, mtime: float, size: int) -> Image.Image | None:
        """Return the cached thumbnail for *path* at (*mtime*, *size*), or ``None``."""
        name = thumb_cache_name_from_stamp(path, mtime, size)
        target = self._cache_dir / (name[:-4] + ".enc" if self._key else name)
        try:
            data = target.read_bytes()
        except OSError:
            return None
        try:
            if self._key:
                if self._crypto is None:
                    self._crypto = ThumbCrypto(self._key, self._cache_dir)
                data = self._crypto.decrypt(data)
            image = Image.open(io.BytesIO(data))
            image.load()
            return image
        except Exception as exc:  # noqa: BLE001 — unreadable thumb means "no thumb"
            _log.debug("Cached thumbnail unusable for %s: %s", path, exc)
            return None
