from __future__ import annotations

import json
import logging
import math
import os
import time
from datetime import timedelta
from pathlib import Path
from typing import Callable, Sequence

import sqlcipher3
from PySide6.QtCore import Property, QObject, Signal, Slot

from ...data.duplicate_review_repository import DuplicateReviewRepository, SavedReviewGroup
from ...data.image_index_repository import ImageIndexRepository
from ...data.indexed_folder_repository import IndexedFolderRepository
from ...data.recycle_bin_repository import RecycleBinRepository
from ...i18n import _
from ...indexing.duplicate_apply import DuplicateApplyGroup, DuplicateApplyResult
from ...indexing.duplicate_scan import DuplicateScanReload, DuplicateScanResult
from ...models.duplicate_settings import DuplicateSettings
from ..models.duplicate_group_list_model import DuplicateGroupListModel
from ..models.settings_model import SettingsModel
from ..workers.duplicate_worker import DuplicateApplyWorker, DuplicateScanWorker

_log = logging.getLogger(__name__)
_monotonic = time.monotonic

# Worker stages grouped into the detection methods the user enabled.
_STEP_OF_STAGE = {
    "sizes": "exact", "exact": "exact", "likely": "likely",
    "visual_prepare": "visual", "visual": "visual",
}
# Wait this long into a stage before estimating its remaining time.
_ESTIMATE_AFTER_SECONDS = 2.0


