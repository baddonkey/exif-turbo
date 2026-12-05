from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from types import TracebackType
from typing import Self

from PySide6.QtCore import QLockFile

from ..i18n import _

_local = threading.local()


class MediaPathLock:
    """Coordinate cooperating writers across databases for one media path."""

    def __init__(self, path: Path) -> None:
        resolved = path.resolve()
        name = os.path.normcase(resolved.name).encode("utf-8")
        digest = hashlib.sha256(name).hexdigest()
        self._lock_path = str(resolved.parent / f".exif-turbo-media-{digest}.lock")

    def __enter__(self) -> Self:
        locks: dict[str, tuple[QLockFile, int]] = getattr(_local, "locks", {})
        existing = locks.get(self._lock_path)
        if existing is not None:
            locks[self._lock_path] = (existing[0], existing[1] + 1)
            return self
        lock = QLockFile(self._lock_path)
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            raise BlockingIOError(_("Media file is unavailable or another operation is modifying it"))
        locks[self._lock_path] = (lock, 1)
        _local.locks = locks
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        locks: dict[str, tuple[QLockFile, int]] = _local.locks
        lock, count = locks[self._lock_path]
        if count == 1:
            del locks[self._lock_path]
            lock.unlock()
        else:
            locks[self._lock_path] = (lock, count - 1)
