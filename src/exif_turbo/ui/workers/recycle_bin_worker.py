from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from PySide6.QtCore import QThread, Signal

from ...data.image_index_repository import ImageIndexRepository
from ...data.indexed_folder_repository import IndexedFolderRepository
from ...data.recycle_bin_repository import RecycleBinRepository
from ...i18n import _
from ...indexing.exif_metadata_extractor import ExifMetadataExtractor
from ...indexing.exact_duplicates import fingerprint_file
from ...indexing.metadata_extractor import MetadataExtractor
from ...indexing.recycle_bin_reindexer import RecycleBinReindexer
from ...indexing.recycle_bin_storage import RecycleBinStorage
from ...tagging.sidecar_repository import FilesystemSidecarRepository
from ...utils.media_cache_cleanup import remove_media_caches

_log = logging.getLogger(__name__)
BinOperation = Literal["move_marked", "restore", "purge", "expire", "retry", "reconcile"]


@dataclass(frozen=True)
class RecycleBinFailure:
    item: str
    message: str


@dataclass(frozen=True)
class RecycleBinBatchResult:
    batch_id: str
    entry_ids: tuple[str, ...]
    paths: tuple[str, ...]
    failures: tuple[RecycleBinFailure, ...]
    canceled: bool
    unindexed_paths: tuple[str, ...] = ()
    operation: BinOperation | None = None
    warnings: tuple[str, ...] = ()


