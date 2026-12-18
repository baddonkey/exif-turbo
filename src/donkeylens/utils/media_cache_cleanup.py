from __future__ import annotations

from pathlib import Path
from typing import Iterable

from .preview_cache import preview_cache_name_from_stamp, preview_dir
from .thumb_cache import thumb_cache_name_from_stamp


def remove_media_caches(
    cache_dir: Path, stamps: Iterable[tuple[str, float, int]], *, encrypted: bool,
) -> tuple[str, ...]:
    failures: list[str] = []
    for path, mtime, size in stamps:
        thumb = thumb_cache_name_from_stamp(path, mtime, size)
        preview = preview_cache_name_from_stamp(path, mtime, size)
        preview_name = preview[:-4] + (".jpg.enc" if encrypted else ".jpg")
        candidates = (
            cache_dir / (thumb[:-4] + (".enc" if encrypted else ".png")),
            cache_dir / (thumb[:-4] + ".skip"),
            preview_dir(cache_dir) / preview_name,
            preview_dir(cache_dir) / (preview_name + ".skip"),
        )
        for candidate in candidates:
            try:
                candidate.unlink()
            except FileNotFoundError:
                continue
            except OSError as exc:
                failures.append(f"{candidate}: {exc}")
    return tuple(failures)
