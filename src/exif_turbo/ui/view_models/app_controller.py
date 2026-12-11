from __future__ import annotations

import base64
import html as html_lib
import io
import json
import logging
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, List, Sequence, Tuple

if TYPE_CHECKING:
    from PIL import Image as PilImage

    from ..providers.preview_image_provider import PreviewImageProvider
    from ..providers.thumb_image_provider import ThumbnailImageProvider

import sqlcipher3
from PIL import Image
from PySide6.QtCore import (
    Property,
    QObject,
    QByteArray,
    QMimeData,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QCursor, QDesktopServices, QGuiApplication, QImage

from ...data.ai_search_session import AiSearchSession
from ...data.ai_index_revision import AiIndexRevision
from ...data.ai_vector_backend import AiVectorIndexError
from ...data.hybrid_search import HybridSearchResults
from .search_coordinator import SearchCoordinator
from ...data.image_index_repository import (
    ImageIndexRepository,
)
from ...data.indexed_folder_repository import IndexedFolderRepository
from ...data.password_policy import validate_new_database_password
from ...data._connection import is_plaintext_database
from ...i18n import _
from ...indexing.exif_metadata_extractor import get_exiftool_version
from ...indexing.ai_indexer_service import (
    CLIP_MODEL_NAME,
    CLIP_PRETRAINED,
    CLIP_VECTOR_DIMENSION,
)
from ...indexing.image_utils import needs_rendered_decode
from ...models.indexed_folder import IndexedFolder
from ...models.hybrid_search_state import HybridSearchState
from ...models.derivative_export_flavour import DerivativeExportFlavour
from ...models.search_result import SearchResult
from ...models.image_search_query import (
    EncodedImageSearch, ImageSearchFile, ImageSearchPixels, ImageSearchQuery,
)
from ...tagging.derivative_export_service import (
    extract_embedded_keyword_labels,
    extract_embedded_description,
)
from ...tagging.media_tool_discovery import check_media_tools
from ...tagging.custom_tag_migration import CustomTagMigrationService
from ...utils.preview_cache import (
    clear_cached_previews_for,
    count_cached_previews,
    list_existing_previews,
    preview_cache_name_from_stamp,
    preview_dir,
)
from ...utils.json_export import JsonExportFormat
from ...utils.process_memory import current_rss_bytes
from ...utils.thumb_cache import thumb_cache_name_from_stamp
from ..models.checked_filter_proxy_model import CheckedFilterProxyModel
from ..models.exif_list_model import ExifListModel
from ..models.folder_list_model import FolderListModel
from ..models.search_list_model import SearchListModel
from ..models.settings_model import SettingsModel
from ..workers.ai_scan_worker import AiScanWorker
from ..workers.ai_search_worker import AiSearchWorker
from ..workers.hybrid_page_worker import HybridPageWorker
from ..workers.hybrid_search_worker import HybridSearchWorker
from ..workers.bulk_op_worker import BulkOpWorker
from ..workers.copy_tags_worker import CopyTagsWorker
from ..workers.derivative_export_worker import DerivativeExportWorker
from ..workers.derivative_export_worker import DerivativeExportWorker
from ..workers.folder_tree_worker import FolderTreeWorker
from ..workers.image_set_membership_worker import ImageSetMembershipWorker
from ..workers.index_worker import IndexWorker
from ..workers.maintenance_worker import MaintenanceWorker
from ..workers.password_change_worker import PasswordChangeWorker
from ..workers.preview_build_worker import PreviewBuildWorker
from ..workers.recycle_bin_worker import RecycleBinBatchResult
from ..workers.search_worker import SearchPageWorker, SearchWorker
from ..workers.thumb_worker import ThumbWorker
from ..workers.year_counts_worker import YearCountsWorker
from ...utils.preview_render import MAX_PREVIEW_PX, render_preview
from .mcp_controller import McpController
from .recycle_bin_controller import RecycleBinController
from .duplicate_controller import DuplicateController
from .tagging_controller import TaggingController

_PAGE_SIZE = 50
_BROWSE_JUMP_PAGE_SIZE = 500
_DEFAULT_WORKERS = max(1, (os.cpu_count() or 2) // 2)
_MAX_THUMB_WORKERS = 2
_log = logging.getLogger(__name__)


def _pyinstaller_clean_env() -> dict[str, str]:
    env = os.environ.copy()
    orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
    if orig is not None:
        env["LD_LIBRARY_PATH"] = orig
    else:
        env.pop("LD_LIBRARY_PATH", None)
    return env



def _qimage_thumbnail(image: QImage) -> str:
    """Return a small PNG data URL for *image*, shown while its search runs."""
    small = image.scaled(
        64, 64, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
    ).convertToFormat(QImage.Format.Format_RGBA8888)
    pixels = Image.frombytes("RGBA", (small.width(), small.height()), bytes(small.constBits()))
    buf = io.BytesIO()
    pixels.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class AppController(QObject):
    statusTextChanged = Signal()
    isIndexingChanged = Signal()
    isBuildingThumbsChanged = Signal()
    isBuildingPreviewsChanged = Signal()
    isAiScanningChanged = Signal()
    isAiSearchModeChanged = Signal()
    isHybridSearchModeChanged = Signal()
    hybridSortByChanged = Signal()
    hybridSearchStateChanged = Signal()
    aiEnabledChanged = Signal()
    imageSearchStateChanged = Signal()
    aiScanFolderIdChanged = Signal()
    aiScanFolderNameChanged = Signal()
    aiScanIsFullRescanChanged = Signal()
    aiScanCurrentChanged = Signal()
    aiScanTotalChanged = Signal()
    aiScanCurrentFileChanged = Signal()
    previewBuildFolderIdChanged = Signal()
    previewCurrentChanged = Signal()
    previewTotalChanged = Signal()
    previewCurrentFileChanged = Signal()
    useRawPreviewChanged = Signal()
    isCancelingChanged = Signal()
    detailsHtmlChanged = Signal()
    geoLocationUrlChanged = Signal()
    geoGoogleMapsUrlChanged = Signal()
    geoWikipediaUrlChanged = Signal()
    findScrollFractionChanged = Signal()
    selectedImageSourceChanged = Signal()
    selectedThumbSourceChanged = Signal()
    selectedHasPreviewChanged = Signal()
    totalResultsChanged = Signal()
    loadedResultsChanged = Signal()
    searchRestoreReady = Signal()
    searchStateSnapshotChanged = Signal()
    searchErrorChanged = Signal()
    isLockedChanged = Signal()
    isNewDatabaseChanged = Signal()
    unlockErrorChanged = Signal()
    indexCurrentChanged = Signal()
    indexTotalChanged = Signal()
    indexCurrentFileChanged = Signal()
    thumbCurrentChanged = Signal()
    thumbTotalChanged = Signal()
    thumbCurrentFileChanged = Signal()
    sortByChanged = Signal()
    extFilterChanged = Signal()
    searchImageSetFilterChanged = Signal()
    currentResultRowChanged = Signal()
    availableFormatsChanged = Signal()
    folderTreeChanged = Signal()
    folderFilterChanged = Signal()
    searchFolderFiltersChanged = Signal()
    indexedFoldersChanged = Signal()
    indexQueuePositionChanged = Signal()
    indexQueueTotalChanged = Signal()
    folderWorkflowRunningChanged = Signal()
    checkedCountChanged = Signal()
    checkedOnlyFilterChanged = Signal()
    currentProxyResultRowChanged = Signal()
    isBusyChanged = Signal()
    isSearchingChanged = Signal()
    busyLabelChanged = Signal()
    busyDetailChanged = Signal()
    bulkProgressChanged = Signal()
    refreshTagsChanged = Signal()
    isUnlockingChanged = Signal()
    passwordChangeFinished = Signal(bool, str)  # (success, message)
    busyCancelableChanged = Signal()
    exiftoolMissingChanged = Signal()
    exiftoolVersionChanged = Signal()
    mediaToolsChanged = Signal()
    clipboardCopyDone = Signal(str)  # message to show in toast
    dateFilterChanged = Signal()
    yearCountsChanged = Signal()
    yearCountsLoadingChanged = Signal()
    taggingStateChanged = Signal()
    bulkTagOperationChanged = Signal()
    derivativeOperationChanged = Signal()
    mcpStatusChanged = Signal()
    imageSetsChanged = Signal()
    imageSetMembersChanged = Signal()
    imageSetStatusChanged = Signal()
    imageSetOperationChanged = Signal()
    imageSetOperationProgressChanged = Signal()
    imageSetEmptyReplaceConfirmationRequired = Signal()
    actionScopeChanged = Signal()
    taggingSelectionChanged = Signal()
    recycleBatchChanged = Signal()

    def __init__(
        self,
        db_path: Path,
        search_model: SearchListModel,
        exif_model: ExifListModel,
        folder_model: FolderListModel,
        settings: SettingsModel | None = None,
        cache_dir: Path | None = None,
        thumb_provider: "ThumbnailImageProvider | None" = None,
        preview_provider: "PreviewImageProvider | None" = None,
        allow_plaintext_db: bool = False,
    ) -> None:
        super().__init__()
        self._db_path = db_path
        self._settings = settings
        self._cache_dir = cache_dir
        self._thumb_provider = thumb_provider
        self._preview_provider = preview_provider
        self._allow_plaintext_db = allow_plaintext_db
        self._repo: ImageIndexRepository | None = None
        self._folder_repo: IndexedFolderRepository | None = None
        self._recycle_bin = RecycleBinController(
            db_path, self, cache_dir=cache_dir,
            is_other_busy=lambda: (
                self._is_busy or self._is_indexing or self._is_building_thumbs
                or self._is_building_previews or self._is_ai_scanning
                or self._duplicates.is_busy
            ),
        )
        self._recycle_bin.operationCompleted.connect(self._on_recycle_bin_completed)
        self._recycle_bin.operationFailed.connect(self._on_recycle_bin_failed)
        self._duplicates = DuplicateController(
            db_path, settings,
            is_other_busy=lambda: (
                self._is_busy or self._is_indexing or self._is_building_thumbs
                or self._is_building_previews or self._is_ai_scanning
                or self._recycle_bin.is_busy
            ),
            parent=self, cache_dir=cache_dir,
        )
        self._duplicates.operationCompleted.connect(self._on_duplicates_completed)
        self._duplicates.operationFailed.connect(self._on_duplicates_failed)
        self._last_bin_batch_id = ""
        self._last_bin_entry_ids: list[str] = []
        self._key = ""
        self._search_model = search_model
        self._search_model.set_sha256_loader(
            lambda path: self._stored_sha256_label(path) or ""
        )
        self._exif_model = exif_model
        self._folder_model = folder_model
        self._status_text = _("Enter the database password to continue")
        self._status_folder_name = ""
        self._status_is_error = False
        self._is_locked = True
        self._is_new_database = not db_path.exists() or is_plaintext_database(db_path)
        self._unlock_error = ""
        self._is_indexing = False
        self._is_building_thumbs = False
        self._is_canceling = False
        self._index_current = 0
        self._index_total = 0
        self._index_current_file = ""
        self._thumb_current = 0
        self._thumb_total = 0
        self._thumb_current_file = ""
        self._details_html = ""
        self._geo_location_url = ""
        self._geo_google_maps_url = ""
        self._geo_wikipedia_url = ""
        self._find_scroll_fraction = 0.0
        self._selected_image_source = ""
        self._selected_thumb_source = ""
        self._selected_has_preview = False
        self._current_result_row: int = -1
        self._preview_bust: int = 0
        self._total_results = 0
        self._loaded_results = 0
        self._loaded_offset = 0
        self._loading = False
        self._pending_load_more_request = False
        self._search_error: str = ""
        self._details_plain_text = ""
        self._query_text = ""
        self._find_text = ""
        self._find_positions: List[Tuple[int, int]] = []
        self._find_index = -1
        self._sort_by = self._settings.sort_by if self._settings else "captured_desc"
        self._ext_filter = ""
        self._search_image_set_id: int | None = None
        self._available_formats: str = "[]"
        self._folder_filter: str = ""
        self._image_set_status = ""
        self._search_folder_filters: set[str] = set()
        # Snapshot of Search-tab filter state, captured when the user switches
        # to the Browse tab so the Browse view can show un-filtered folder
        # contents. Restored when the user returns to the Search tab.
        # `None` means no snapshot is currently held.
        self._search_state_snapshot: dict | None = None
        # When restoring from Browse → Search, load enough pages of results so
        # the previously-selected image (identified by its DB id) is included in
        # the model.  0 means no pending restore.
        self._pending_restore_image_id: int = 0
        # When jumping from Search → Browse, keep the target image id here
        # until it is actually loaded and selected in the Browse model.
        self._pending_browse_jump_id: int = 0
        self._folder_tree: str = "[]"
        self._folder_tree_dirty: bool = False
        self._folder_tree_worker: FolderTreeWorker | None = None
        self._folder_tree_worker_shows_busy_ui: bool = False
        self._pending_preview_path: str = ""
        # DB-stored (mtime, size) for the pending preview; used to compute the
        # on-disk cache filename without statting the (possibly missing) source.
        self._pending_preview_stamp: tuple[float, int] | None = None
        # Pixel count (width * height) from indexed exiftool metadata; passed
        # to providers so they can route large images to pyvips without probing.
        self._pending_preview_pixel_count: int | None = None
        self._index_worker: IndexWorker | None = None
        self._thumb_worker: ThumbWorker | None = None
        self._thumb_cancel_for_index_pending = False
        self._preview_worker: PreviewBuildWorker | None = None
        self._is_building_previews: bool = False
        self._preview_build_folder_id: int = 0
        self._preview_current: int = 0
        self._preview_total: int = 0
        self._preview_current_file: str = ""
        self._preview_oversized_skipped: int = 0
        self._ai_scan_worker: AiScanWorker | None = None
        self._is_ai_scanning: bool = False
        self._is_ai_search_mode: bool = False
        self._is_hybrid_search_mode: bool = False
        self._hybrid_sort_by = ""
        self._hybrid_results: HybridSearchResults | None = None
        self._hybrid_search_worker: HybridSearchWorker | None = None
        self._hybrid_data_version = 0
        self._hybrid_local_changes = 0
        self._hybrid_index_generation: tuple[int, int] | None = None
        self._hybrid_invalidation_timer = QTimer(self)
        self._hybrid_invalidation_timer.setInterval(1000)
        self._hybrid_invalidation_timer.timeout.connect(self._check_hybrid_generation)
        self._ai_enabled: bool = self._settings.ai_enabled if self._settings else False
        self._ai_search_worker: AiSearchWorker | None = None
        self._ai_search_session = AiSearchSession(self._db_path)
        self._image_search_query: ImageSearchQuery | None = None
        self._image_search_encoded: EncodedImageSearch | None = None
        self._image_search_message = ""
        self._image_search_action = ""
        self._image_search_precision = "normal"
        self._image_search_partial = False
        self._image_search_generation: tuple[tuple[int, int] | None, tuple[str, int]] | None = None
        self._pending_image_search_generation: tuple[tuple[int, int] | None, tuple[str, int]] | None = None
        self._image_search_timer = QTimer(self)
        self._image_search_timer.setInterval(1000)
        self._image_search_timer.timeout.connect(self._check_image_search_generation)
        self._last_ai_query: str = ""
        self._last_ai_precision: str = "normal"
        self._has_ai_search_run: bool = False
        # Set to True by aiSearch() so _on_search_finished always selects row 0
        # for a fresh AI search (not a browse-restore).
        self._ai_select_first: bool = False
        # All AI result rows held in memory so we can page them without SQL.
        self._ai_result_cache: list[SearchResult] = []
        # Semantic result paths BEFORE the date filter is applied.  Drives the
        # AI-mode year histogram so selecting a single year does not collapse
        # the other selectable years.
        self._ai_facet_paths: list[str] = []
        self._ai_scan_folder_id: int = 0
        self._ai_scan_folder_name: str = ""
        self._ai_scan_is_full_rescan: bool = False
        self._ai_scan_current: int = 0
        self._ai_scan_total: int = 0
        self._ai_scan_current_file: str = ""
        self._use_raw_preview: bool = False
        self._scanning_folder_id: int | None = None
        self._scanning_folder_name: str = ""
        self._thumb_folder_name: str = ""
        self._pending_thumb_folder_name: str = ""
        self._preview_build_folder_name: str = ""
        self._scan_queue: list[tuple[int, bool]] = []
        self._folder_workflow_queue: list[tuple[int, bool]] = []
        self._active_folder_workflow: tuple[int, bool] | None = None
        self._folder_workflow_step: str = ""
        self._index_queue_position = 0
        self._index_queue_total = 0
        self._app_closing = False
        self._pending_thumb_restart = False
        self._search_worker: SearchWorker | None = None
        self._year_counts_worker: YearCountsWorker | None = None
        self._pending_year_counts_serial: int = 0
        self._is_loading_year_counts: bool = False
        self._year_counts_loading_serial: int = 0
        self._load_more_worker: SearchPageWorker | HybridPageWorker | None = None
        self._page_load_mode = "append"
        self._search_coordinator = SearchCoordinator()
        self._date_from: int | None = None
        self._date_to: int | None = None
        self._year_counts: str = "[]"
        # Workers that have emitted results_ready but whose QThread cleanup has
        # not yet completed.  We keep them in this set so the Python object is
        # not garbage-collected while QThreadWrapper::run() is still unwinding
        # its C++ stack (which holds a reference via AutoDecRef).  Each worker
        # is removed in _on_search_worker_done, which is connected to
        # QThread.finished — emitted only after run() has fully returned.
        self._finishing_search_workers: set[QThread] = set()
        self._search_shows_busy_ui: bool = False
        self._filter_proxy: CheckedFilterProxyModel | None = None
        self._checked_only_filter_active: bool = False
        self._checked_total_count: int = 0
        self._checked_in_results_count: int = 0
        self._is_busy: bool = False
        self._is_searching: bool = False
        self._busy_cancelable: bool = True
        self._busy_label: str = ""
        self._busy_detail: str = ""
        self._bulk_progress: int = 0
        self._bulk_progress_total: int = 0
        self._bulk_worker: BulkOpWorker | None = None
        self._image_set_worker: ImageSetMembershipWorker | None = None
        self._action_image_set_id: int | None = None
        self._set_tagging_path: str | None = None
        self.currentResultRowChanged.connect(self.taggingSelectionChanged.emit)
        self.imageSetMembersChanged.connect(self._validate_set_tagging_selection)
        self.imageSetsChanged.connect(self._validate_set_tagging_selection)
        self.imageSetsChanged.connect(self.actionScopeChanged.emit)
        self.imageSetMembersChanged.connect(self.actionScopeChanged.emit)
        self.checkedCountChanged.connect(self.actionScopeChanged.emit)
        self.totalResultsChanged.connect(self.actionScopeChanged.emit)
        self.isLockedChanged.connect(self.actionScopeChanged.emit)
        self._image_set_progress = 0
        self._image_set_progress_total = 0
        self._maint_worker: MaintenanceWorker | None = None
        self._maint_operation: str = ""
        self._maint_folder_name: str = ""
        self._maint_status_operation: str = ""
        self._pending_remove_folder: IndexedFolder | None = None
        self._pending_export_path: Path | None = None
        self._is_unlocking: bool = False
        self._exiftool_missing: bool = False
        self._exiftool_version: str = ""  # populated lazily by checkExiftool slot
        self._media_tools_json = "[]"
        self._password_change_worker: PasswordChangeWorker | None = None
        self._password_change_old: str = ""
        self._password_change_new: str = ""
        self._tagging = TaggingController(
            db_path=db_path,
            settings=settings,
            get_key=lambda: self._key,
            is_locked=lambda: self._is_locked,
            get_repository=lambda: self._repo,
            get_folder_repository=lambda: self._folder_repo,
            selected_path=self._tagging_selected_path,
            refresh_after_mutation=self._refresh_after_tag_mutation,
            copy_worker_factory=lambda *args, **kwargs: CopyTagsWorker(*args, **kwargs),
            derivative_worker_factory=lambda *args, **kwargs: DerivativeExportWorker(
                *args, **kwargs
            ),
            parent=self,
        )
        self._tagging.taggingStateChanged.connect(self.taggingStateChanged)
        self._tagging.bulkTagOperationChanged.connect(self.bulkTagOperationChanged)
        self._tagging.derivativeOperationChanged.connect(self.derivativeOperationChanged)
        self._mcp = McpController(
            settings=settings,
            is_locked=lambda: self._is_locked,
            selected_path=self._tagging_selected_path,
            selected_image_id=self._mcp_selected_image_id,
            selected_metadata_json=self._mcp_selected_metadata_json,
            selected_has_preview=self._mcp_selected_has_preview,
            selected_free_tags=self._mcp_selected_free_tags,
            selected_description=self._mcp_selected_description,
            selected_description_excluded=self._mcp_selected_description_excluded,
            load_preview_image=self._mcp_load_preview_image,
            get_tagging_service=lambda: self._tagging.service,
            tagging_available=lambda: self._tagging.free_tagging_available,
            refresh_after_mutation=self._refresh_after_tag_mutation,
            list_image_sets=self._mcp_list_image_sets,
            get_image_set_images=self._mcp_get_image_set_images,
            load_indexed_preview_image=self._mcp_load_indexed_preview_image,
            set_image_custom_tags=self._mcp_set_image_custom_tags,
            set_image_description=self._mcp_set_image_description,
            set_image_description_excluded=self._mcp_set_image_description_excluded,
            selected_tag_exclusions=self._mcp_selected_tag_exclusions,
            set_image_embedded_tag_excluded=self._mcp_set_image_embedded_tag_excluded,
            set_image_all_embedded_tags_excluded=self._mcp_set_image_all_embedded_tags_excluded,
            parent=self,
        )
        self._mcp.mcpStatusChanged.connect(self.mcpStatusChanged)
        # Timer: kick off a batch thumb build while indexing runs. Fires 5 s
        # after indexing begins so the DB has a first batch of rows to process.
        self._thumb_batch_timer = QTimer(self)
        self._thumb_batch_timer.setInterval(5_000)
        self._thumb_batch_timer.timeout.connect(self._start_auto_thumbs)
        # Timer: refresh the search list with newly written thumbs every 10 s
        # during a thumb build — ensures mid-batch thumbnails appear on macOS
        # where LowestPriority threads are aggressively throttled by the OS.
        self._thumb_refresh_timer = QTimer(self)
        self._thumb_refresh_timer.setInterval(10_000)
        self._thumb_refresh_timer.timeout.connect(self._on_thumb_refresh_tick)
        # Timer: resume workers after yielding I/O bandwidth to a preview load.
        # This is a fallback only — the primary trigger is onPreviewStatusChanged()
        # called by QML when the image reaches Ready or Error status.  The timer
        # fires after 10 s so workers are not stuck paused if QML never reports
        # (e.g. empty source, app minimised, or the image provider crashes).
        self._preview_resume_timer = QTimer(self)
        self._preview_resume_timer.setSingleShot(True)
        self._preview_resume_timer.setInterval(10_000)
        self._preview_resume_timer.timeout.connect(self._resume_thumb_for_preview)
        # Timer: delay the full preview load by 150 ms so visible card thumbnails
        # in the list get a chance to render before the heavier preview decode starts.
        self._preview_delay_timer = QTimer(self)
        self._preview_delay_timer.setSingleShot(True)
        self._preview_delay_timer.setInterval(150)
        self._preview_delay_timer.timeout.connect(self._load_pending_preview)
        # Timer: log process memory every 30 s while background work runs, so
        # a memory blow-up can be traced from the log even if the OS kills us.
        self._memory_log_timer = QTimer(self)
        self._memory_log_timer.setInterval(30_000)
        self._memory_log_timer.timeout.connect(self._log_memory_usage)
        self._last_progress_update: float = 0.0
        self._last_thumb_progress_update: float = 0.0

    # ── Properties ───────────────────────────────────────────────────────────

    @Property(bool, notify=isLockedChanged)
    def isLocked(self) -> bool:
        return self._is_locked

    @Property(bool, notify=isNewDatabaseChanged)
    def isNewDatabase(self) -> bool:
        return self._is_new_database

    @Property(str, notify=unlockErrorChanged)
    def unlockError(self) -> str:
        return self._unlock_error

    @Property(str, constant=True)
    def appVersion(self) -> str:
        from exif_turbo import __version__
        return __version__

    @Property(str, notify=statusTextChanged)
    def statusText(self) -> str:
        return self._status_text

    @Property(str, notify=statusTextChanged)
    def statusFolderName(self) -> str:
        return self._status_folder_name

    @Property(bool, notify=statusTextChanged)
    def statusIsError(self) -> bool:
        return self._status_is_error

    @Property(bool, notify=isIndexingChanged)
    def isIndexing(self) -> bool:
        return self._is_indexing

    @Property(bool, notify=isBuildingThumbsChanged)
    def isBuildingThumbs(self) -> bool:
        return self._is_building_thumbs

    # ── Preview cache build state ──────────────────────────────────────────────

    @Property(bool, notify=isBuildingPreviewsChanged)
    def isBuildingPreviews(self) -> bool:
        return self._is_building_previews

    @Property(int, notify=previewBuildFolderIdChanged)
    def previewBuildFolderId(self) -> int:
        return self._preview_build_folder_id

    @Property(int, notify=previewCurrentChanged)
    def previewCurrent(self) -> int:
        return self._preview_current

    @Property(int, notify=previewTotalChanged)
    def previewTotal(self) -> int:
        return self._preview_total

    @Property(str, notify=previewCurrentFileChanged)
    def previewCurrentFile(self) -> str:
        return self._preview_current_file

    @Property(bool, notify=useRawPreviewChanged)
    def useRawPreview(self) -> bool:
        return self._use_raw_preview

    # ── AI-scan state ──────────────────────────────────────────────────────────

    @Property(bool, notify=isAiScanningChanged)
    def isAiScanning(self) -> bool:
        return self._is_ai_scanning

    @Property(int, notify=aiScanFolderIdChanged)
    def aiScanFolderId(self) -> int:
        return self._ai_scan_folder_id

    @Property(str, notify=aiScanFolderNameChanged)
    def aiScanFolderName(self) -> str:
        return self._ai_scan_folder_name

    @Property(bool, notify=aiScanIsFullRescanChanged)
    def aiScanIsFullRescan(self) -> bool:
        return self._ai_scan_is_full_rescan

    @Property(int, notify=aiScanCurrentChanged)
    def aiScanCurrent(self) -> int:
        return self._ai_scan_current

    @Property(int, notify=aiScanTotalChanged)
    def aiScanTotal(self) -> int:
        return self._ai_scan_total

    @Property(str, notify=aiScanCurrentFileChanged)
    def aiScanCurrentFile(self) -> str:
        return self._ai_scan_current_file

    # ── AI-search mode ─────────────────────────────────────────────────────────

    @Property(bool, notify=isAiSearchModeChanged)
    def isAiSearchMode(self) -> bool:
        return self._is_ai_search_mode

    @Property(bool, notify=isHybridSearchModeChanged)
    def isHybridSearchMode(self) -> bool:
        return self._is_hybrid_search_mode

    @Property(str, notify=hybridSortByChanged)
    def hybridSortBy(self) -> str:
        return self._hybrid_sort_by

    @Property(str, notify=hybridSearchStateChanged)
    def hybridQuery(self) -> str:
        return self._query_text

    @Property(str, notify=hybridSearchStateChanged)
    def hybridPrecision(self) -> str:
        return self._last_ai_precision

    @Property(int, notify=totalResultsChanged)
    def hybridTotalMatched(self) -> int:
        return self._hybrid_results.total_count if self._hybrid_results is not None else 0

    @Property(bool, notify=aiEnabledChanged)
    def aiEnabled(self) -> bool:
        return self._ai_enabled

    @Slot(bool)
    def setAiEnabled(self, value: bool) -> None:
        if value and self._settings and not self._settings.aiFeatureAvailable:
            value = False
        if self._ai_enabled == value:
            return
        self._ai_enabled = value
        if self._settings:
            self._settings.setAiEnabled(value)
        # If AI is turned off while in AI mode, revert to EXIF mode.
        if not value and self._is_ai_search_mode:
            self.setAiSearchMode(False)
        if not value and self._is_hybrid_search_mode:
            self.setHybridSearchMode(False)
            self._run_search()
        self.aiEnabledChanged.emit()

    # ── Tagging ───────────────────────────────────────────────────────────────

    @Property(bool, notify=taggingStateChanged)
    def taggingEnabled(self) -> bool:
        return self._tagging.tagging_enabled

    @Property(bool, notify=taggingStateChanged)
    def freeTaggingAvailable(self) -> bool:
        return self._tagging.free_tagging_available

    # ── MCP interface ─────────────────────────────────────────────────────────

    @Property(bool, notify=mcpStatusChanged)
    def mcpRunning(self) -> bool:
        return self._mcp.is_running

    @Property(str, notify=mcpStatusChanged)
    def mcpUrl(self) -> str:
        return self._mcp.url

    @Property(str, notify=mcpStatusChanged)
    def mcpStatusMessage(self) -> str:
        return self._mcp.status_message

    def _mcp_selected_image_row(
        self,
    ) -> tuple[int, str, str, str, int, float] | None:
        path = self._tagging_selected_path()
        if not path or self._repo is None:
            return None
        rows = self._repo.get_images_by_paths([path])
        return rows[0] if rows else None

    def _mcp_selected_image_id(self) -> int | None:
        if self._action_image_set_id is None:
            return self._search_model.get_image_id(self._current_result_row)
        row = self._mcp_selected_image_row()
        return None if row is None else row[0]

    def _mcp_selected_metadata_json(self) -> str | None:
        if self._action_image_set_id is None:
            return self._search_model.get_metadata_json(self._current_result_row)
        row = self._mcp_selected_image_row()
        return None if row is None else row[3]

    def _mcp_selected_has_preview(self) -> bool:
        if self._action_image_set_id is None:
            return self._selected_has_preview
        row = self._mcp_selected_image_row()
        return row is not None and self._compute_has_preview(row[1], (row[5], row[4]))

    def _mcp_selected_free_tags(self) -> tuple[str, ...]:
        path = self._tagging_selected_path()
        if not path:
            return ()
        if self._repo is not None:
            try:
                return self._repo.get_free_tags(path)
            except Exception:  # noqa: BLE001
                _log.exception("Failed to read free tags for MCP selection")
        return tuple(self._tagging.free_tags_model._rows)

    def _mcp_selected_description(self) -> str:
        path = self._tagging_selected_path()
        service = self._tagging.service
        if not path or service is None:
            return ""
        return service.get_image_tagging_state(path).description

    def _mcp_selected_description_excluded(self) -> bool:
        path = self._tagging_selected_path()
        service = self._tagging.service
        return bool(path and service and service.get_image_tagging_state(path).exclude_embedded_description)

    def _mcp_selected_tag_exclusions(self) -> tuple[tuple[str, ...], bool]:
        path = self._tagging_selected_path()
        service = self._tagging.service
        sidecar = service.get_image_tagging_state(path).sidecar if path and service else None
        return (
            ((), False) if sidecar is None
            else (sidecar.excluded_embedded_tags, sidecar.exclude_all_embedded_tags)
        )

    def _mcp_load_preview_image(self) -> PilImage.Image | None:
        path = self._tagging_selected_path()
        if not path:
            return None
        if self._action_image_set_id is not None:
            image_id = self._mcp_selected_image_id()
            return (
                None if image_id is None
                else self._mcp_load_indexed_preview_image(image_id)
            )
        try:
            return self._load_preview_for_clipboard(path)
        except Exception:  # noqa: BLE001
            _log.exception("Failed to load preview image for MCP")
            return None

    def _mcp_list_image_sets(self) -> list[dict[str, object]]:
        if self._repo is None or self._is_locked:
            raise RuntimeError("The active database is not available.")
        return self._repo.list_image_sets()

    def _mcp_get_image_set_images(
        self,
        set_id: int,
        limit: int,
        offset: int,
    ) -> list[dict[str, object]]:
        if self._repo is None or self._is_locked:
            raise RuntimeError("The active database is not available.")
        images = self._repo.get_image_set_members(
            set_id, limit=limit, offset=offset
        )
        service = self._tagging.service
        for image in images:
            image_path = str(image["path"])
            image["free_tags"] = list(self._repo.get_free_tags(image_path))
            state = None if service is None else service.get_image_tagging_state(image_path)
            image["description"] = "" if state is None else state.description
            image["exclude_embedded_description"] = bool(
                state and state.exclude_embedded_description
            )
            sidecar = None if state is None else state.sidecar
            image["excluded_embedded_tags"] = (
                [] if sidecar is None else list(sidecar.excluded_embedded_tags)
            )
            image["exclude_all_embedded_tags"] = bool(sidecar and sidecar.exclude_all_embedded_tags)
        return images

    def _mcp_load_indexed_preview_image(
        self,
        image_id: int,
    ) -> PilImage.Image | None:
        if self._repo is None or self._is_locked:
            return None
        info = self._repo.get_indexed_image_preview_info(image_id)
        if info is None:
            return None
        path, mtime, size = info
        try:
            if self._preview_provider is not None:
                cached = self._preview_provider._try_load_cached(
                    path, (mtime, size)
                )
                if cached is not None:
                    return cached
            return render_preview(path, MAX_PREVIEW_PX)
        except Exception:  # noqa: BLE001
            _log.exception("Failed to load indexed image preview for MCP: %s", path)
            return None

    def _mcp_set_image_custom_tags(
        self,
        image_id: int,
        image_path: str,
        labels: Sequence[str],
        mode: str,
    ) -> tuple[str, ...]:
        if not self._tagging.free_tagging_available:
            raise RuntimeError(
                "Custom tagging is disabled. Enable it in Settings before adding tags."
            )
        if self._repo is None or self._is_locked:
            raise RuntimeError("The active database is not available.")
        if self._repo.get_indexed_image_path(image_id) != image_path:
            raise RuntimeError("The image ID and path do not identify the same indexed image.")
        service = self._tagging.service
        if service is None:
            raise RuntimeError("Tagging service is not available.")
        if mode == "append":
            state = service.get_image_tagging_state(image_path).sidecar
            existing = () if state is None else state.free_tags
            labels = [*existing, *labels]
        elif mode != "replace":
            raise RuntimeError("mode must be 'append' or 'replace'.")
        result = service.replace_free_tags(image_path, labels)
        self._refresh_after_tag_mutation()
        return result.sidecar.free_tags

    def _mcp_set_image_description(
        self,
        image_id: int,
        image_path: str,
        description: str,
        mode: str,
    ) -> tuple[str, bool]:
        if not self._tagging.free_tagging_available:
            raise RuntimeError(
                "Custom tagging is disabled. Enable it in Settings before editing descriptions."
            )
        if self._repo is None or self._is_locked:
            raise RuntimeError("The active database is not available.")
        if self._repo.get_indexed_image_path(image_id) != image_path:
            raise RuntimeError("The image ID and path do not identify the same indexed image.")
        service = self._tagging.service
        if service is None:
            raise RuntimeError("Tagging service is not available.")
        result = service.set_description(image_path, description, mode)
        self._refresh_after_tag_mutation()
        return result.sidecar.description, result.changed

    def _mcp_set_image_description_excluded(
        self, image_id: int, image_path: str, excluded: bool
    ) -> tuple[bool, bool]:
        if not self._tagging.free_tagging_available:
            raise RuntimeError("Custom tagging is disabled or the database is locked.")
        if self._repo is None or self._is_locked:
            raise RuntimeError("The active database is not available.")
        if self._repo.get_indexed_image_path(image_id) != image_path:
            raise RuntimeError("The image ID and path do not identify the same indexed image.")
        service = self._tagging.service
        if service is None:
            raise RuntimeError("Tagging service is not available.")
        result = service.set_embedded_description_excluded(image_path, excluded)
        self._refresh_after_tag_mutation()
        return result.sidecar.exclude_embedded_description, result.changed

    def _mcp_set_image_embedded_tag_excluded(
        self, image_id: int, image_path: str, tag: str, excluded: bool
    ) -> tuple[tuple[str, ...], bool, bool]:
        return self._mcp_set_image_tag_exclusion(image_id, image_path, excluded, tag=tag)

    def _mcp_set_image_all_embedded_tags_excluded(
        self, image_id: int, image_path: str, excluded: bool
    ) -> tuple[tuple[str, ...], bool, bool]:
        return self._mcp_set_image_tag_exclusion(image_id, image_path, excluded)

    def _mcp_set_image_tag_exclusion(
        self, image_id: int, image_path: str, excluded: bool, *, tag: str | None = None,
    ) -> tuple[tuple[str, ...], bool, bool]:
        if not self._tagging.free_tagging_available:
            raise RuntimeError("Custom tagging is disabled or the database is locked.")
        if self._repo is None or self._is_locked:
            raise RuntimeError("The active database is not available.")
        if self._repo.get_indexed_image_path(image_id) != image_path:
            raise RuntimeError("The image ID and path do not identify the same indexed image.")
        service = self._tagging.service
        if service is None:
            raise RuntimeError("Tagging service is not available.")
        result = (
            service.set_all_embedded_tags_excluded(image_path, excluded) if tag is None
            else service.set_embedded_tag_excluded(image_path, tag, excluded)
        )
        self._refresh_after_tag_mutation()
        return (
            result.sidecar.excluded_embedded_tags,
            result.sidecar.exclude_all_embedded_tags, result.changed,
        )

    @Property(bool, notify=taggingStateChanged)
    def excludeEmbeddedDescription(self) -> bool:
        return self._tagging.exclude_embedded_description

    @Property(str, notify=taggingStateChanged)
    def embeddedImageDescription(self) -> str:
        return self._tagging.embedded_description

    @Property(str, notify=taggingStateChanged)
    def finalDerivativeDescription(self) -> str:
        return self._tagging.derivative_description

    @Slot(bool)
    def setSelectedEmbeddedDescriptionExcluded(self, excluded: bool) -> None:
        self._tagging.set_embedded_description_excluded(excluded)

    @Property(QObject, constant=True)
    def embeddedTagsModel(self) -> QObject:
        return self._tagging.embedded_tags_model

    @property
    def recycle_bin_controller(self) -> RecycleBinController:
        return self._recycle_bin

    @Property(QObject, constant=True)
    def recycleBin(self) -> QObject:
        return self._recycle_bin

    @property
    def duplicate_controller(self) -> DuplicateController:
        return self._duplicates

    @Property(QObject, constant=True)
    def duplicates(self) -> QObject:
        return self.duplicate_controller

    @Property(bool, notify=recycleBatchChanged)
    def hasRecycleBatch(self) -> bool:
        return bool(self._last_bin_entry_ids)

    def _set_last_recycle_batch(self, batch_id: str, entry_ids: list[str]) -> None:
        self._last_bin_batch_id = batch_id
        self._last_bin_entry_ids = entry_ids
        self.recycleBatchChanged.emit()

    @Slot()
    def undoRecycleBatch(self) -> None:
        try:
            self._recycle_bin.undo_batch(self._last_bin_batch_id, self._last_bin_entry_ids)
        except (KeyError, OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            self._on_recycle_bin_failed(str(exc))

    @Slot(result=bool)
    def selectRecycleBatch(self) -> bool:
        try:
            self._recycle_bin.select_batch(self._last_bin_batch_id, self._last_bin_entry_ids)
            return True
        except (KeyError, OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            self._on_recycle_bin_failed(str(exc))
            return False

    @Property(bool, notify=taggingStateChanged)
    def excludeAllEmbeddedTags(self) -> bool:
        return self._tagging.exclude_all_embedded_tags

    @Property(QObject, constant=True)
    def derivativeTagsModel(self) -> QObject:
        return self._tagging.derivative_tags_model

    @Property(QObject, constant=True)
    def freeTagsModel(self) -> QObject:
        return self._tagging.free_tags_model

    @Property(QObject, constant=True)
    def freeTagSuggestionsModel(self) -> QObject:
        return self._tagging.free_tag_suggestions_model

    @Property(str, notify=taggingStateChanged)
    def selectedTaggingError(self) -> str:
        return self._tagging.selected_error

    @Property(str, notify=taggingStateChanged)
    def selectedImageDescription(self) -> str:
        return self._tagging.selected_description

    @Property(str, notify=taggingStateChanged)
    def descriptionDraft(self) -> str:
        return self._tagging.description_draft

    @Property(bool, notify=taggingStateChanged)
    def descriptionDraftActive(self) -> bool:
        return self._tagging.description_draft_active

    @Property(bool, notify=taggingStateChanged)
    def descriptionDraftMatchesSelection(self) -> bool:
        return self._tagging.description_draft_matches_selection

    @Property(bool, notify=taggingStateChanged)
    def descriptionDraftCanEdit(self) -> bool:
        return self._tagging.description_draft_can_edit

    @Property(str, notify=taggingStateChanged)
    def descriptionDraftFilename(self) -> str:
        return self._tagging.description_draft_filename

    @Property(bool, notify=taggingStateChanged)
    def descriptionDraftSavedChanged(self) -> bool:
        return self._tagging.description_draft_saved_changed

    @Property(bool, notify=bulkTagOperationChanged)
    def isTaggingBulk(self) -> bool:
        return self._tagging.is_bulk_operation

    @Property(bool, notify=bulkTagOperationChanged)
    def isCopyingDescription(self) -> bool:
        return self._tagging.is_copying_description

    @Property(int, notify=bulkTagOperationChanged)
    def taggingBulkCurrent(self) -> int:
        return self._tagging.bulk_progress[0]

    @Property(int, notify=bulkTagOperationChanged)
    def taggingBulkTotal(self) -> int:
        return self._tagging.bulk_progress[1]

    @Property(str, notify=bulkTagOperationChanged)
    def taggingBulkSummary(self) -> str:
        return self._tagging.bulk_summary

    @Property(bool, notify=derivativeOperationChanged)
    def isExportingDerivatives(self) -> bool:
        return self._tagging.is_derivative_operation

    @Property(int, notify=derivativeOperationChanged)
    def derivativeCurrent(self) -> int:
        return self._tagging.derivative_progress[0]

    @Property(int, notify=derivativeOperationChanged)
    def derivativeTotal(self) -> int:
        return self._tagging.derivative_progress[1]

    @Property(str, notify=derivativeOperationChanged)
    def derivativeResultSummary(self) -> str:
        return self._tagging.derivative_summary

    @Property(bool, notify=isCancelingChanged)
    def isCanceling(self) -> bool:
        return self._is_canceling

    @Property(str, notify=detailsHtmlChanged)
    def detailsHtml(self) -> str:
        return self._details_html

    @Property(str, notify=detailsHtmlChanged)
    def detailsPlainText(self) -> str:
        return self._details_plain_text

    @Property(str, notify=geoLocationUrlChanged)
    def geoLocationUrl(self) -> str:
        return self._geo_location_url

    @Property(str, notify=geoGoogleMapsUrlChanged)
    def geoGoogleMapsUrl(self) -> str:
        return self._geo_google_maps_url

    @Property(str, notify=geoWikipediaUrlChanged)
    def geoWikipediaUrl(self) -> str:
        return self._geo_wikipedia_url

    @Property(float, notify=findScrollFractionChanged)
    def findScrollFraction(self) -> float:
        return self._find_scroll_fraction

    @Property(str, notify=selectedImageSourceChanged)
    def selectedImageSource(self) -> str:
        return self._selected_image_source

    @Property(str, notify=selectedImageSourceChanged)
    def pendingPreviewPath(self) -> str:
        return self._pending_preview_path

    @Property(str, notify=selectedThumbSourceChanged)
    def selectedThumbSource(self) -> str:
        return self._selected_thumb_source

    @Property(bool, notify=selectedHasPreviewChanged)
    def selectedHasPreview(self) -> bool:
        return self._selected_has_preview

    @Property(int, notify=currentResultRowChanged)
    def currentResultRow(self) -> int:
        return self._current_result_row

    @Property(str, notify=currentResultRowChanged)
    def selectedFilename(self) -> str:
        path = self._search_model.get_path(self._current_result_row)
        return Path(path).name if path else ""

    @Property(int, notify=totalResultsChanged)
    def totalResults(self) -> int:
        return self._total_results

    @Property(int, notify=loadedResultsChanged)
    def loadedResults(self) -> int:
        return self._loaded_results

    @Property(str, notify=searchErrorChanged)
    def searchError(self) -> str:
        return self._search_error

    @Property(int, notify=indexCurrentChanged)
    def indexCurrent(self) -> int:
        return self._index_current

    @Property(int, notify=indexTotalChanged)
    def indexTotal(self) -> int:
        return self._index_total

    @Property(str, notify=indexCurrentFileChanged)
    def indexCurrentFile(self) -> str:
        return self._index_current_file

    @Property(int, notify=thumbCurrentChanged)
    def thumbCurrent(self) -> int:
        return self._thumb_current

    @Property(int, notify=thumbTotalChanged)
    def thumbTotal(self) -> int:
        return self._thumb_total

    @Property(str, notify=thumbCurrentFileChanged)
    def thumbCurrentFile(self) -> str:
        return self._thumb_current_file

    @Property(str, notify=sortByChanged)
    def sortBy(self) -> str:
        return self._sort_by

    @Property(str, notify=extFilterChanged)
    def extFilter(self) -> str:
        return self._ext_filter

    @Property(str, notify=availableFormatsChanged)
    def availableFormats(self) -> str:
        return self._available_formats

    @Property(str, notify=folderFilterChanged)
    def folderFilter(self) -> str:
        return self._folder_filter

    @Property(bool, notify=searchStateSnapshotChanged)
    def hasSearchStateSnapshot(self) -> bool:
        return self._search_state_snapshot is not None

    @Property(int, notify=searchImageSetFilterChanged)
    def searchImageSetId(self) -> int:
        return -2 if self._search_image_set_id is None else self._search_image_set_id

    @Property(str, notify=searchFolderFiltersChanged)
    def searchFolderFilters(self) -> str:
        return json.dumps(sorted(self._search_folder_filters))

    @Property(int, notify=indexedFoldersChanged)
    def indexedFolderCount(self) -> int:
        return self._folder_model.rowCount()

    @Property(str, notify=indexedFoldersChanged)
    def searchFolderListJson(self) -> str:
        return json.dumps([
            {"path": f.path, "name": f.display_name, "status": f.status}
            for f in self._folder_model._rows
            if f.enabled
        ])

    @Property(str, notify=folderTreeChanged)
    def folderTree(self) -> str:
        return self._folder_tree

    @Property(int, notify=indexQueuePositionChanged)
    def indexQueuePosition(self) -> int:
        return self._index_queue_position

    @Property(int, notify=indexQueueTotalChanged)
    def indexQueueTotal(self) -> int:
        return self._index_queue_total

    @Property(bool, notify=folderWorkflowRunningChanged)
    def folderWorkflowRunning(self) -> bool:
        return bool(self._active_folder_workflow or self._folder_workflow_queue)

    @Property(int, notify=checkedCountChanged)
    def checkedCount(self) -> int:
        return self._checked_total_count

    @Property(int, notify=checkedCountChanged)
    def checkedInResultsCount(self) -> int:
        return self._checked_in_results_count

    @Property(bool, notify=checkedOnlyFilterChanged)
    def checkedOnlyFilter(self) -> bool:
        return self._checked_only_filter_active

    @Property(int, notify=currentProxyResultRowChanged)
    def currentProxyResultRow(self) -> int:
        if self._filter_proxy is None or self._current_result_row < 0:
            return self._current_result_row
        return self._filter_proxy.proxy_row_for(self._current_result_row)

    @Property(bool, notify=isBusyChanged)
    def isBusy(self) -> bool:
        return self._is_busy

    @Property(bool, notify=isSearchingChanged)
    def isSearching(self) -> bool:
        return self._is_searching

    @Property(str, notify=busyLabelChanged)
    def busyLabel(self) -> str:
        return self._busy_label

    @Property(str, notify=busyDetailChanged)
    def busyDetail(self) -> str:
        return self._busy_detail

    @Property(bool, notify=busyCancelableChanged)
    def busyCancelable(self) -> bool:
        return self._busy_cancelable

    @Property(int, notify=bulkProgressChanged)
    def bulkProgress(self) -> int:
        return self._bulk_progress

    @Property(int, notify=bulkProgressChanged)
    def bulkProgressTotal(self) -> int:
        return self._bulk_progress_total

    @Property(bool, notify=refreshTagsChanged)
    def isRefreshingTags(self) -> bool:
        return self._maint_operation == "refresh_sidecars"

    @Property(str, notify=refreshTagsChanged)
    def refreshTagsFolderName(self) -> str:
        return self._maint_folder_name

    @Property(int, notify=refreshTagsChanged)
    def refreshTagsCurrent(self) -> int:
        return self._bulk_progress

    @Property(int, notify=refreshTagsChanged)
    def refreshTagsTotal(self) -> int:
        return self._bulk_progress_total

    @Property(str, notify=refreshTagsChanged)
    def refreshTagsCurrentFile(self) -> str:
        return self._busy_detail

    @Property(bool, notify=refreshTagsChanged)
    def refreshTagsCancelable(self) -> bool:
        return self._busy_cancelable

    @Property(bool, notify=isUnlockingChanged)
    def isUnlocking(self) -> bool:
        return self._is_unlocking

    @Property(bool, notify=exiftoolMissingChanged)
    def exiftoolMissing(self) -> bool:
        return self._exiftool_missing

    @Property(str, notify=exiftoolVersionChanged)
    def exiftoolVersion(self) -> str:
        return self._exiftool_version

    @Property(str, notify=mediaToolsChanged)
    def mediaToolsJson(self) -> str:
        return self._media_tools_json

    @Property(float, notify=dateFilterChanged)
    def dateFrom(self) -> float:
        return float(self._date_from) if self._date_from is not None else -1.0

    @Property(float, notify=dateFilterChanged)
    def dateTo(self) -> float:
        return float(self._date_to) if self._date_to is not None else -1.0

    @Property(str, notify=yearCountsChanged)
    def yearCounts(self) -> str:
        return self._year_counts

    @Property(bool, notify=yearCountsLoadingChanged)
    def isLoadingYearCounts(self) -> bool:
        return self._is_loading_year_counts

    @Slot()
    def checkExiftool(self) -> None:
        """Re-probe exiftool and update exiftoolMissing / exiftoolVersion."""
        version = get_exiftool_version()
        missing = version == ""
        version_changed = version != self._exiftool_version
        missing_changed = missing != self._exiftool_missing
        self._exiftool_version = version
        self._exiftool_missing = missing
        if version_changed:
            self.exiftoolVersionChanged.emit()
        if missing_changed:
            self.exiftoolMissingChanged.emit()

    @Slot()
    def checkMediaTools(self) -> None:
        self._media_tools_json = json.dumps(check_media_tools())
        self.mediaToolsChanged.emit()

    def set_filter_proxy(self, proxy: CheckedFilterProxyModel) -> None:
        self._filter_proxy = proxy
        proxy.filterActiveChanged.connect(self._on_filter_active_changed)

    def _on_filter_active_changed(self) -> None:
        self.checkedOnlyFilterChanged.emit()
        self.currentProxyResultRowChanged.emit()

    def _recompute_checked_in_results(self) -> None:
        """Recompute total + in-result mark counts respecting enabled folders."""
        if self._repo is None:
            self._checked_total_count = 0
            self._checked_in_results_count = 0
            return
        if self._search_model.checked_count == 0:
            self._checked_total_count = 0
            self._checked_in_results_count = 0
            return
        self._checked_total_count = self._repo.count_images(
            "",
            restrict_to_enabled_folders=(self._folder_repo is not None),
            marked_only=True,
        )
        if self._is_hybrid_search_mode:
            self._checked_in_results_count = sum(
                self._search_model.is_path_checked(match.path)
                for match in (self._hybrid_results.matches if self._hybrid_results else ())
            )
            return
        path_filter = self._current_path_filter()
        self._checked_in_results_count = self._repo.count_images(
            self._query_text, ext_filter=self._ext_filter,
            path_filter=path_filter,
            restrict_to_enabled_folders=(self._folder_repo is not None),
            marked_only=True,
            date_from=self._date_from,
            date_to=self._date_to,
            image_set_id=self._search_image_set_id,
        )

    def _load_marks(self) -> None:
        """Restore marked image paths from the database into the in-memory set."""
        if self._repo is None:
            return
        try:
            paths = self._repo.get_marked_paths()
            self._search_model.set_checked_paths(paths)
            self._recompute_checked_in_results()
            self.checkedCountChanged.emit()
        except Exception as exc:
            _log.warning("Failed to load marks from DB: %s", exc)

    @Slot(object)
    def _on_recycle_bin_completed(self, result: object) -> None:
        if not isinstance(result, RecycleBinBatchResult) or self._repo is None:
            return
        if result.operation == "move_marked" and result.entry_ids:
            self._set_last_recycle_batch(result.batch_id, list(result.entry_ids))
        elif set(result.entry_ids) & set(self._last_bin_entry_ids):
            self._set_last_recycle_batch("", [])
        if result.paths:
            self._load_marks()
            self._load_formats()
            self._invalidate_folder_tree()
            self._load_indexed_folders()
            self.search(self._query_text)
            self.imageSetsChanged.emit()
            self.imageSetMembersChanged.emit()
        self._set_status(self._recycle_bin.report_text, error=bool(result.failures or result.warnings))

    @Slot(str)
    def _on_recycle_bin_failed(self, message: str) -> None:
        self._set_status(_("Recycle Bin operation failed: {error}").format(error=message), error=True)

    @Slot(object)
    def _on_duplicates_completed(self, result: object) -> None:
        from ...indexing.duplicate_apply import DuplicateApplyResult

        if not isinstance(result, DuplicateApplyResult) or self._repo is None:
            return
        refresh_error = ""
        try:
            self._recycle_bin.refresh()
        except (OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            refresh_error = str(exc)
        if result.moved:
            self._set_last_recycle_batch(result.batch_id, [entry_id for entry_id, _ in result.moved])
        if result.moved:
            self._load_marks()
            self._load_formats()
            self._invalidate_folder_tree()
            self._load_indexed_folders()
            self.search(self._query_text)
            self.imageSetsChanged.emit()
            self.imageSetMembersChanged.emit()
        if refresh_error:
            self._on_recycle_bin_failed(refresh_error)
        else:
            self._set_status(self._duplicates.report_text, error=bool(result.failures or result.warnings))

    @Slot(str)
    def _on_duplicates_failed(self, message: str) -> None:
        self._set_status(_("Duplicate operation failed: {error}").format(error=message), error=True)

    # ── Slots ─────────────────────────────────────────────────────────────────

    # ── Selection slots ───────────────────────────────────────────────────

    @Slot(bool)
    def setCheckedOnlyFilter(self, active: bool) -> None:
        if self._checked_only_filter_active == active:
            return
        self._checked_only_filter_active = active
        self.checkedOnlyFilterChanged.emit()
        self._run_search()

    def _current_path_filter(self) -> list[str] | None:
        if self._folder_filter:
            return [self._folder_filter]
        if self._search_folder_filters:
            return sorted(self._search_folder_filters)
        return None

    @Property(str, notify=imageSetsChanged)
    def imageSetsJson(self) -> str:
        if self._repo is None:
            return "[]"
        return json.dumps(self._repo.list_image_sets(), ensure_ascii=False)

    @Property(str, notify=imageSetStatusChanged)
    def imageSetStatus(self) -> str:
        return self._image_set_status

    @Property(bool, notify=imageSetOperationChanged)
    def imageSetOperationRunning(self) -> bool:
        return self._image_set_worker is not None

    @Property(int, notify=imageSetOperationProgressChanged)
    def imageSetOperationProgress(self) -> int:
        return self._image_set_progress

    @Property(int, notify=imageSetOperationProgressChanged)
    def imageSetOperationProgressTotal(self) -> int:
        return self._image_set_progress_total

    @Slot(int, int, int, result=str)
    def imageSetMembersJson(self, set_id: int, limit: int, offset: int) -> str:
        if self._repo is None:
            return "[]"
        try:
            members = self._repo.get_image_set_members(
                set_id, limit=limit, offset=offset
            )
        except Exception as exc:  # noqa: BLE001
            self._set_image_set_status(str(exc))
            return "[]"
        return json.dumps(members, ensure_ascii=False)

    @Slot(int, result=str)
    def imageSetMemberThumbnailSource(self, image_id: int) -> str:
        if self._repo is None or self._search_model.cache_dir is None:
            return ""
        info = self._repo.get_indexed_image_preview_info(image_id)
        if info is None:
            return ""
        path, mtime, size = info
        cache_name = thumb_cache_name_from_stamp(path, mtime, size)
        extension = ".enc" if self._key else ".png"
        if not (self._search_model.cache_dir / (cache_name[:-4] + extension)).is_file():
            return ""
        return f"image://thumb/{cache_name[:-4]}"

    def _set_image_set_status(self, message: str) -> None:
        self._image_set_status = message
        self.imageSetStatusChanged.emit()

    @Slot(int)
    def toggleChecked(self, proxy_row: int) -> None:
        row = self._filter_proxy.source_row_for(proxy_row) if self._filter_proxy else proxy_row
        is_checked_now = self._search_model.toggle_checked(row)
        path = self._search_model.get_path(row)
        if path is not None and self._repo is not None:
            self._repo.mark_image(path, is_checked_now)
        self._recompute_checked_in_results()
        self.checkedCountChanged.emit()
        if self._is_hybrid_search_mode and self._checked_only_filter_active:
            self._run_search()

    @Slot(int)
    def setActionImageSet(self, set_id: int) -> None:
        action_set_id = None if set_id == 0 else max(0, set_id)
        if self._action_image_set_id != action_set_id:
            self._action_image_set_id = action_set_id
            self._set_tagging_path = None
            self._refresh_tagging_selection()
            self.actionScopeChanged.emit()

    def _tagging_selected_path(self) -> str | None:
        if self._is_locked:
            return None
        if self._action_image_set_id is not None:
            return self._set_tagging_path
        return self._search_model.get_path(self._current_result_row)

    def _validate_set_tagging_selection(self) -> None:
        if (
            self._set_tagging_path and self._repo is not None
            and self._action_image_set_id is not None
            and not self._repo.image_set_contains_path(
                self._action_image_set_id, self._set_tagging_path
            )
        ):
            self._set_tagging_path = None
            self._refresh_tagging_selection()

    @Property(bool, notify=taggingSelectionChanged)
    def hasTaggingSelection(self) -> bool:
        return self._tagging_selected_path() is not None

    @Property(str, notify=taggingSelectionChanged)
    def taggingFilename(self) -> str:
        path = self._tagging_selected_path()
        return Path(path).name if path else ""

    @Property(str, notify=taggingSelectionChanged)
    def selectedSetMemberPath(self) -> str:
        return self._set_tagging_path or ""

    @Slot(str)
    def selectImageSetMember(self, path: str) -> None:
        if self._repo is None or not self._action_image_set_id or self._is_locked:
            return
        if path and not self._repo.image_set_contains_path(self._action_image_set_id, path):
            return
        self._set_tagging_path = path or None
        self._refresh_tagging_selection()

    def _refresh_tagging_selection(self) -> None:
        path = self._tagging_selected_path()
        metadata_json = "{}"
        if path and self._repo is not None:
            rows = self._repo.get_images_by_paths([path])
            if rows:
                metadata_json = rows[0][3]
        try:
            metadata = json.loads(metadata_json)
        except (TypeError, ValueError):
            metadata = {}
        self._tagging.set_embedded_tags(
            extract_embedded_keyword_labels(metadata) if isinstance(metadata, dict) else ()
        )
        self._tagging.set_embedded_description(
            extract_embedded_description(metadata) if isinstance(metadata, dict) else ""
        )
        self._tagging.refresh_selected_state()
        self.taggingSelectionChanged.emit()

    @Property(int, notify=actionScopeChanged)
    def actionImageCount(self) -> int:
        if self._action_image_set_id is None:
            return self._total_results
        if self._repo is None or self._action_image_set_id == 0:
            return 0
        return self._repo.count_images("", image_set_id=self._action_image_set_id)

    @Property(int, notify=actionScopeChanged)
    def actionMarkedCount(self) -> int:
        if self._action_image_set_id is None:
            return self._checked_total_count
        if self._repo is None or self._action_image_set_id == 0:
            return 0
        return self._repo.count_images(
            "", marked_only=True, image_set_id=self._action_image_set_id
        )

    @Slot()
    def selectAll(self) -> None:
        if self._repo is None:
            return
        self._start_bulk_op(
            "select_all",
            _("Selecting all matching images\u2026"),
            mark_value=True,
            image_paths=(
                self._reference_result_paths()
                if (self._is_ai_search_mode or self._is_hybrid_search_mode)
                and self._action_image_set_id is None
                else None
            ),
        )

    @Slot()
    def deselectAll(self) -> None:
        if self._repo is None:
            return
        self._start_bulk_op(
            "deselect_all",
            _("Deselecting all matching images\u2026"),
            mark_value=False,
        )

    @Slot()
    def invertSelection(self) -> None:
        if self._repo is None:
            return
        self._start_bulk_op(
            "invert",
            _("Inverting selection\u2026"),
        )

    @Slot()
    def selectMissingThumbnails(self) -> None:
        """Mark every matching image whose thumbnail is not yet cached.

        Images flagged unthumbnailable (``.skip`` sentinel) are excluded so
        running this repeatedly converges on the empty set.
        """
        if self._repo is None or self._cache_dir is None:
            return
        self._start_bulk_op(
            "select_missing_thumbs",
            _("Selecting images without a cached thumbnail\u2026"),
            cache_dir=self._cache_dir,
        )

    @Slot()
    def deleteMarkedImages(self) -> None:
        """Move marked images in the active scope to the Recycle Bin."""
        if self._repo is None:
            return
        if self.actionMarkedCount == 0:
            self._set_status(_("No marked images to move."))
            return
        if (
            self._is_busy or self._is_indexing or self._is_building_thumbs
            or self._is_building_previews or self._is_ai_scanning
            or self._duplicates.busy or self._action_image_set_id == 0
        ):
            self._set_status(_("Another operation is already running."), error=True)
            return
        days = self._settings.recycle_bin_retention_days if self._settings else 30
        try:
            self._recycle_bin.start(
                "move_marked", marked_set_id=self._action_image_set_id,
                retention=timedelta(days=days) if days else None,
            )
        except (OSError, RuntimeError, ValueError, sqlcipher3.DatabaseError) as exc:
            self._on_recycle_bin_failed(str(exc))

    @Slot(str)
    def exportMarkedMetadataJson(self, file_url: str) -> None:
        file_path = Path(QUrl(file_url).toLocalFile())
        if self._repo is None:
            return
        export_count = (
            self.actionImageCount if self._action_image_set_id is not None
            else self._checked_total_count
        )
        if export_count == 0:
            self._set_status(_("No marked images to export."))
            return
        self._pending_export_path = file_path
        self._start_bulk_op(
            "export_json",
            _("Exporting metadata\u2026"),
            file_path=file_path,
            sort_by=self._sort_by,
            json_format=self._settings.json_export_format if self._settings else None,
        )

    @Slot()
    def cancelBulkOp(self) -> None:
        if self._bulk_worker is not None:
            self._bulk_worker.cancel()
        if self._maint_worker is not None:
            self._maint_worker.cancel()

    @Slot()
    def cancelRefreshTags(self) -> None:
        if self._maint_operation == "refresh_sidecars" and self._maint_worker is not None:
            self._maint_worker.cancel()

    # ── Bulk-op worker helpers ────────────────────────────────────────────

    def _start_bulk_op(
        self,
        operation: str,
        label: str,
        *,
        mark_value: bool = True,
        file_path: Path | None = None,
        sort_by: str = "path_asc",
        json_format: JsonExportFormat | None = None,
        cache_dir: Path | None = None,
        image_paths: List[str] | None = None,
    ) -> None:
        """Spawn a BulkOpWorker and show the busy overlay."""
        if self._is_busy or self._action_image_set_id == 0:
            return
        set_scoped = self._action_image_set_id is not None
        if (
            self._is_hybrid_search_mode and not set_scoped
            and operation in {"select_all", "deselect_all", "invert", "select_missing_thumbs"}
        ):
            image_paths = self._reference_result_paths()
        self._bulk_worker = BulkOpWorker(
            self._db_path,
            self._key,
            operation,
            query="" if set_scoped else self._query_text,
            ext_filter="" if set_scoped else self._ext_filter,
            path_filter=None if set_scoped else self._current_path_filter(),
            restrict_to_enabled_folders=not set_scoped and self._folder_repo is not None,
            marked_only=False if set_scoped else self._checked_only_filter_active,
            mark_value=mark_value,
            file_path=file_path,
            sort_by=sort_by,
            json_format=json_format,
            cache_dir=cache_dir,
            image_paths=image_paths,
            date_from=None if set_scoped else self._date_from,
            date_to=None if set_scoped else self._date_to,
            image_set_id=self._action_image_set_id if set_scoped else self._search_image_set_id,
            marked_set_id=self._action_image_set_id,
            export_all_in_set=set_scoped and self.actionMarkedCount == 0,
        )
        self._bulk_worker.progress.connect(self._on_bulk_progress)
        self._bulk_worker.finished.connect(self._on_bulk_finished)
        self._bulk_worker.failed.connect(self._on_bulk_failed)
        self._bulk_worker.canceled.connect(self._on_bulk_canceled)
        self._bulk_progress = 0
        self._bulk_progress_total = 0
        self._busy_label = label
        self._busy_cancelable = True
        self._is_busy = True
        self.isBusyChanged.emit()
        self.busyLabelChanged.emit()
        self.busyCancelableChanged.emit()
        self.bulkProgressChanged.emit()
        self._bulk_worker.start()

    def _on_bulk_progress(self, done: int, total: int) -> None:
        self._bulk_progress = done
        self._bulk_progress_total = total
        self.bulkProgressChanged.emit()

    def _clear_bulk_busy(self) -> None:
        worker = self._bulk_worker
        if worker is not None:
            worker.wait()
        self._bulk_worker = None
        self._is_busy = False
        self.isBusyChanged.emit()

    def _on_bulk_finished(self) -> None:
        worker = self._bulk_worker
        if worker is None:
            return
        self._clear_bulk_busy()
        if worker._operation == "select_all":
            # RETURNING paths come directly from the UPDATE transaction \u2014
            # no cold-cache SELECT needed.  For a plain select-all the new
            # checked-in-results count equals the total result count.
            self._search_model.add_to_checked(worker.result_paths)
            self._recompute_checked_in_results()
            self.checkedCountChanged.emit()
        elif worker._operation == "deselect_all":
            self._search_model.remove_from_checked(worker.result_paths)
            self._recompute_checked_in_results()
            self.checkedCountChanged.emit()
        elif worker._operation == "invert":
            self._search_model.add_to_checked(worker.result_paths_added)
            self._search_model.remove_from_checked(worker.result_paths_removed)
            self._recompute_checked_in_results()
            self.checkedCountChanged.emit()
        elif worker._operation == "select_missing_thumbs":
            self._search_model.set_checked_paths(worker.result_paths)
            self._recompute_checked_in_results()
            self.checkedCountChanged.emit()
        elif worker._operation == "delete_marked":
            # Refresh the search list so deleted rows disappear, and report
            # the outcome in the status bar.
            self._search_model.set_checked_paths(worker.result_paths)
            self._load_formats()
            self._invalidate_folder_tree()
            self._load_indexed_folders()
            self.search(self._query_text)
            self.imageSetsChanged.emit()
            self.imageSetMembersChanged.emit()
            parts = [
                _("Deleted {n} image(s).").format(n=worker.result_deleted_count)
            ]
            if worker.result_missing_count:
                parts.append(
                    _("{n} were already missing.").format(
                        n=worker.result_missing_count
                    )
                )
            if worker.result_failed_count:
                parts.append(
                    _("{n} could not be deleted.").format(
                        n=worker.result_failed_count
                    )
                )
            self._set_status(" ".join(parts))
        elif worker._operation == "export_json":
            fp = self._pending_export_path
            self._pending_export_path = None
            if fp is not None:
                self._set_status(
                    _("Exported {count} image(s) to {name}").format(
                        count=worker.result_export_count, name=fp.name
                    )
                )
        if self._is_hybrid_search_mode and worker._operation in {
            "select_all", "deselect_all", "invert", "select_missing_thumbs"
        }:
            self._run_search()

    def _on_bulk_failed(self, msg: str) -> None:
        self._clear_bulk_busy()
        self._set_status(_("Operation failed: {}").format(msg))

    def _on_bulk_canceled(self) -> None:
        self._clear_bulk_busy()
        self._set_status(_("Operation canceled."))

    # ── Maintenance-op worker helpers (remove folder / reset database) ────────

    def _start_maintenance_op(
        self,
        operation: str,
        label: str,
        *,
        folder_id: int | None = None,
        folder_path: str | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        """Spawn a MaintenanceWorker and show the busy overlay."""
        if self._is_busy:
            return
        self._maint_operation = operation
        folder = self._folder_repo.get_by_id(folder_id) if self._folder_repo and folder_id else None
        self._maint_folder_name = folder.display_name if folder is not None else ""
        self._maint_status_operation = {
            "refresh_sidecars": _("Refresh Tags"),
            "remove_folder": _("Remove Folder"),
        }.get(operation, "")
        self._maint_worker = MaintenanceWorker(
            self._db_path,
            self._key,
            operation,
            folder_id=folder_id,
            folder_path=folder_path,
            cache_dir=cache_dir,
        )
        self._maint_worker.progress.connect(self._on_maint_progress)
        self._maint_worker.cancelable.connect(self._on_maint_cancelable)
        self._maint_worker.finished.connect(self._on_maint_finished)
        self._maint_worker.failed.connect(self._on_maint_failed)
        self._maint_worker.canceled.connect(self._on_maint_canceled)
        self._bulk_progress = 0
        self._bulk_progress_total = 0
        self._busy_detail = ""
        self._busy_label = label
        self._busy_cancelable = True
        self._is_busy = True
        self.isBusyChanged.emit()
        self.busyLabelChanged.emit()
        self.busyDetailChanged.emit()
        self.busyCancelableChanged.emit()
        self.bulkProgressChanged.emit()
        self.refreshTagsChanged.emit()
        if self._maint_folder_name and self._maint_status_operation:
            self._set_folder_operation_status(
                self._maint_folder_name,
                self._maint_status_operation,
                _("Starting..."),
            )
        self._maint_worker.start()

    def _on_maint_progress(self, done: int, total: int, message: str) -> None:
        self._bulk_progress = done
        self._bulk_progress_total = total
        self.bulkProgressChanged.emit()
        if message and message != self._busy_detail:
            self._busy_detail = message
            self.busyDetailChanged.emit()
        self.refreshTagsChanged.emit()
        if self._maint_folder_name and self._maint_status_operation:
            detail = _("{done} / {total}").format(done=done, total=total) if total else message
            self._set_folder_operation_status(
                self._maint_folder_name, self._maint_status_operation, detail
            )

    def _on_maint_cancelable(self, flag: bool) -> None:
        if self._busy_cancelable != flag:
            self._busy_cancelable = flag
            self.busyCancelableChanged.emit()
            self.refreshTagsChanged.emit()

    def _clear_maint_busy(self) -> None:
        worker = self._maint_worker
        if isinstance(worker, QThread):
            worker.wait()
        self._maint_worker = None
        self._is_busy = False
        self._busy_detail = ""
        self.isBusyChanged.emit()
        self.busyDetailChanged.emit()
        self.refreshTagsChanged.emit()

    @Slot()
    def _on_maint_finished(self) -> None:
        if self._app_closing or self._maint_worker is None:
            return
        sender = self.sender()
        if sender is not None and sender is not self._maint_worker:
            return
        operation = self._maint_operation
        worker = self._maint_worker
        folder_name = self._maint_folder_name
        self._maint_operation = ""
        self._clear_maint_busy()
        if operation == "remove_folder":
            self._finish_remove_folder()
            self._set_folder_operation_status(
                folder_name, _("Remove Folder"), _("Removed")
            )
        elif operation == "reset_database":
            self._finish_reset_database()
        elif operation == "remove_controlled_tags":
            self._finish_unlock_after_custom_tag_migration()
            if worker is not None and worker.sidecar_error_count:
                self._set_status(
                    _(
                        "Removed cached vocabulary tags, but {count} sidecar(s) "
                        "could not be cleaned; cleanup will retry on next unlock."
                    ).format(count=worker.sidecar_error_count)
                )
        elif operation == "refresh_sidecars" and worker is not None:
            self._finish_refresh_sidecars(
                worker.sidecar_image_count,
                worker.sidecar_error_count,
                folder_name,
            )
            if self._folder_workflow_step == "tags":
                self._advance_folder_workflow()
        self._maint_folder_name = ""
        self._maint_status_operation = ""
        self._resume_queued_folder_workflows()

    @Slot(str)
    def _on_maint_failed(self, msg: str) -> None:
        if self._app_closing:
            return
        migration_failed = self._maint_operation == "remove_controlled_tags"
        workflow_failed = self._folder_workflow_step == "tags"
        folder_name = self._maint_folder_name
        status_operation = self._maint_status_operation
        self._maint_operation = ""
        self._pending_remove_folder = None
        self._clear_maint_busy()
        if folder_name and status_operation:
            self._set_folder_operation_status(
                folder_name,
                status_operation,
                _("Failed: {error}").format(error=msg),
                error=True,
            )
        else:
            self._set_status(_("Operation failed: {}").format(msg))
        self._maint_folder_name = ""
        self._maint_status_operation = ""
        if migration_failed:
            self._abort_unlock_after_custom_tag_migration(msg)
            return
        if workflow_failed:
            self._finish_folder_workflow()
        else:
            self._resume_queued_folder_workflows()

    @Slot()
    def _on_maint_canceled(self) -> None:
        if self._app_closing:
            return
        workflow_canceled = self._folder_workflow_step == "tags"
        folder_name = self._maint_folder_name
        status_operation = self._maint_status_operation
        self._maint_operation = ""
        self._pending_remove_folder = None
        self._clear_maint_busy()
        if folder_name and status_operation:
            self._set_folder_operation_status(folder_name, status_operation, _("Canceled"))
        else:
            self._set_status(_("Operation canceled."))
        self._maint_folder_name = ""
        self._maint_status_operation = ""
        if workflow_canceled:
            self._cancel_folder_workflow()
        else:
            self._resume_queued_folder_workflows()


    @Slot(str)
    def unlock(self, password: str) -> None:
        """Show the unlock spinner, then run the actual DB open after one paint frame."""
        if self._is_unlocking:
            return
        if not password and not self._allow_plaintext_db:
            self._unlock_error = _("Password must not be empty.")
            self.unlockErrorChanged.emit()
            return
        if self._is_new_database and password:
            try:
                validate_new_database_password(password)
            except ValueError as exc:
                self._unlock_error = _(str(exc))
                self.unlockErrorChanged.emit()
                return
        self._is_unlocking = True
        self._unlock_error = ""
        self.isUnlockingChanged.emit()
        self.unlockErrorChanged.emit()
        # Defer the blocking DB open by 50 ms so QML can repaint with the
        # spinner before the main thread is occupied with key derivation.
        QTimer.singleShot(50, lambda: self._do_unlock(password))

    def _do_unlock(self, password: str) -> None:
        if self._app_closing:
            return
        if not password and not self._allow_plaintext_db:
            self._unlock_error = _("Password must not be empty.")
            self._is_unlocking = False
            self.isUnlockingChanged.emit()
            self.unlockErrorChanged.emit()
            return
        if self._is_new_database and password:
            try:
                validate_new_database_password(password)
            except ValueError as exc:
                self._unlock_error = _(str(exc))
                self._is_unlocking = False
                self.isUnlockingChanged.emit()
                self.unlockErrorChanged.emit()
                return
        repo: ImageIndexRepository | None = None
        folder_repo: IndexedFolderRepository | None = None
        try:
            repo = ImageIndexRepository(self._db_path, key=password)
            repo.count_images("")  # verify key — raises DatabaseError on wrong key
            folder_repo = IndexedFolderRepository(self._db_path, key=password)
            self._repo = repo
            self._folder_repo = folder_repo
            self._key = password
            self._initialize_tagging_services()
            self._recycle_bin.attach(repo, password)
            self._duplicates.attach(repo, folder_repo, password)
            self._unlock_error = ""
            self._is_locked = False
            self._is_new_database = False
            self._ext_filter = ""
            self._sort_by = self._settings.sort_by if self._settings else "captured_desc"
            self._folder_filter = ""
            self._search_folder_filters = set()
            self._date_from = None
            self._date_to = None
            self._status_text = ""
            self._status_folder_name = ""
            self._status_is_error = False
            self._is_unlocking = False
            self.isUnlockingChanged.emit()
            # Wipe plain PNG thumbs on first unlock with a password (one-time migration
            # to encrypted cache).  Thumbs are rebuilt as .enc by ThumbWorker.
            cache_dir = self._search_model.cache_dir
            if password and cache_dir.exists():
                plain_pngs = [
                    f for f in cache_dir.iterdir()
                    if f.suffix in (".png", ".skip") or f.name == "thumbs_skipped.log"
                ]
                if plain_pngs:
                    for f in plain_pngs:
                        try:
                            f.unlink()
                        except OSError:
                            pass
            # Configure the thumbnail provider and search model encryption mode.
            if self._thumb_provider is not None:
                self._thumb_provider.set_key(password, cache_dir)
            if self._preview_provider is not None:
                self._preview_provider.set_cache(cache_dir, password)
            self._search_model.set_encryption(bool(password))
            self.isLockedChanged.emit()
            self.imageSetsChanged.emit()
            self.unlockErrorChanged.emit()
            self.statusTextChanged.emit()
            # Check exiftool availability once after unlock and warn if missing.
            version = get_exiftool_version()
            self._exiftool_version = version
            self.exiftoolVersionChanged.emit()
            if version == "":
                self._exiftool_missing = True
                self.exiftoolMissingChanged.emit()
            self._folder_tree_dirty = True  # loaded on demand when Browse tab is opened
            self._load_indexed_folders()
            self._load_marks()
            if repo.migration_completed(CustomTagMigrationService.MIGRATION_NAME):
                self._finish_unlock_after_custom_tag_migration()
            else:
                self._start_maintenance_op(
                    "remove_controlled_tags",
                    _("Removing legacy vocabulary tags…"),
                )
        except sqlcipher3.DatabaseError:
            self._duplicates.detach()
            self._recycle_bin.detach()
            self._unlock_error = _("Wrong password — please try again.")
            self._is_unlocking = False
            self.isUnlockingChanged.emit()
            self.unlockErrorChanged.emit()
            if repo is not None:
                repo.close()
            if folder_repo is not None:
                folder_repo.close()
            self._repo = None
            self._folder_repo = None
            self._is_locked = True
        except Exception as exc:
            self._duplicates.detach()
            self._recycle_bin.detach()
            self._unlock_error = _("Failed to open database: {error}").format(error=exc)
            self._is_unlocking = False
            self.isUnlockingChanged.emit()
            self.unlockErrorChanged.emit()
            if repo is not None:
                repo.close()
            if folder_repo is not None:
                folder_repo.close()
            self._repo = None
            self._folder_repo = None
            self._is_locked = True

    def _finish_unlock_after_custom_tag_migration(self) -> None:
        self.search("")
        if self._folder_repo:
            for folder in self._folder_repo.get_pending_folders():
                self._start_managed_folder_indexing(folder, force=False)
        if not self._scan_queue and not self._is_indexing:
            self._start_auto_thumbs()
        self._recycle_bin.schedule_maintenance()
        self._mcp.sync_from_settings()

    def _abort_unlock_after_custom_tag_migration(self, error: str) -> None:
        self._duplicates.detach()
        self._recycle_bin.detach()
        self._clear_tagging_services()
        for repository in (self._folder_repo, self._repo):
            if repository is not None:
                try:
                    repository.close()
                except Exception:  # noqa: BLE001
                    _log.exception("Failed to close database after tag migration error")
        self._folder_repo = None
        self._repo = None
        self._key = ""
        self._is_locked = True
        self._unlock_error = _(
            "Could not remove legacy vocabulary tags: {error}"
        ).format(error=error)
        self.isLockedChanged.emit()
        self.unlockErrorChanged.emit()

    @Slot(str, str)
    def changePassword(self, old_password: str, new_password: str) -> None:
        """Re-encrypt the SQLCipher database under *new_password*.

        SQLCipher's ``PRAGMA rekey`` rewrites every page of the database
        and can take several seconds on a large index, so the work runs on
        a :class:`PasswordChangeWorker` background thread.  While it runs
        the busy overlay blocks all GUI interaction (no Cancel button —
        rekey cannot be safely interrupted mid-flight).

        Emits :py:attr:`passwordChangeFinished` ``(success, message)`` on
        completion.
        """
        if self._is_locked or self._repo is None:
            self.passwordChangeFinished.emit(False, _("Database is locked."))
            return
        if (
            self._is_indexing or self._is_building_thumbs or self._is_busy
            or self._recycle_bin.busy or self._duplicates.busy
            or self._is_building_previews or self._is_ai_scanning
            or any(worker is not None and worker.isRunning() for worker in (
                self._ai_search_worker, self._search_worker, self._year_counts_worker,
                self._load_more_worker, self._folder_tree_worker,
                *self._finishing_search_workers,
            ))
        ):
            self.passwordChangeFinished.emit(
                False,
                _("Cannot change password while indexing or thumb-building is running."),
            )
            return
        if old_password != self._key:
            self.passwordChangeFinished.emit(False, _("Current password is incorrect."))
            return
        try:
            validate_new_database_password(new_password)
        except ValueError as exc:
            self.passwordChangeFinished.emit(False, _(str(exc)))
            return
        if new_password == old_password:
            self.passwordChangeFinished.emit(
                False, _("New password must differ from the current password.")
            )
            return
        # Close our long-lived connections so the worker is the sole writer
        # while the rekey is in flight.
        self._duplicates.detach()
        self._recycle_bin.detach()
        if self._folder_repo is not None:
            try:
                self._folder_repo.close()
            except Exception:  # noqa: BLE001
                _log.exception("Failed to close folder repository before rekey")
            self._folder_repo = None
        try:
            self._repo.close()
        except Exception:  # noqa: BLE001
            _log.exception("Failed to close image repository before rekey")
        self._repo = None
        # Configure busy overlay (non-cancelable).
        cache_dir = self._search_model.cache_dir
        self._busy_label = _("Changing password\u2026")
        self._busy_cancelable = False
        self._bulk_progress = 0
        self._bulk_progress_total = 0
        self._is_busy = True
        self.busyLabelChanged.emit()
        self.busyCancelableChanged.emit()
        self.bulkProgressChanged.emit()
        self.isBusyChanged.emit()
        # Spawn the worker.  Stash inputs on the controller for the result
        # handlers — keep separate fields so a concurrent bulk op can't
        # clobber them.
        self._password_change_worker = PasswordChangeWorker(
            self._db_path, old_password, new_password, cache_dir
        )
        self._password_change_old = old_password
        self._password_change_new = new_password
        self._password_change_worker.finished.connect(self._on_password_change_finished)
        self._password_change_worker.failed.connect(self._on_password_change_failed)
        self._password_change_worker.start()

    def _clear_busy_after_password_change(self) -> None:
        self._ai_search_session.invalidate()
        self._password_change_old = ""
        self._password_change_new = ""
        self._is_busy = False
        self._busy_cancelable = True
        self._busy_label = ""
        self.isBusyChanged.emit()
        self.busyCancelableChanged.emit()
        self.busyLabelChanged.emit()

    def _on_password_change_finished(self) -> None:
        new_password = self._password_change_new
        # Re-open the long-lived connections under the new key.
        try:
            self._repo = ImageIndexRepository(self._db_path, key=new_password)
            self._folder_repo = IndexedFolderRepository(self._db_path, key=new_password)
        except Exception as exc:  # noqa: BLE001
            _log.exception("Failed to reopen database after rekey")
            self._password_change_worker = None
            self._clear_busy_after_password_change()
            self.passwordChangeFinished.emit(
                False,
                _("Database password changed, but reopening failed: {error}").format(error=str(exc)),
            )
            return
        self._key = new_password
        if self._thumb_provider is not None:
            self._thumb_provider.set_key(new_password, self._search_model.cache_dir)
        if self._preview_provider is not None:
            self._preview_provider.set_cache(self._search_model.cache_dir, new_password)
        try:
            self._recycle_bin.attach(self._repo, new_password)
            self._duplicates.attach(self._repo, self._folder_repo, new_password)
            self._recycle_bin.schedule_maintenance()
        except Exception as exc:  # noqa: BLE001 — explicitly report recovery unavailability
            _log.exception("Could not reopen Recycle Bin after rekey")
            self._password_change_worker = None
            self._clear_busy_after_password_change()
            self.passwordChangeFinished.emit(
                False,
                _("Password changed, but the Recycle Bin could not be opened: {error}").format(
                    error=str(exc)
                ),
            )
            return
        self._password_change_worker = None
        self._clear_busy_after_password_change()
        self.passwordChangeFinished.emit(True, _("Password changed successfully."))

    def _on_password_change_failed(self, message: str) -> None:
        old_password = self._password_change_old
        # Best-effort: try to reopen with the OLD key so the app stays usable.
        # If the failure was during rewrap (DB rekey already succeeded),
        # reopening with the old key will fail too — fall back to new key
        # and clear the thumb cache.
        reopened_key = old_password
        try:
            self._repo = ImageIndexRepository(self._db_path, key=old_password)
            self._repo.count_images("")  # verify
            self._folder_repo = IndexedFolderRepository(self._db_path, key=old_password)
        except Exception:  # noqa: BLE001
            _log.warning("Reopening with old key failed; trying new key (rewrap stage)")
            try:
                if self._repo is not None:
                    self._repo.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                new_password = self._password_change_new
                self._repo = ImageIndexRepository(self._db_path, key=new_password)
                self._folder_repo = IndexedFolderRepository(self._db_path, key=new_password)
                self._key = new_password
                reopened_key = new_password
                # Thumb cache may now be unreadable — clear it.
                cache_dir = self._search_model.cache_dir
                self._purge_thumb_cache(cache_dir)
                if self._thumb_provider is not None:
                    self._thumb_provider.set_key(new_password, cache_dir)
                if self._preview_provider is not None:
                    self._preview_provider.set_cache(cache_dir, new_password)
            except Exception:  # noqa: BLE001
                _log.exception("Failed to reopen database with either key")
                self._repo = None
                self._folder_repo = None
        if self._repo is not None:
            try:
                self._recycle_bin.attach(self._repo, reopened_key)
                if self._folder_repo is not None:
                    self._duplicates.attach(self._repo, self._folder_repo, reopened_key)
                self._recycle_bin.schedule_maintenance()
            except Exception as exc:  # noqa: BLE001 — keep the rekey failure visible
                _log.exception("Could not reopen Recycle Bin after password-change failure")
                message = f"{message}; Recycle Bin unavailable: {exc}"
        self._password_change_worker = None
        self._clear_busy_after_password_change()
        if reopened_key == old_password:
            self.passwordChangeFinished.emit(
                False, _("Failed to change password: {error}").format(error=message)
            )
        else:
            self.passwordChangeFinished.emit(
                False,
                _("Password changed but thumbnail cache could not be re-wrapped ({error}). The cache has been cleared and will be rebuilt.").format(error=message),
            )

    @staticmethod
    def _purge_thumb_cache(cache_dir: Path) -> None:
        if not cache_dir.exists():
            return
        for entry in cache_dir.iterdir():
            if entry.is_file():
                try:
                    entry.unlink()
                except OSError:
                    pass

    def _set_search_error(self, message: str) -> None:
        if self._search_error == message:
            return
        self._search_error = message
        self.searchErrorChanged.emit()

    @Slot(str)
    def search(self, query: str) -> None:
        if self._repo is None:
            return
        new_query = query.strip()
        if new_query != self._query_text:
            self._current_result_row = 0  # new query — start from top
        self._query_text = new_query
        self._run_search()

    @Slot(str)
    def setSortBy(self, sort: str) -> None:
        if self._is_hybrid_search_mode:
            if sort and sort not in ImageIndexRepository._SORT_MAP:
                self._set_search_error(_("Unknown search sort order."))
                return
            if self._hybrid_sort_by != sort:
                self._hybrid_sort_by = sort
                self._current_result_row = 0
                self.hybridSortByChanged.emit()
                cached = (
                    self._hybrid_results
                    if self._hybrid_results is not None and self._hybrid_generation_is_current()
                    else None
                )
                self._start_hybrid_search_worker(
                    self._query_text, self._last_ai_precision, cached_results=cached
                )
            return
        if self._sort_by == sort:
            return
        self._sort_by = sort
        if self._settings:
            self._settings.setSortBy(sort)
        self._current_result_row = 0
        self.sortByChanged.emit()
        self._run_search()

    @Slot(str)
    def setExtFilter(self, ext: str) -> None:
        if self._ext_filter == ext:
            return
        self._ext_filter = ext
        self._current_result_row = 0
        self.extFilterChanged.emit()
        if self._rerun_ai_search_for_filter_change():
            return
        self._run_search()

    @Slot(int)
    def setSearchImageSetFilter(self, set_id: int) -> None:
        if set_id < -2 or set_id == 0:
            self._set_status(_("The selected image set filter is invalid."))
            return
        selected_id = None if set_id == -2 else set_id
        if selected_id == self._search_image_set_id:
            return
        if selected_id is not None and selected_id > 0 and self._repo is not None:
            if not any(item["id"] == selected_id for item in self._repo.list_image_sets()):
                self._set_status(_("The selected image set no longer exists."))
                return
        self._search_image_set_id = selected_id
        self._current_result_row = 0
        self.searchImageSetFilterChanged.emit()
        if self._rerun_ai_search_for_filter_change():
            return
        self._run_search()

    @Slot(int, int, result=bool)
    def openImageSetMemberInSearch(self, set_id: int, image_id: int) -> bool:
        if self._repo is None or self._is_locked:
            return False
        image_path = self._repo.get_indexed_image_path(image_id)
        if (
            set_id < 1
            or image_path is None
            or not self._repo.image_set_contains_path(set_id, image_path)
        ):
            self._set_status(_("This image is no longer in the selected set."))
            return False

        self.setHybridSearchMode(False)
        self.setAiSearchMode(False)
        self._last_ai_query = ""
        self._query_text = ""
        self._current_result_row = 0
        if self._folder_filter:
            self._folder_filter = ""
            self.folderFilterChanged.emit()
        if self._search_folder_filters:
            self._search_folder_filters.clear()
            self.searchFolderFiltersChanged.emit()
        if self._ext_filter:
            self._ext_filter = ""
            self.extFilterChanged.emit()
        if self._date_from is not None or self._date_to is not None:
            self._date_from = None
            self._date_to = None
            self.dateFilterChanged.emit()
        if self._checked_only_filter_active:
            self._checked_only_filter_active = False
            self.checkedOnlyFilterChanged.emit()
        if self._search_image_set_id != set_id:
            self._search_image_set_id = set_id
            self.searchImageSetFilterChanged.emit()

        self._pending_restore_image_id = image_id
        self._run_search()
        return True

    @Slot(str)
    def setFolderFilter(self, path: str) -> None:
        if self._folder_filter == path:
            return
        self._folder_filter = path
        self._current_result_row = 0
        self.folderFilterChanged.emit()
        if self._rerun_ai_search_for_filter_change():
            return
        self._run_search()

    @Slot(str)
    def toggleSearchFolderFilter(self, path: str) -> None:
        if path in self._search_folder_filters:
            self._search_folder_filters.discard(path)
        else:
            self._search_folder_filters.add(path)
        self._current_result_row = 0
        self.searchFolderFiltersChanged.emit()
        if self._rerun_ai_search_for_filter_change():
            return
        self._run_search()

    @Slot()
    def clearSearchFolderFilters(self) -> None:
        if not self._search_folder_filters:
            return
        self._search_folder_filters.clear()
        self._current_result_row = 0
        self.searchFolderFiltersChanged.emit()
        if self._rerun_ai_search_for_filter_change():
            return
        self._run_search()

    @Slot(str)
    def setSearchFolderFilter(self, path: str) -> None:
        new_set: set[str] = {path} if path else set()
        if new_set == self._search_folder_filters:
            return
        self._search_folder_filters = new_set
        self._current_result_row = 0
        self.searchFolderFiltersChanged.emit()
        if self._rerun_ai_search_for_filter_change():
            return
        self._run_search()

    def _ai_search_is_unfiltered_empty(self) -> bool:
        """True when AI mode should fall back to a normal empty search.

        When the AI query is blank and neither the timeline (date) filter nor
        any search-field-area filter (folder, format, marked-only) is active,
        the semantic result set is simply "everything in scope". In that case
        the normal paginated search yields the same images without touching the
        AI index or hydrating every indexed row at once.
        """
        return (
            self._image_search_query is None
            and not self._last_ai_query.strip()
            and self._date_from is None
            and self._date_to is None
            and not self._ext_filter
            and self._search_image_set_id is None
            and not self._checked_only_filter_active
            and self._current_path_filter() is None
        )

    def _results_use_ai_pipeline(self) -> bool:
        """Whether result handling should use the in-memory AI result pipeline.

        AI mode with an active query or filter caches the full ranked result
        set in memory and derives facets from it. The unfiltered-empty case
        instead flows through the normal paginated pipeline (see
        :meth:`_ai_search_is_unfiltered_empty`).
        """
        return self._is_ai_search_mode and not self._ai_search_is_unfiltered_empty()

    def _reference_result_paths(self) -> list[str]:
        if self._is_hybrid_search_mode:
            return [match.path for match in self._hybrid_results.matches] if self._hybrid_results else []
        return [result.path for result in self._ai_result_cache]

    def _run_empty_ai_fallback_search(self) -> None:
        """Show all in-scope images via the normal paginated search pipeline.

        Used when AI mode has a blank query and no active filters, avoiding the
        cost of loading the AI index and hydrating every indexed row at once.
        """
        self._query_text = ""
        self._current_result_row = 0
        self._run_search()

    def _rerun_ai_search_for_filter_change(self) -> bool:
        if not self._is_ai_search_mode:
            return False
        if self._rerun_image_search():
            return True
        if not self._has_ai_search_run or self._db_path is None:
            return False
        self._ai_select_first = True
        if self._ai_search_is_unfiltered_empty():
            self._run_empty_ai_fallback_search()
            return True
        self._start_ai_search_worker(self._last_ai_query, self._last_ai_precision)
        return True

    @Slot(str)
    @Slot(str, int)
    def browseFolder(self, path: str, target_id: int = 0) -> None:
        """Navigate to a folder in the Browse tab.

        Clears any active search query so the full folder contents are shown.
        Clicking the already-selected folder clears the filter.

        *target_id* is the DB primary key of the image to pre-scroll to once
        the folder results have loaded (passed from the "Browse →" button in
        QML).  0 means no pre-scroll target.
        """
        if self._folder_filter == path:
            self._folder_filter = ""
            self._pending_browse_jump_id = 0
            search_offset = 0
            jump_page_size = _PAGE_SIZE
        else:
            self._query_text = ""
            self._folder_filter = path
            self._pending_browse_jump_id = target_id
            search_offset = 0
            jump_page_size = _PAGE_SIZE
            if target_id and self._repo is not None:
                target_offset = self._repo.find_image_offset(
                    target_id,
                    query=self._query_text,
                    sort_by=self._sort_by,
                    ext_filter=self._ext_filter,
                    path_filter=[path],
                    restrict_to_enabled_folders=(self._folder_repo is not None),
                    marked_only=self._checked_only_filter_active,
                    date_from=self._date_from,
                    date_to=self._date_to,
                    image_set_id=self._search_image_set_id,
                )
                if target_offset is not None:
                    # Always load from the START of the folder through the target
                    # (plus one screen of forward buffer).  This keeps
                    # _loaded_offset == 0, so scrolling up never triggers a
                    # front-prepend.  A prepend would have to insert the earlier
                    # rows and shift contentY by their full height to stay put —
                    # a large instantaneous jump that macOS renders as a dark area
                    # and that desyncs the scrollbar thumb.  Loading forward-only
                    # (append via loadMore) never moves existing rows, so the view
                    # and scrollbar stay consistent.
                    search_offset = 0
                    jump_page_size = max(_PAGE_SIZE, target_offset + _PAGE_SIZE)
        show_busy_ui = self._pending_browse_jump_id != 0
        self.folderFilterChanged.emit()
        self._run_search(
            show_busy_ui=show_busy_ui, offset=search_offset, page_size=jump_page_size
        )

    @Slot(str)
    def enterBrowseTab(self, query_text: str = "") -> None:
        """Snapshot Search-tab filter state and clear it for Browse mode.

        Called by QML when the user switches from the Search tab to the
        Browse tab. Captures the current query text (passed in from the
        searchField QML control), search-folder-filters, extension filter
        and date range so they can be restored on return. The cleared
        state ensures Browse shows un-filtered folder contents.

        No-op if a snapshot is already held (e.g. Browse -> Settings ->
        Browse navigation should not overwrite the original snapshot).
        """
        if self._search_state_snapshot is not None:
            return
        self._search_state_snapshot = {
            "query_text": query_text,
            "search_folder_filters": set(self._search_folder_filters),
            "ext_filter": self._ext_filter,
            "search_image_set_id": self._search_image_set_id,
            "date_from": self._date_from,
            "date_to": self._date_to,
            "checked_only_filter": self._checked_only_filter_active,
            "was_ai_search_mode": self._is_ai_search_mode,
            "was_hybrid_search_mode": self._is_hybrid_search_mode,
            "hybrid_results": self._hybrid_results,
            "current_image_id": self._search_model.get_image_id(self._current_result_row) or 0,
            "ai_rows": list(self._ai_result_cache) if (
                self._results_use_ai_pipeline() and self._image_search_query is None
            ) else None,
            "ai_facet_paths": list(self._ai_facet_paths) if (
                self._is_ai_search_mode and self._image_search_query is None
            ) else None,
            "ai_total_results": self._total_results if self._is_ai_search_mode else 0,
            "ai_loaded_results": self._loaded_results if self._is_ai_search_mode else 0,
        }
        self.searchStateSnapshotChanged.emit()
        if self._is_hybrid_search_mode:
            self.setHybridSearchMode(False)
        if self._is_ai_search_mode:
            self.setAiSearchMode(False)
        self._query_text = ""
        if self._search_image_set_id is not None:
            self._search_image_set_id = None
            self.searchImageSetFilterChanged.emit()
        if self._search_folder_filters:
            self._search_folder_filters.clear()
            self.searchFolderFiltersChanged.emit()
        if self._ext_filter:
            self._ext_filter = ""
            self.extFilterChanged.emit()
        if self._date_from is not None or self._date_to is not None:
            self._date_from = None
            self._date_to = None
            self.dateFilterChanged.emit()
        if self._checked_only_filter_active:
            self._checked_only_filter_active = False
            self.checkedOnlyFilterChanged.emit()
        # Do not run a search here — the Browse tab triggers its own
        # query when the user picks a folder (browseFolder).

    @Slot(result=str)
    def leaveBrowseTab(self) -> str:
        """Restore the Search-tab filter snapshot captured by enterBrowseTab.

        Clears the Browse-side folder filter, restores the saved search
        state and re-runs the search. Returns the previously-saved query
        text so the QML searchField can be repopulated. Without a held
        snapshot this is a no-op that returns an empty string, leaving the
        current Search state and results untouched.
        """
        snapshot = self._search_state_snapshot
        if snapshot is None:
            return ""
        self._search_state_snapshot = None
        self.searchStateSnapshotChanged.emit()
        # Discard any in-flight forward Browse-jump target — it belongs to
        # the Browse session we are now leaving.
        self._pending_browse_jump_id = 0
        # Always drop the Browse-tab folder filter when returning.
        if self._folder_filter:
            self._folder_filter = ""
            self.folderFilterChanged.emit()
        restore_ai_search_mode = bool(snapshot.get("was_ai_search_mode", False))
        restore_hybrid_search_mode = bool(snapshot.get("was_hybrid_search_mode", False))
        if self._is_ai_search_mode != restore_ai_search_mode:
            self._is_ai_search_mode = restore_ai_search_mode
            self.isAiSearchModeChanged.emit()
        self._query_text = snapshot["query_text"]
        restored_set_id = snapshot.get("search_image_set_id")
        if restored_set_id is not None and restored_set_id > 0 and self._repo is not None:
            if not any(item["id"] == restored_set_id for item in self._repo.list_image_sets()):
                restored_set_id = None
        if restored_set_id != self._search_image_set_id:
            self._search_image_set_id = restored_set_id
            self.searchImageSetFilterChanged.emit()
        image_id = snapshot.get("current_image_id", 0)
        restored_search_folders = snapshot["search_folder_filters"]
        if restored_search_folders != self._search_folder_filters:
            self._search_folder_filters = restored_search_folders
            self.searchFolderFiltersChanged.emit()
        if snapshot["ext_filter"] != self._ext_filter:
            self._ext_filter = snapshot["ext_filter"]
            self.extFilterChanged.emit()
        if (
            snapshot["date_from"] != self._date_from
            or snapshot["date_to"] != self._date_to
        ):
            self._date_from = snapshot["date_from"]
            self._date_to = snapshot["date_to"]
            self.dateFilterChanged.emit()
        if snapshot.get("checked_only_filter", False) != self._checked_only_filter_active:
            self._checked_only_filter_active = snapshot.get("checked_only_filter", False)
            self.checkedOnlyFilterChanged.emit()
        if restore_hybrid_search_mode:
            self.setHybridSearchMode(True)
            self._pending_restore_image_id = image_id
            self._run_search()
        elif self._is_ai_search_mode and snapshot.get("ai_rows") is not None:
            # Restore AI results directly — no re-search, no model reload.
            saved_rows = snapshot["ai_rows"]
            self._ai_result_cache = saved_rows
            self._ai_facet_paths = (
                snapshot.get("ai_facet_paths")
                or [res.path for res in saved_rows]
            )
            self._loaded_offset = 0
            self._loading = True
            target_source_row = -1
            if image_id:
                for idx, result in enumerate(saved_rows):
                    if result.image_id == image_id:
                        target_source_row = idx
                        break
            rows_to_restore = _PAGE_SIZE
            if target_source_row >= 0:
                rows_to_restore = max(_PAGE_SIZE, target_source_row + 1)
            self._search_model.set_rows(saved_rows[:rows_to_restore])
            self._recompute_checked_in_results()
            self.checkedCountChanged.emit()
            self._total_results = snapshot["ai_total_results"]
            self._loaded_results = min(len(saved_rows), rows_to_restore)
            did_restore = False
            if image_id and self._loaded_results > 0:
                if self.selectResultById(image_id) < 0:
                    row = (
                        self._current_result_row
                        if 0 <= self._current_result_row < self._loaded_results
                        else 0
                    )
                    self._select_source_row(row)
                did_restore = True
            elif self._loaded_results > 0:
                self._select_source_row(
                    self._current_result_row
                    if 0 <= self._current_result_row < self._loaded_results
                    else 0
                )
            self.totalResultsChanged.emit()
            self.loadedResultsChanged.emit()
            if did_restore:
                QTimer.singleShot(0, self.searchRestoreReady.emit)
            self._loading = False
            self._consume_pending_load_more_request()
            self._schedule_year_counts_reload(self._search_coordinator.serial)
        else:
            if image_id:
                self._pending_restore_image_id = image_id
            self._run_search()
        return self._query_text

    @Slot(float, float)
    def setDateFilter(self, date_from: float, date_to: float) -> None:
        """Set captured_at filter bounds (Unix timestamps, -1 = unset)."""
        new_from = int(date_from) if date_from != -1 else None
        new_to = int(date_to) if date_to != -1 else None
        if new_from == self._date_from and new_to == self._date_to:
            return
        self._date_from = new_from
        self._date_to = new_to
        self._current_result_row = 0
        self.dateFilterChanged.emit()
        if self._rerun_ai_search_for_filter_change():
            return
        self._run_search()

    @Slot()
    def clearDateFilter(self) -> None:
        if self._date_from is None and self._date_to is None:
            return
        self._date_from = None
        self._date_to = None
        self._current_result_row = 0
        self.dateFilterChanged.emit()
        if self._rerun_ai_search_for_filter_change():
            return
        self._run_search()

    def _set_search_busy_ui(self, active: bool) -> None:
        if self._is_searching == active:
            return
        self._is_searching = active
        if active:
            QGuiApplication.setOverrideCursor(QCursor(Qt.CursorShape.BusyCursor))
        else:
            QGuiApplication.restoreOverrideCursor()
        self.isSearchingChanged.emit()

    def _run_search(
        self, show_busy_ui: bool = True, offset: int = 0, page_size: int = _PAGE_SIZE
    ) -> None:
        if self._repo is None or self._db_path is None:
            return
        if self._is_hybrid_search_mode:
            self._start_hybrid_search_worker(self._query_text, self._last_ai_precision)
            return
        if self._is_ai_search_mode and self._rerun_image_search():
            return
        self._clear_status_for_primary_action()
        path_filter = self._current_path_filter()
        params = dict(
            query=self._query_text,
            page_size=page_size,
            offset=offset,
            sort_by=self._sort_by,
            ext_filter=self._ext_filter,
            path_filter=path_filter,
            restrict_to_enabled_folders=(self._folder_repo is not None),
            marked_only=self._checked_only_filter_active,
            date_from=self._date_from,
            date_to=self._date_to,
            image_set_id=self._search_image_set_id,
        )
        request = self._search_coordinator.request(
            params,
            show_busy_ui=show_busy_ui,
            worker_active=self._search_worker is not None,
        )
        if request is None:
            return
        self._start_search_request(request.params, request.show_busy_ui, request.serial)

    def _start_search_request(
        self, params: dict, show_busy_ui: bool, serial: int
    ) -> None:
        if self._db_path is None:
            return
        worker = SearchWorker(
            self._db_path,
            self._key,
            serial=serial,
            **params,
        )
        worker.results_ready.connect(self._on_search_finished)
        worker.failed.connect(self._on_search_failed)
        worker.finished.connect(self._on_search_worker_done)
        self._search_worker = worker
        self._search_shows_busy_ui = show_busy_ui
        self._set_search_busy_ui(show_busy_ui)
        worker.start()

    @Slot()
    def _on_search_worker_done(self) -> None:
        """Slot connected to QThread.finished (emitted after run() fully exits).

        Releases the Python reference to the old worker only after Qt has
        confirmed the thread has fully unwound — preventing the GC from
        destroying the QThread wrapper while its C++ run() is still live.
        """
        worker = self.sender()
        if isinstance(worker, QThread):
            worker.wait()
        self._finishing_search_workers.discard(worker)  # type: ignore[arg-type]
        if isinstance(worker, QThread):
            worker.deleteLater()

    @Slot(list, int, list, int)
    def _on_search_finished(
        self,
        rows: list,
        total: int,
        format_counts: list,
        serial: int,
    ) -> None:
        if self._app_closing:
            return
        ai_facet_paths: list[str] | None = None
        sender = self.sender()
        hybrid = isinstance(sender, HybridSearchWorker)
        if isinstance(sender, SearchWorker) and sender is not self._search_worker:
            return
        image_ready = isinstance(sender, AiSearchWorker) and sender.image_query is not None
        if image_ready:
            assert isinstance(sender, AiSearchWorker)
            if (
                sender is not self._ai_search_worker or not self._search_coordinator.is_current(serial)
                or not self._is_ai_search_mode or sender.encoded_image is None
            ):
                return
            generation = self._current_image_search_generation()
            if generation != self._pending_image_search_generation:
                assert sender.image_query is not None
                self._start_ai_search_worker(sender.image_query, self._image_search_precision)
                return
            self._image_search_query = sender.image_query
            self._image_search_encoded = sender.encoded_image
            self._image_search_generation = generation
            self._image_search_message = "" if total else _("No similar photos found. Try Broad or widen the filters.")
            self._image_search_timer.start()
            self._ai_select_first = True
            self._pending_restore_image_id = 0
        if self.sender() is self._ai_search_worker:
            ai_facet_paths = list(
                getattr(self._ai_search_worker, "facet_paths", []) or []
            )
            self._ai_search_worker = None
        normal_sender = isinstance(sender, SearchWorker) or sender is None
        old_worker = self._search_worker if normal_sender else None
        if normal_sender:
            self._search_worker = None
        # Keep a Python reference to the outgoing worker until QThread.finished
        # fires (_on_search_worker_done).  Without this, the GC can destroy the
        # Python wrapper while QThreadWrapper::run() is still unwinding its
        # C++ stack, causing Qt to call abort().
        if old_worker is not None:
            self._finishing_search_workers.add(old_worker)
        # If newer params are waiting, fire a follow-up search and discard
        # these (now stale) results — only the latest request matters.
        pending = self._search_coordinator.take_pending() if normal_sender else None
        if pending is not None:
            self._start_search_request(
                pending.params, pending.show_busy_ui, pending.serial
            )
            return
        # Discard results that belong to a superseded search.
        if not self._search_coordinator.is_current(serial):
            return
        self._set_search_error("")
        search_offset = 0
        if isinstance(sender, SearchWorker):
            search_offset = sender._offset  # type: ignore[attr-defined]
        all_results = [
            SearchResult(image_id=r[0], path=r[1], filename=r[2], metadata_json=r[3], size=r[4], mtime=r[5])
            for r in rows
        ]
        # For AI searches, store all results in-memory and load only the first
        # page into the model; further pages are served from _ai_result_cache
        # by loadMore() without touching the database.
        if hybrid:
            self._ai_result_cache = []
            first_page = all_results
            self._loaded_offset = 0
        elif self._results_use_ai_pipeline():
            self._ai_result_cache = all_results
            # Timeline facet source: the semantic set before date filtering.
            # Fall back to the (date-filtered) result paths if the worker did
            # not supply facet paths. This keeps tests that patch
            # AiSearchWorker.run and emit rows directly from losing the year
            # histogram source.
            self._ai_facet_paths = (
                ai_facet_paths
                if ai_facet_paths
                else [res.path for res in all_results]
            )
            first_page = all_results[:_PAGE_SIZE]
            self._loaded_offset = 0
        else:
            self._ai_result_cache = []
            first_page = all_results
            self._loaded_offset = search_offset
        # Block loadMore for the duration of the model reset.  Without this
        # guard, endResetModel() causes the Browse ListView to fire loadMore
        # (stale _loaded_results < _total_results), which emits
        # loadedResultsChanged prematurely and consumes _pendingBrowseTarget
        # before the real emission at the end of this method.
        self._loading = True
        self._search_model.set_rows(first_page)
        self._recompute_checked_in_results()
        self.checkedCountChanged.emit()
        self._total_results = total
        self._loaded_results = len(first_page)
        # Returning from Browse: synchronously load enough additional pages
        # so the previously-selected image is reachable in the model before
        # the QML scroll-restore handler runs.  Uses the DB image id so a
        # concurrent indexer run that changes row counts doesn't land on the
        # wrong image.
        if self._pending_restore_image_id and self._repo is not None:
            target_id = self._pending_restore_image_id
            while (
                self._search_model.find_row_by_id(target_id) < 0
                and self._loaded_results < self._total_results
            ):
                if hybrid and self._hybrid_results is not None:
                    more_rows = self._hybrid_results.hydrate_page(
                        self._repo, self._loaded_results, _PAGE_SIZE
                    )
                else:
                    more_rows = self._repo.search_images(
                        self._query_text,
                        _PAGE_SIZE,
                        self._loaded_results,
                        sort_by=self._sort_by,
                        ext_filter=self._ext_filter,
                        path_filter=self._current_path_filter(),
                        restrict_to_enabled_folders=(self._folder_repo is not None),
                        marked_only=self._checked_only_filter_active,
                        date_from=self._date_from,
                        date_to=self._date_to,
                    )
                if not more_rows:
                    break
                more_results = [
                    SearchResult(
                        image_id=r[0], path=r[1], filename=r[2], metadata_json=r[3],
                        size=r[4], mtime=r[5],
                    )
                    for r in more_rows
                ]
                self._search_model.append_rows(more_results)
                self._loaded_results += len(more_results)
        # Restore: select the target image BEFORE emitting loadedResultsChanged
        # so that QML's onLoadedResultsChanged reads the correct
        # currentProxyResultRow when it schedules the positionViewAtIndex call.
        # If selection happens after the emit, QML captures a stale row from
        # the previous search and scrolls to the wrong image.
        _did_restore = False
        if self._loaded_results > 0 and self._pending_restore_image_id:
            restore_id = self._pending_restore_image_id
            self._pending_restore_image_id = 0
            if self.selectResultById(restore_id) < 0:
                # Image was deleted from the index while browsing; keep the
                # previous search context if it is still a valid row.
                row = (
                    self._current_result_row
                    if 0 <= self._current_result_row < self._loaded_results
                    else 0
                )
                self._select_source_row(row)
            _did_restore = True
        # Fresh AI search: always land on row 0 (best match).
        if self._ai_select_first:
            self._ai_select_first = False
            if self._loaded_results > 0 and not _did_restore:
                self._select_source_row(0)
                _did_restore = True
        # Keep _loading=True through both emits so loadMore cannot fire
        # prematurely during totalResultsChanged or loadedResultsChanged and
        # consume _pendingBrowseTarget before onLoadedResultsChanged handles it.
        pending_browse_jump_id = self._pending_browse_jump_id
        had_pending_browse_jump = pending_browse_jump_id != 0
        if (
            had_pending_browse_jump
            and self._search_model.find_row_by_id(pending_browse_jump_id) < 0
        ):
            self._clear_details()
        self.totalResultsChanged.emit()
        self.loadedResultsChanged.emit()
        if _did_restore:
            # Emit one tick later so QML restores viewport state only after
            # tab visibility/layout transitions settle.
            QTimer.singleShot(0, self.searchRestoreReady.emit)
        self._loading = False
        self._consume_pending_load_more_request()
        if self._results_use_ai_pipeline() and self._repo is not None:
            ai_paths = self._ai_format_facet_source_paths()
            format_counts = self._repo.get_format_counts_by_paths(ai_paths)
        self._apply_format_counts(format_counts)
        # Keep first paint responsive: refresh year histogram on next event-loop
        # tick after the result list and selection have already rendered.
        self._schedule_year_counts_reload(serial)
        if self._loaded_results > 0:
            if not _did_restore and not had_pending_browse_jump:
                row = (
                    self._current_result_row
                    if 0 <= self._current_result_row < self._loaded_results
                    else 0
                )
                self._select_source_row(row)
        else:
            self._clear_details()
        self._search_shows_busy_ui = False
        self._set_search_busy_ui(False)
        if image_ready:
            self.imageSearchStateChanged.emit()

    def _schedule_year_counts_reload(self, serial: int) -> None:
        """Refresh year counts after the current search result has rendered."""
        if self._app_closing:
            return
        if self._is_hybrid_search_mode:
            return
        self._year_counts_loading_serial = serial
        self._set_year_counts_loading(True)
        if self._results_use_ai_pipeline():
            # AI-mode year counts currently depend on in-memory AI path sets.
            # Keep the existing synchronous path for that mode.
            def _reload_ai() -> None:
                try:
                    if not self._search_coordinator.is_current(serial):
                        return
                    self._load_year_counts()
                finally:
                    if serial == self._year_counts_loading_serial:
                        self._set_year_counts_loading(False)

            QTimer.singleShot(0, _reload_ai)
            return

        if self._db_path is None:
            self._set_year_counts_loading(False)
            return
        if self._year_counts_worker is not None:
            self._pending_year_counts_serial = serial
            return

        worker = YearCountsWorker(
            self._db_path,
            self._key,
            serial=serial,
            query=self._query_text,
            ext_filter=self._ext_filter,
            path_filter=self._current_path_filter(),
            restrict_to_enabled_folders=(self._folder_repo is not None),
            image_set_id=self._search_image_set_id,
        )
        worker.results_ready.connect(self._on_year_counts_ready)
        worker.failed.connect(self._on_year_counts_failed)
        worker.finished.connect(self._on_year_counts_finished)
        self._year_counts_worker = worker
        worker.start()

    def _on_year_counts_ready(self, counts: list, serial: int) -> None:
        if not self._search_coordinator.is_current(serial):
            return
        self._year_counts = json.dumps([{"year": y, "count": c} for y, c in counts])
        self.yearCountsChanged.emit()

    def _on_year_counts_failed(self, error: str, serial: int) -> None:
        _log.debug("Year-count worker failed (serial=%s): %s", serial, error)

    def _on_year_counts_finished(self) -> None:
        if self._app_closing:
            return
        finished_worker = self.sender()
        if isinstance(finished_worker, QThread):
            finished_worker.wait()
            finished_worker.deleteLater()
        worker = self._year_counts_worker
        if not isinstance(finished_worker, QThread) or finished_worker is worker:
            self._year_counts_worker = None
        if self._pending_year_counts_serial:
            serial = self._pending_year_counts_serial
            self._pending_year_counts_serial = 0
            self._schedule_year_counts_reload(serial)
            return
        if worker is not None and worker._serial == self._year_counts_loading_serial:
            self._set_year_counts_loading(False)

    def _set_year_counts_loading(self, loading: bool) -> None:
        if self._is_loading_year_counts == loading:
            return
        self._is_loading_year_counts = loading
        self.yearCountsLoadingChanged.emit()

    @Slot(str)
    def _on_search_failed(self, error: str) -> None:
        if self._app_closing:
            return
        sender = self.sender()
        if isinstance(sender, SearchWorker) and sender is not self._search_worker:
            return
        if sender is self._ai_search_worker:
            self._ai_search_worker = None
        old_worker = self._search_worker if isinstance(sender, SearchWorker) or sender is None else None
        if old_worker is not None:
            self._search_worker = None
        if old_worker is not None:
            self._finishing_search_workers.add(old_worker)
        if isinstance(sender, (SearchWorker, AiSearchWorker)) and not self._search_coordinator.is_current(sender._serial):
            return
        _log.error("Search failed: %s", error)
        self._set_search_error(error)
        self._search_model.set_rows([])
        self._total_results = 0
        self._loaded_results = 0
        self._loaded_offset = 0
        self._loading = False
        self._consume_pending_load_more_request()
        try:
            self._recompute_checked_in_results()
        except Exception as exc:
            _log.warning("Failed to recompute checked counters after search failure: %s", exc)
            self._checked_total_count = 0
            self._checked_in_results_count = 0
        self.checkedCountChanged.emit()
        self.totalResultsChanged.emit()
        self.loadedResultsChanged.emit()
        self._clear_details()
        self._search_shows_busy_ui = False
        self._set_search_busy_ui(False)

    def _apply_format_counts(self, counts: list) -> None:
        """Update the available-formats property from a pre-fetched counts list."""
        items = [{"ext": ext, "count": cnt} for ext, cnt in counts]
        if self._ext_filter and not any(it["ext"] == self._ext_filter for it in items):
            items.append({"ext": self._ext_filter, "count": 0})
        self._available_formats = json.dumps(items)
        self.availableFormatsChanged.emit()

    def _ai_facet_source_paths(self) -> list[str]:
        """Return source paths used for AI mode facet/timeline counts.

        Empty AI text query keeps facets broad (folder-scope only), while a
        non-empty query follows the semantic result set.  In both cases the
        active date filter is intentionally ignored so picking one year does
        not hide the other years from the histogram.
        """
        if self._repo is None:
            return []
        if self._last_ai_query.strip():
            return list(self._ai_facet_paths)
        return sorted(
            self._repo.get_filtered_paths(
                path_filter=self._current_path_filter(),
                restrict_to_enabled_folders=(self._folder_repo is not None),
                image_set_id=self._search_image_set_id,
            )
        )

    def _ai_format_facet_source_paths(self) -> list[str]:
        """Return source paths used for AI format chips.

        In empty AI text mode, timeline/date selection scopes formats, but
        ext-chip selection itself does not (facet behavior).
        """
        if self._repo is None:
            return []
        if self._last_ai_query.strip():
            return [res.path for res in self._ai_result_cache]
        return sorted(
            self._repo.get_filtered_paths(
                path_filter=self._current_path_filter(),
                restrict_to_enabled_folders=(self._folder_repo is not None),
                date_from=self._date_from,
                date_to=self._date_to,
                image_set_id=self._search_image_set_id,
            )
        )

    def _load_year_counts(self) -> None:
        if self._repo is None:
            return
        if self._results_use_ai_pipeline():
            ai_paths = self._ai_facet_source_paths()
            counts = self._repo.get_year_counts_by_paths(ai_paths)
        else:
            counts = self._repo.get_year_counts(
                query=self._query_text,
                ext_filter=self._ext_filter,
                path_filter=self._current_path_filter(),
                restrict_to_enabled_folders=(self._folder_repo is not None),
                image_set_id=self._search_image_set_id,
            )
        self._year_counts = json.dumps([{"year": y, "count": c} for y, c in counts])
        self.yearCountsChanged.emit()

    def _load_formats(
        self,
        query: str = "",
        path_filter: list[str] | None = None,
        restrict_to_enabled_folders: bool = False,
    ) -> None:
        if self._repo is None:
            return
        import json as _json
        counts = self._repo.get_format_counts(
            query=query,
            path_filter=path_filter,
            restrict_to_enabled_folders=restrict_to_enabled_folders,
        )
        self._apply_format_counts(counts)

    def _invalidate_folder_tree(self) -> None:
        """Mark the folder tree as stale; it will be rebuilt on next Browse tab visit."""
        self._folder_tree_dirty = True

    def _start_folder_tree_worker(self, show_busy_ui: bool) -> None:
        if self._repo is None or self._folder_tree_worker is not None:
            return
        self._folder_tree_worker_shows_busy_ui = show_busy_ui
        if show_busy_ui:
            self._is_searching = True
            self.isSearchingChanged.emit()
        self._folder_tree_worker = FolderTreeWorker(self._db_path, self._key)
        self._folder_tree_worker.results_ready.connect(self._on_folder_tree_ready)
        self._folder_tree_worker.failed.connect(self._on_folder_tree_failed)
        # Clear the Python reference only after run() has fully returned.
        # Qt emits finished() after QThreadWrapper::run() exits, so by the time
        # this slot fires the C++ thread infrastructure is fully unwound and it
        # is safe to drop the last Python reference.  Setting self._folder_tree_worker
        # to None inside a results_ready/failed handler races with run() still
        # being on the C++ call stack, which causes Qt to call qFatal().
        self._folder_tree_worker.finished.connect(self._on_folder_tree_finished)
        self._folder_tree_worker.start()

    @Slot()
    def loadFolderTree(self) -> None:
        """Load the folder tree in the background when Browse becomes visible."""
        if self._repo is None or not self._folder_tree_dirty:
            return
        self._start_folder_tree_worker(show_busy_ui=False)

    def _load_folder_tree(self) -> None:
        if self._repo is None:
            return
        nodes = self._repo.get_folder_tree()
        self._folder_tree = json.dumps(nodes)
        self.folderTreeChanged.emit()

    @Slot()
    def reloadFolderTree(self) -> None:
        """Force-rebuild the folder tree off the GUI thread.

        Uses the search overlay to dim the UI while the query runs, so
        the grey-out is actually visible (the worker thread keeps the
        event loop free for rendering).
        """
        if self._repo is None or self._folder_tree_worker is not None:
            return
        self._start_folder_tree_worker(show_busy_ui=True)

    def _on_folder_tree_finished(self) -> None:
        """Release the worker reference after the thread has fully exited."""
        worker = self.sender()
        if isinstance(worker, QThread):
            worker.wait()
            worker.deleteLater()
        if not isinstance(worker, QThread) or worker is self._folder_tree_worker:
            self._folder_tree_worker = None

    def _on_folder_tree_ready(self, json_str: str) -> None:
        self._folder_tree = json_str
        self._folder_tree_dirty = False
        if self._folder_tree_worker_shows_busy_ui:
            self._is_searching = False
            self.isSearchingChanged.emit()
            self._set_status(_("Folder list reloaded."))
        self._folder_tree_worker_shows_busy_ui = False
        self.folderTreeChanged.emit()

    def _on_folder_tree_failed(self, error: str) -> None:
        if self._folder_tree_worker_shows_busy_ui:
            self._is_searching = False
            self.isSearchingChanged.emit()
        self._folder_tree_worker_shows_busy_ui = False
        _log.error("Folder tree reload failed: %s", error)

    @Slot(result=bool)
    def loadMore(self) -> bool:
        if self._loading:
            self._pending_load_more_request = True
            return False
        if self._is_hybrid_search_mode:
            if self._hybrid_results is None or self._loaded_results >= self._total_results:
                self._pending_load_more_request = False
                return False
            if not self._hybrid_generation_is_current():
                self._start_hybrid_search_worker(self._query_text, self._last_ai_precision)
                return False
            self._loading = True
            worker = HybridPageWorker(
                self._db_path, self._key, self._hybrid_results,
                self._loaded_results, _PAGE_SIZE, self._search_coordinator.serial,
            )
            worker.results_ready.connect(self._on_hybrid_page_ready)
            worker.failed.connect(self._on_hybrid_page_failed)
            worker.finished.connect(self._on_search_worker_done)
            self._load_more_worker = worker
            self._finishing_search_workers.add(worker)
            worker.start()
            return True
        if self._results_use_ai_pipeline():
            if self._loaded_results >= self._total_results:
                self._pending_load_more_request = False
                return False
            next_page = self._ai_result_cache[
                self._loaded_results : self._loaded_results + _PAGE_SIZE
            ]
            if not next_page:
                self._pending_load_more_request = False
                return False
            self._loading = True
            self._search_model.append_rows(next_page)
            self._loaded_results += len(next_page)
            self.loadedResultsChanged.emit()
            self._loading = False
            self._consume_pending_load_more_request()
            return True
        if self._loaded_offset + self._loaded_results >= self._total_results:
            self._pending_load_more_request = False
            return False
        if self._db_path is None:
            self._pending_load_more_request = False
            return False
        page_size = _PAGE_SIZE
        if self._pending_browse_jump_id:
            page_size = _BROWSE_JUMP_PAGE_SIZE
        self._loading = True
        worker = SearchPageWorker(
            self._db_path,
            self._key,
            query=self._query_text,
            page_size=page_size,
            offset=self._loaded_offset + self._loaded_results,
            sort_by=self._sort_by,
            ext_filter=self._ext_filter,
            path_filter=self._current_path_filter(),
            restrict_to_enabled_folders=(self._folder_repo is not None),
            marked_only=self._checked_only_filter_active,
            serial=self._search_coordinator.serial,
            date_from=self._date_from,
            date_to=self._date_to,
            image_set_id=self._search_image_set_id,
        )
        worker.results_ready.connect(self._on_load_more_finished)
        worker.failed.connect(self._on_load_more_failed)
        worker.finished.connect(self._on_search_worker_done)
        self._load_more_worker = worker
        self._finishing_search_workers.add(worker)
        worker.start()
        return True

    def _consume_pending_load_more_request(self) -> None:
        if not self._pending_load_more_request or self._loading:
            return
        self._pending_load_more_request = False
        QTimer.singleShot(0, self.loadMore)

    def _on_load_more_finished(self, rows: list, serial: int) -> None:
        self._load_more_worker = None
        if not self._search_coordinator.is_current(serial):
            self._loading = False
            self._consume_pending_load_more_request()
            return
        results = [
            SearchResult(
                image_id=r[0], path=r[1], filename=r[2], metadata_json=r[3],
                size=r[4], mtime=r[5],
            )
            for r in rows
        ]
        self._search_model.append_rows(results)
        self._loaded_results += len(results)
        self.loadedResultsChanged.emit()
        self._loading = False
        self._consume_pending_load_more_request()

    def _on_load_more_failed(self, error: str) -> None:
        self._load_more_worker = None
        _log.error("Load-more failed: %s", error)
        self._loading = False
        self._consume_pending_load_more_request()
        # Notify QML so it can clear any pending upward-prepend hold state even
        # though the row count did not change.
        self.loadedResultsChanged.emit()

    @Slot(list, int)
    def _on_hybrid_page_ready(self, rows: list, serial: int) -> None:
        if self.sender() is not self._load_more_worker:
            return
        if not self._search_coordinator.is_current(serial) or not self._is_hybrid_search_mode:
            self._load_more_worker = None
            self._loading = False
            return
        if not self._hybrid_generation_is_current():
            self._load_more_worker = None
            self._loading = False
            self._start_hybrid_search_worker(self._query_text, self._last_ai_precision)
            return
        self._on_load_more_finished(rows, serial)

    @Slot(str, int)
    def _on_hybrid_page_failed(self, error: str, serial: int) -> None:
        if self.sender() is not self._load_more_worker or not self._search_coordinator.is_current(serial):
            return
        self._load_more_worker = None
        self._loading = False
        if not self._hybrid_generation_is_current():
            self._start_hybrid_search_worker(self._query_text, self._last_ai_precision)
            return
        self._set_search_error(error)
        _log.error("Hybrid page failed: %s", error)
        self.loadedResultsChanged.emit()

    @Slot(int)
    def selectResult(self, proxy_row: int) -> None:
        self._clear_status_for_primary_action()
        # Map proxy row → source row when the checked-only filter is active.
        row = self._filter_proxy.source_row_for(proxy_row) if self._filter_proxy else proxy_row
        self._select_source_row(row)

    @Slot(int, result=int)
    def selectResultById(self, image_id: int) -> int:
        """Find the image with *image_id* in the current results, select it,
        and return its proxy row (or -1 if not found).

        Used by QML to scroll Browse tab to a specific image after
        navigating from a Search result card.
        """
        self._clear_status_for_primary_action()
        n = self._search_model.rowCount()
        for source_row in range(n):
            if self._search_model.get_image_id(source_row) == image_id:
                self._select_source_row(source_row)
                if self._pending_browse_jump_id == image_id:
                    self._pending_browse_jump_id = 0
                pr = (
                    self._filter_proxy.proxy_row_for(source_row)
                    if self._filter_proxy
                    else source_row
                )
                return pr
        return -1

    @Slot(str, result=int)
    def selectResultByPath(self, path: str) -> int:
        """Find the image at *path* in the current results, select it, and
        return its proxy row (or -1 if not found).
        """
        self._clear_status_for_primary_action()
        n = self._search_model.rowCount()
        for source_row in range(n):
            if self._search_model.get_path(source_row) == path:
                self._select_source_row(source_row)
                pr = (
                    self._filter_proxy.proxy_row_for(source_row)
                    if self._filter_proxy
                    else source_row
                )
                return pr
        return -1

    def _stored_sha256_label(self, path: str | None) -> str | None:
        """Stored content digest for the Metadata panel, or None when absent.

        Appends a warning when the file's live stat no longer matches the
        identity the digest was read under.
        """
        if not path or self._repo is None:
            return None
        try:
            stored = self._repo.get_content_hashes([path]).get(path)
        except sqlcipher3.DatabaseError:
            return None
        if stored is None:
            return None
        digest, size, mtime_ns = stored
        try:
            info = os.stat(path)
        except OSError:
            return digest
        if (info.st_size, info.st_mtime_ns) != (size, mtime_ns):
            return digest + " " + _("(file changed since hashing)")
        return digest

    def _select_source_row(self, row: int) -> None:
        """Select a result by its source-model row (no proxy mapping)."""
        # A new selection supersedes any in-flight preview.  Resume workers
        # immediately so card thumbnails can render during the debounce window.
        self._preview_resume_timer.stop()
        self._resume_thumb_for_preview()
        meta_json = self._search_model.get_metadata_json(row)
        path = self._search_model.get_path(row)
        if not meta_json:
            self._clear_details()
            return
        try:
            parsed = json.loads(meta_json)
            sha256 = self._stored_sha256_label(path)
            if sha256 is not None:
                parsed = {"File:SHA256": sha256, **parsed}
            plain_text = json.dumps(parsed, ensure_ascii=False, indent=2)
        except Exception:
            plain_text = meta_json
        self._details_plain_text = plain_text
        self._find_text = ""
        self._find_positions = []
        self._find_index = -1
        self._update_details_html()
        self._update_exif_table(meta_json)
        self._current_result_row = row
        self.currentResultRowChanged.emit()
        self.currentProxyResultRowChanged.emit()
        self.refreshSelectedTaggingState()
        # Show thumb placeholder immediately from local cache (instant, no disk I/O)
        thumb_uri = self._search_model.data(
            self._search_model.index(row, 0),
            SearchListModel.ThumbnailSourceRole,
        )
        self._selected_thumb_source = thumb_uri or ""
        self.selectedThumbSourceChanged.emit()
        # Debounce the full preview load — lets visible card thumbnails in the
        # list render before the heavier preview decode starts.
        self._pending_preview_path = path or ""
        self._pending_preview_stamp = self._search_model.get_stamp(row)
        self._pending_preview_pixel_count = self._search_model.get_pixel_count(row)
        # Selecting a new image always falls back to the cached preview
        # (per-image scope for the toggle).  When no cached preview exists
        # for this image we transparently switch to the original instead;
        # the toggle is hidden in that case (see selectedHasPreview).
        has_preview = self._compute_has_preview(
            self._pending_preview_path, self._pending_preview_stamp
        )
        if has_preview != self._selected_has_preview:
            self._selected_has_preview = has_preview
            self.selectedHasPreviewChanged.emit()
        desired_raw = not has_preview
        if self._use_raw_preview != desired_raw:
            self._use_raw_preview = desired_raw
            self.useRawPreviewChanged.emit()
        self._preview_delay_timer.start()  # resets if already running

    @Slot(str)
    def findNext(self, find_text: str) -> None:
        if find_text != self._find_text:
            self._find_text = find_text
            self._find_positions = self._find_all(self._details_plain_text, find_text)
            self._find_index = -1
        if not self._find_positions:
            return
        self._find_index = (self._find_index + 1) % len(self._find_positions)
        self._update_details_html()
        self._update_find_scroll()

    @Slot(str)
    def findPrev(self, find_text: str) -> None:
        if find_text != self._find_text:
            self._find_text = find_text
            self._find_positions = self._find_all(self._details_plain_text, find_text)
            self._find_index = len(self._find_positions)
        if not self._find_positions:
            return
        self._find_index = (self._find_index - 1) % len(self._find_positions)
        self._update_details_html()
        self._update_find_scroll()

    # ── Indexed-folder management slots ──────────────────────────────────

    @Slot(str)
    def addIndexedFolder(self, folder_url: str) -> None:
        if self._repo is None or self._folder_repo is None:
            return
        folder = Path(QUrl(folder_url).toLocalFile())
        if not folder.is_dir():
            return
        path_str = str(folder)
        if self._folder_repo.exists(path_str):
            self._set_status(_("Folder already tracked: {}").format(folder.name))
            return
        folder_obj = self._folder_repo.add(path_str)
        self._folder_model.add_folder(folder_obj)
        self.indexedFoldersChanged.emit()
        self._enqueue_folder_workflow(folder_obj.id, force=True)

    @Slot(int)
    def removeIndexedFolder(self, folder_id: int) -> None:
        if self._repo is None or self._folder_repo is None:
            return
        if (
            self._is_busy
            or self._is_indexing
            or self._is_building_previews
            or self._is_ai_scanning
            or self.folderWorkflowRunning
        ):
            self._set_status(_("Wait for the current folder operation to finish."))
            return
        folder = self._folder_repo.get_by_id(folder_id)
        if folder is None:
            return
        # Remove from pending queue before deleting
        self._scan_queue = [(fid, f) for fid, f in self._scan_queue if fid != folder_id]
        if self._scanning_folder_id == folder_id and self._index_worker:
            self._index_worker.cancel()
        # The heavy work — clearing this folder's cached previews and purging
        # its index rows — runs on a MaintenanceWorker so the GUI stays
        # responsive and a progress overlay can be shown.  The matching UI /
        # model updates happen in _finish_remove_folder once the worker is done.
        self._pending_remove_folder = folder
        self._start_maintenance_op(
            "remove_folder",
            _("Removing folder\u2026"),
            folder_id=folder_id,
            folder_path=folder.path,
            cache_dir=self._search_model.cache_dir,
        )

    def _finish_remove_folder(self) -> None:
        folder = self._pending_remove_folder
        self._pending_remove_folder = None
        if folder is None:
            return
        self._folder_model.remove_folder(folder.id)
        # Drop the removed folder from the active search-filter selection
        # so the search reverts to "all folders" instead of filtering on a
        # path that no longer exists.
        if folder.path in self._search_folder_filters:
            self._search_folder_filters.discard(folder.path)
            self.searchFolderFiltersChanged.emit()
        if self._folder_filter == folder.path:
            self._folder_filter = ""
            self.folderFilterChanged.emit()
        self.indexedFoldersChanged.emit()
        self._invalidate_folder_tree()
        self._load_formats()
        self._run_search()

    @Slot(int, bool)
    def setFolderEnabled(self, folder_id: int, enabled: bool) -> None:
        if self._folder_repo is None:
            return
        if not enabled:
            # Remove from scan queue when disabling
            self._scan_queue = [(fid, f) for fid, f in self._scan_queue if fid != folder_id]
            if self._scanning_folder_id == folder_id and self._index_worker:
                self._index_worker.cancel()
        self._folder_repo.set_enabled(folder_id, enabled)
        updated = self._folder_repo.get_by_id(folder_id)
        if updated:
            self._folder_model.update_folder(updated)
        # If the folder being disabled is the current search/browse filter,
        # drop the filter so the search reverts to "all enabled folders"
        # instead of producing 0 results for an excluded path.
        if not enabled and updated is not None:
            if updated.path in self._search_folder_filters:
                self._search_folder_filters.discard(updated.path)
                self.searchFolderFiltersChanged.emit()
            if self._folder_filter == updated.path:
                self._folder_filter = ""
                self.folderFilterChanged.emit()
        self.indexedFoldersChanged.emit()
        self._run_search()

    @Slot(int)
    def rescanFolder(self, folder_id: int) -> None:
        if self._folder_repo is None:
            return
        folder = self._folder_repo.get_by_id(folder_id)
        if folder is None:
            return
        self._start_managed_folder_indexing(folder, force=False)

    @Slot(int)
    def fullRescanFolder(self, folder_id: int) -> None:
        if self._folder_repo is None:
            return
        folder = self._folder_repo.get_by_id(folder_id)
        if folder is None:
            return
        self._start_managed_folder_indexing(folder, force=True)

    @Slot(int)
    def refreshSidecarsForFolder(self, folder_id: int) -> None:
        if self._folder_repo is None:
            return
        folder = self._folder_repo.get_by_id(folder_id)
        if folder is None:
            return
        self._start_maintenance_op(
            "refresh_sidecars",
            _("Refreshing sidecar tags\u2026"),
            folder_id=folder_id,
            folder_path=folder.path,
        )

    @Slot(int)
    def scanFolder(self, folder_id: int) -> None:
        self._queue_folder_workflows([folder_id], force=False)

    @Slot(int)
    def fullScanFolder(self, folder_id: int) -> None:
        self._queue_folder_workflows([folder_id], force=True)

    def _finish_refresh_sidecars(
        self, image_count: int, error_count: int, folder_name: str
    ) -> None:
        self._refresh_selected_tagging_state()
        self._run_search()
        if error_count:
            self._set_folder_operation_status(
                folder_name,
                _("Refresh Tags"),
                _("{count} images refreshed; {errors} sidecars had errors").format(
                    count=image_count,
                    errors=error_count,
                ),
                error=True,
            )
        else:
            self._set_folder_operation_status(
                folder_name,
                _("Refresh Tags"),
                _("{count} images refreshed").format(
                    count=image_count,
                )
            )

    @Slot()
    def rescanAllFolders(self) -> None:
        if self._folder_repo is None:
            return
        folders = self._folder_repo.get_enabled_folders()
        self._queue_folder_workflows([folder.id for folder in folders], force=False)

    @Slot()
    def fullRescanAllFolders(self) -> None:
        if self._folder_repo is None:
            return
        folders = self._folder_repo.get_enabled_folders()
        self._queue_folder_workflows([folder.id for folder in folders], force=True)

    def _queue_folder_workflows(self, folder_ids: list[int], *, force: bool) -> None:
        if self._folder_repo is None or not folder_ids:
            return
        if (
            self.folderWorkflowRunning
            or self._is_indexing
            or self._is_busy
            or self._is_building_previews
            or self._is_ai_scanning
        ):
            self._set_status(_("Wait for the current folder operation to finish."))
            return
        self._folder_workflow_queue = [(folder_id, force) for folder_id in folder_ids]
        self.folderWorkflowRunningChanged.emit()
        self._start_next_folder_workflow()

    def _enqueue_folder_workflow(self, folder_id: int, *, force: bool) -> None:
        if self._folder_repo is None:
            return
        was_running = self.folderWorkflowRunning
        self._folder_workflow_queue.append((folder_id, force))
        if not was_running:
            self.folderWorkflowRunningChanged.emit()
        self._start_next_folder_workflow()

    def _start_next_folder_workflow(self) -> None:
        if self._app_closing or self._active_folder_workflow is not None:
            return
        if (
            self._is_indexing
            or self._is_busy
            or self._is_building_previews
            or self._is_ai_scanning
        ):
            return
        if self._scan_queue:
            self._process_next_in_queue()
            return
        if not self._folder_workflow_queue:
            self._active_folder_workflow = None
            self._folder_workflow_step = ""
            self.folderWorkflowRunningChanged.emit()
            return
        folder_id, force = self._folder_workflow_queue.pop(0)
        folder = self._folder_repo.get_by_id(folder_id) if self._folder_repo else None
        if folder is None or not folder.enabled:
            self._start_next_folder_workflow()
            return
        self._active_folder_workflow = (folder_id, force)
        self._folder_workflow_step = "scan"
        self._start_managed_folder_indexing(folder, force=force)

    def _advance_folder_workflow(self) -> None:
        if self._active_folder_workflow is None:
            return
        folder_id, force = self._active_folder_workflow
        if self._folder_workflow_step == "scan":
            self._folder_workflow_step = "tags"
            self.refreshSidecarsForFolder(folder_id)
        elif self._folder_workflow_step == "tags":
            if force and not self._clear_previews_for_folder(folder_id):
                self._finish_folder_workflow()
                return
            self._folder_workflow_step = "previews"
            self.buildPreviewsForFolder(folder_id)
        elif self._folder_workflow_step == "previews" and self._ai_enabled:
            self._folder_workflow_step = "ai"
            self._start_ai_scan(folder_id, force_rebuild=force)
        else:
            self._finish_folder_workflow()

    def _finish_folder_workflow(self) -> None:
        self._active_folder_workflow = None
        self._folder_workflow_step = ""
        self._start_next_folder_workflow()

    def _resume_queued_folder_workflows(self) -> None:
        if self._folder_workflow_queue and self._active_folder_workflow is None:
            self._start_next_folder_workflow()

    def _cancel_folder_workflow(self) -> None:
        was_running = self.folderWorkflowRunning
        self._folder_workflow_queue.clear()
        self._active_folder_workflow = None
        self._folder_workflow_step = ""
        if was_running:
            self.folderWorkflowRunningChanged.emit()

    def _load_indexed_folders(self) -> None:
        if self._folder_repo is None:
            return
        folders = self._folder_repo.get_all()
        self._folder_model.set_rows(folders)
        self._refresh_all_preview_counts()
        self.indexedFoldersChanged.emit()

    def _refresh_all_preview_counts(self) -> None:
        """Recount cached previews for every folder currently in the model."""
        if self._repo is None:
            return
        cache_dir = self._search_model.cache_dir
        encrypted = bool(self._key)
        try:
            existing = list_existing_previews(cache_dir, encrypted=encrypted)
        except Exception:  # noqa: BLE001
            existing = set()
        for f in list(self._folder_model._rows):
            try:
                stamps = self._repo.get_folder_stamps(f.id)
            except Exception:  # noqa: BLE001
                stamps = {}
            cached = count_cached_previews(
                cache_dir, stamps, encrypted=encrypted, existing=existing
            )
            self._folder_model.set_preview_count(f.id, cached, len(stamps))

    def _refresh_preview_count(self, folder_id: int) -> None:
        """Recount cached previews for a single folder."""
        if self._repo is None or folder_id <= 0:
            return
        cache_dir = self._search_model.cache_dir
        encrypted = bool(self._key)
        try:
            stamps = self._repo.get_folder_stamps(folder_id)
        except Exception:  # noqa: BLE001
            stamps = {}
        cached = count_cached_previews(cache_dir, stamps, encrypted=encrypted)
        self._folder_model.set_preview_count(folder_id, cached, len(stamps))

    def _start_managed_folder_indexing(self, folder_obj, *, force: bool = False) -> None:
        """Enqueue a folder for indexing and start the queue if idle."""
        if self._repo is None or self._folder_repo is None:
            return
        entry = (folder_obj.id, force)
        if entry not in self._scan_queue:
            self._scan_queue.append(entry)
            self._index_queue_total += 1
            self.indexQueueTotalChanged.emit()
            # Mark as queued in DB/model unless it is already being scanned
            if folder_obj.status not in ("scanning",):
                self._folder_repo.update_status(folder_obj.id, "queued")
                updated = self._folder_repo.get_by_id(folder_obj.id)
                if updated:
                    self._folder_model.update_folder(updated)
        self._process_next_in_queue()

    def _process_next_in_queue(self) -> None:
        """Start the next folder in the scan queue if not already indexing."""
        if self._is_indexing or self._thumb_cancel_for_index_pending:
            return
        if not self._scan_queue:
            self._resume_queued_folder_workflows()
            return
        if self._thumb_worker is not None and self._thumb_worker.isRunning():
            self._cancel_thumb_worker_before_indexing()
            return
        folder_id, force = self._scan_queue.pop(0)
        self._index_queue_position += 1
        self.indexQueuePositionChanged.emit()
        folder_obj = self._folder_repo.get_by_id(folder_id) if self._folder_repo else None
        if folder_obj is None:
            # Folder was removed while queued — skip and try the next one
            self._process_next_in_queue()
            return
        self._actually_start_indexing(folder_obj, force=force)

    def _cancel_thumb_worker_before_indexing(self) -> None:
        worker = self._thumb_worker
        if worker is None or not worker.isRunning() or self._thumb_cancel_for_index_pending:
            return

        self._thumb_cancel_for_index_pending = True
        try:
            worker.progress.disconnect(self._on_thumb_progress)
        except RuntimeError:
            pass

        self._thumb_refresh_timer.stop()
        worker.cancel()
        self._is_building_thumbs = False
        self._pending_thumb_restart = False
        self._thumb_folder_name = ""
        self.isBuildingThumbsChanged.emit()

    def _finish_thumb_worker_before_indexing(self, worker: ThumbWorker) -> None:
        if worker is not self._thumb_worker:
            return
        self._thumb_worker = None
        self._thumb_cancel_for_index_pending = False
        worker.deleteLater()
        if not self._app_closing:
            self._process_next_in_queue()

    def _reset_index_queue_progress(self) -> None:
        self._index_queue_position = 0
        self._index_queue_total = 0
        self.indexQueuePositionChanged.emit()
        self.indexQueueTotalChanged.emit()

    def _actually_start_indexing(self, folder_obj, *, force: bool) -> None:
        """Immediately start an IndexWorker for the given folder."""
        if self._repo is None:
            return
        if self._exiftool_missing:
            # Surface the warning again in case the user dismissed the dialog
            # and then tried to start a scan from the folder actions.
            self.exiftoolMissingChanged.emit()
            self._reset_index_queue_progress()
            self._cancel_folder_workflow()
            return
        # Bail out early if the folder is not reachable (network drive detached).
        if not Path(folder_obj.path).exists():
            if self._folder_repo:
                self._folder_repo.update_status(
                    folder_obj.id, "error",
                    error_message=_("Folder not accessible"),
                )
                updated = self._folder_repo.get_by_id(folder_obj.id)
                if updated:
                    self._folder_model.update_folder(updated)
            self._set_folder_operation_status(
                folder_obj.display_name,
                _("Indexing"),
                _("Folder not accessible"),
                error=True,
            )
            self._reset_index_queue_progress()
            if self._folder_workflow_step == "scan":
                self._finish_folder_workflow()
            self._process_next_in_queue()
            return
        self._scanning_folder_id = folder_obj.id
        self._scanning_folder_name = folder_obj.display_name
        if self._folder_repo:
            self._folder_repo.update_status(folder_obj.id, "scanning")
            updated = self._folder_repo.get_by_id(folder_obj.id)
            if updated:
                self._folder_model.update_folder(updated)
        self._is_indexing = True
        self._index_current = 0
        self._index_total = 0
        self._index_current_file = ""
        self.isIndexingChanged.emit()
        self.indexCurrentChanged.emit()
        self.indexTotalChanged.emit()
        self.indexCurrentFileChanged.emit()
        self._set_folder_operation_status(
            folder_obj.display_name, _("Indexing"), _("Starting...")
        )
        self._index_worker = IndexWorker(
            self._db_path,
            [Path(folder_obj.path)],
            workers=self._settings.workerCount if self._settings else _DEFAULT_WORKERS,
            key=self._key,
            force=force,
            blacklist=self._settings.blacklist_patterns if self._settings else [],
            folder_id=folder_obj.id,
        )
        self._index_worker.finished.connect(self._on_managed_folder_index_done)
        self._index_worker.failed.connect(self._on_managed_folder_index_failed)
        self._index_worker.progress.connect(self._on_index_progress)
        self._index_worker.canceled.connect(self._on_managed_folder_index_canceled)
        # Run below normal priority so the GUI and preview thread get preference.
        self._index_worker.start(QThread.Priority.LowPriority)
        # Arm the thumb timer immediately so ThumbWorker starts ~5 s into indexing
        # and already-indexed images get thumbnails without waiting for the full
        # scan to complete. ThumbWorker is capped at _MAX_THUMB_WORKERS threads
        # to limit GIL pressure during the scan phase on Windows.
        self._thumb_batch_timer.start()
        self._start_memory_logging()

    def _start_memory_logging(self) -> None:
        if not self._memory_log_timer.isActive():
            self._log_memory_usage()
            self._memory_log_timer.start()

    def _log_memory_usage(self) -> None:
        active = {
            "indexing": self._is_indexing,
            "thumbnails": self._is_building_thumbs,
            "previews": self._is_building_previews,
            "ai": self._is_ai_scanning,
        }
        if not any(active.values()):
            self._memory_log_timer.stop()
            return
        rss = current_rss_bytes()
        if rss is None:
            self._memory_log_timer.stop()
            return
        running = ", ".join(name for name, on in active.items() if on)
        _log.info("Memory: RSS %.0f MB (active: %s)", rss / (1024 * 1024), running)

    def _on_managed_folder_index_done(self, count: int, error_count: int = 0) -> None:
        self._thumb_batch_timer.stop()
        self._is_indexing = False
        self.isIndexingChanged.emit()
        completed_folder_id = self._scanning_folder_id
        completed_folder_name = self._scanning_folder_name
        if self._folder_repo and self._scanning_folder_id is not None:
            self._folder_repo.update_status(
                self._scanning_folder_id, "indexed", image_count=count
            )
            updated = self._folder_repo.get_by_id(self._scanning_folder_id)
            if updated:
                self._folder_model.update_folder(updated)
        self._scanning_folder_id = None
        self._scanning_folder_name = ""
        if error_count:
            status_detail = _(
                "{count} images indexed; {errors} skipped due to errors"
            ).format(
                count=count, errors=error_count
            )
        else:
            status_detail = _("{count} images indexed").format(count=count)
        self._load_formats()
        self._invalidate_folder_tree()
        self.search(self._query_text)
        self._set_folder_operation_status(
            completed_folder_name, _("Indexing"), status_detail
        )
        if (
            self._active_folder_workflow is not None
            and self._active_folder_workflow[0] == completed_folder_id
            and self._folder_workflow_step == "scan"
        ):
            self._index_queue_position = 0
            self._index_queue_total = 0
            self.indexQueuePositionChanged.emit()
            self.indexQueueTotalChanged.emit()
            if self._is_building_thumbs:
                self._pending_thumb_restart = True
                self._pending_thumb_folder_name = completed_folder_name
            else:
                self._start_auto_thumbs(completed_folder_name)
            self._advance_folder_workflow()
            return
        if self._scan_queue:
            # More folders waiting — keep going before building thumbs
            self._process_next_in_queue()
        else:
            # Entire queue drained — reset counters and build thumbnails
            self._index_queue_position = 0
            self._index_queue_total = 0
            self.indexQueuePositionChanged.emit()
            self.indexQueueTotalChanged.emit()
            if self._is_building_thumbs:
                # A thumb worker started by the 8-second timer is still running
                # with a stale DB snapshot.  Flag it to restart when it finishes
                # so it picks up any images added since it began.
                self._pending_thumb_restart = True
                self._pending_thumb_folder_name = completed_folder_name
            else:
                self._start_auto_thumbs(completed_folder_name)
            self._resume_queued_folder_workflows()

    def _on_managed_folder_index_failed(self, error: str) -> None:
        self._thumb_batch_timer.stop()
        self._is_indexing = False
        self.isIndexingChanged.emit()
        failed_folder_id = self._scanning_folder_id
        failed_folder_name = self._scanning_folder_name
        if self._folder_repo and self._scanning_folder_id is not None:
            self._folder_repo.update_status(
                self._scanning_folder_id, "error", error_message=error
            )
            updated = self._folder_repo.get_by_id(self._scanning_folder_id)
            if updated:
                self._folder_model.update_folder(updated)
        self._scanning_folder_id = None
        self._scanning_folder_name = ""
        self._set_folder_operation_status(
            failed_folder_name,
            _("Indexing"),
            _("Failed: {error}").format(error=error),
            error=True,
        )
        if (
            self._active_folder_workflow is not None
            and self._active_folder_workflow[0] == failed_folder_id
            and self._folder_workflow_step == "scan"
        ):
            self._index_queue_position = 0
            self._index_queue_total = 0
            self.indexQueuePositionChanged.emit()
            self.indexQueueTotalChanged.emit()
            self._finish_folder_workflow()
            return
        if self._scan_queue:
            self._process_next_in_queue()
        else:
            self._index_queue_position = 0
            self._index_queue_total = 0
            self.indexQueuePositionChanged.emit()
            self.indexQueueTotalChanged.emit()
            self._resume_queued_folder_workflows()


    def _on_managed_folder_index_canceled(self, count: int) -> None:
        self._thumb_batch_timer.stop()
        self._is_indexing = False
        self.isIndexingChanged.emit()
        workflow_canceled = (
            self._active_folder_workflow is not None
            and self._active_folder_workflow[0] == self._scanning_folder_id
            and self._folder_workflow_step == "scan"
        )
        canceled_folder_name = self._scanning_folder_name
        if not self._app_closing:
            # User-initiated cancel: reset folder to new
            if self._folder_repo and self._scanning_folder_id is not None:
                self._folder_repo.update_status(
                    self._scanning_folder_id, "new", image_count=count
                )
                updated = self._folder_repo.get_by_id(self._scanning_folder_id)
                if updated:
                    self._folder_model.update_folder(updated)
        self._scanning_folder_id = None
        self._scanning_folder_name = ""
        # Reset queue counters (cancel stops the whole queue)
        self._index_queue_position = 0
        self._index_queue_total = 0
        self.indexQueuePositionChanged.emit()
        self.indexQueueTotalChanged.emit()
        if not self._app_closing:
            self._is_canceling = False
            self.isCancelingChanged.emit()
            self.search(self._query_text)
            self._set_folder_operation_status(
                canceled_folder_name,
                _("Indexing"),
                _("Canceled after {count} images").format(count=count),
            )
        if workflow_canceled:
            self._cancel_folder_workflow()
        else:
            self._process_next_in_queue()

    @Slot()
    def cancelIndex(self) -> None:
        try:
            # Reset all queued (not yet started) folders back to "new"
            if self._folder_repo:
                for folder_id, _force in self._scan_queue:
                    self._folder_repo.update_status(folder_id, "new")
                    updated = self._folder_repo.get_by_id(folder_id)
                    if updated:
                        self._folder_model.update_folder(updated)
            self._scan_queue.clear()
            if self._thumb_worker and self._thumb_worker.isRunning():
                self._thumb_batch_timer.stop()
                self._thumb_worker.cancel()
            if self._index_worker and self._index_worker.isRunning():
                self._is_canceling = True
                self.isCancelingChanged.emit()
                self._set_folder_operation_status(
                    self._scanning_folder_name, _("Indexing"), _("Canceling...")
                )
                self._index_worker.cancel()
        except Exception:
            _log.exception("cancelIndex failed")
            # Reset stuck UI state so the button is usable again.
            self._is_canceling = False
            self.isCancelingChanged.emit()

    @Slot()
    def onAppClosing(self) -> None:
        """Called when the application window is about to close.

        Persists the currently-scanning folder as 'queued' so that it resumes
        on the next launch, then cancels any running workers.
        """
        self._app_closing = True
        self._cancel_tagging_workers(wait=False)
        if self._folder_repo and self._scanning_folder_id is not None:
            self._folder_repo.update_status(self._scanning_folder_id, "queued")
        if self._index_worker and self._index_worker.isRunning():
            self._index_worker.cancel()
        if self._thumb_worker and self._thumb_worker.isRunning():
            self._thumb_worker.cancel()
        if self._preview_worker and self._preview_worker.isRunning():
            self._preview_worker.cancel()
        self._scan_queue.clear()
        self._cancel_folder_workflow()

    @Slot()
    def cancelThumbnails(self) -> None:
        if self._thumb_worker and self._thumb_worker.isRunning():
            self._thumb_worker.cancel()

    # ── Preview-cache build ───────────────────────────────────────────────

    @Slot(int)
    def buildPreviewsForFolder(self, folder_id: int) -> None:
        """Render the preview-cache for every image in *folder_id*.

        No-op while another preview build is already running — the user must
        cancel it first.  Runs independently of the thumbnail worker; both
        may be active at once.
        """
        if self._repo is None or self._is_building_previews:
            return
        cache_dir = self._search_model.cache_dir
        target = self._settings.previewMaxSize if self._settings else 2048
        workers = self._settings.workerCount if self._settings else _DEFAULT_WORKERS
        self._preview_worker = PreviewBuildWorker(
            self._db_path,
            cache_dir,
            folder_id,
            target,
            workers=workers,
            key=self._key,
        )
        self._preview_worker.progress.connect(self._on_preview_progress)
        self._preview_worker.finished.connect(self._on_preview_done)
        self._preview_worker.failed.connect(self._on_preview_failed)
        self._preview_worker.canceled.connect(self._on_preview_canceled)
        self._preview_worker.oversized.connect(self._on_preview_oversized)
        self._is_building_previews = True
        self._start_memory_logging()
        self._preview_build_folder_id = folder_id
        folder = self._folder_repo.get_by_id(folder_id) if self._folder_repo else None
        self._preview_build_folder_name = folder.display_name if folder is not None else ""
        self._preview_current = 0
        self._preview_total = 0
        self._preview_current_file = ""
        self._preview_oversized_skipped = 0
        self.isBuildingPreviewsChanged.emit()
        self.previewBuildFolderIdChanged.emit()
        self.previewCurrentChanged.emit()
        self.previewTotalChanged.emit()
        self.previewCurrentFileChanged.emit()
        self._set_folder_operation_status(
            self._preview_build_folder_name, _("Previews"), _("Starting...")
        )
        self._preview_worker.start(QThread.Priority.LowPriority)

    @Slot()
    def cancelPreviewBuild(self) -> None:
        if self._preview_worker and self._preview_worker.isRunning():
            self._preview_worker.cancel()

    # ── AI-scan ───────────────────────────────────────────────────────────────

    @Slot(int)
    def aiScanFolder(self, folder_id: int) -> None:
        """Build CLIP vectors for images in *folder_id* that are not indexed yet.

        No-op while another AI scan is already running — the user must cancel
        it first.  Progress is reported via the aiScanCurrent / aiScanTotal /
        aiScanCurrentFile properties.
        """
        self._start_ai_scan(folder_id, force_rebuild=False)

    @Slot(int)
    def aiFullRescanFolder(self, folder_id: int) -> None:
        """Rebuild the CLIP vector index for every image in *folder_id*."""
        self._start_ai_scan(folder_id, force_rebuild=True)

    def _start_ai_scan(self, folder_id: int, *, force_rebuild: bool) -> None:
        if self._folder_repo is None or self._is_ai_scanning:
            return
        folder = self._folder_repo.get_by_id(folder_id)
        if folder is None:
            return
        self._ai_scan_worker = AiScanWorker(
            self._db_path,
            folder_id,
            folder.path,
            key=self._key,
            force_rebuild=force_rebuild,
        )
        self._ai_scan_worker.progress.connect(self._on_ai_scan_progress)
        self._ai_scan_worker.finished.connect(self._on_ai_scan_finished)
        self._ai_scan_worker.failed.connect(self._on_ai_scan_failed)
        self._ai_scan_worker.canceled.connect(self._on_ai_scan_canceled)
        self._is_ai_scanning = True
        self._start_memory_logging()
        self._ai_scan_folder_id = folder_id
        self._ai_scan_folder_name = folder.display_name
        self._ai_scan_is_full_rescan = force_rebuild
        self._ai_scan_current = 0
        self._ai_scan_total = 0
        self._ai_scan_current_file = ""
        self.isAiScanningChanged.emit()
        self.aiScanFolderIdChanged.emit()
        self.aiScanFolderNameChanged.emit()
        self.aiScanIsFullRescanChanged.emit()
        self.aiScanCurrentChanged.emit()
        self.aiScanTotalChanged.emit()
        self.aiScanCurrentFileChanged.emit()
        self._set_folder_operation_status(
            self._ai_scan_folder_name,
            _("AI Full Scan") if force_rebuild else _("AI-Scan"),
            _("Starting..."),
        )
        self._ai_scan_worker.start(QThread.Priority.LowPriority)

    @Slot()
    def cancelAiScan(self) -> None:
        if self._ai_scan_worker and self._ai_scan_worker.isRunning():
            self._ai_scan_worker.cancel()

    @Slot(bool)
    def setAiSearchMode(self, enabled: bool) -> None:
        if enabled and self._is_hybrid_search_mode:
            self.setHybridSearchMode(False)
        if self._is_ai_search_mode == enabled:
            return
        if not enabled:
            self.removeImageSearch()
        self._is_ai_search_mode = enabled
        self.isAiSearchModeChanged.emit()

    @Slot(bool)
    def setHybridSearchMode(self, enabled: bool) -> None:
        if self._is_hybrid_search_mode == enabled:
            return
        if enabled and self._is_ai_search_mode:
            self.setAiSearchMode(False)
        self._is_hybrid_search_mode = enabled
        self._search_coordinator.clear()
        self._search_coordinator.begin_secondary_search()
        if self._hybrid_search_worker is not None:
            self._hybrid_search_worker.requestInterruption()
            self._hybrid_search_worker = None
        if isinstance(self._load_more_worker, HybridPageWorker):
            self._load_more_worker.requestInterruption()
            self._load_more_worker = None
            self._loading = False
        self._hybrid_results = None
        self._hybrid_invalidation_timer.stop()
        self._set_search_busy_ui(False)
        self.isHybridSearchModeChanged.emit()
        self.totalResultsChanged.emit()

    @Slot(str, str)
    def hybridSearch(self, query: str, precision: str = "normal") -> None:
        if self._repo is None or self._db_path is None:
            return
        self._query_text = query.strip()
        self._last_ai_precision = precision
        self.hybridSearchStateChanged.emit()
        self._current_result_row = 0
        self._ai_select_first = True
        self._start_hybrid_search_worker(self._query_text, precision)

    def _hybrid_generation_is_current(self) -> bool:
        return (
            self._repo is not None
            and int(self._repo.conn.execute("PRAGMA data_version").fetchone()[0])
            == self._hybrid_data_version
            and self._repo.conn.total_changes == self._hybrid_local_changes
            and self._ai_search_session.disk_generation() == self._hybrid_index_generation
        )

    def _check_hybrid_generation(self) -> None:
        if (
            self._is_hybrid_search_mode and self._hybrid_results is not None
            and not self._hybrid_generation_is_current()
        ):
            self._start_hybrid_search_worker(self._query_text, self._last_ai_precision)

    def _start_hybrid_search_worker(
        self, query: str, precision: str, *, cached_results: HybridSearchResults | None = None
    ) -> None:
        if self._repo is None or self._db_path is None or not self._is_hybrid_search_mode:
            return
        if self._hybrid_search_worker is not None:
            self._hybrid_search_worker.requestInterruption()
        if isinstance(self._load_more_worker, HybridPageWorker):
            self._load_more_worker.requestInterruption()
            self._load_more_worker = None
            self._loading = False
        self._clear_status_for_primary_action()
        self._search_coordinator.clear()
        serial = self._search_coordinator.begin_secondary_search()
        data_version = int(
            self._repo.conn.execute("PRAGMA data_version").fetchone()[0]
        )
        local_changes = self._repo.conn.total_changes
        index_generation = self._ai_search_session.disk_generation()
        if (
            data_version != self._hybrid_data_version
            or local_changes != self._hybrid_local_changes
            or index_generation != self._hybrid_index_generation
        ):
            cached_results = None
        self._hybrid_results = None
        self._hybrid_data_version = data_version
        self._hybrid_local_changes = local_changes
        self._hybrid_index_generation = index_generation
        worker = HybridSearchWorker(
            self._db_path, self._key, query, serial,
            page_size=_PAGE_SIZE,
            precision=precision,
            sort_by=self._hybrid_sort_by,
            path_filter=self._current_path_filter(),
            ext_filter=self._ext_filter,
            restrict_to_enabled_folders=self._folder_repo is not None,
            marked_only=self._checked_only_filter_active,
            date_from=self._date_from,
            date_to=self._date_to,
            image_set_id=self._search_image_set_id,
            session=self._ai_search_session,
            cached_results=cached_results,
        )
        worker.results_ready.connect(self._on_hybrid_search_ready)
        worker.failed.connect(self._on_hybrid_search_failed)
        worker.canceled.connect(self._on_hybrid_search_canceled)
        worker.finished.connect(self._on_search_worker_done)
        self._hybrid_search_worker = worker
        self._finishing_search_workers.add(worker)
        self._set_search_busy_ui(True)
        worker.start()

    @Slot(list, int, int)
    def _on_hybrid_search_ready(self, rows: list, total: int, serial: int) -> None:
        worker = self.sender()
        if (
            not isinstance(worker, HybridSearchWorker)
            or worker is not self._hybrid_search_worker
            or not self._search_coordinator.is_current(serial)
            or not self._is_hybrid_search_mode
            or self._app_closing
        ):
            return
        if not self._hybrid_generation_is_current():
            self._start_hybrid_search_worker(self._query_text, self._last_ai_precision)
            return
        self._hybrid_search_worker = None
        self._hybrid_results = worker.results
        self._hybrid_invalidation_timer.start()
        self._year_counts = json.dumps([
            {"year": year, "count": count} for year, count in worker.year_counts
        ])
        self.yearCountsChanged.emit()
        self._on_search_finished(rows, total, worker.format_counts, serial)

    @Slot(str, int)
    def _on_hybrid_search_failed(self, error: str, serial: int) -> None:
        if (
            self.sender() is not self._hybrid_search_worker
            or not self._search_coordinator.is_current(serial)
            or not self._is_hybrid_search_mode
            or self._app_closing
        ):
            return
        if not self._hybrid_generation_is_current():
            self._start_hybrid_search_worker(self._query_text, self._last_ai_precision)
            return
        self._hybrid_search_worker = None
        self._hybrid_results = None
        self._search_model.set_rows([])
        self._total_results = 0
        self._loaded_results = 0
        self._loading = False
        self._set_search_error(error)
        self._clear_details()
        self._set_search_busy_ui(False)
        self.totalResultsChanged.emit()
        self.loadedResultsChanged.emit()
        _log.error("Hybrid search failed: %s", error)

    @Slot(int)
    def _on_hybrid_search_canceled(self, serial: int) -> None:
        if (
            self.sender() is self._hybrid_search_worker
            and self._search_coordinator.is_current(serial)
        ):
            self._hybrid_search_worker = None
            self._set_search_busy_ui(False)

    @Slot(str, str)
    def aiSearch(self, query: str, precision: str = "normal") -> None:
        """Kick off a CLIP vector search with *query* text."""
        query = query.strip()
        if self._db_path is None:
            return
        if self._is_ai_search_mode and self._rerun_image_search(precision):
            return
        self._last_ai_query = query
        self._last_ai_precision = precision
        self._has_ai_search_run = True
        self._ai_select_first = True
        if self._ai_search_is_unfiltered_empty():
            self._run_empty_ai_fallback_search()
            return
        self._start_ai_search_worker(query, precision)

    @Property(bool, notify=imageSearchStateChanged)
    def imageSearchPending(self) -> bool:
        return self._ai_search_worker is not None and self._ai_search_worker.image_query is not None

    @Property(str, notify=imageSearchStateChanged)
    def imageSearchLabel(self) -> str:
        # A pending reference is shown right away so the user sees what is being searched.
        worker = self._ai_search_worker
        query = worker.image_query if worker is not None and worker.image_query is not None else None
        if query is None:
            query = self._image_search_query
        if query is None:
            return ""
        return query.path.name if isinstance(query, ImageSearchFile) else _("Pasted image")

    @Property(str, notify=imageSearchStateChanged)
    def imageSearchThumbnail(self) -> str:
        worker = self._ai_search_worker
        if worker is not None and worker.image_query is not None:
            return worker.pending_thumbnail
        return self._image_search_encoded.thumbnail if self._image_search_encoded is not None else ""

    @Property(str, notify=imageSearchStateChanged)
    def imageSearchMessage(self) -> str:
        return self._image_search_message

    @Property(str, notify=imageSearchStateChanged)
    def imageSearchAction(self) -> str:
        return self._image_search_action

    @Slot(result=str)
    def imageSearchFileFilter(self) -> str:
        extensions = Image.registered_extensions()
        globs = sorted(f"*{ext}" for ext, fmt in extensions.items() if fmt in Image.OPEN)
        return _("Images ({formats})").format(formats=" ".join(globs))

    def _preview_image_search_query(self, image_id: int = 0) -> ImageSearchFile | None:
        if image_id and self._repo is not None:
            path = self._repo.get_indexed_image_path(image_id)
        else:
            row = self._current_result_row
            path = self._search_model.get_path(row)
            image_id = self._search_model.get_image_id(row) or 0
        if not path or not image_id or self._is_locked:
            return None
        file = Path(path)
        if not needs_rendered_decode(file) and file.suffix.lower() not in Image.registered_extensions():
            return None
        return ImageSearchFile(file, image_id)

    @Property(bool, notify=currentResultRowChanged)
    def canSearchByPreview(self) -> bool:
        return self._preview_image_search_query() is not None

    @Slot(result=int)
    def previewImageSearchId(self) -> int:
        query = self._preview_image_search_query()
        return (query.image_id or 0) if query is not None else 0

    @Slot("QVariantList", result=bool)
    def searchByImageUrls(self, urls: list[QUrl]) -> bool:
        if not self._is_ai_search_mode or not self._ai_enabled:
            return False
        if len(urls) == 1 and urls[0].isLocalFile() and not urls[0].host() and urls[0].toLocalFile():
            self._start_ai_search_worker(ImageSearchFile(Path(urls[0].toLocalFile())), self._image_search_precision)
            return True
        self._report_invalid_image_search()
        return False

    @Slot(result=bool)
    def canPasteSearchImage(self) -> bool:
        """Return whether the clipboard holds something Paste would use as an image reference."""
        if not self._is_ai_search_mode or not self._ai_enabled:
            return False
        mime = QGuiApplication.clipboard().mimeData()
        return mime is not None and (mime.hasImage() or mime.hasUrls())

    @Slot(result=bool)
    def pasteSearchImage(self) -> bool:
        if not self._is_ai_search_mode or not self._ai_enabled:
            return False
        clipboard = QGuiApplication.clipboard()
        mime = clipboard.mimeData()
        if mime is None:
            return False
        if mime.hasImage():
            image = clipboard.image()
            if image.isNull() or image.width() * image.height() > (Image.MAX_IMAGE_PIXELS or 89_478_485):
                self._report_invalid_image_search()
                return True
            rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
            query = ImageSearchPixels((rgba.width(), rgba.height()), bytes(rgba.constBits()))
            self._start_ai_search_worker(
                query, self._image_search_precision, thumbnail=_qimage_thumbnail(image),
            )
            return True
        if mime.hasUrls():
            self.searchByImageUrls(mime.urls())
            return True
        return False

    @Slot(str, result=bool)
    @Slot(str, int, result=bool)
    def searchByPreview(self, precision: str, image_id: int = 0) -> bool:
        if not self._ai_enabled:
            return False
        query = self._preview_image_search_query(image_id)
        if query is None:
            return False
        self.setAiSearchMode(True)
        self._start_ai_search_worker(query, precision)
        return True

    @Slot(str)
    def setImageSearchPrecision(self, precision: str) -> None:
        self._image_search_precision = precision
        self._rerun_image_search(precision)

    @Property(bool, notify=imageSearchStateChanged)
    def imageSearchPartialMatches(self) -> bool:
        return self._image_search_partial

    @Slot(bool)
    def setImageSearchPartialMatches(self, enabled: bool) -> None:
        if enabled == self._image_search_partial:
            return
        self._image_search_partial = enabled
        self.imageSearchStateChanged.emit()
        self._rerun_image_search()

    def _report_invalid_image_search(self) -> None:
        self.cancelImageSearch()
        self._image_search_message = _("Choose one readable image file.")
        self._image_search_action = ""
        self.imageSearchStateChanged.emit()

    @Slot()
    def cancelImageSearch(self) -> None:
        if not self.imageSearchPending:
            return
        assert self._ai_search_worker is not None
        self._ai_search_worker.requestInterruption()
        self._ai_search_worker = None
        self._search_coordinator.begin_secondary_search()
        self.imageSearchStateChanged.emit()

    @Slot()
    def removeImageSearch(self) -> None:
        self.cancelImageSearch()
        if self._image_search_query is not None:
            self._image_search_query = None
            self._image_search_encoded = None
            self._image_search_timer.stop()
            self._search_coordinator.begin_secondary_search()
            self._clear_image_search_results()
        self._image_search_message = ""
        self._image_search_action = ""
        self.imageSearchStateChanged.emit()

    def _clear_image_search_results(self) -> None:
        self._ai_result_cache = []
        self._ai_facet_paths = []
        self._total_results = self._loaded_results = self._loaded_offset = 0
        self._loading = True
        self._search_model.set_rows([])
        self._recompute_checked_in_results()
        self._year_counts = "[]"
        self._clear_details()
        self.yearCountsChanged.emit()
        self.checkedCountChanged.emit()
        self.totalResultsChanged.emit()
        self.loadedResultsChanged.emit()
        self._loading = False
        self._consume_pending_load_more_request()

    def _current_image_search_generation(self) -> tuple[tuple[int, int] | None, tuple[str, int]] | None:
        if self._repo is None:
            return None
        try:
            return self._ai_search_session.disk_generation(), AiIndexRevision.state_for_connection(self._repo.conn)
        except AiVectorIndexError:
            return None

    def _check_image_search_generation(self) -> None:
        if self._image_search_query is None or self.imageSearchPending:
            return
        generation = self._current_image_search_generation()
        if generation != self._image_search_generation:
            self._image_search_generation = generation
            # Keep the committed results visible until the refresh succeeds.
            self._rerun_image_search()

    def _rerun_image_search(self, precision: str | None = None) -> bool:
        pending = self._ai_search_worker
        query = pending.image_query if pending is not None else None
        if query is None:
            query = self._image_search_query
        if query is None:
            return False
        self._start_ai_search_worker(query, precision or self._image_search_precision)
        return True

    @Slot(str)
    def _on_image_search_failed(self, error: str) -> None:
        worker = self.sender()
        if (
            not isinstance(worker, AiSearchWorker) or worker is not self._ai_search_worker
            or not self._search_coordinator.is_current(worker._serial) or self._app_closing
        ):
            return
        self._ai_search_worker = None
        self._image_search_message = error
        self._image_search_action = worker.image_error_action
        self.imageSearchStateChanged.emit()

    def _start_ai_search_worker(
        self, query: str | ImageSearchQuery, precision: str, *, thumbnail: str = "",
    ) -> None:
        """Internal helper: create and start an AiSearchWorker."""
        if self._db_path is None or self._is_locked or self._app_closing:
            return
        image_search = not isinstance(query, str)
        if self._ai_search_worker is not None:
            self._ai_search_worker.requestInterruption()
        if image_search:
            self._image_search_precision = precision
            self._pending_image_search_generation = self._current_image_search_generation()
            self._image_search_message = ""
            self._image_search_action = ""
            self._search_coordinator.clear()
        self._clear_status_for_primary_action()
        serial = self._search_coordinator.begin_secondary_search()
        worker = AiSearchWorker(
            self._db_path,
            self._key,
            query,
            serial,
            session=self._ai_search_session,
            precision=precision,
            path_filter=self._current_path_filter(),
            ext_filter=self._ext_filter,
            date_from=self._date_from,
            date_to=self._date_to,
            image_set_id=self._search_image_set_id,
            marked_only=image_search and self._checked_only_filter_active,
            partial_matches=image_search and self._image_search_partial,
            encoded_image=self._image_search_encoded if query is self._image_search_query else None,
        )
        if image_search:
            committed = self._image_search_encoded if query is self._image_search_query else None
            worker.pending_thumbnail = thumbnail or (committed.thumbnail if committed is not None else "")
        worker.results_ready.connect(self._on_search_finished)
        worker.failed.connect(self._on_image_search_failed if image_search else self._on_search_failed)
        worker.finished.connect(self._on_search_worker_done)
        self._ai_search_worker = worker
        self._finishing_search_workers.add(worker)
        self._search_shows_busy_ui = not image_search
        self._set_search_busy_ui(not image_search)
        worker.start()
        if image_search:
            self.imageSearchStateChanged.emit()

    def _on_ai_scan_progress(self, done: int, total: int, path: str) -> None:
        self._ai_scan_current = done
        self._ai_scan_total = total
        self._ai_scan_current_file = path
        self.aiScanCurrentChanged.emit()
        self.aiScanTotalChanged.emit()
        self.aiScanCurrentFileChanged.emit()
        self._set_folder_operation_status(
            self._ai_scan_folder_name,
            _("AI Full Scan") if self._ai_scan_is_full_rescan else _("AI-Scan"),
            _("{done} / {total}").format(done=done, total=total),
        )

    def _clear_ai_scan_state(self) -> None:
        self._is_ai_scanning = False
        self._ai_scan_folder_id = 0
        self._ai_scan_folder_name = ""
        self._ai_scan_is_full_rescan = False
        self._ai_scan_current = 0
        self._ai_scan_total = 0
        self._ai_scan_current_file = ""
        self.isAiScanningChanged.emit()
        self.aiScanFolderIdChanged.emit()
        self.aiScanFolderNameChanged.emit()
        self.aiScanIsFullRescanChanged.emit()
        self.aiScanCurrentChanged.emit()
        self.aiScanTotalChanged.emit()
        self.aiScanCurrentFileChanged.emit()

    def _on_ai_scan_finished(self, indexed: int, errors: int) -> None:
        completed_folder_id = self._ai_scan_folder_id
        completed_folder_name = self._ai_scan_folder_name
        was_full_rescan = self._ai_scan_is_full_rescan
        self._clear_ai_scan_state()
        if self._is_hybrid_search_mode:
            self._run_search()
        msg = _("{n} images vectorised").format(n=indexed)
        if errors:
            msg += "; " + _("{n} files could not be processed").format(n=errors)
        self._set_folder_operation_status(
            completed_folder_name,
            _("AI Full Scan") if was_full_rescan else _("AI-Scan"),
            msg,
        )
        if (
            self._active_folder_workflow is not None
            and self._active_folder_workflow[0] == completed_folder_id
            and self._folder_workflow_step == "ai"
        ):
            self._finish_folder_workflow()
        else:
            self._resume_queued_folder_workflows()

    def _on_ai_scan_failed(self, error: str) -> None:
        failed_folder_id = self._ai_scan_folder_id
        failed_folder_name = self._ai_scan_folder_name
        was_full_rescan = self._ai_scan_is_full_rescan
        self._clear_ai_scan_state()
        self._set_folder_operation_status(
            failed_folder_name,
            _("AI Full Scan") if was_full_rescan else _("AI-Scan"),
            _("Failed: {error}").format(error=error),
            error=True,
        )
        if (
            self._active_folder_workflow is not None
            and self._active_folder_workflow[0] == failed_folder_id
            and self._folder_workflow_step == "ai"
        ):
            self._finish_folder_workflow()
        else:
            self._resume_queued_folder_workflows()

    def _on_ai_scan_canceled(self, indexed: int) -> None:
        canceled_folder_name = self._ai_scan_folder_name
        was_full_rescan = self._ai_scan_is_full_rescan
        workflow_canceled = (
            self._active_folder_workflow is not None
            and self._active_folder_workflow[0] == self._ai_scan_folder_id
            and self._folder_workflow_step == "ai"
        )
        self._clear_ai_scan_state()
        self._set_folder_operation_status(
            canceled_folder_name,
            _("AI Full Scan") if was_full_rescan else _("AI-Scan"),
            _("Canceled after {n} images").format(n=indexed),
        )
        if workflow_canceled:
            self._cancel_folder_workflow()
        else:
            self._resume_queued_folder_workflows()

    def _on_preview_progress(self, done: int, total: int, path: str) -> None:
        self._preview_current = done
        self._preview_total = total
        self._preview_current_file = path
        self.previewCurrentChanged.emit()
        self.previewTotalChanged.emit()
        self.previewCurrentFileChanged.emit()
        self._set_folder_operation_status(
            self._preview_build_folder_name,
            _("Previews"),
            _("{done} / {total}").format(done=done, total=total),
        )

    def _clear_preview_build_state(self) -> None:
        self._is_building_previews = False
        self._preview_build_folder_id = 0
        self._preview_build_folder_name = ""
        self.isBuildingPreviewsChanged.emit()
        self.previewBuildFolderIdChanged.emit()

    def _on_preview_oversized(self, count: int) -> None:
        self._preview_oversized_skipped = count

    def _join_preview_worker(self) -> None:
        worker = self._preview_worker
        if worker is None:
            return
        worker.wait()
        if self._preview_worker is worker:
            self._preview_worker = None

    def _on_preview_done(self, built: int, total: int) -> None:
        self._join_preview_worker()
        folder_id = self._preview_build_folder_id
        folder_name = self._preview_build_folder_name
        oversized = self._preview_oversized_skipped
        self._clear_preview_build_state()
        if folder_id > 0:
            self._refresh_preview_count(folder_id)
        msg = _("{built} / {total} built").format(
            built=built, total=total
        )
        if oversized:
            msg += " " + _("{n} image(s) skipped — too large to decode safely.").format(
                n=oversized
            )
        self._set_folder_operation_status(folder_name, _("Previews"), msg)
        if (
            self._active_folder_workflow is not None
            and self._active_folder_workflow[0] == folder_id
            and self._folder_workflow_step == "previews"
        ):
            self._advance_folder_workflow()
        else:
            self._resume_queued_folder_workflows()

    def _on_preview_failed(self, error: str) -> None:
        self._join_preview_worker()
        folder_id = self._preview_build_folder_id
        folder_name = self._preview_build_folder_name
        self._clear_preview_build_state()
        if folder_id > 0:
            self._refresh_preview_count(folder_id)
        self._set_folder_operation_status(
            folder_name,
            _("Previews"),
            _("Failed: {error}").format(error=error),
            error=True,
        )
        if (
            self._active_folder_workflow is not None
            and self._active_folder_workflow[0] == folder_id
            and self._folder_workflow_step == "previews"
        ):
            self._finish_folder_workflow()
        else:
            self._resume_queued_folder_workflows()

    def _on_preview_canceled(self, built: int, total: int) -> None:
        self._join_preview_worker()
        folder_id = self._preview_build_folder_id
        folder_name = self._preview_build_folder_name
        workflow_canceled = (
            self._active_folder_workflow is not None
            and self._active_folder_workflow[0] == folder_id
            and self._folder_workflow_step == "previews"
        )
        self._clear_preview_build_state()
        if folder_id > 0:
            self._refresh_preview_count(folder_id)
        self._set_folder_operation_status(
            folder_name,
            _("Previews"),
            _("Canceled after {built} / {total}").format(
                built=built, total=total
            )
        )
        if workflow_canceled:
            self._cancel_folder_workflow()
        else:
            self._resume_queued_folder_workflows()

    @Slot(int)
    def clearPreviewsForFolder(self, folder_id: int) -> None:
        """Delete every cached preview belonging to *folder_id*."""
        self._clear_previews_for_folder(folder_id)

    def _clear_previews_for_folder(self, folder_id: int) -> bool:
        if self._repo is None or folder_id <= 0:
            return False
        folder = self._folder_repo.get_by_id(folder_id) if self._folder_repo else None
        folder_name = folder.display_name if folder is not None else str(folder_id)
        if self._is_building_previews and self._preview_build_folder_id == folder_id:
            # Don't race the worker — make the user cancel first.
            self._set_folder_operation_status(
                folder_name,
                _("Clear Previews"),
                _("Cancel the running preview build first"),
            )
            return False
        cache_dir = self._search_model.cache_dir
        encrypted = bool(self._key)
        try:
            stamps = self._repo.get_folder_stamps(folder_id)
        except Exception as exc:  # noqa: BLE001
            self._set_folder_operation_status(
                folder_name,
                _("Clear Previews"),
                _("Failed: {error}").format(error=str(exc)),
                error=True,
            )
            return False
        try:
            removed = clear_cached_previews_for(cache_dir, stamps, encrypted=encrypted)
        except Exception as exc:  # noqa: BLE001
            self._set_folder_operation_status(
                folder_name,
                _("Clear Previews"),
                _("Failed: {error}").format(error=str(exc)),
                error=True,
            )
            return False
        self._refresh_preview_count(folder_id)
        self._set_folder_operation_status(
            folder_name,
            _("Clear Previews"),
            _("{n} cached previews removed").format(n=removed),
        )
        return True

    # ── Preview source toggle ─────────────────────────────────────────────

    def _load_preview_for_clipboard(self, path: str) -> "Image.Image":
        """Return a Pillow image for *path* matching what is currently on screen.

        - "Show Original" mode (``_use_raw_preview`` is True): decode the
          source file directly so the user copies the full-resolution original.
        - Preview mode (default): read from the local preview cache when
          available, so clipboard copy works even when the source volume is
          disconnected.
        """
        from PIL import Image  # noqa: PLC0415

        if self._use_raw_preview:
            # User is viewing the full-resolution source — copy that.
            return render_preview(path, MAX_PREVIEW_PX)

        stamp = self._pending_preview_stamp
        if self._preview_provider is not None and self._preview_provider._cache_dir is not None:
            cached = self._preview_provider._try_load_cached(path, stamp)
            if cached is not None:
                return cached
        return render_preview(path, MAX_PREVIEW_PX)

    @Slot()
    def recreateThumbnail(self) -> None:
        """Delete the cached thumbnail for the selected image and rebuild it."""
        path = self._pending_preview_path
        stamp = self._pending_preview_stamp
        if not path:
            return
        cache_dir = self._search_model.cache_dir
        if stamp is not None:
            cache_name = thumb_cache_name_from_stamp(path, stamp[0], stamp[1])
        else:
            from ...utils.thumb_cache import thumb_cache_path as _tcp
            cache_name = _tcp(path, cache_dir).name
        base = cache_dir / cache_name          # always .png stem
        encrypted = bool(self._key)
        for suffix in (".enc" if encrypted else ".png", ".skip"):
            try:
                base.with_suffix(suffix).unlink(missing_ok=True)
            except OSError:
                pass
        # Clear the displayed thumb immediately so the UI shows a blank placeholder.
        self._selected_thumb_source = ""
        self.selectedThumbSourceChanged.emit()
        # Bust the left-grid thumbnail URI so QML's pixmap cache refetches the
        # rebuilt PNG once the worker finishes (the filename is identical so
        # without a busted URL QML would keep serving the stale cached image).
        if self._current_result_row >= 0:
            self._search_model.bust_thumbnail(self._current_result_row)
        # Rebuild: ensure the thumb worker runs a fresh scan that includes this
        # file.  If a worker is already running it has already captured its
        # `paths` list (before we deleted the skip), so cancel it and let the
        # `_pending_thumb_restart` flag trigger a new run once it exits.
        if self._is_building_thumbs and self._thumb_worker is not None:
            self._pending_thumb_restart = True
            self._thumb_worker.cancel()
        elif not self._is_building_thumbs:
            self._start_auto_thumbs()

    @Slot()
    def recreatePreview(self) -> None:
        """Delete the cached preview for the selected image and re-render it."""
        path = self._pending_preview_path
        stamp = self._pending_preview_stamp
        if not path:
            return
        cache_dir = self._search_model.cache_dir
        if stamp is not None:
            cache_name = preview_cache_name_from_stamp(path, stamp[0], stamp[1])
        else:
            from ...utils.preview_cache import preview_cache_path as _pcp
            cache_name = _pcp(path, cache_dir).name
        encrypted = bool(self._key)
        cached_file = preview_dir(cache_dir) / cache_name  # always ends in .jpg
        # Worker saves as <sha1>.jpg (plain) or <sha1>.jpg.enc (encrypted).
        # Use with_suffix on the full compound extension to get the right filename.
        enc_file = cached_file.with_name(cache_name + ".enc")  # <sha1>.jpg.enc
        for f in (enc_file if encrypted else cached_file, cached_file):
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
        # Bust the URL cache so QML Image reloads from the provider.
        self._preview_bust += 1
        # Update hasPreview flag then force the provider to re-render.
        has_preview = self._compute_has_preview(path, stamp)
        if has_preview != self._selected_has_preview:
            self._selected_has_preview = has_preview
            self.selectedHasPreviewChanged.emit()
        self._refresh_selected_image_source()

    @Slot()
    def copyPreviewToClipboard(self) -> None:
        """Copy the currently displayed preview image to the system clipboard.

        Falls back to copying the file path (as plain text) when the image
        cannot be decoded (e.g. source file on a disconnected drive).
        """
        path = self._pending_preview_path
        if not path:
            return
        try:
            pil_img = self._load_preview_for_clipboard(path)
            buf = io.BytesIO()
            pil_img.save(buf, format="PNG")
            png_bytes = buf.getvalue()
            mime = QMimeData()
            # image/png → public.png UTI on macOS and MIME on Linux so that
            # native apps (Messages, Mail, GIMP, etc.) receive a real image.
            mime.setData("image/png", QByteArray(png_bytes))
            # setImageData → CF_DIB on Windows so legacy Win32 apps (Paint,
            # older Office builds) that only read CF_DIB still work.
            rgba = pil_img.convert("RGBA")
            raw = bytes(rgba.tobytes("raw", "RGBA"))
            qimage = QImage(
                raw, rgba.width, rgba.height, QImage.Format.Format_RGBA8888
            ).copy()
            mime.setImageData(qimage)
            QGuiApplication.clipboard().setMimeData(mime)
            self.clipboardCopyDone.emit(_("Image copied to clipboard"))
        except Exception:  # noqa: BLE001
            _log.exception("copyPreviewToClipboard failed for %r, falling back to path", path)
            QGuiApplication.clipboard().setText(path)
            self.clipboardCopyDone.emit(_("Path copied to clipboard"))

    @Slot(str)
    def copyTextToClipboard(self, text: str) -> None:
        """Copy plain *text* to the system clipboard and show a toast."""
        value = (text or "").strip()
        if not value:
            return
        QGuiApplication.clipboard().setText(value)
        self.clipboardCopyDone.emit(_("Copied to clipboard"))

    @Slot(str)
    def doSavePreview(self, file_url: str) -> None:
        """Save the currently displayed preview image to the path chosen in QML."""
        path = self._pending_preview_path
        if not path:
            return
        dest = Path(QUrl(file_url).toLocalFile())
        try:
            pil_img = self._load_preview_for_clipboard(path)
        except OSError:
            _log.exception("doSavePreview failed to load preview for %r", path)
            self.clipboardCopyDone.emit(_("Preview source file not accessible"))
            return
        try:
            if dest.suffix.lower() == ".png":
                pil_img.save(str(dest), format="PNG")
            else:
                pil_img.convert("RGB").save(str(dest), format="JPEG", quality=95)
            self.clipboardCopyDone.emit(_("Preview saved"))
        except Exception:  # noqa: BLE001
            _log.exception("doSavePreview failed for %r → %r", path, dest)

    @Slot(str)
    def doSaveOriginal(self, file_url: str) -> None:
        """Copy the original source file to the path chosen in QML."""
        path = self._pending_preview_path
        if not path:
            return
        if not os.path.exists(path):
            self._warn_unavailable(path)
            self.clipboardCopyDone.emit(_("File not accessible"))
            return
        dest = Path(QUrl(file_url).toLocalFile())
        try:
            shutil.copy2(path, str(dest))
            self.clipboardCopyDone.emit(_("Original saved"))
        except OSError:
            _log.exception("doSaveOriginal failed for %r → %r", path, dest)
            self._warn_unavailable(path)
            self.clipboardCopyDone.emit(_("File not accessible"))
        except Exception:  # noqa: BLE001
            _log.exception("doSaveOriginal failed for %r → %r", path, dest)

    @Slot(bool)
    def setUseRawPreview(self, use_raw: bool) -> None:
        """Switch the big preview between cached preview and full-res raw."""
        if self._use_raw_preview == use_raw:
            return
        self._clear_status_for_primary_action()
        if use_raw:
            path = self._pending_preview_path
            if path and not os.path.exists(path):
                self._warn_unavailable(path)
                return
        self._use_raw_preview = use_raw
        self.useRawPreviewChanged.emit()
        # Re-resolve the source so the QML Image picks up the new scheme.
        self._refresh_selected_image_source()

    def _refresh_selected_image_source(self) -> None:
        path = self._pending_preview_path
        if not path:
            return
        scheme = "raw" if (self._use_raw_preview and os.path.exists(path)) else "preview"
        self._selected_image_source = self._build_preview_uri(path, scheme)
        self.selectedImageSourceChanged.emit()

    def _build_preview_uri(self, path: str, scheme: str) -> str:
        """Build an ``image://<scheme>/<encoded-path>`` URI.

        When a DB-stored stamp is known for the pending preview, append it as
        a query string so the provider can locate the cached preview without
        statting the source file (which may live on a disconnected drive).
        """
        encoded = urllib.parse.quote(path, safe="")
        stamp = self._pending_preview_stamp
        px = self._pending_preview_pixel_count
        bust = f"&t={self._preview_bust}" if self._preview_bust else ""
        if stamp is not None:
            px_param = f"&px={px}" if px else ""
            return f"image://{scheme}/{encoded}?m={stamp[0]}&s={stamp[1]}{px_param}{bust}"
        if bust:
            return f"image://{scheme}/{encoded}?{bust[1:]}"  # strip leading &
        return f"image://{scheme}/{encoded}"

    @Slot()
    def resetDatabase(self) -> None:
        """Wipe all images, indexed-folder records, and the thumbnail cache."""
        if self._repo is None or self._folder_repo is None:
            return
        if self._is_busy or self._recycle_bin.busy or self._duplicates.busy:
            self._set_status(_("Another operation is already running."), error=True)
            return
        self._cancel_tagging_workers(wait=True)
        # The heavy work — clearing the on-disk cache, deleting every index
        # row and vacuuming the database — runs on a MaintenanceWorker so the
        # GUI stays responsive and a progress overlay can be shown.  The
        # provider/model resets happen in _finish_reset_database afterwards.
        self._start_maintenance_op(
            "reset_database",
            _("Resetting database\u2026"),
            cache_dir=self._cache_dir,
        )

    def _finish_reset_database(self) -> None:
        self._duplicates.detach()
        if self._repo is not None and self._folder_repo is not None:
            self._duplicates.attach(self._repo, self._folder_repo, self._key)
        if self._cache_dir is not None:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
        # Re-configure providers so they generate a fresh master key against
        # the newly-empty cache dir.  Without this the providers keep the old
        # in-memory ThumbCrypto (keyed to the deleted .thumb_key) and every
        # subsequent thumbnail request silently fails with InvalidTag.
        if self._thumb_provider is not None and self._cache_dir is not None:
            self._thumb_provider.set_key(self._key, self._cache_dir)
        if self._preview_provider is not None and self._cache_dir is not None:
            self._preview_provider.set_cache(self._cache_dir, self._key)
        self._search_model.set_rows([])
        self._exif_model.set_rows([])
        self._folder_model.set_rows([])
        self._clear_tagging_services()
        self._initialize_tagging_services()
        self._total_results = 0
        self.totalResultsChanged.emit()
        self._clear_details()
        self._folder_tree_dirty = True
        self.folderTreeChanged.emit()
        self._set_status(_("Database reset"))

    # ── Tagging application adapter ──────────────────────────────────────────

    def _initialize_tagging_services(self) -> None:
        self._tagging.initialize(self._repo)

    def _clear_tagging_services(self) -> None:
        self._tagging.clear()

    @Slot(bool)
    def setTaggingEnabled(self, enabled: bool) -> None:
        self._tagging.set_enabled(enabled)

    @Slot(str)
    def searchFreeTags(self, query: str) -> None:
        self._tagging.search_free_tags(query)

    @Slot()
    def refreshSelectedTaggingState(self) -> None:
        if self._action_image_set_id is not None:
            self._refresh_tagging_selection()
        else:
            self._tagging.refresh_selected_state()

    def _refresh_selected_tagging_state(self) -> None:
        self.refreshSelectedTaggingState()

    @Slot(str)
    def addSelectedFreeTag(self, label: str) -> None:
        self._mutate_selected_free_tag(label, remove=False)

    @Slot(str)
    def removeSelectedFreeTag(self, label: str) -> None:
        self._mutate_selected_free_tag(label, remove=True)

    @Slot(str, bool)
    def setSelectedEmbeddedTagExcluded(self, label: str, excluded: bool) -> None:
        self._tagging.set_embedded_tag_excluded(label, excluded)

    @Slot(bool)
    def setExcludeAllSelectedEmbeddedTags(self, excluded: bool) -> None:
        self._tagging.set_all_embedded_tags_excluded(excluded)

    @Slot(str, result=bool)
    def updateSelectedDescriptionDraft(self, description: str) -> bool:
        return self._tagging.update_description_draft(description)

    @Slot()
    def discardSelectedDescriptionDraft(self) -> None:
        self._tagging.discard_description_draft()

    @Slot(str, result=bool)
    def saveSelectedDescription(self, mode: str) -> bool:
        return self._tagging.save_description_draft(mode)

    def _mutate_selected_free_tag(self, label: str, *, remove: bool) -> None:
        self._tagging.mutate_selected_free_tag(label, remove=remove)

    def _refresh_after_tag_mutation(self) -> None:
        self._tagging.refresh_selected_state()
        if self._current_result_row >= 0:
            index = self._search_model.index(self._current_result_row)
            self._search_model.dataChanged.emit(index, index, [])
        if self._is_hybrid_search_mode:
            self._run_search()

    @Slot(int, result=bool)
    def saveHybridSearchToImageSet(self, set_id: int) -> bool:
        if self._repo is None or self._is_locked or not self._is_hybrid_search_mode:
            self._set_image_set_status(_("Run a Hybrid search before saving its view."))
            return False
        state = HybridSearchState(
            query=self._query_text,
            precision=self._last_ai_precision,
            sort_by=self._hybrid_sort_by,
            path_filter=tuple(self._current_path_filter() or ()),
            ext_filter=self._ext_filter,
            date_from=self._date_from,
            date_to=self._date_to,
            marked_only=self._checked_only_filter_active,
            image_set_id=self._search_image_set_id,
        )
        try:
            self._repo.set_image_set_search_state(set_id, state)
        except (ValueError, KeyError, sqlcipher3.Error) as exc:
            self._set_image_set_status(str(exc))
            return False
        self._set_image_set_status(_("Hybrid search view saved."))
        self.imageSetsChanged.emit()
        return True

    @Slot(int, result=bool)
    def restoreHybridSearchFromImageSet(self, set_id: int) -> bool:
        if self._repo is None or self._is_locked:
            self._set_image_set_status(_("Unlock the database to manage sets."))
            return False
        if not self._ai_enabled:
            self._set_image_set_status(_("Enable AI search before restoring this Hybrid view."))
            return False
        try:
            state = self._repo.get_image_set_search_state(set_id)
            if state.image_set_id is not None and state.image_set_id > 0 and not any(
                item["id"] == state.image_set_id for item in self._repo.list_image_sets()
            ):
                raise ValueError("The saved search refers to an image set that no longer exists.")
        except (ValueError, KeyError, sqlcipher3.Error) as exc:
            self._set_image_set_status(str(exc))
            return False
        self.setHybridSearchMode(True)
        self._query_text = state.query
        self._last_ai_precision = state.precision
        self._hybrid_sort_by = state.sort_by
        self._folder_filter = ""
        self._search_folder_filters = set(state.path_filter)
        self._ext_filter = state.ext_filter
        self._date_from = state.date_from
        self._date_to = state.date_to
        self._checked_only_filter_active = state.marked_only
        self._search_image_set_id = state.image_set_id
        self._current_result_row = 0
        self.hybridSearchStateChanged.emit()
        self.hybridSortByChanged.emit()
        self.folderFilterChanged.emit()
        self.searchFolderFiltersChanged.emit()
        self.extFilterChanged.emit()
        self.dateFilterChanged.emit()
        self.checkedOnlyFilterChanged.emit()
        self.searchImageSetFilterChanged.emit()
        self._set_image_set_status(_("Hybrid search view restored."))
        self._run_search()
        return True

    @Slot(str, result=int)
    def createImageSet(self, name: str) -> int:
        if self._repo is None or self._is_locked:
            self._set_image_set_status(_("Unlock the database to manage sets."))
            return 0
        try:
            set_id = self._repo.create_image_set(name)
        except Exception as exc:  # noqa: BLE001
            self._set_image_set_status(str(exc))
            return 0
        self._set_image_set_status(_("Set created."))
        self.imageSetsChanged.emit()
        self.imageSetMembersChanged.emit()
        return set_id

    @Slot(int, str, result=bool)
    def renameImageSet(self, set_id: int, name: str) -> bool:
        if self._repo is None or self._is_locked:
            self._set_image_set_status(_("Unlock the database to manage sets."))
            return False
        try:
            self._repo.rename_image_set(set_id, name)
        except Exception as exc:  # noqa: BLE001
            self._set_image_set_status(str(exc))
            return False
        self._set_image_set_status(_("Set renamed."))
        self.imageSetsChanged.emit()
        return True

    @Slot(int, result=bool)
    def deleteImageSet(self, set_id: int) -> bool:
        if self._repo is None or self._is_locked:
            self._set_image_set_status(_("Unlock the database to manage sets."))
            return False
        try:
            deleted = self._repo.delete_image_set(set_id)
        except Exception as exc:  # noqa: BLE001
            self._set_image_set_status(str(exc))
            return False
        if deleted:
            self._set_image_set_status(_("Set deleted."))
            self.imageSetsChanged.emit()
            self.imageSetMembersChanged.emit()
            snapshot = self._search_state_snapshot
            if snapshot is not None and snapshot["search_image_set_id"] == set_id:
                snapshot["search_image_set_id"] = None
            if self._search_image_set_id == set_id:
                self._search_image_set_id = None
                self.searchImageSetFilterChanged.emit()
                if not self._rerun_ai_search_for_filter_change():
                    self._run_search()
        return deleted

    @Slot(int, str, bool, result=bool)
    def changeImageSetMembers(
        self,
        set_id: int,
        target_scope: str,
        add: bool,
    ) -> bool:
        if self._repo is None or self._is_locked:
            self._set_image_set_status(_("Unlock the database to manage sets."))
            return False
        if self._image_set_worker is not None:
            self._set_image_set_status(_("A set operation is already running."))
            return False
        snapshot = self._search_state_snapshot if target_scope == "results" else None
        image_paths = None
        if target_scope == "results":
            if snapshot is not None:
                hybrid_results = snapshot.get("hybrid_results")
                if hybrid_results is not None:
                    image_paths = [match.path for match in hybrid_results.matches]
                elif snapshot["ai_rows"] is not None:
                    image_paths = [result.path for result in snapshot["ai_rows"]]
            elif self._results_use_ai_pipeline() or self._is_hybrid_search_mode:
                image_paths = self._reference_result_paths()
        self._image_set_worker = ImageSetMembershipWorker(
            self._db_path,
            self._key,
            set_id,
            target_scope,
            add,
            selected_path=self._search_model.get_path(self._current_result_row),
            image_paths=image_paths,
            query=snapshot["query_text"] if snapshot is not None else self._query_text,
            ext_filter=snapshot["ext_filter"] if snapshot is not None else self._ext_filter,
            path_filter=(
                sorted(snapshot["search_folder_filters"]) or None
                if snapshot is not None
                else self._current_path_filter()
            ),
            restrict_to_enabled_folders=self._folder_repo is not None,
            marked_only=(
                snapshot["checked_only_filter"]
                if snapshot is not None
                else self._checked_only_filter_active
            ),
            date_from=snapshot["date_from"] if snapshot is not None else self._date_from,
            date_to=snapshot["date_to"] if snapshot is not None else self._date_to,
            browse_folder=self._folder_filter,
            image_set_id=(
                snapshot["search_image_set_id"]
                if snapshot is not None
                else self._search_image_set_id
            ),
        )
        self._image_set_worker.progress.connect(self._on_image_set_worker_progress)
        self._image_set_worker.result_ready.connect(self._on_image_set_worker_result)
        self._image_set_worker.failed.connect(self._on_image_set_worker_failed)
        self._image_set_worker.canceled.connect(self._on_image_set_worker_canceled)
        self._image_set_worker.empty_replace_confirmation_required.connect(
            self._on_image_set_empty_replace_confirmation_required
        )
        self._image_set_worker.finished.connect(
            self._on_image_set_worker_thread_finished
        )
        self._image_set_progress = 0
        self._image_set_progress_total = 0
        action = _("Adding") if add else _("Removing")
        self._set_image_set_status(_("{} images from set…").format(action))
        self.imageSetOperationChanged.emit()
        self.imageSetOperationProgressChanged.emit()
        self._image_set_worker.start()
        return True

    @Slot()
    def cancelImageSetOperation(self) -> None:
        if self._image_set_worker is not None:
            self._image_set_worker.cancel()
            self._set_image_set_status(_("Cancellation requested…"))

    @Slot(int, int)
    def _on_image_set_worker_progress(self, done: int, total: int) -> None:
        self._image_set_progress = done
        self._image_set_progress_total = total
        self.imageSetOperationProgressChanged.emit()

    @Slot(int, int, int)
    def _on_image_set_worker_result(
        self,
        total: int,
        added: int,
        removed: int,
    ) -> None:
        worker = self._image_set_worker
        if worker is not None and worker._target_scope == "filter":
            self._set_image_set_status(
                _("Filter matched {} images; {} added, {} removed.").format(
                    total, added, removed
                )
            )
        else:
            self._set_image_set_status(
                _("{} images processed; {} added, {} removed.").format(
                    total, added, removed
                )
            )
        self.imageSetsChanged.emit()
        self.imageSetMembersChanged.emit()
        if worker is not None:
            self._refresh_search_for_image_set(worker._set_id)

    @Slot(str)
    def _on_image_set_worker_failed(self, message: str) -> None:
        self._set_image_set_status(_("Set operation failed: {}").format(message))

    @Slot(int, int, int)
    def _on_image_set_worker_canceled(
        self,
        completed: int,
        added: int,
        removed: int,
    ) -> None:
        self._set_image_set_status(
            _("Canceled after {} images; {} added, {} removed.").format(
                completed, added, removed
            )
        )
        self.imageSetsChanged.emit()
        self.imageSetMembersChanged.emit()
        worker = self._image_set_worker
        if worker is not None:
            self._refresh_search_for_image_set(worker._set_id)

    def _refresh_search_for_image_set(self, set_id: int) -> None:
        if self._search_image_set_id != set_id:
            return
        if not self._rerun_ai_search_for_filter_change():
            self._run_search()

    @Slot()
    def _on_image_set_empty_replace_confirmation_required(self) -> None:
        self._set_image_set_status(
            _("This filter matches no images. Confirm to empty the set.")
        )
        self.imageSetEmptyReplaceConfirmationRequired.emit()

    @Slot()
    def _on_image_set_worker_thread_finished(self) -> None:
        worker = self._image_set_worker
        if worker is not None:
            worker.wait()
        self._image_set_worker = None
        self.imageSetOperationChanged.emit()

    @Slot(int, str, result=bool)
    def removeImageSetMember(self, set_id: int, image_path: str) -> bool:
        if self._repo is None or self._is_locked:
            self._set_image_set_status(_("Unlock the database to manage sets."))
            return False
        try:
            removed = self._repo.remove_images_from_set(set_id, [image_path])
        except Exception as exc:  # noqa: BLE001
            self._set_image_set_status(str(exc))
            return False
        self._set_image_set_status(_("Image removed from set.") if removed else "")
        self.imageSetsChanged.emit()
        self.imageSetMembersChanged.emit()
        if removed:
            self._refresh_search_for_image_set(set_id)
        return bool(removed)

    @Slot(int, result=int)
    def countImageSetFilterMatches(self, set_id: int) -> int:
        if self._repo is None or self._is_locked:
            self._set_image_set_status(_("Unlock the database to manage sets."))
            return -1
        try:
            return self._repo.count_image_set_filter_matches(set_id)
        except Exception as exc:  # noqa: BLE001
            self._set_image_set_status(str(exc))
            return -1

    @Slot(int, str, bool, result=bool)
    def reapplyImageSetFilter(
        self,
        set_id: int,
        mode: str,
        confirm_empty_replace: bool,
    ) -> bool:
        if self._repo is None or self._is_locked:
            self._set_image_set_status(_("Unlock the database to manage sets."))
            return False
        if mode not in {"add", "replace"}:
            self._set_image_set_status(_("Choose Add or Replace for filter reapply."))
            return False
        if self._image_set_worker is not None:
            self._set_image_set_status(_("A set operation is already running."))
            return False
        self._image_set_worker = ImageSetMembershipWorker(
            self._db_path,
            self._key,
            set_id,
            "filter",
            mode == "add",
            filter_mode=mode,
            confirm_empty_replace=confirm_empty_replace,
        )
        self._image_set_worker.progress.connect(self._on_image_set_worker_progress)
        self._image_set_worker.result_ready.connect(self._on_image_set_worker_result)
        self._image_set_worker.failed.connect(self._on_image_set_worker_failed)
        self._image_set_worker.canceled.connect(self._on_image_set_worker_canceled)
        self._image_set_worker.empty_replace_confirmation_required.connect(
            self._on_image_set_empty_replace_confirmation_required
        )
        self._image_set_worker.finished.connect(
            self._on_image_set_worker_thread_finished
        )
        self._image_set_progress = 0
        self._image_set_progress_total = 0
        self._set_image_set_status(_("Applying saved filter…"))
        self.imageSetOperationChanged.emit()
        self.imageSetOperationProgressChanged.emit()
        self._image_set_worker.start()
        return True

    @Slot(int, result=bool)
    def saveCurrentSearchAsImageSetFilter(self, set_id: int) -> bool:
        if self._repo is None or self._is_locked:
            self._set_image_set_status(_("Unlock the database to manage sets."))
            return False
        if self._is_ai_search_mode and self._last_ai_query.strip():
            self._set_image_set_status(
                _("Semantic AI queries cannot be saved as text filters.")
            )
            return False
        conditions: list[dict[str, object]] = []
        if self._query_text.strip():
            conditions.append(
                {"field": "text", "operator": "matches", "value": self._query_text}
            )
        paths = self._current_path_filter()
        if paths:
            conditions.append(
                {"field": "folder", "operator": "within_any", "value": paths}
            )
        if self._ext_filter:
            conditions.append(
                {
                    "field": "file_type",
                    "operator": "equals",
                    "value": self._ext_filter,
                }
            )
        if self._date_from is not None or self._date_to is not None:
            conditions.append(
                {
                    "field": "capture_date",
                    "operator": "between",
                    "value": {"from": self._date_from, "to": self._date_to},
                }
            )
        if self._checked_only_filter_active:
            conditions.append(
                {"field": "marked", "operator": "equals", "value": True}
            )
        if not conditions:
            self._set_image_set_status(
                _("Add a search condition before saving a filter.")
            )
            return False
        try:
            self._repo.set_image_set_filter(
                set_id,
                {"op": "and", "conditions": conditions},
            )
        except Exception as exc:  # noqa: BLE001
            self._set_image_set_status(str(exc))
            return False
        self._set_image_set_status(_("Current search saved as the set filter."))
        self.imageSetsChanged.emit()
        return True

    @Slot(int, str, result=bool)
    def setImageSetFilterJson(self, set_id: int, filter_json: str) -> bool:
        if self._repo is None or self._is_locked:
            self._set_image_set_status(_("Unlock the database to manage sets."))
            return False
        try:
            parsed = json.loads(filter_json)
            if not isinstance(parsed, dict):
                raise ValueError("A saved filter must be a group object.")
            self._repo.set_image_set_filter(set_id, parsed)
        except Exception as exc:  # noqa: BLE001
            self._set_image_set_status(str(exc))
            return False
        self._set_image_set_status(_("Set filter saved."))
        self.imageSetsChanged.emit()
        return True

    @Slot(int, result=bool)
    def clearImageSetFilter(self, set_id: int) -> bool:
        if self._repo is None or self._is_locked:
            self._set_image_set_status(_("Unlock the database to manage sets."))
            return False
        try:
            self._repo.set_image_set_filter(set_id, None)
        except Exception as exc:  # noqa: BLE001
            self._set_image_set_status(str(exc))
            return False
        self._set_image_set_status(_("Set filter cleared."))
        self.imageSetsChanged.emit()
        return True

    @Slot(str, str)
    def copySelectedTags(self, target_scope: str, mode: str) -> None:
        self._copy_selected_metadata(target_scope, mode)

    @Slot(str, str)
    def copySelectedDescription(self, target_scope: str, mode: str) -> None:
        self._copy_selected_metadata(target_scope, mode, copy_description=True)

    def _copy_selected_metadata(
        self, target_scope: str, mode: str, *, copy_description: bool = False,
    ) -> None:
        source_path = self._tagging_selected_path()
        if source_path is None or not self._tagging.can_copy_metadata(source_path):
            return
        if mode not in {"add", "replace"}:
            self._tagging.show_copy_error(
                _("Choose whether to add or replace descriptions.") if copy_description
                else _("Choose whether to add or replace tags.")
            )
            return
        worker_kwargs: dict[str, object] = {}
        if target_scope.startswith("set:"):
            try:
                target_set_id = int(target_scope.removeprefix("set:"))
            except ValueError:
                target_set_id = 0
            if self._repo is None or not any(
                image_set["id"] == target_set_id
                for image_set in self._repo.list_image_sets()
            ):
                self._tagging.show_copy_error(_("Choose a valid copy target."))
                return
            worker_kwargs = {"image_set_id": target_set_id}
        elif self._action_image_set_id is not None:
            if target_scope not in {"marked", "set"}:
                self._tagging.show_copy_error(_("Choose a valid copy target."))
                return
            worker_kwargs = {
                "image_set_id": self._action_image_set_id,
                "marked_only": target_scope == "marked",
            }
        elif target_scope == "marked":
            worker_kwargs = {
                "marked_only": True,
                "restrict_to_enabled_folders": self._folder_repo is not None,
            }
        elif target_scope in {"results", "folder"}:
            if target_scope == "folder" and not self._folder_filter:
                self._tagging.show_copy_error(_("Choose a folder in Browse first."))
                return
            if self._results_use_ai_pipeline() or self._is_hybrid_search_mode:
                worker_kwargs = {
                    "image_paths": self._reference_result_paths()
                }
            else:
                worker_kwargs = {
                    "query": self._query_text,
                    "ext_filter": self._ext_filter,
                    "path_filter": self._current_path_filter(),
                    "restrict_to_enabled_folders": self._folder_repo is not None,
                    "date_from": self._date_from,
                    "date_to": self._date_to,
                    "image_set_id": self._search_image_set_id,
                }
        else:
            self._tagging.show_copy_error(_("Choose a valid copy target."))
            return
        if copy_description:
            worker_kwargs["copy_description"] = True
        self._tagging.copy_selected_metadata(source_path, mode, worker_kwargs)

    @Slot()
    def cancelBulkTagging(self) -> None:
        self._tagging.cancel_bulk_tagging()

    @Slot(str)
    @Slot(str, str, bool)
    def generateDerivativesForMarked(
        self,
        output_url: str,
        flavours_json: str = "",
        preserve_folder_structure: bool = True,
    ) -> None:
        flavour_options = self._derivative_flavour_options(
            flavours_json, preserve_folder_structure
        )
        if flavour_options is None:
            return
        if self._action_image_set_id is not None:
            self._start_derivative_export(
                output_url, matching_results=True, marked_only=True,
                image_set_id=self._action_image_set_id, **flavour_options,
            )
            return
        self._start_derivative_export(output_url, **flavour_options)

    @Slot(str)
    @Slot(str, str, bool)
    def generateDerivativesForCurrentResults(
        self,
        output_url: str,
        flavours_json: str = "",
        preserve_folder_structure: bool = True,
    ) -> None:
        flavour_options = self._derivative_flavour_options(
            flavours_json, preserve_folder_structure
        )
        if flavour_options is None:
            return
        if self._action_image_set_id is not None:
            self._start_derivative_export(
                output_url, matching_results=True,
                image_set_id=self._action_image_set_id, **flavour_options,
            )
            return
        if self._results_use_ai_pipeline() or self._is_hybrid_search_mode:
            self._start_derivative_export(
                output_url,
                image_paths=self._reference_result_paths(),
                **flavour_options,
            )
            return
        self._start_derivative_export(
            output_url,
            matching_results=True,
            query=self._query_text,
            ext_filter=self._ext_filter,
            path_filter=self._current_path_filter(),
            restrict_to_enabled_folders=self._folder_repo is not None,
            marked_only=self._checked_only_filter_active,
            date_from=self._date_from,
            date_to=self._date_to,
            image_set_id=self._search_image_set_id,
            **flavour_options,
        )

    def _derivative_flavour_options(
        self, flavours_json: str, preserve_folder_structure: bool
    ) -> dict[str, object] | None:
        if not flavours_json:
            return {}
        try:
            raw_flavours = json.loads(flavours_json)
            if not isinstance(raw_flavours, list) or not raw_flavours:
                raise ValueError("select at least one export flavour")
            flavours = [
                DerivativeExportFlavour.from_dict(value) for value in raw_flavours
            ]
            return {
                "flavours": flavours,
                "preserve_folder_structure": preserve_folder_structure,
            }
        except (json.JSONDecodeError, ValueError) as exc:
            self._set_status(
                _("Cannot start derivative export: {error}").format(error=exc)
            )
            return None

    def _start_derivative_export(
        self,
        output_url: str,
        **worker_options: object,
    ) -> None:
        if self._action_image_set_id == 0:
            return
        self._tagging.start_derivative_export(output_url, **worker_options)

    def _on_derivative_result(self, result: object) -> None:
        self._tagging.handle_derivative_result(result)

    @Slot()
    def cancelDerivativeExport(self) -> None:
        self._tagging.cancel_derivative_export()

    def _cancel_tagging_workers(self, *, wait: bool) -> None:
        self._tagging.cancel_workers(wait=wait)

    @Slot(str)
    def openUrl(self, url: str) -> None:
        """Open an arbitrary URL (http/https/file) in the system default app."""
        if not url:
            return
        if sys.platform == "linux":
            subprocess.Popen(["xdg-open", url], env=_pyinstaller_clean_env())
        else:
            QDesktopServices.openUrl(QUrl(url))

    @Slot(str)
    def openImage(self, path: str) -> None:
        if not path:
            return
        if not os.path.exists(path):
            self._warn_unavailable(path)
            return
        if sys.platform == "linux":
            subprocess.Popen(["xdg-open", path], env=_pyinstaller_clean_env())
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    @Slot(str)
    def openFolder(self, path: str) -> None:
        if not path:
            return
        if not os.path.exists(path):
            self._warn_unavailable(path)
            return
        if os.name == "nt":
            # /select,"<path>" must be passed as a shell string so the quoted
            # path survives argument splitting even when it contains spaces.
            # Windows NTFS paths cannot contain " so the quoting is safe.
            norm = os.path.normpath(path)
            subprocess.Popen(f'explorer /select,"{norm}"', shell=True)
        elif sys.platform == "darwin":
            # -R reveals (selects) the item in Finder.
            subprocess.Popen(["open", "-R", path])
        else:
            subprocess.Popen(
                ["xdg-open", str(Path(path).parent)],
                env=_pyinstaller_clean_env(),
            )

    # ── Private helpers ───────────────────────────────────────────────────────

    def _set_status(
        self, text: str, *, error: bool = False, folder_name: str = ""
    ) -> None:
        if (
            self._status_text != text
            or self._status_is_error != error
            or self._status_folder_name != folder_name
        ):
            self._status_text = text
            self._status_is_error = error
            self._status_folder_name = folder_name
            self.statusTextChanged.emit()

    def _set_folder_operation_status(
        self, folder_name: str, operation: str, detail: str, *, error: bool = False
    ) -> None:
        self._set_status(
            _("{folder}, {operation}: {detail}").format(
                folder=folder_name,
                operation=operation,
                detail=detail,
            ),
            error=error,
            folder_name=folder_name,
        )

    @Slot()
    def clearStatus(self) -> None:
        self._set_status("")

    def _clear_status_for_primary_action(self) -> None:
        if not self._status_text:
            return
        self._set_status("")

    def _expected_data_source(self, path: str) -> str:
        """Return the indexed-folder root that should contain *path*, or "".

        When an indexed file cannot be opened because its original location is
        unavailable, this points the user at the folder they need to (re)attach
        or mount.  The longest matching indexed-folder root wins so nested
        folders are reported precisely.  Returns "" when no managed folder
        covers *path* (so we never guess a path the app does not know).
        """
        if self._folder_repo is None:
            return ""
        try:
            target = os.path.normcase(os.path.normpath(path))
        except (OSError, ValueError):
            return ""
        best_root = ""
        best_len = -1
        for folder in self._folder_repo.get_all():
            root_raw = os.path.normpath(folder.path)
            root = os.path.normcase(root_raw)
            try:
                common = os.path.commonpath([root, target])
            except ValueError:
                # Different drives / unrelated roots (e.g. C: vs D: on Windows).
                continue
            if common == root and len(root) > best_len:
                best_root = root_raw
                best_len = len(root)
        return best_root

    def _warn_unavailable(self, path: str) -> None:
        """Show a red status-bar warning for an unavailable indexed file.

        If the file belongs to a known indexed folder, hint which data source
        to attach; otherwise fall back to a plain file-not-found message.
        """
        source = self._expected_data_source(path)
        if source:
            self._set_status(
                _(
                    "Original data source not attached: {source} — "
                    "attach or mount this folder to open files."
                ).format(source=source),
                error=True,
            )
        else:
            self._set_status(
                _("File not found: {}").format(Path(path).name),
                error=True,
            )

    def _clear_details(self) -> None:
        self._preview_delay_timer.stop()
        self._pending_preview_path = ""
        self._pending_preview_stamp = None
        self._pending_preview_pixel_count = None
        self._details_plain_text = ""
        self._details_html = ""
        self.detailsHtmlChanged.emit()
        if self._geo_location_url:
            self._geo_location_url = ""
            self.geoLocationUrlChanged.emit()
        if self._geo_google_maps_url:
            self._geo_google_maps_url = ""
            self.geoGoogleMapsUrlChanged.emit()
        if self._geo_wikipedia_url:
            self._geo_wikipedia_url = ""
            self.geoWikipediaUrlChanged.emit()
        self._exif_model.set_rows([])
        if self._action_image_set_id is None or self._is_locked:
            self._tagging.clear_embedded_tags()
        self._selected_image_source = ""
        self._selected_thumb_source = ""
        self._current_result_row = -1
        self.selectedImageSourceChanged.emit()
        self.selectedThumbSourceChanged.emit()
        self.currentResultRowChanged.emit()
        self.currentProxyResultRowChanged.emit()
        if self._selected_has_preview:
            self._selected_has_preview = False
            self.selectedHasPreviewChanged.emit()

    def _compute_has_preview(
        self, path: str, stamp: tuple[float, int] | None
    ) -> bool:
        """Return True when a rendered preview exists in the on-disk cache.

        Uses DB-stored ``stamp`` (mtime, size) to compute the cache filename so
        the lookup works even when the source drive is disconnected.  Falls
        back to ``False`` for legacy rows without a stamp — the cache key is
        derived from those values, so without them we cannot locate the file.
        """
        if not path or self._cache_dir is None or stamp is None:
            return False
        try:
            name = preview_cache_name_from_stamp(path, stamp[0], stamp[1])
        except Exception:
            return False
        cache_path = preview_dir(self._cache_dir) / name
        if cache_path.exists():
            return True
        # Encrypted variant used when a DB key is set.
        return cache_path.with_suffix(".jpg.enc").exists()

    def _update_exif_table(self, meta_json: str) -> None:
        try:
            parsed = json.loads(meta_json)
            if isinstance(parsed, dict):
                if self._action_image_set_id is None:
                    self._tagging.set_embedded_tags(
                        extract_embedded_keyword_labels(parsed)
                    )
                    self._tagging.set_embedded_description(
                        extract_embedded_description(parsed)
                    )
                rows = sorted(
                    [(str(k), str(v)) for k, v in parsed.items()],
                    key=lambda r: r[0].lower(),
                )
                self._exif_model.set_rows(rows)
                osm_url, gmaps_url, wiki_url = self._extract_geo_urls(parsed)
                if osm_url != self._geo_location_url:
                    self._geo_location_url = osm_url
                    self.geoLocationUrlChanged.emit()
                if gmaps_url != self._geo_google_maps_url:
                    self._geo_google_maps_url = gmaps_url
                    self.geoGoogleMapsUrlChanged.emit()
                if wiki_url != self._geo_wikipedia_url:
                    self._geo_wikipedia_url = wiki_url
                    self.geoWikipediaUrlChanged.emit()
                return
        except Exception:
            pass
        self._exif_model.set_rows([])
        if self._action_image_set_id is None or self._is_locked:
            self._tagging.clear_embedded_tags()
        if self._geo_location_url:
            self._geo_location_url = ""
            self.geoLocationUrlChanged.emit()
        if self._geo_google_maps_url:
            self._geo_google_maps_url = ""
            self.geoGoogleMapsUrlChanged.emit()
        if self._geo_wikipedia_url:
            self._geo_wikipedia_url = ""
            self.geoWikipediaUrlChanged.emit()

    @staticmethod
    def _extract_geo_urls(parsed: dict) -> tuple[str, str, str]:
        lat_raw = parsed.get("GPS:GPSLatitude")
        lon_raw = parsed.get("GPS:GPSLongitude")
        if lat_raw is None or lon_raw is None:
            return "", "", ""
        try:
            lat = float(lat_raw)
            lon = float(lon_raw)
        except (TypeError, ValueError):
            return "", "", ""
        lat_ref = str(parsed.get("GPS:GPSLatitudeRef", "N")).strip().upper()
        lon_ref = str(parsed.get("GPS:GPSLongitudeRef", "E")).strip().upper()
        if lat_ref == "S":
            lat = -lat
        if lon_ref == "W":
            lon = -lon
        osm = f"https://www.openstreetmap.org/?mlat={lat:.6f}&mlon={lon:.6f}&zoom=14"
        gmaps = f"https://www.google.com/maps?q={lat:.6f},{lon:.6f}"
        # GeoHack is the official Wikimedia coordinate hub — shows Wikipedia articles
        # and other geo tools for exact coordinates without any geolocation prompt.
        lat_hemi = "N" if lat >= 0 else "S"
        lon_hemi = "E" if lon >= 0 else "W"
        wiki = (
            f"https://geohack.toolforge.org/geohack.php"
            f"?params={abs(lat):.6f}_{lat_hemi}_{abs(lon):.6f}_{lon_hemi}_"
        )
        return osm, gmaps, wiki

    def _update_details_html(self) -> None:
        text = self._details_plain_text
        ranges: List[Tuple[int, int, str]] = []
        if self._query_text:
            # Strip FTS5 phrase-quote characters and trailing prefix-wildcards
            # so a query like `"GPS:"` or `Canon*` highlights the literal
            # substring rather than the syntax-decorated form.
            highlight_query = self._query_text.replace('"', "").rstrip("*").strip()
            if highlight_query:
                for s, e in self._find_all(text, highlight_query):
                    ranges.append((s, e, "#fff176"))
        if self._find_positions and self._find_index >= 0:
            s, e = self._find_positions[self._find_index]
            ranges.append((s, e, "#ffab40"))
        self._details_html = self._build_html(text, ranges)
        self.detailsHtmlChanged.emit()

    def _update_find_scroll(self) -> None:
        if not self._find_positions or self._find_index < 0:
            return
        char_pos = self._find_positions[self._find_index][0]
        text_len = len(self._details_plain_text)
        self._find_scroll_fraction = char_pos / text_len if text_len else 0.0
        self.findScrollFractionChanged.emit()

    def _on_index_progress(self, current: int, total: int, path: str) -> None:
        # Cache GC sentinel: emitted once after build_index, before the
        # finished signal, while orphaned thumb/preview files are unlinked.
        if current == -1 and total == -1:
            self._set_folder_operation_status(
                self._scanning_folder_name, _("Indexing"), _("Cleaning up cache...")
            )
            return
        # Negative total (excluding the -1/-1 sentinel above) marks the
        # post-scan sidecar-tag sync phase — reported separately so the UI
        # doesn't look frozen at "N / N" while it runs on large/slow scans.
        if total < 0:
            self._set_folder_operation_status(
                self._scanning_folder_name,
                _("Indexing"),
                _("Synchronizing tags: {current} / {total}").format(
                    current=current, total=-total
                ),
            )
            return
        # current == 0 and total > 0 is the scan-complete sentinel emitted by
        # IndexerService once the directory walk finishes and the file count is
        # known.  Never throttle it — it fires exactly once per run and is the
        # trigger to start the thumbnail batch timer.
        is_scan_complete = current == 0 and total > 0
        # Throttle UI updates to at most ~10 Hz — prevents flooding the event loop
        # on large folders with thousands of files.
        now = time.monotonic()
        if not is_scan_complete and now - self._last_progress_update < 0.1 and current != total:
            return
        self._last_progress_update = now
        self._index_current = current
        self._index_total = total
        self._index_current_file = Path(path).name if path else ""
        self.indexCurrentChanged.emit()
        self.indexTotalChanged.emit()
        self.indexCurrentFileChanged.emit()
        if total == 0 and current > 0:
            detail = _("{current} found while scanning").format(current=current)
        elif is_scan_complete:
            detail = _("0 / {total}").format(total=total)
        else:
            detail = _("{current} / {total}").format(current=current, total=total)
        self._set_folder_operation_status(
            self._scanning_folder_name, _("Indexing"), detail
        )
        if is_scan_complete:
            pass  # timer already running since indexing started

    def _on_thumb_progress(self, current: int, total: int, path: str) -> None:
        # Throttle to ~5 Hz — ThumbWorker can fire thousands of signals per second
        # with multi-threaded workers, which floods the GUI event loop.
        if self._thumb_cancel_for_index_pending:
            return
        now = time.monotonic()
        if now - self._last_thumb_progress_update < 0.2 and current != total:
            return
        self._last_thumb_progress_update = now
        self._thumb_current = current
        self._thumb_total = total
        self._thumb_current_file = Path(path).name if path else ""
        self.thumbCurrentChanged.emit()
        self.thumbTotalChanged.emit()
        self.thumbCurrentFileChanged.emit()
        if self._thumb_folder_name:
            self._set_folder_operation_status(
                self._thumb_folder_name,
                _("Thumbnails"),
                _("{current} / {total}").format(current=current, total=total),
            )

    def _start_auto_thumbs(self, folder_name: str = "") -> None:
        """Queue thumbnail generation for all images not yet cached."""
        if self._repo is None or self._is_building_thumbs:
            return
        self._is_building_thumbs = True
        self._thumb_folder_name = folder_name or self._scanning_folder_name
        self._thumb_current = 0
        self._thumb_total = 0  # indeterminate until ThumbWorker reports total
        self._thumb_current_file = ""
        self.isBuildingThumbsChanged.emit()
        self.thumbCurrentChanged.emit()
        self.thumbTotalChanged.emit()
        self.thumbCurrentFileChanged.emit()
        if self._thumb_folder_name:
            self._set_folder_operation_status(
                self._thumb_folder_name, _("Thumbnails"), _("Starting...")
            )
        self._thumb_worker = ThumbWorker(
            self._db_path,
            self._search_model.cache_dir,
            workers=min(
                self._settings.workerCount if self._settings else _DEFAULT_WORKERS,
                _MAX_THUMB_WORKERS,
            ),
            key=self._key,
        )
        self._thumb_worker.progress.connect(self._on_thumb_progress)
        self._thumb_worker.finished.connect(self._on_thumb_worker_finished)
        # LowPriority (QoS utility) instead of LowestPriority (QoS background):
        # on macOS, LowestPriority maps to QOS_CLASS_BACKGROUND which the scheduler
        # starves whenever IndexWorker (LowPriority/utility) is active, making thumbs
        # appear to generate only after indexing finishes.
        self._thumb_worker.start(QThread.Priority.LowPriority)
        self._thumb_refresh_timer.start()
        self._start_memory_logging()

    def _load_pending_preview(self) -> None:
        """Fire the full preview load after the debounce delay."""
        path = self._pending_preview_path
        if path:
            scheme = "raw" if (self._use_raw_preview and os.path.exists(path)) else "preview"
            self._selected_image_source = self._build_preview_uri(path, scheme)
        else:
            self._selected_image_source = ""
        self.selectedImageSourceChanged.emit()
        # Pause background workers to yield I/O bandwidth to the preview load
        if self._thumb_worker and self._thumb_worker.isRunning():
            self._thumb_worker.pause()
        if self._index_worker and self._index_worker.isRunning():
            self._index_worker.pause()
        self._preview_resume_timer.start()  # resets if already running

    def _resume_thumb_for_preview(self) -> None:
        if self._thumb_worker and self._thumb_worker.isRunning():
            self._thumb_worker.resume()
        if self._index_worker and self._index_worker.isRunning():
            self._index_worker.resume()

    @Slot()
    def onPreviewStatusChanged(self) -> None:
        """Called by QML when the full-res preview image reaches Ready or Error.

        Cancels the fallback timer and immediately resumes background workers
        so they are not kept paused longer than necessary.  On macOS, the scan
        phase can hold off disk I/O long enough that a NAS preview read takes
        more than the old 2-second fixed timeout; signalling from QML means
        workers resume the instant the decode finishes, no earlier and no later.
        """
        self._preview_resume_timer.stop()
        self._resume_thumb_for_preview()

    def _refresh_selected_thumb_source(self) -> None:
        """Re-read the thumbnail URI for the current row and emit if changed."""
        row = self._current_result_row
        if row < 0:
            return
        uri = self._search_model.data(
            self._search_model.index(row, 0),
            SearchListModel.ThumbnailSourceRole,
        )
        new_uri = uri or ""
        if new_uri != self._selected_thumb_source:
            self._selected_thumb_source = new_uri
            self.selectedThumbSourceChanged.emit()

    def _on_thumb_refresh_tick(self) -> None:
        """Periodic mid-batch refresh so thumbnails appear as they are written."""
        if self._is_building_thumbs:
            self._search_model.refresh_thumbnails()
            self._refresh_selected_thumb_source()

    @Slot()
    def _on_thumb_worker_finished(self) -> None:
        worker = self.sender()
        if not isinstance(worker, ThumbWorker):
            return
        worker.wait()
        if self._thumb_worker is not worker:
            worker.deleteLater()
            return
        if self._thumb_cancel_for_index_pending:
            self._finish_thumb_worker_before_indexing(worker)
            return
        self._thumb_worker = None
        worker.deleteLater()
        if self._app_closing:
            return
        if worker._terminal_kind == "completed":
            self._on_thumb_done(*worker._terminal_counts)
        elif worker._terminal_kind == "canceled":
            self._on_thumb_canceled(*worker._terminal_counts)
        else:
            self._on_thumb_failed(
                worker._terminal_error or "Thumbnail worker exited without a result"
            )

    def _on_thumb_done(self, cached: int, total: int) -> None:
        if self._thumb_cancel_for_index_pending:
            return
        self._thumb_refresh_timer.stop()
        self._is_building_thumbs = False
        self.isBuildingThumbsChanged.emit()
        self._search_model.refresh_thumbnails()
        self._refresh_selected_thumb_source()
        folder_name = self._thumb_folder_name
        if folder_name:
            self._set_folder_operation_status(
                folder_name,
                _("Thumbnails"),
                _("{cached} / {total} built").format(cached=cached, total=total),
            )
        if self._pending_thumb_restart:
            self._pending_thumb_restart = False
            restart_folder_name = self._pending_thumb_folder_name or folder_name
            self._pending_thumb_folder_name = ""
            self._start_auto_thumbs(restart_folder_name)
        else:
            self._thumb_folder_name = ""

    def _on_thumb_failed(self, error: str) -> None:
        if self._thumb_cancel_for_index_pending:
            return
        self._thumb_refresh_timer.stop()
        self._is_building_thumbs = False
        self.isBuildingThumbsChanged.emit()
        if self._thumb_folder_name:
            self._set_folder_operation_status(
                self._thumb_folder_name,
                _("Thumbnails"),
                _("Failed: {error}").format(error=error),
                error=True,
            )
        self._thumb_folder_name = ""

    def _on_thumb_canceled(self, cached: int, total: int) -> None:
        if self._thumb_cancel_for_index_pending:
            return
        self._thumb_refresh_timer.stop()
        self._is_building_thumbs = False
        self.isBuildingThumbsChanged.emit()
        self._search_model.refresh_thumbnails()
        folder_name = self._thumb_folder_name
        if folder_name:
            self._set_folder_operation_status(
                folder_name,
                _("Thumbnails"),
                _("Canceled after {cached} / {total}").format(
                    cached=cached, total=total
                ),
            )
        if self._pending_thumb_restart:
            self._pending_thumb_restart = False
            restart_folder_name = self._pending_thumb_folder_name or folder_name
            self._pending_thumb_folder_name = ""
            self._start_auto_thumbs(restart_folder_name)
        else:
            self._thumb_folder_name = ""

    def close(self) -> None:
        self._app_closing = True
        self._image_search_query = None
        self._image_search_encoded = None
        self._duplicates.detach()
        self._recycle_bin.detach()
        self._search_coordinator.clear()
        self._hybrid_results = None
        self._search_state_snapshot = None
        self._pending_year_counts_serial = 0
        self._scan_queue.clear()
        self._folder_workflow_queue.clear()
        for timer in self.findChildren(QTimer):
            timer.stop()
        # Stop any running background QThread workers before closing the DB
        # connections they may still be using.  Without this, a worker that
        # is mid-flight (e.g. ThumbWorker hashing files) can outlive the
        # repository and crash the process when it next touches the closed
        # connection — observed both on app exit and across pytest fixtures.
        workers = (
            self._thumb_worker,
            self._preview_worker,
            self._index_worker,
            self._password_change_worker,
            self._maint_worker,
            *self._tagging.workers,
            self._search_worker,
            self._year_counts_worker,
            self._load_more_worker,
            self._folder_tree_worker,
            self._ai_scan_worker,
            self._ai_search_worker,
            self._hybrid_search_worker,
            self._bulk_worker,
            self._image_set_worker,
            *self._finishing_search_workers,
        )
        running_workers: list[QThread] = []
        for worker in workers:
            if worker is not None and worker.isRunning():
                running_workers.append(worker)
                cancel = getattr(worker, "cancel", None)
                if callable(cancel):
                    cancel()
                else:
                    worker.requestInterruption()
                worker.quit()
        for worker in running_workers:
            worker.wait()
        self._thumb_worker = None
        self._preview_worker = None
        self._thumb_cancel_for_index_pending = False
        self._index_worker = None
        self._password_change_worker = None
        self._maint_worker = None
        self._tagging.release_workers()
        self._search_worker = None
        self._year_counts_worker = None
        self._load_more_worker = None
        self._folder_tree_worker = None
        self._ai_scan_worker = None
        self._ai_search_worker = None
        self._hybrid_search_worker = None
        self._bulk_worker = None
        self._image_set_worker = None
        self._finishing_search_workers.clear()
        self._mcp.close()
        self._tagging.close()
        self._ai_search_session.close()
        self._key = ""
        self._password_change_old = ""
        self._password_change_new = ""
        if self._thumb_provider is not None:
            self._thumb_provider.set_key("", self._search_model.cache_dir)
        if self._preview_provider is not None:
            self._preview_provider.set_cache(self._search_model.cache_dir, "")
        self._is_locked = True

        if self._repo is not None:
            self._repo.close()
            self._repo = None
        if self._folder_repo is not None:
            self._folder_repo.close()
            self._folder_repo = None


    @staticmethod
    def _find_all(text: str, query: str) -> List[Tuple[int, int]]:
        if not query:
            return []
        positions: List[Tuple[int, int]] = []
        lower_text = text.lower()
        lower_query = query.lower()
        start = 0
        while True:
            pos = lower_text.find(lower_query, start)
            if pos == -1:
                break
            positions.append((pos, pos + len(query)))
            start = pos + 1
        return positions

    @staticmethod
    def _build_html(text: str, ranges: List[Tuple[int, int, str]]) -> str:
        sorted_ranges = sorted(ranges, key=lambda r: r[0])
        parts: List[str] = [
            "<pre style=\"font-family: 'Courier New', monospace;"
            " white-space: pre-wrap; word-break: break-all;"
            " font-size: 11pt; margin: 0; padding: 8px;\">"
        ]
        last = 0
        for start, end, color in sorted_ranges:
            if start < last:
                continue
            parts.append(html_lib.escape(text[last:start]))
            # Force dark text on the (light) yellow/orange highlight so the
            # contrast is readable in both light and dark themes — without an
            # explicit color the span inherits the panel's foreground (white
            # on dark theme), which is unreadable on yellow.
            parts.append(
                f'<span style="background-color:{color};color:#000000">'
            )
            parts.append(html_lib.escape(text[start:end]))
            parts.append("</span>")
            last = end
        parts.append(html_lib.escape(text[last:]))
        parts.append("</pre>")
        return "".join(parts)
