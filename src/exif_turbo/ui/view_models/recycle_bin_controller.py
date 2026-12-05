from __future__ import annotations

import logging
import threading
import urllib.parse
from datetime import timedelta
from pathlib import Path
from typing import Callable

import sqlcipher3
from PySide6.QtCore import Property, QObject, QTimer, QUrl, Signal, Slot

from ...data.image_index_repository import ImageIndexRepository
from ...data.recycle_bin_repository import RecycleBinEntry, RecycleBinRepository
from ...i18n import _
from ...indexing.metadata_extractor import MetadataExtractor
from ...indexing.recycle_bin_storage import RecycleBinStorage
from ...utils.media_cipher import MediaCipher
from ..models.recycle_bin_list_model import RecycleBinListModel
from ..providers.recycle_bin_image_provider import StoredPreview
from ..workers.recycle_bin_worker import (
    BinOperation,
    RecycleBinBatchResult,
    RecycleBinWorker,
)

_log = logging.getLogger(__name__)

_PURGEABLE_STATES = ("binned", "purging")

class RecycleBinController(QObject):
    busyChanged = Signal()
    progressChanged = Signal()
    reportChanged = Signal()
    operationCompleted = Signal(object)
    operationFailed = Signal(str)

    def __init__(
        self, db_path: Path, parent: QObject | None = None, *,
        is_other_busy: Callable[[], bool] | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._cache_dir = cache_dir
        self._is_other_busy = is_other_busy or (lambda: False)
        self._model = RecycleBinListModel()
        self._model.setParent(self)
        self._preview_lock = threading.Lock()
        self._preview_paths: dict[str, Path] = {}
        self._preview_cipher: MediaCipher | None = None
        self._repository: RecycleBinRepository | None = None
        self._key = ""
        self._worker: RecycleBinWorker | None = None
        self._result: RecycleBinBatchResult | None = None
        self._error = ""
        self._done = 0
        self._total = 0
        self._report = ""
        self._maintenance_queue: list[BinOperation] = []
        self._maintenance_errors: list[str] = []
        self._maintenance_active = False
        self._maintenance_timer = QTimer(self)
        self._maintenance_timer.setInterval(60 * 60 * 1000)
        self._maintenance_timer.timeout.connect(self.schedule_maintenance)
        self._maintenance_defer_timer = QTimer(self)
        self._maintenance_defer_timer.setSingleShot(True)
        self._maintenance_defer_timer.setInterval(1000)
        self._maintenance_defer_timer.timeout.connect(self._start_next_maintenance)

    @Property(QObject, constant=True)
    def model(self) -> RecycleBinListModel:
        return self._model

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self.is_busy

    @property
    def is_busy(self) -> bool:
        return self._worker is not None

    @Property(int, notify=progressChanged)
    def progress(self) -> int:
        return self._done

    @Property(int, notify=progressChanged)
    def progressTotal(self) -> int:
        return self._total

    @Property(str, notify=reportChanged)
    def report(self) -> str:
        return self.report_text

    @property
    def report_text(self) -> str:
        return self._report

    def attach(self, images: ImageIndexRepository, key: str) -> None:
        if self._repository is not None or self._worker is not None:
            raise RuntimeError(_("Recycle Bin is already open"))
        repository = RecycleBinRepository(images)
        entries = repository.list_entries()
        self._repository = repository
        self._key = key
        self._load_entries(entries)

    def detach(self) -> None:
        self._maintenance_timer.stop()
        self._maintenance_defer_timer.stop()
        self._maintenance_queue.clear()
        self._maintenance_errors.clear()
        self._maintenance_active = False
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.cancel()
            worker.wait()
        self._repository = None
        self._key = ""
        self._result = None
        self._error = ""
        self._report = ""
        progress_changed = self._done != 0 or self._total != 0
        self._done = self._total = 0
        self._load_entries([])
        self._model.setFilter("", "")
        if progress_changed:
            self.progressChanged.emit()
        self.reportChanged.emit()
        if worker is not None:
            self.busyChanged.emit()

    def schedule_maintenance(self) -> None:
        if self._repository is None:
            return
        if self._maintenance_active:
            return
        self._maintenance_active = True
        self._maintenance_queue = ["reconcile", "expire"]
        self._maintenance_errors = []
        self._maintenance_timer.start()
        self._start_next_maintenance()

    def _start_next_maintenance(self) -> None:
        if self._repository is not None and self._worker is None and self._maintenance_queue:
            if self._is_other_busy():
                self._maintenance_defer_timer.start()
            else:
                self.start(self._maintenance_queue.pop(0))
        elif self._worker is None and not self._maintenance_queue:
            self._maintenance_active = False

    def refresh(self) -> None:
        if self._repository is None:
            raise RuntimeError(_("Recycle Bin is locked"))
        self._load_entries(self._repository.list_entries())

    def empty_confirmed(self, expected_entry_ids: list[str]) -> None:
        self.refresh()
        current_ids = self._model.all_ids()
        if (
            len(expected_entry_ids) != len(current_ids)
            or set(expected_entry_ids) != set(current_ids)
        ):
            raise ValueError(_("Recycle Bin contents changed; confirm emptying again"))
        self.start("purge", entry_ids=list(current_ids))

    def selected_purge_summary(self) -> dict[str, object]:
        """Selected entries that can be permanently deleted, with their logical size."""
        if self._repository is None:
            raise RuntimeError(_("Recycle Bin is locked"))
        entries = [self._repository.get_entry(entry_id) for entry_id in self._model.selected_ids()]
        purgeable = [entry for entry in entries if entry.state in _PURGEABLE_STATES]
        return {
            "entryIds": [entry.id for entry in purgeable],
            "bytes": str(sum(entry.image_size + (entry.sidecar_size or 0) for entry in purgeable)),
            "skipped": len(entries) - len(purgeable),
            "hidden": self._model.selected_hidden_count(),
        }

    def delete_selected_confirmed(self, expected_entry_ids: list[str]) -> None:
        if not expected_entry_ids:
            raise ValueError(_("Select at least one entry to delete"))
        self.refresh()
        selected = set(self._model.selected_ids())
        if self._repository is None:
            raise RuntimeError(_("Recycle Bin is locked"))
        current = {entry.id: entry for entry in self._repository.list_entries()}
        if any(
            entry_id not in selected
            or entry_id not in current
            or current[entry_id].state not in _PURGEABLE_STATES
            for entry_id in expected_entry_ids
        ):
            raise ValueError(_("Recycle Bin contents changed; confirm deletion again"))
        self.start("purge", entry_ids=list(dict.fromkeys(expected_entry_ids)))

    def undo_batch(
        self, batch_id: str, entry_ids: list[str], *,
        extractor: MetadataExtractor | None = None,
    ) -> None:
        if not entry_ids:
            raise ValueError(_("Undo requires successfully moved entries"))
        entries = self._batch_entries(batch_id, entry_ids)
        destinations = {entry.id: Path(entry.original_path) for entry in entries}
        self.start("restore", destinations=destinations, extractor=extractor)

    def select_batch(self, batch_id: str, entry_ids: list[str]) -> None:
        self._batch_entries(batch_id, entry_ids)
        self.refresh()
        self._model.setFilter("", "")
        self._model.set_selected_ids(entry_ids)

    def _batch_entries(self, batch_id: str, entry_ids: list[str]) -> list[RecycleBinEntry]:
        if self._repository is None:
            raise RuntimeError(_("Recycle Bin is locked"))
        if not batch_id or not entry_ids:
            raise ValueError(_("No completed batch is available"))
        if len(set(entry_ids)) != len(entry_ids):
            raise ValueError(_("Batch contains duplicate entries"))
        entries = [self._repository.get_entry(entry_id) for entry_id in entry_ids]
        if any(entry.batch_id != batch_id or entry.state != "binned" for entry in entries):
            raise ValueError(_("Entries must belong to the completed batch"))
        return entries

    @Slot()
    def restoreSelected(self) -> None:
        try:
            if self._repository is None:
                raise RuntimeError(_("Recycle Bin is locked"))
            ids = self._model.selected_ids()
            if not ids:
                raise ValueError(_("Select at least one entry to restore"))
            destinations = {
                entry.id: Path(entry.original_path)
                for entry in (self._repository.get_entry(entry_id) for entry_id in ids)
            }
            self.start("restore", destinations=destinations)
        except (KeyError, OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    @Slot(str)
    def restoreEntry(self, entry_id: str) -> None:
        try:
            if self._repository is None:
                raise RuntimeError(_("Recycle Bin is locked"))
            entry = self._repository.get_entry(entry_id)
            self.start("restore", destinations={entry.id: Path(entry.original_path)})
        except (KeyError, OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    @Slot(str, str)
    def restoreToUrl(self, entry_id: str, file_url: str) -> None:
        try:
            local_path = QUrl(file_url).toLocalFile()
            if not local_path:
                raise ValueError(_("Choose a local destination file"))
            self.start("restore", destinations={entry_id: Path(local_path)})
        except (KeyError, OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    @Slot(str, str)
    def restoreToFolder(self, entry_id: str, folder_url: str) -> None:
        try:
            if self._repository is None:
                raise RuntimeError(_("Recycle Bin is locked"))
            local_path = QUrl(folder_url).toLocalFile()
            if not local_path:
                raise ValueError(_("Choose a local destination folder"))
            entry = self._repository.get_entry(entry_id)
            destination = Path(local_path) / Path(entry.original_path).name
            self.start("restore", destinations={entry_id: destination})
        except (KeyError, OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    @Slot(str)
    def retryEntry(self, entry_id: str) -> None:
        try:
            self.start("retry", entry_ids=[entry_id])
        except (OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    @Slot(result="QVariantMap")
    def selectedPurgeSummary(self) -> dict[str, object]:
        try:
            return self.selected_purge_summary()
        except (KeyError, OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))
            return {}

    @Slot("QVariantList")
    def deleteSelectedConfirmed(self, entry_ids: list[object]) -> None:
        try:
            if not all(isinstance(item, str) for item in entry_ids):
                raise ValueError(_("Invalid Recycle Bin confirmation"))
            self.delete_selected_confirmed([item for item in entry_ids if isinstance(item, str)])
        except (KeyError, OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    @Slot("QVariantList")
    def emptyConfirmed(self, entry_ids: list[object]) -> None:
        try:
            if not all(isinstance(item, str) for item in entry_ids):
                raise ValueError(_("Invalid Recycle Bin confirmation"))
            self.empty_confirmed([item for item in entry_ids if isinstance(item, str)])
        except (OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    @Slot(str, result=str)
    def previewSource(self, entry_id: str) -> str:
        with self._preview_lock:
            known = entry_id in self._preview_paths
        if not known:
            return ""
        return "image://recyclebin/" + urllib.parse.quote(entry_id, safe="")

    def stored_preview(self, entry_id: str) -> StoredPreview | None:
        """Thread-safe lookup used by the ``recyclebin`` image provider."""
        with self._preview_lock:
            path = self._preview_paths.get(entry_id)
            cipher = self._preview_cipher
        if path is None or cipher is None:
            return None
        return path, cipher

    def _load_entries(self, entries: list[RecycleBinEntry]) -> None:
        paths: dict[str, Path] = {}
        cipher: MediaCipher | None = None
        if self._repository is not None:
            storage = RecycleBinStorage(self._repository, self._db_path)
            cipher = storage.cipher
            paths = {entry.id: storage.image_path(entry) for entry in entries}
        with self._preview_lock:
            self._preview_paths = paths
            self._preview_cipher = cipher
        self._model.set_entries(entries)

    @Slot(result=str)
    def heldBytes(self) -> str:
        if self._repository is None:
            self.operationFailed.emit(_("Recycle Bin is locked"))
            return ""
        try:
            return str(RecycleBinStorage(self._repository, self._db_path).held_bytes())
        except (OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))
            return ""

    def start(
        self,
        operation: BinOperation,
        *,
        marked_set_id: int | None = None,
        retention: timedelta | None = timedelta(days=30),
        destinations: dict[str, Path] | None = None,
        entry_ids: list[str] | None = None,
        extractor: MetadataExtractor | None = None,
    ) -> None:
        if self._repository is None:
            raise RuntimeError(_("Recycle Bin is locked"))
        if self._worker is not None:
            raise RuntimeError(_("A Recycle Bin operation is already running"))
        if self._is_other_busy():
            raise RuntimeError(_("Another operation is already running"))
        worker = RecycleBinWorker(
            self._db_path, self._key, operation, marked_set_id=marked_set_id,
            retention=retention, destinations=destinations, entry_ids=entry_ids,
            extractor=extractor, cache_dir=self._cache_dir,
        )
        self._worker = worker
        self._result = None
        self._error = ""
        self._report = ""
        self._done = self._total = 0
        worker.progress.connect(self._on_progress)
        worker.result_ready.connect(self._on_result)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_finished)
        worker.start()
        self.busyChanged.emit()
        self.progressChanged.emit()
        self.reportChanged.emit()

    @Slot()
    def cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel()

    @Slot(int, int)
    def _on_progress(self, done: int, total: int) -> None:
        if self._worker is None or self.sender() is not self._worker:
            return
        self._done, self._total = done, total
        self.progressChanged.emit()

    @Slot(object)
    def _on_result(self, result: object) -> None:
        if self._worker is not None and self.sender() is self._worker and isinstance(result, RecycleBinBatchResult):
            self._result = result

    @Slot(str)
    def _on_failed(self, error: str) -> None:
        if self._worker is not None and self.sender() is self._worker:
            self._error = error

    @Slot()
    def _on_finished(self) -> None:
        if self._worker is None or self.sender() is not self._worker:
            return
        operation = self._worker._operation
        self._worker = None
        result, error = self._result, self._error
        try:
            self.refresh()
        except Exception as exc:  # noqa: BLE001 — surface refresh failures to the UI
            _log.exception("Could not refresh Recycle Bin")
            self.busyChanged.emit()
            self.operationFailed.emit(f"{type(exc).__name__}: {exc}")
            return
        self.busyChanged.emit()
        if error:
            if operation in ("reconcile", "expire"):
                self._maintenance_errors.append(error)
            self._report = error
            self.reportChanged.emit()
            self.operationFailed.emit(error)
        elif result is not None:
            parts = [_("Completed: {count} item(s).").format(count=len(result.entry_ids))]
            if result.canceled:
                parts.append(_("Operation canceled."))
            parts.extend(
                _("{item}: {error}").format(item=failure.item, error=failure.message)
                for failure in result.failures
            )
            parts.extend(
                _("Restored outside indexed folders: {path}").format(path=path)
                for path in result.unindexed_paths
            )
            parts.extend(_("Cache cleanup failed: {error}").format(error=warning) for warning in result.warnings)
            if result.operation in ("reconcile", "expire"):
                self._maintenance_errors.extend(
                    _("{item}: {error}").format(item=failure.item, error=failure.message)
                    for failure in result.failures
                )
                if result.operation == "expire" and self._maintenance_errors:
                    parts.extend(self._maintenance_errors)
            self._report = "\n".join(parts)
            self.reportChanged.emit()
            self.operationCompleted.emit(result)
            if result.operation == "expire" and self._maintenance_errors:
                self.operationFailed.emit("\n".join(self._maintenance_errors))
        else:
            self.operationFailed.emit(_("Recycle Bin worker exited without a result"))
        self._start_next_maintenance()
