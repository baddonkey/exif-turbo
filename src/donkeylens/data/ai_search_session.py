from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

from ..utils.vec1_extension import bundled_vec1_extension
from .ai_index_revision import AiIndexRevision
from .ai_vec1_repository import AiVec1Repository
from .ai_vector_backend import AiVectorBackend, AiVectorIndexChangedError


class AiSearchSession:
    """Serialize local searches and reject results from a changed AI index."""

    def __init__(
        self, db_path: Path, *, extension_resolver: Callable[[], Path] | None = None
    ) -> None:
        self._db_path = db_path
        self._extension_resolver = extension_resolver
        self._lock = RLock()
        self._closed = False

    def disk_generation(self) -> tuple[int, int] | None:
        """Identify database replacement without treating WAL maintenance as a write."""
        try:
            stat = self._db_path.stat()
        except FileNotFoundError:
            return None
        return (stat.st_dev, stat.st_ino)

    @contextmanager
    def repository(self, key: str, *, read_only: bool = False) -> Generator[AiVectorBackend]:
        with self._lock:
            if self._closed:
                raise RuntimeError("AI search session is closed")
            resolver = self._extension_resolver or bundled_vec1_extension
            candidate = AiVec1Repository(self._db_path, key, resolver())
            generation = self.disk_generation()
            if read_only:
                candidate.load(read_only=True)
            else:
                candidate.load()
            try:
                revision = AiIndexRevision(self._db_path, key, read_only=read_only)
                state = revision.state()
                yield candidate
                if self.disk_generation() != generation or revision.state() != state:
                    raise AiVectorIndexChangedError("AI index changed during search; retry the search")
            finally:
                candidate.close()

    def invalidate(self) -> None:
        """Wait for any active lease to finish."""
        with self._lock:
            pass

    def close(self) -> None:
        with self._lock:
            self._closed = True