class DuplicateController(QObject):
    busyChanged = Signal()
    progressChanged = Signal()
    selectedGroupChanged = Signal()
    reportChanged = Signal()
    operationCompleted = Signal(object)
    operationFailed = Signal(str)
    # Emitted after (re)opening the database; the saved review is not loaded yet.
    attached = Signal()

    def __init__(
        self, db_path: Path, settings: SettingsModel | None,
        *, is_other_busy: Callable[[], bool], parent: QObject | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._settings = settings
        self._cache_dir = cache_dir
        self._is_other_busy = is_other_busy
        self._images: ImageIndexRepository | None = None
        self._folders: IndexedFolderRepository | None = None
        self._reviews: DuplicateReviewRepository | None = None
        self._key = ""
        self._model = DuplicateGroupListModel()
        self._model.setParent(self)
        self._model.set_reference_loader(self._load_group_reference_data)
        self._worker: DuplicateScanWorker | DuplicateApplyWorker | None = None
        self._result: DuplicateScanResult | DuplicateScanReload | DuplicateApplyResult | None = None
        self._error = ""
        self._report = ""
        self._selected_key = ""
        self._details = "{}"
        self._retry_entries = "[]"
        self._stage = ""
        self._done = 0
        self._total = 0
        self._steps: tuple[str, ...] = ()
        self._groups_found = 0
        self._stage_started = 0.0
        self._remaining = -1
        self._scan_warnings: list[str] = []

    @Property(QObject, constant=True)
    def model(self) -> DuplicateGroupListModel:
        return self._model

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._worker is not None

    @Property(str, notify=progressChanged)
    def progressStage(self) -> str:
        return self._stage

    @Property(int, notify=progressChanged)
    def progress(self) -> int:
        return self._done

    @Property(int, notify=progressChanged)
    def progressTotal(self) -> int:
        return self._total

    @Property(int, notify=progressChanged)
    def progressStep(self) -> int:
        """1-based detection step of the current stage, or 0 outside detection."""
        step = _STEP_OF_STAGE.get(self._stage)
        return self._steps.index(step) + 1 if step in self._steps else 0

    @Property(int, notify=progressChanged)
    def progressSteps(self) -> int:
        return len(self._steps)

    @Property(int, notify=progressChanged)
    def groupsFound(self) -> int:
        return self._groups_found

    @Property(int, notify=progressChanged)
    def remainingSeconds(self) -> int:
        """Estimated seconds left in the current stage, or -1 when unknown."""
        return self._remaining

    @Property(str, notify=selectedGroupChanged)
    def selectedGroupJson(self) -> str:
        return self._details

    @Property(str, notify=selectedGroupChanged)
    def retryableEntriesJson(self) -> str:
        return self._retry_entries

    @Property(str, notify=reportChanged)
    def report(self) -> str:
        return self._report

    def attach(
        self, images: ImageIndexRepository, folders: IndexedFolderRepository, key: str,
    ) -> None:
        if self._reviews is not None or self._worker is not None:
            raise RuntimeError(_("Duplicate review is already open"))
        self._reviews = DuplicateReviewRepository(images)
        self._images = images
        self._folders = folders
        self._key = key
        self.attached.emit()

    def detach(self) -> None:
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.cancel()
            worker.wait()
        self._images = None
        self._folders = None
        self._reviews = None
        self._key = ""
        self._result = None
        self._error = self._report = self._selected_key = self._stage = ""
        self._details = "{}"
        self._retry_entries = "[]"
        self._done = self._total = 0
        self._steps = ()
        self._groups_found = 0
        self._remaining = -1
        self._scan_warnings = []
        self._model.set_groups([])
        self._model.clear_reference_data()
        self._model.setFilter("", False)
        self.selectedGroupChanged.emit()
        self.progressChanged.emit()
        self.reportChanged.emit()
        if worker is not None:
            self.busyChanged.emit()

    def _ensure_available(self) -> None:
        if self._reviews is None or self._images is None or self._folders is None:
            raise RuntimeError(_("Duplicate review is locked"))
        if self._worker is not None or self._is_other_busy():
            raise RuntimeError(_("Another operation is already running"))

    def _start_worker(
        self, worker: DuplicateScanWorker | DuplicateApplyWorker, steps: tuple[str, ...] = (),
    ) -> None:
        self._worker = worker
        self._result = None
        self._error = self._report = ""
        self._stage = ""
        self._done = self._total = 0
        self._steps = steps
        self._groups_found = 0
        self._stage_started = _monotonic()
        self._remaining = -1
        worker.progress.connect(self._on_progress)
        if isinstance(worker, DuplicateScanWorker):
            worker.group_ready.connect(self._on_group)
        worker.result_ready.connect(self._on_result)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_finished)
        worker.start()
        self.busyChanged.emit()
        self.progressChanged.emit()
        self.reportChanged.emit()

    @Slot("QVariantList")
    @Slot("QVariantList", "QVariantList")
    def startScan(self, scope_paths: list[object], set_ids: list[object] | None = None) -> None:
        try:
            self._ensure_available()
            if not all(isinstance(item, str) for item in scope_paths):
                raise ValueError(_("Invalid duplicate folder scope"))
            requested_sets = list(set_ids or [])
            if not all(
                isinstance(item, (int, float)) and not isinstance(item, bool)
                and float(item).is_integer() and item > 0
                for item in requested_sets
            ):
                raise ValueError(_("Duplicate scan scope contains an unknown image set"))
            assert self._folders is not None
            enabled = self._folders.get_enabled_folders()
            by_path = {
                os.path.normcase(os.path.normpath(folder.path)): folder.id for folder in enabled
            }
            requested = [
                os.path.normcase(os.path.normpath(item))
                for item in scope_paths if isinstance(item, str)
            ]
            if any(path not in by_path for path in requested):
                raise ValueError(_("Duplicate scope includes a disabled or unknown folder"))
            settings = self._settings.duplicate_settings if self._settings else DuplicateSettings()
            visual = settings.visual
            warnings: list[str] = []
            if visual and self._settings is not None and not self._settings.ai_enabled:
                if not settings.exact and not settings.likely:
                    raise ValueError(_("Enable local AI indexing or select another detection method"))
                visual = False
                warnings.append(_("Visual matching was skipped because local AI indexing is disabled."))
            self._model.set_groups([])
            self._model.clear_reference_data()
            self._selected_key = ""
            self._details = "{}"
            self._retry_entries = "[]"
            self.selectedGroupChanged.emit()
            worker = DuplicateScanWorker(
                self._db_path, self._key,
                folder_ids=[by_path[path] for path in requested] if requested else None,
                set_ids=[int(item) for item in requested_sets if isinstance(item, (int, float))],
                exact=settings.exact, likely=settings.likely, visual=visual,
                minimum_similarity=settings.minimum_similarity,
                preferred_folder=settings.preferred_folder,
                cache_dir=self._cache_dir,
            )
            self._scan_warnings = warnings
            steps = (("exact",) if settings.exact else ()) + (("likely",) if settings.likely else ())
            self._start_worker(worker, steps + (("visual",) if visual else ()))
            if warnings:
                self._report = "\n".join(warnings)
                self.reportChanged.emit()
        except (OSError, ValueError, RuntimeError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    @Slot()
    def loadLatest(self) -> None:
        try:
            self._ensure_available()
            assert self._reviews is not None
            latest = self._reviews.latest_saved_scan()
            if latest is None:
                return
            self._scan_warnings = []
            self._start_worker(DuplicateScanWorker(
                self._db_path, self._key, reload_scan_id=latest.scan_id,
            ))
        except (OSError, ValueError, RuntimeError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    @Slot()
    def cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel()

    @Slot(str)
    def selectGroup(self, group_key: str) -> None:
        try:
            group = self._model.get_group(group_key)
            self._model.ensure_loaded(group_key)
            self._selected_key = group_key
            self._update_details(group)
        except (KeyError, ValueError, sqlcipher3.DatabaseError) as exc:
            self._selected_key = ""
            self._details = "{}"
            self._retry_entries = "[]"
            self.selectedGroupChanged.emit()
            self.operationFailed.emit(str(exc))

    def _update_details(self, group: SavedReviewGroup) -> None:
        if self._images is None:
            raise RuntimeError(_("Duplicate review is locked"))
        paths = [member.path for member in group.members]
        rows = {row[1]: row for row in self._images.get_images_by_paths(paths)}
        image_sets = self._images.list_image_sets()
        members: list[dict[str, object]] = []
        for member in group.members:
            row = rows.get(member.path)
            if row is None:
                if not group.stale:
                    raise ValueError(_("Image is no longer indexed: {path}").format(path=member.path))
                members.append({
                    "path": member.path, "filename": Path(member.path).name,
                    "metadata": {}, "size": 0, "choice": group.review.choices[member.path],
                    "sidecar": member.sidecar_sha256 is not None, "description": "",
                    "tags": [], "sets": [],
                })
                continue
            members.append({
                "path": member.path,
                "filename": row[2],
                "metadata": json.loads(row[3]),
                "size": row[4],
                "choice": group.review.choices[member.path],
                "sidecar": member.sidecar_sha256 is not None,
                "description": self._images.get_description(member.path),
                "tags": self._images.get_free_tags(member.path),
                "sets": [
                    item["name"] for item in image_sets
                    if self._images.image_set_contains_path(item["id"], member.path)
                ],
            })
        self._details = json.dumps({
            "key": group.review.key, "type": group.review.match_type,
            "status": group.review.status, "reference": group.review.reference,
            "stale": group.stale, "members": members,
        }, ensure_ascii=False)
        paths_to_retry = {
            member.path for member in group.members
            if group.review.choices[member.path] == "bin"
        }
        self._retry_entries = json.dumps([
            {"id": entry.id, "path": entry.original_path}
            for entry in RecycleBinRepository(self._images).list_entries()
            if entry.source == "duplicates" and entry.state in ("staging", "prepared")
            and entry.original_path in paths_to_retry
        ], ensure_ascii=False)
        self.selectedGroupChanged.emit()

    def _review_action(self, action: str, path: str = "", choice: str = "") -> None:
        if self._reviews is None:
            raise RuntimeError(_("Duplicate review is locked"))
        if self._worker is not None:
            raise RuntimeError(_("Wait for the current duplicate operation"))
        group = self._model.get_group(self._selected_key)
        if group.stale:
            raise ValueError(_("Files changed since review; scan again before deciding"))
        if action == "choice":
            if choice == "keep":
                review = self._reviews.set_choice(group.review.key, path, "keep")
            elif choice == "bin":
                review = self._reviews.set_choice(group.review.key, path, "bin")
            elif choice == "undecided":
                review = self._reviews.set_choice(group.review.key, path, "undecided")
            else:
                raise ValueError(_("Invalid duplicate review choice"))
        elif action == "keep_all":
            review = self._reviews.keep_all(group.review.key)
        elif action == "skip":
            review = self._reviews.skip(group.review.key)
        elif action == "pin":
            review = self._reviews.pin_reference(group.review.key, path)
        else:
            raise ValueError(_("Invalid duplicate review action"))
        updated = SavedReviewGroup(review, group.members)
        self._model.update_group(updated)
        finished = action in ("skip", "keep_all") or (
            group.review.status == "pending" and review.status != "pending"
        )
        next_key = self._model.next_visible_key(review.key) if finished else ""
        if next_key:
            self.selectGroup(next_key)
        else:
            self._update_details(updated)

    @Slot(str, str)
    def setChoice(self, path: str, choice: str) -> None:
        self._run_review_action("choice", path, choice)

    @Slot()
    def keepAll(self) -> None:
        self._run_review_action("keep_all")

    @Slot()
    def skip(self) -> None:
        self._run_review_action("skip")

    @Slot(str)
    def pinReference(self, path: str) -> None:
        self._run_review_action("pin", path)

    @Slot()
    def resetReview(self) -> None:
        try:
            if self._reviews is None:
                raise RuntimeError(_("Duplicate review is locked"))
            if self._worker is not None:
                raise RuntimeError(_("Wait for the current duplicate operation"))
            groups = self._model.all_groups()
            reviews = self._reviews.reset([group.review.key for group in groups])
            self._model.set_groups([
                SavedReviewGroup(review, group.members, stale=group.stale)
                for group, review in zip(groups, reviews)
            ])
            if self._selected_key:
                self._update_details(self._model.get_group(self._selected_key))
        except (KeyError, OSError, ValueError, RuntimeError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    def _run_review_action(self, action: str, path: str = "", choice: str = "") -> None:
        try:
            self._review_action(action, path, choice)
        except (KeyError, OSError, ValueError, RuntimeError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    def _apply_preview(self) -> tuple[str, list[DuplicateApplyGroup]]:
        self._ensure_available()
        items: list[dict[str, object]] = []
        groups: list[DuplicateApplyGroup] = []
        for group in self._model.all_groups():
            if group.stale or group.review.status != "reviewed":
                continue
            choices = group.review.choices
            keepers = [path for path, choice in choices.items() if choice == "keep"]
            targets = [member for member in group.members if choices[member.path] == "bin"]
            if not targets:
                continue
            groups.append(DuplicateApplyGroup(
                group.review.key, group.members, tuple(sorted(choices.items()))
            ))
            for target in targets:
                path = Path(target.path)
                sidecar = path.with_name(path.name + ".sidecar.json")
                items.append({
                    "group": group.review.key, "path": target.path, "keepers": keepers,
                    "sidecar": str(sidecar) if target.sidecar_sha256 is not None else "",
                    "bytes": path.stat().st_size + (
                        sidecar.stat().st_size if target.sidecar_sha256 is not None else 0
                    ),
                })
        return json.dumps(items, ensure_ascii=False, sort_keys=True), groups

    @Slot(result=str)
    def applyPreview(self) -> str:
        try:
            preview, _ = self._apply_preview()
            return preview
        except (KeyError, OSError, ValueError, RuntimeError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))
            return ""

    @Slot(str)
    def applyReviewed(self, confirmed_preview: str) -> None:
        try:
            preview, groups = self._apply_preview()
            if preview != confirmed_preview:
                raise ValueError(_("Duplicate choices or files changed; review the summary again"))
            if not groups:
                raise ValueError(_("No reviewed files are selected for removal"))
            days = self._settings.duplicate_settings.retention_days if self._settings else 30
            self._start_worker(DuplicateApplyWorker(
                self._db_path, self._key, groups,
                retention=timedelta(days=days) if days else None,
                cache_dir=self._cache_dir,
            ))
        except (KeyError, OSError, ValueError, RuntimeError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    @Slot(str)
    def retryRemoval(self, entry_id: str) -> None:
        try:
            self._ensure_available()
            group = self._model.get_group(self._selected_key)
            if entry_id not in {item["id"] for item in json.loads(self._retry_entries)}:
                raise ValueError(_("Select an interrupted removal in this review group"))
            requested = DuplicateApplyGroup(
                group.review.key, group.members, tuple(sorted(group.review.choices.items()))
            )
            self._start_worker(DuplicateApplyWorker(
                self._db_path, self._key, [requested], retention=None,
                retry_entry_id=entry_id, cache_dir=self._cache_dir,
            ))
        except (KeyError, OSError, ValueError, RuntimeError, sqlcipher3.DatabaseError) as exc:
            self.operationFailed.emit(str(exc))

    @Slot(str, int, int)
    def _on_progress(self, stage: str, done: int, total: int) -> None:
        if self._worker is None or self.sender() is not self._worker:
            return
        now = _monotonic()
        if stage != self._stage:
            self._stage_started = now
        self._stage, self._done, self._total = stage, done, total
        elapsed = now - self._stage_started
        self._remaining = (
            math.ceil(elapsed / done * (total - done))
            if 0 < done < total and elapsed >= _ESTIMATE_AFTER_SECONDS else -1
        )
        self.progressChanged.emit()

    @Slot(object)
    def _on_group(self, group: object) -> None:
        if self._worker is not None and self.sender() is self._worker and isinstance(group, SavedReviewGroup):
            self._model.add_group(group)
            self._groups_found += 1
            self.progressChanged.emit()

    def _load_group_reference_data(self, groups: Sequence[SavedReviewGroup]) -> None:
        if self._images is None:
            return
        paths = self._model.missing_reference_data([
            member.path for group in groups for member in group.members
        ])
        try:
            for start in range(0, len(paths), 500):
                self._model.set_reference_data(self._images.get_images_by_paths(paths[start:start + 500]))
        except sqlcipher3.DatabaseError as exc:
            _log.exception("Could not load duplicate card details")
            self.operationFailed.emit(str(exc))

    @Slot(object)
    def _on_result(self, result: object) -> None:
        if self._worker is not None and self.sender() is self._worker and isinstance(
            result, (DuplicateScanResult, DuplicateScanReload, DuplicateApplyResult),
        ):
            self._result = result

    @Slot(str)
    def _on_failed(self, error: str) -> None:
        if self._worker is not None and self.sender() is self._worker:
            self._error = error

    @Slot()
    def _on_finished(self) -> None:
        if self._worker is None or self.sender() is not self._worker:
            return
        self._worker = None
        result, error = self._result, self._error
        if isinstance(result, (DuplicateScanResult, DuplicateScanReload)):
            self._model.set_groups(result.groups)
            messages = self._scan_warnings + [
                _("{path}: {error}").format(path=issue.path, error=issue.message)
                for issue in result.issues
            ]
            if isinstance(result, DuplicateScanResult):
                messages.extend(
                    _("Folder unavailable: {path}").format(path=path)
                    for path in result.offline_folders
                )
                messages.append(_("AI coverage: {covered}/{total}").format(
                    covered=result.ai_covered, total=result.ai_total,
                ))
            if result.canceled:
                messages.append(_("Operation canceled."))
            self._report = "\n".join(messages)
            self._scan_warnings = []
        elif isinstance(result, DuplicateApplyResult):
            moved_paths = {path for _entry_id, path in result.moved}
            groups = [
                SavedReviewGroup(group.review, group.members, stale=True)
                if any(member.path in moved_paths for member in group.members)
                else group
                for group in self._model.all_groups()
            ]
            self._model.set_groups(groups)
            if moved_paths:
                self._selected_key = ""
                self._details = "{}"
                self._retry_entries = "[]"
                self.selectedGroupChanged.emit()
            elif self._selected_key:
                try:
                    self._update_details(self._model.get_group(self._selected_key))
                except (KeyError, ValueError, sqlcipher3.DatabaseError) as exc:
                    self._selected_key = ""
                    self._details = "{}"
                    self._retry_entries = "[]"
                    self.selectedGroupChanged.emit()
                    error = str(exc)
            self._report = "\n".join([
                _("Moved {count} file(s) to the Recycle Bin.").format(count=len(result.moved)),
                *([_("Operation canceled.")] if result.canceled else []),
                *[
                    _("{path}: {error}").format(path=failure.path, error=failure.message)
                    for failure in result.failures
                ],
                *[
                    _("Cache cleanup failed: {error}").format(error=warning)
                    for warning in result.warnings
                ],
            ])
        self.reportChanged.emit()
        self.busyChanged.emit()
        if result is not None:
            self.operationCompleted.emit(result)
        if error:
            self.operationFailed.emit(error)
        elif result is None:
            self.operationFailed.emit(_("Duplicate worker exited without a result"))
