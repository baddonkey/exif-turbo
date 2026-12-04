from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from ...data.ai_search_session import AiSearchSession
from ...data.ai_vector_backend import AiVectorBackend
from ...data.duplicate_review_repository import DuplicateReviewRepository
from ...data.image_index_repository import ImageIndexRepository
from ...data.indexed_folder_repository import IndexedFolderRepository
from ...data.recycle_bin_repository import RecycleBinRepository
from ...i18n import _
from ...indexing.duplicate_apply import DuplicateApplyGroup, DuplicateApplyService
from ...indexing.duplicate_scan import DuplicateScanResult, DuplicateScanService
from ...indexing.recycle_bin_storage import RecycleBinStorage
from ...utils.media_cache_cleanup import remove_media_caches
from ...utils.preview_cache import CachedPreviewReader

_log = logging.getLogger(__name__)


class ProgressThrottle:
    """Forward progress at most every ``interval`` seconds per stage.

    Stage changes and completed stages (``done >= total``) always pass, so the
    UI never misses a new stage or a final count.
    """

    def __init__(
        self, emit: Callable[[str, int, int], None], interval: float = 0.1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._emit = emit
        self._interval = interval
        self._clock = clock
        self._stage: str | None = None
        self._last = 0.0

    def __call__(self, stage: str, done: int, total: int) -> None:
        now = self._clock()
        if stage == self._stage and done < total and now - self._last < self._interval:
            return
        self._stage, self._last = stage, now
        self._emit(stage, done, total)


class DuplicateScanWorker(QThread):
    progress = Signal(str, int, int)
    group_ready = Signal(object)
    result_ready = Signal(object)
    failed = Signal(str)

    def __init__(
        self, db_path: Path, key: str, *, folder_ids: list[int] | None = None,
        set_ids: list[int] | None = None,
        exact: bool = True, likely: bool = True, maximum_distance: int = 8,
        visual: bool = False, minimum_similarity: float = 0.9,
        preferred_folder: str = "",
        reload_scan_id: str | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        super().__init__()
        self._db_path = db_path
        self._key = key
        self._cache_dir = cache_dir
        self._folder_ids = list(folder_ids) if folder_ids is not None else None
        self._set_ids = list(set_ids or [])
        self._exact = exact
        self._likely = likely
        self._maximum_distance = maximum_distance
        self._visual = visual
        self._minimum_similarity = minimum_similarity
        self._preferred_folder = preferred_folder
        self._reload_scan_id = reload_scan_id
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        images: ImageIndexRepository | None = None
        folders: IndexedFolderRepository | None = None
        session: AiSearchSession | None = None
        progress = ProgressThrottle(self.progress.emit)
        progress("reload" if self._reload_scan_id is not None else "prepare", 0, 0)
        try:
            images = ImageIndexRepository(self._db_path, key=self._key)
            folders = IndexedFolderRepository(self._db_path, key=self._key)
            reviews = DuplicateReviewRepository(images)
            service = DuplicateScanService(
                images, folders, reviews,
                preview_reader=(
                    CachedPreviewReader(self._cache_dir, self._key)
                    if self._cache_dir is not None else None
                ),
            )
            if self._reload_scan_id is not None:
                self.result_ready.emit(
                    service.reload(self._reload_scan_id, cancel_check=self._cancel.is_set)
                )
                return
            def scan(backend: AiVectorBackend | None) -> DuplicateScanResult:
                return service.scan(
                    folder_ids=self._folder_ids, set_ids=self._set_ids,
                    exact=self._exact, likely=self._likely,
                    maximum_distance=self._maximum_distance, visual_backend=backend,
                    minimum_similarity=self._minimum_similarity,
                    preferred_folder=self._preferred_folder,
                    cancel_check=self._cancel.is_set,
                    on_progress=progress, on_group=self.group_ready.emit,
                )

            if self._visual:
                session = AiSearchSession(self._db_path)
                result = None
                try:
                    with session.repository(self._key) as backend:
                        result = scan(backend)
                except Exception:
                    if result is not None:
                        reviews.invalidate_scan(result.scan_id)
                    raise
            else:
                result = scan(None)
            self.result_ready.emit(result)
        except Exception as exc:  # noqa: BLE001 — explicitly report worker failures
            _log.exception("Duplicate scan failed")
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            if session is not None:
                session.close()
            if folders is not None:
                folders.close()
            if images is not None:
                images.close()
            self._key = ""


class DuplicateApplyWorker(QThread):
    progress = Signal(str, int, int)
    result_ready = Signal(object)
    failed = Signal(str)

    def __init__(
        self, db_path: Path, key: str, groups: list[DuplicateApplyGroup],
        *, retention: timedelta | None, retry_entry_id: str | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        super().__init__()
        self._db_path = db_path
        self._key = key
        self._groups = list(groups)
        self._retention = retention
        self._retry_entry_id = retry_entry_id
        self._cache_dir = cache_dir
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        images: ImageIndexRepository | None = None
        try:
            images = ImageIndexRepository(self._db_path, key=self._key)
            repository = RecycleBinRepository(images)
            service = DuplicateApplyService(
                DuplicateReviewRepository(images), repository,
                RecycleBinStorage(repository, self._db_path),
            )
            cache_stamps: dict[str, tuple[float, int]] = {}
            if self._cache_dir is not None:
                paths = list({member.path for group in self._groups for member in group.members})
                for start in range(0, len(paths), 500):
                    for row in images.get_images_by_paths(paths[start:start + 500]):
                        cache_stamps[row[1]] = (row[5], row[4])
            if self._retry_entry_id is not None:
                if len(self._groups) != 1:
                    raise ValueError(_("Retry requires exactly one reviewed group"))
                self.progress.emit(_("Applying review"), 0, 1)
                result = service.retry(
                    self._groups[0], self._retry_entry_id, cancel_check=self._cancel.is_set,
                )
                if not result.canceled:
                    self.progress.emit(_("Applying review"), 1, 1)
            else:
                result = service.apply(
                    self._groups, retention=self._retention, cancel_check=self._cancel.is_set,
                    on_progress=lambda done, total: self.progress.emit(_("Applying review"), done, total),
                )
            if self._cache_dir is not None and result.moved:
                warnings: list[str] = []
                for _entry_id, path in result.moved:
                    stamp = cache_stamps.get(path)
                    if stamp is None:
                        warnings.append(_("Cache stamp unavailable: {path}").format(path=path))
                    else:
                        warnings.extend(remove_media_caches(
                            self._cache_dir, [(path, stamp[0], stamp[1])],
                            encrypted=bool(self._key),
                        ))
                result = replace(result, warnings=tuple(warnings))
            self.result_ready.emit(result)
        except Exception as exc:  # noqa: BLE001 — explicitly report worker failures
            _log.exception("Duplicate apply failed")
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            if images is not None:
                images.close()
            self._key = ""