class RecycleBinWorker(QThread):
    progress = Signal(int, int)
    result_ready = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        db_path: Path,
        key: str,
        operation: BinOperation,
        *,
        marked_set_id: int | None = None,
        retention: timedelta | None = timedelta(days=30),
        destinations: dict[str, Path] | None = None,
        entry_ids: list[str] | None = None,
        extractor: MetadataExtractor | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        super().__init__()
        self._db_path = db_path
        self._key = key
        self._operation = operation
        self._marked_set_id = marked_set_id
        self._retention = retention
        self._destinations = dict(destinations or {})
        self._entry_ids = list(entry_ids or [])
        self._extractor = extractor or ExifMetadataExtractor()
        self._cache_dir = cache_dir
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        images: ImageIndexRepository | None = None
        folders: IndexedFolderRepository | None = None
        try:
            images = ImageIndexRepository(self._db_path, key=self._key)
            repository = RecycleBinRepository(images)
            storage = RecycleBinStorage(repository, self._db_path)
            if self._operation == "move_marked":
                items = images.get_marked_paths(image_set_id=self._marked_set_id)
            elif self._operation in ("restore", "retry", "reconcile"):
                folders = IndexedFolderRepository(self._db_path, key=self._key)
                if self._operation == "restore":
                    items = list(self._destinations)
                elif self._operation == "reconcile":
                    entries = repository.list_entries()
                    items = [entry.id for entry in entries if entry.state != "binned"]
                    items.extend(
                        entry.id for entry in entries
                        if entry.state == "binned" and storage.needs_encryption(entry)
                    )
                else:
                    items = self._entry_ids
            elif self._operation == "purge":
                items = self._entry_ids
            elif self._operation == "expire":
                items = [entry.id for entry in repository.list_expired(datetime.now(timezone.utc))]
            else:
                raise ValueError(_("Unknown Recycle Bin operation: {operation}").format(operation=self._operation))

            cache_stamps: dict[str, tuple[float, int]] = {}
            batch_id = uuid4().hex
            completed_ids: list[str] = []
            completed_paths: list[str] = []
            failures: list[RecycleBinFailure] = []
            unindexed_paths: list[str] = []
            warnings: list[str] = []
            moved_paths: list[str] = []
            self.progress.emit(0, len(items))
            for index, item in enumerate(items):
                if self._cancel.is_set():
                    break
                try:
                    if self._operation == "move_marked":
                        path = Path(item)
                        if self._cache_dir is not None:
                            rows = images.get_images_by_paths([item])
                            if rows:
                                cache_stamps[item] = (rows[0][5], rows[0][4])
                        image_identity, image_sha256 = fingerprint_file(
                            path, cancel_check=self._cancel.is_set,
                        )
                        sidecar = FilesystemSidecarRepository.sidecar_path(path)
                        try:
                            sidecar.lstat()
                        except FileNotFoundError:
                            sidecar_size = None
                            sidecar_sha256 = None
                        else:
                            sidecar_identity, sidecar_sha256 = fingerprint_file(
                                sidecar, cancel_check=self._cancel.is_set,
                            )
                            sidecar_size = sidecar_identity.size
                        if self._cancel.is_set():
                            break
                        entry = repository.create_entry(
                            path, batch_id=batch_id, source="marked",
                            image_size=image_identity.size, sidecar_size=sidecar_size,
                            removed_at=datetime.now(timezone.utc), retention=self._retention,
                            expected_image_sha256=image_sha256,
                            expected_sidecar_sha256=sidecar_sha256,
                        )
                        storage.prepare(entry.id, cancel_check=self._cancel.is_set)
                        if self._cancel.is_set():
                            repository.record_error(entry.id, _("Canceled before moving the original"))
                            break
                        storage.move_prepared(entry.id)
                        completed_ids.append(entry.id)
                        completed_paths.append(item)
                        moved_paths.append(item)
                    elif self._operation in ("restore", "retry", "reconcile"):
                        entry = repository.get_entry(item)
                        if self._operation == "reconcile" and entry.state == "binned":
                            storage.encrypt_legacy(item)
                            self.progress.emit(index + 1, len(items))
                            continue
                        if self._operation == "reconcile" and entry.state in ("staging", "prepared"):
                            message = entry.error or _("Interrupted removal requires review and retry")
                            if entry.error is None:
                                repository.record_error(item, message)
                            raise ValueError(message)
                        if self._operation == "retry" and entry.state in ("staging", "prepared"):
                            if entry.source == "duplicates":
                                raise ValueError(_("Return to duplicate review to retry this removal"))
                            if self._cache_dir is not None:
                                rows = images.get_images_by_paths([entry.original_path])
                                if rows:
                                    cache_stamps[entry.original_path] = (rows[0][5], rows[0][4])
                            if entry.expected_image_sha256 is None:
                                raise ValueError(_("Removal lacks the original file fingerprint"))
                            if entry.state == "staging":
                                storage.prepare(item, cancel_check=self._cancel.is_set)
                            if self._cancel.is_set():
                                repository.record_error(item, _("Canceled before moving the original"))
                                break
                            storage.move_prepared(item)
                            completed_ids.append(item)
                            completed_paths.append(entry.original_path)
                            moved_paths.append(entry.original_path)
                            self.progress.emit(index + 1, len(items))
                            continue
                        if self._operation in ("retry", "reconcile") and entry.state == "purging":
                            if self._operation == "reconcile" and not Path(entry.original_path).parent.is_dir():
                                message = _("Original folder is unavailable; purge retry deferred")
                                repository.record_error(item, message)
                                raise OSError(message)
                            storage.purge(item)
                            completed_ids.append(item)
                            self.progress.emit(index + 1, len(items))
                            continue
                        if self._operation in ("retry", "reconcile"):
                            if entry.destination_path is None:
                                raise ValueError(_("Entry has no interrupted operation to retry"))
                            destination = Path(entry.destination_path)
                        else:
                            destination = self._destinations[item]
                        if entry.state in ("binned", "restoring"):
                            storage.restore_files(item, destination)
                        if folders is None:
                            raise RuntimeError(_("Indexed folder repository is unavailable"))
                        reindexer = RecycleBinReindexer(images, folders, self._extractor)
                        if not storage.complete_restore(item, reindexer):
                            unindexed_paths.append(str(destination))
                        completed_ids.append(item)
                        completed_paths.append(str(destination))
                    else:
                        if self._operation == "expire":
                            entry = repository.get_entry(item)
                            if not Path(entry.original_path).parent.is_dir():
                                message = _("Original folder is unavailable; automatic expiry deferred")
                                repository.record_error(item, message)
                                raise OSError(message)
                        storage.purge(item)
                        completed_ids.append(item)
                except Exception as exc:  # noqa: BLE001 — retain per-item results and report
                    if isinstance(exc, InterruptedError) and self._cancel.is_set():
                        break
                    _log.exception("Recycle Bin operation failed for %s", item)
                    failures.append(RecycleBinFailure(item, f"{type(exc).__name__}: {exc}"))
                self.progress.emit(index + 1, len(items))
            if self._cache_dir is not None:
                for path in moved_paths:
                    stamp = cache_stamps.get(path)
                    if stamp is None:
                        warnings.append(_("Cache stamp unavailable: {path}").format(path=path))
                    else:
                        warnings.extend(remove_media_caches(
                            self._cache_dir, [(path, stamp[0], stamp[1])],
                            encrypted=bool(self._key),
                        ))
            self.result_ready.emit(RecycleBinBatchResult(
                batch_id, tuple(completed_ids), tuple(completed_paths),
                tuple(failures), self._cancel.is_set(), tuple(unindexed_paths),
                self._operation, tuple(warnings),
            ))
        except Exception as exc:  # noqa: BLE001 — report worker setup failures
            _log.exception("Recycle Bin worker failed")
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            if folders is not None:
                folders.close()
            if images is not None:
                images.close()
            self._key = ""
