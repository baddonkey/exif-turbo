from __future__ import annotations

import json
import os
import platform
import sys
import uuid
from pathlib import Path
from typing import List

from PySide6.QtCore import Property, QObject, Signal, Slot

from donkeylens.i18n import _, apply_language, available_languages, current_theme, set_theme
from donkeylens.models.derivative_export_flavour import (
    DerivativeExportFlavour,
    default_derivative_export_flavours,
)
from donkeylens.models.duplicate_settings import DuplicateSettings
from donkeylens.utils import ai_device
from donkeylens.utils.json_export import JsonExportFormat
from donkeylens.utils.preview_render import (
    DEFAULT_VIPS_ALLOWED_EXTENSIONS,
    configure_vips_allowed_extensions,
    normalize_vips_extension,
)
from donkeylens.ui.workers.gpu_backend_install_worker import GpuBackendInstallWorker


_CPU_COUNT = os.cpu_count() or 2
_DEFAULT_WORKERS = max(1, _CPU_COUNT // 2)
_MIN_WORKERS = 1
_MAX_WORKERS = min(_CPU_COUNT, 16)

# Patterns that are almost always noise — applied as defaults on first run
_DEFAULT_BLACKLIST: List[str] = [
    ".*",           # hidden files / dotfiles
    "Thumbs.db",    # Windows thumbnail cache
    "desktop.ini",  # Windows folder metadata
    "@eaDir",       # Synology thumbnail dirs
    ".DS_Store",    # macOS metadata
]

# Allowed long-edge sizes for the on-disk preview cache.  Anything larger than
# 4K is rarely useful as a preview — if the user wants 1:1 they can flip the
# in-preview toggle to fall back to the full-resolution raw provider.
_PREVIEW_SIZE_CHOICES: List[int] = [1280, 1600, 2048, 2560, 3840]
_DEFAULT_PREVIEW_SIZE = 2048

_DEFAULT_SORT = "captured_desc"
_VALID_SORTS = {
    "filename_asc", "filename_desc",
    "path_asc",     "path_desc",
    "size_desc",    "size_asc",
    "captured_desc", "captured_asc",
}

# JSON export formatting defaults — compact (one record per line) keeps the
# historical output unchanged unless the user opts in to pretty-printing.
_DEFAULT_JSON_PRETTY = False
_DEFAULT_AUTO_REPAIR_DERIVATIVE_TAGS = True
_DEFAULT_WRITE_DESCRIPTION_TO_XPCOMMENT = True
_VALID_INDENT_STYLES = {"space", "tab"}
_DEFAULT_JSON_INDENT_STYLE = "space"
_DEFAULT_JSON_INDENT_SIZE = 2
_JSON_INDENT_SIZE_CHOICES: List[int] = [2, 4, 8]
_MIN_JSON_INDENT_SIZE = 1
_MAX_JSON_INDENT_SIZE = 8

# MCP Streamable HTTP interface (opt-in; binds locally by default).
_DEFAULT_MCP_ENABLED = False
_DEFAULT_MCP_HOST = "127.0.0.1"
_DEFAULT_MCP_PORT = 8765
_MIN_MCP_PORT = 1
_MAX_MCP_PORT = 65535

_IS_MACOS_INTEL = sys.platform == "darwin" and platform.machine().lower() in {"x86_64", "amd64"}
_AI_FEATURE_SUPPORTED = not _IS_MACOS_INTEL
_AI_UNAVAILABLE_REASON = _("PyTorch is not available on macOS Intel for Python 3.13+.")

class SettingsModel(QObject):
    """Persistent settings stored per-database as JSON.

    Exposes:
    - ``workerCount``  — parallel threads for indexing / thumbnail generation
    - ``blacklist``    — list of glob patterns; matching paths are skipped
    - ``language``     — UI language code (persisted globally, not per-DB)
    """

    workerCountChanged = Signal()
    blacklistChanged = Signal()
    themeChanged = Signal()
    languageChanged = Signal()
    retranslateRequested = Signal()
    previewMaxSizeChanged = Signal()
    libvipsExtensionsChanged = Signal()
    sortByChanged = Signal()
    aiEnabledChanged = Signal()
    gpuAccelerationEnabledChanged = Signal()
    gpuBackendStateChanged = Signal()
    gpuInstallProgressChanged = Signal()
    gpuInstallFinished = Signal(bool, str)
    taggingSettingsChanged = Signal()
    derivativeExportSettingsChanged = Signal()
    derivativeExportSaveErrorChanged = Signal()
    jsonExportFormatChanged = Signal()
    mcpSettingsChanged = Signal()
    duplicateSettingsChanged = Signal()
    duplicateSettingsErrorChanged = Signal()
    recycleBinRetentionDaysChanged = Signal()
    recycleBinRetentionErrorChanged = Signal()

    def __init__(self, settings_path: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._path = settings_path
        self._worker_count: int = _DEFAULT_WORKERS
        self._blacklist: List[str] = list(_DEFAULT_BLACKLIST)
        self._theme: str = current_theme()
        self._language: str = "en"
        self._preview_max_size: int = _DEFAULT_PREVIEW_SIZE
        self._libvips_extensions: List[str] = list(DEFAULT_VIPS_ALLOWED_EXTENSIONS)
        self._sort_by: str = _DEFAULT_SORT
        self._ai_enabled: bool = _AI_FEATURE_SUPPORTED
        self._gpu_acceleration_enabled: bool = False
        self._gpu_consent_backends: set[str] = set()
        self._gpu_install_worker: GpuBackendInstallWorker | None = None
        self._gpu_install_in_progress: bool = False
        self._gpu_install_status: str = ""
        self._gpu_restart_required: bool = False
        self._tagging_enabled: bool = True
        self._auto_repair_derivative_tags = _DEFAULT_AUTO_REPAIR_DERIVATIVE_TAGS
        self._write_description_to_xpcomment = _DEFAULT_WRITE_DESCRIPTION_TO_XPCOMMENT
        self._derivative_export_flavours = list(default_derivative_export_flavours())
        self._derivative_export_save_error = ""
        self._last_save_error = ""
        self._json_pretty: bool = _DEFAULT_JSON_PRETTY
        self._json_indent_style: str = _DEFAULT_JSON_INDENT_STYLE
        self._json_indent_size: int = _DEFAULT_JSON_INDENT_SIZE
        self._mcp_enabled: bool = _DEFAULT_MCP_ENABLED
        self._mcp_host: str = _DEFAULT_MCP_HOST
        self._mcp_port: int = _DEFAULT_MCP_PORT
        self._duplicate_settings = DuplicateSettings()
        self._duplicate_settings_error = ""
        self._recycle_bin_retention_days = 30
        self._recycle_bin_retention_error = ""
        self._load()
        configure_vips_allowed_extensions(self._libvips_extensions)

    # ── Properties ───────────────────────────────────────────────────────────

    @Property(int, notify=workerCountChanged)
    def workerCount(self) -> int:
        return self._worker_count

    @Property(int, constant=True)
    def minWorkers(self) -> int:
        return _MIN_WORKERS

    @Property(int, constant=True)
    def maxWorkers(self) -> int:
        return _MAX_WORKERS

    @Property(int, constant=True)
    def defaultWorkers(self) -> int:
        return _DEFAULT_WORKERS

    @Property(int, constant=True)
    def cpuCount(self) -> int:
        return _CPU_COUNT

    @Property(bool, constant=True)
    def workersLocked(self) -> bool:
        return False

    # ── AI features ───────────────────────────────────────────────────────────

    @Property(bool, notify=aiEnabledChanged)
    def aiEnabled(self) -> bool:
        return self._ai_enabled

    @Property(bool, constant=True)
    def aiFeatureAvailable(self) -> bool:
        return _AI_FEATURE_SUPPORTED

    @Property(str, constant=True)
    def aiFeatureUnavailableReason(self) -> str:
        return _AI_UNAVAILABLE_REASON if not _AI_FEATURE_SUPPORTED else ""

    @property
    def ai_enabled(self) -> bool:
        """Python-only accessor for AppController."""
        return self._ai_enabled

    @Slot(bool)
    def setAiEnabled(self, value: bool) -> None:
        if value and not _AI_FEATURE_SUPPORTED:
            return
        if self._ai_enabled == value:
            return
        self._ai_enabled = value
        self.aiEnabledChanged.emit()
        self._save()

    # ── GPU acceleration (experimental) ───────────────────────────────────────

    @Property(bool, notify=gpuAccelerationEnabledChanged)
    def gpuAccelerationEnabled(self) -> bool:
        return self._gpu_acceleration_enabled

    @Property(bool, notify=gpuBackendStateChanged)
    def gpuBackendAvailable(self) -> bool:
        return ai_device.is_gpu_available()

    @Property(str, notify=gpuBackendStateChanged)
    def gpuBackendName(self) -> str:
        return ai_device.backend_display_name(ai_device.detect_backend())

    @Property(bool, notify=gpuBackendStateChanged)
    def gpuRuntimeInstalled(self) -> bool:
        backend = ai_device.downloadable_backend_for_platform()
        return bool(backend and ai_device.is_gpu_runtime_installed(backend))

    @Property(str, notify=gpuBackendStateChanged)
    def gpuRuntimeIssue(self) -> str:
        unsupported_architectures = ai_device.unsupported_rocm_gpu_architectures()
        if not unsupported_architectures:
            return ""
        return _(
            "The installed AMD ROCm runtime does not support GPU architecture(s): "
            "{architectures}. AI features will run on CPU."
        ).format(architectures=", ".join(unsupported_architectures))

    @Property(str, notify=gpuBackendStateChanged)
    def gpuRuntimeBackend(self) -> str:
        return ai_device.downloadable_backend_for_platform() or ""

    @Property(bool, notify=gpuBackendStateChanged)
    def gpuRestartRequired(self) -> bool:
        return self._gpu_restart_required

    @Slot(bool)
    def setGpuAccelerationEnabled(self, value: bool) -> None:
        if value and not (_AI_FEATURE_SUPPORTED and ai_device.is_gpu_available()):
            return
        if self._gpu_acceleration_enabled == value:
            return
        self._gpu_acceleration_enabled = value
        ai_device.set_gpu_enabled(value)
        self.gpuAccelerationEnabledChanged.emit()
        self._save()

    @Slot(str)
    def removeGpuRuntime(self, backend: str) -> None:
        """Uninstall a downloaded accelerator runtime and revert to CPU."""
        self.setGpuAccelerationEnabled(False)
        ai_device.remove_gpu_runtime(backend)
        self._gpu_restart_required = False
        self._gpu_consent_backends.discard(backend)
        self._save()
        self.gpuBackendStateChanged.emit()

    @Property(str, notify=gpuBackendStateChanged)
    def gpuInstallableBackend(self) -> str:
        """The one downloadable backend relevant to this OS, or "" if none

        (e.g. macOS needs no download; MPS already works out of the box)."""
        if ai_device.is_gpu_available() or self.gpuRuntimeInstalled:
            return ""  # a no-download backend is already usable
        return ai_device.downloadable_backend_for_platform() or ""

    @Slot(str, result="QVariant")
    def gpuBackendMetadata(self, backend: str):
        """Consent-screen metadata for *backend* — name/source/size/license/risk."""
        info = ai_device.backend_info(backend)
        if info is None:
            return {}
        return {
            "displayName": info.display_name,
            "supported": info.supported,
            "unsupportedReason": info.unsupported_reason,
            "indexUrl": info.index_url,
            "sizeMb": info.size_mb,
            "licenseName": info.license_name,
            "licenseUrl": info.license_url,
            "riskNote": info.risk_note,
        }

    @Slot(str, result=bool)
    def hasGpuConsent(self, backend: str) -> bool:
        return backend in self._gpu_consent_backends

    @Slot(str)
    def recordGpuConsent(self, backend: str) -> None:
        self._gpu_consent_backends.add(backend)
        self._save()

    @Property(bool, notify=gpuInstallProgressChanged)
    def gpuInstallInProgress(self) -> bool:
        return self._gpu_install_in_progress

    @Property(str, notify=gpuInstallProgressChanged)
    def gpuInstallStatusText(self) -> str:
        return self._gpu_install_status

    @Slot(str)
    def startGpuBackendInstall(self, backend: str) -> None:
        """Download and install *backend* in the background (requires consent)."""
        if self._gpu_install_in_progress or backend not in self._gpu_consent_backends:
            return
        self._gpu_install_in_progress = True
        self._gpu_install_status = _("Starting download...")
        self.gpuInstallProgressChanged.emit()
        worker = GpuBackendInstallWorker(backend)
        worker.progress.connect(self._on_gpu_install_progress)
        worker.finished.connect(lambda ok, msg: self._on_gpu_install_finished(backend, ok, msg))
        self._gpu_install_worker = worker
        worker.start()

    @Slot()
    def cancelGpuBackendInstall(self) -> None:
        if self._gpu_install_worker is not None:
            self._gpu_install_worker.cancel()

    def _on_gpu_install_progress(self, line: str) -> None:
        self._gpu_install_status = line
        self.gpuInstallProgressChanged.emit()

    def _on_gpu_install_finished(self, backend: str, success: bool, message: str) -> None:
        self._gpu_install_in_progress = False
        self._gpu_install_worker = None
        if success:
            # torch may already be imported in this process (module imports
            # are cached) — the newly-downloaded build only takes effect after
            # a restart, even though the files are now on disk and the
            # setting will show as available on next launch.
            self._gpu_restart_required = True
            self._gpu_install_status = _("Installed — restart DonkeyLens to enable GPU acceleration.")
        else:
            self._gpu_install_status = message
        self.gpuInstallProgressChanged.emit()
        self.gpuBackendStateChanged.emit()
        self.gpuInstallFinished.emit(success, message)

    # ── Tagging ───────────────────────────────────────────────────────────────

    @Property(bool, notify=taggingSettingsChanged)
    def taggingEnabled(self) -> bool:
        return self._tagging_enabled

    @property
    def tagging_enabled(self) -> bool:
        return self._tagging_enabled

    @Property(bool, notify=taggingSettingsChanged)
    def autoRepairDerivativeTags(self) -> bool:
        return self._auto_repair_derivative_tags

    @property
    def auto_repair_derivative_tags(self) -> bool:
        return self._auto_repair_derivative_tags

    @Property(bool, notify=taggingSettingsChanged)
    def writeDescriptionToXpComment(self) -> bool:
        return self._write_description_to_xpcomment

    @property
    def write_description_to_xpcomment(self) -> bool:
        return self._write_description_to_xpcomment

    @Slot(bool)
    def setTaggingEnabled(self, value: bool) -> None:
        if self._tagging_enabled == value:
            return
        self._tagging_enabled = value
        self.taggingSettingsChanged.emit()
        self._save()

    @Slot(bool)
    def setAutoRepairDerivativeTags(self, value: bool) -> None:
        if self._auto_repair_derivative_tags == value:
            return
        self._auto_repair_derivative_tags = value
        self.taggingSettingsChanged.emit()
        self._save()

    @Slot(bool)
    def setWriteDescriptionToXpComment(self, value: bool) -> None:
        if self._write_description_to_xpcomment == value:
            return
        self._write_description_to_xpcomment = value
        self.taggingSettingsChanged.emit()
        self._save()

    @Property(str, notify=derivativeExportSettingsChanged)
    def derivativeExportFlavoursJson(self) -> str:
        return json.dumps(
            [flavour.to_dict() for flavour in self._derivative_export_flavours],
            ensure_ascii=False,
        )

    @Property(str, constant=True)
    def defaultDerivativeExportFlavoursJson(self) -> str:
        return json.dumps(
            [flavour.to_dict() for flavour in default_derivative_export_flavours()],
            ensure_ascii=False,
        )

    @property
    def derivative_export_flavours(self) -> tuple[DerivativeExportFlavour, ...]:
        return tuple(self._derivative_export_flavours)

    @Property(str, notify=derivativeExportSaveErrorChanged)
    def derivativeExportSaveError(self) -> str:
        return self._derivative_export_save_error

    @Slot(str)
    def setDerivativeExportFlavours(self, serialized_flavours: str) -> None:
        try:
            raw_flavours = json.loads(serialized_flavours)
            if not isinstance(raw_flavours, list):
                raise ValueError("flavours must be a list")
            flavours = [
                DerivativeExportFlavour.from_dict(value) for value in raw_flavours
            ]
            flavour_ids = [flavour.flavour_id for flavour in flavours]
            if len(flavour_ids) != len(set(flavour_ids)):
                raise ValueError("flavour IDs must be unique")
        except (json.JSONDecodeError, ValueError) as exc:
            self._set_derivative_export_save_error(str(exc))
            return

        if (
            flavours == self._derivative_export_flavours
            and not self._derivative_export_save_error
        ):
            self._set_derivative_export_save_error("")
            return
        self._derivative_export_flavours = flavours
        self.derivativeExportSettingsChanged.emit()
        if self._save():
            self._set_derivative_export_save_error("")
        else:
            self._set_derivative_export_save_error(
                _("Could not save derivative export settings: {error}").format(
                    error=self._last_save_error
                )
            )

    def _set_derivative_export_save_error(self, error: str) -> None:
        if self._derivative_export_save_error == error:
            return
        self._derivative_export_save_error = error
        self.derivativeExportSaveErrorChanged.emit()

    # ── MCP interface ─────────────────────────────────────────────────────────

    @Property(bool, notify=mcpSettingsChanged)
    def mcpEnabled(self) -> bool:
        return self._mcp_enabled

    @property
    def mcp_enabled(self) -> bool:
        return self._mcp_enabled

    @Slot(bool)
    def setMcpEnabled(self, value: bool) -> None:
        if self._mcp_enabled == value:
            return
        self._mcp_enabled = value
        self.mcpSettingsChanged.emit()
        self._save()

    @Property(str, notify=mcpSettingsChanged)
    def mcpHost(self) -> str:
        return self._mcp_host

    @property
    def mcp_host(self) -> str:
        return self._mcp_host

    @Slot(str)
    def setMcpHost(self, value: str) -> None:
        host = value.strip() or _DEFAULT_MCP_HOST
        if self._mcp_host == host:
            return
        self._mcp_host = host
        self.mcpSettingsChanged.emit()
        self._save()

    @Property(int, notify=mcpSettingsChanged)
    def mcpPort(self) -> int:
        return self._mcp_port

    @property
    def mcp_port(self) -> int:
        return self._mcp_port

    @Slot(int)
    def setMcpPort(self, value: int) -> None:
        if not isinstance(value, int):
            return
        clamped = max(_MIN_MCP_PORT, min(_MAX_MCP_PORT, value))
        if self._mcp_port == clamped:
            return
        self._mcp_port = clamped
        self.mcpSettingsChanged.emit()
        self._save()

    @Property("QVariantList", notify=blacklistChanged)
    def blacklist(self) -> List[str]:
        return list(self._blacklist)

    # ── Preview cache ──────────────────────────────────────────────────────────

    @Property(int, notify=previewMaxSizeChanged)
    def previewMaxSize(self) -> int:
        return self._preview_max_size

    @Property("QVariantList", constant=True)
    def previewSizeChoices(self) -> List[int]:
        return list(_PREVIEW_SIZE_CHOICES)

    @Slot(int)
    def setPreviewMaxSize(self, value: int) -> None:
        if value not in _PREVIEW_SIZE_CHOICES:
            return
        if self._preview_max_size == value:
            return
        self._preview_max_size = value
        self.previewMaxSizeChanged.emit()
        self._save()

    # ── libvips security ─────────────────────────────────────────────────────

    @Property("QVariantList", notify=libvipsExtensionsChanged)
    def libvipsExtensions(self) -> List[str]:
        return list(self._libvips_extensions)

    @Slot(str)
    def addLibvipsExtension(self, value: str) -> None:
        extension = normalize_vips_extension(value)
        if extension is None or extension in self._libvips_extensions:
            return
        self._libvips_extensions.append(extension)
        self._apply_libvips_extensions()

    @Slot(int)
    def removeLibvipsExtension(self, index: int) -> None:
        if not 0 <= index < len(self._libvips_extensions):
            return
        del self._libvips_extensions[index]
        self._apply_libvips_extensions()

    def _apply_libvips_extensions(self) -> None:
        configure_vips_allowed_extensions(self._libvips_extensions)
        self.libvipsExtensionsChanged.emit()
        self._save()

    # ── Theme ─────────────────────────────────────────────────────────────────

    def _get_theme(self) -> str:
        return self._theme

    def _set_theme(self, value: str) -> None:
        if self._theme != value:
            self._theme = value
            set_theme(value)
            self.themeChanged.emit()

    theme = Property(str, _get_theme, _set_theme, notify=themeChanged)

    # ── Language ──────────────────────────────────────────────────────────────

    def _get_language(self) -> str:
        return self._language

    def _set_language(self, value: str) -> None:
        if self._language != value:
            self._language = value
            apply_language(value)
            self.languageChanged.emit()
            self.retranslateRequested.emit()
            self._save()

    language = Property(str, _get_language, _set_language, notify=languageChanged)

    def _get_language_names(self) -> List[str]:
        return [name for _, name in available_languages()]

    def _get_language_codes(self) -> List[str]:
        return [code for code, _ in available_languages()]

    languageNames = Property("QVariantList", _get_language_names, constant=True)  # noqa: N815
    languageCodes = Property("QVariantList", _get_language_codes, constant=True)  # noqa: N815

    # ── Slots ─────────────────────────────────────────────────────────────────

    @Slot(int)
    def setWorkerCount(self, value: int) -> None:
        clamped = max(_MIN_WORKERS, min(_MAX_WORKERS, value))
        if self._worker_count == clamped:
            return
        self._worker_count = clamped
        self.workerCountChanged.emit()
        self._save()

    @Slot(str)
    def addBlacklistEntry(self, pattern: str) -> None:
        pattern = pattern.strip()
        if not pattern or pattern in self._blacklist:
            return
        self._blacklist.append(pattern)
        self.blacklistChanged.emit()
        self._save()

    @Slot(int)
    def removeBlacklistEntry(self, index: int) -> None:
        if 0 <= index < len(self._blacklist):
            del self._blacklist[index]
            self.blacklistChanged.emit()
            self._save()

    @Slot(result="QVariantList")
    def getBlacklist(self) -> List[str]:
        return list(self._blacklist)

    # ── Sort order ────────────────────────────────────────────────────────────

    @Property(str, notify=sortByChanged)
    def sortBy(self) -> str:
        return self._sort_by

    @property
    def sort_by(self) -> str:
        """Python-only accessor for AppController."""
        return self._sort_by

    @Slot(str)
    def setSortBy(self, value: str) -> None:
        if value not in _VALID_SORTS or self._sort_by == value:
            return
        self._sort_by = value
        self.sortByChanged.emit()
        self._save()

    # ── JSON export formatting ────────────────────────────────────────────────

    @Property(bool, notify=jsonExportFormatChanged)
    def jsonExportPretty(self) -> bool:
        return self._json_pretty

    @Slot(bool)
    def setJsonExportPretty(self, value: bool) -> None:
        if self._json_pretty == value:
            return
        self._json_pretty = value
        self.jsonExportFormatChanged.emit()
        self._save()

    @Property(str, notify=jsonExportFormatChanged)
    def jsonExportIndentStyle(self) -> str:
        return self._json_indent_style

    @Slot(str)
    def setJsonExportIndentStyle(self, value: str) -> None:
        if value not in _VALID_INDENT_STYLES or self._json_indent_style == value:
            return
        self._json_indent_style = value
        self.jsonExportFormatChanged.emit()
        self._save()

    @Property(int, notify=jsonExportFormatChanged)
    def jsonExportIndentSize(self) -> int:
        return self._json_indent_size

    @Property("QVariantList", constant=True)
    def jsonExportIndentSizeChoices(self) -> List[int]:
        return list(_JSON_INDENT_SIZE_CHOICES)

    @Slot(int)
    def setJsonExportIndentSize(self, value: int) -> None:
        clamped = max(_MIN_JSON_INDENT_SIZE, min(_MAX_JSON_INDENT_SIZE, value))
        if self._json_indent_size == clamped:
            return
        self._json_indent_size = clamped
        self.jsonExportFormatChanged.emit()
        self._save()

    @property
    def json_export_format(self) -> JsonExportFormat:
        """Python-only accessor for AppController — the current export format."""
        return JsonExportFormat(
            pretty=self._json_pretty,
            indent_style=self._json_indent_style,
            indent_size=self._json_indent_size,
        )

    # ── Python-only API (used by IndexWorker) ────────────────────────────────

    @Property(str, notify=duplicateSettingsChanged)
    def duplicateSettingsJson(self) -> str:
        return json.dumps(self._duplicate_settings.to_dict(), ensure_ascii=False)

    @Property(str, notify=duplicateSettingsErrorChanged)
    def duplicateSettingsError(self) -> str:
        return self._duplicate_settings_error

    @property
    def duplicate_settings(self) -> DuplicateSettings:
        return self._duplicate_settings

    @Slot(str)
    def setDuplicateSettings(self, serialized: str) -> None:
        try:
            settings = DuplicateSettings.from_dict(
                json.loads(serialized), require_complete=True
            )
        except (json.JSONDecodeError, ValueError) as exc:
            self._set_duplicate_settings_error(str(exc))
            return
        previous = self._duplicate_settings
        self._duplicate_settings = settings
        if not self._save():
            self._duplicate_settings = previous
            self._set_duplicate_settings_error(
                _("Could not save duplicate settings: {error}").format(error=self._last_save_error)
            )
            return
        self._set_duplicate_settings_error("")
        if settings != previous:
            self.duplicateSettingsChanged.emit()

    def _set_duplicate_settings_error(self, message: str) -> None:
        if self._duplicate_settings_error != message:
            self._duplicate_settings_error = message
            self.duplicateSettingsErrorChanged.emit()

    @Property(int, notify=recycleBinRetentionDaysChanged)
    def recycleBinRetentionDays(self) -> int:
        return self._recycle_bin_retention_days

    @property
    def recycle_bin_retention_days(self) -> int:
        return self._recycle_bin_retention_days

    @Property(str, notify=recycleBinRetentionErrorChanged)
    def recycleBinRetentionError(self) -> str:
        return self._recycle_bin_retention_error

    @staticmethod
    def _validate_recycle_bin_retention(value: object) -> int:
        if type(value) is not int or value not in (0, 7, 30, 90):
            raise ValueError(_("Retention must be 7, 30, 90 days or manual"))
        return value

    @Slot(int)
    def setRecycleBinRetentionDays(self, days: int) -> None:
        try:
            days = self._validate_recycle_bin_retention(days)
        except ValueError as exc:
            self._set_recycle_bin_retention_error(str(exc))
            return
        previous = self._recycle_bin_retention_days
        self._recycle_bin_retention_days = days
        if not self._save():
            self._recycle_bin_retention_days = previous
            self._set_recycle_bin_retention_error(
                _("Could not save Recycle Bin retention: {error}").format(error=self._last_save_error)
            )
            return
        self._set_recycle_bin_retention_error("")
        if days != previous:
            self.recycleBinRetentionDaysChanged.emit()

    def _set_recycle_bin_retention_error(self, message: str) -> None:
        if message != self._recycle_bin_retention_error:
            self._recycle_bin_retention_error = message
            self.recycleBinRetentionErrorChanged.emit()

    @property
    def blacklist_patterns(self) -> List[str]:
        """Return the raw pattern list for use in the indexing layer."""
        return list(self._blacklist)

    # ── Persistence ──────────────────────────────────────────────────────────

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(data.get("workerCount"), int):
                self._worker_count = max(_MIN_WORKERS, min(_MAX_WORKERS, data["workerCount"]))
            if isinstance(data.get("blacklist"), list):
                self._blacklist = [str(p) for p in data["blacklist"] if p]
            if isinstance(data.get("previewMaxSize"), int) and data["previewMaxSize"] in _PREVIEW_SIZE_CHOICES:
                self._preview_max_size = data["previewMaxSize"]
            if isinstance(data.get("libvipsExtensions"), list):
                loaded_extensions: List[str] = []
                for value in data["libvipsExtensions"]:
                    extension = normalize_vips_extension(str(value))
                    if extension is not None and extension not in loaded_extensions:
                        loaded_extensions.append(extension)
                self._libvips_extensions = loaded_extensions
            if isinstance(data.get("sortBy"), str) and data["sortBy"] in _VALID_SORTS:
                self._sort_by = data["sortBy"]
            if isinstance(data.get("language"), str) and data["language"] in {c for c, _ in available_languages()}:
                self._language = data["language"]
                apply_language(self._language)
            if isinstance(data.get("aiEnabled"), bool):
                self._ai_enabled = data["aiEnabled"] and _AI_FEATURE_SUPPORTED
            if isinstance(data.get("gpuAccelerationEnabled"), bool):
                self._gpu_acceleration_enabled = (
                    data["gpuAccelerationEnabled"]
                    and _AI_FEATURE_SUPPORTED
                    and ai_device.is_gpu_available()
                )
            ai_device.set_gpu_enabled(self._gpu_acceleration_enabled)
            if isinstance(data.get("gpuConsentBackends"), list):
                self._gpu_consent_backends = {
                    str(b) for b in data["gpuConsentBackends"] if isinstance(b, str)
                }
            if isinstance(data.get("taggingEnabled"), bool):
                self._tagging_enabled = data["taggingEnabled"]
            if isinstance(data.get("autoRepairDerivativeTags"), bool):
                self._auto_repair_derivative_tags = data["autoRepairDerivativeTags"]
            if isinstance(data.get("writeDescriptionToXpComment"), bool):
                self._write_description_to_xpcomment = data["writeDescriptionToXpComment"]
            raw_flavours = data.get("derivativeExportFlavours")
            if isinstance(raw_flavours, list):
                try:
                    flavours = [
                        DerivativeExportFlavour.from_dict(value)
                        for value in raw_flavours
                    ]
                    flavour_ids = [flavour.flavour_id for flavour in flavours]
                    if len(flavour_ids) != len(set(flavour_ids)):
                        raise ValueError("flavour IDs must be unique")
                    self._derivative_export_flavours = flavours
                except ValueError:
                    pass
            if isinstance(data.get("jsonExportPretty"), bool):
                self._json_pretty = data["jsonExportPretty"]
            if data.get("jsonExportIndentStyle") in _VALID_INDENT_STYLES:
                self._json_indent_style = data["jsonExportIndentStyle"]
            if isinstance(data.get("jsonExportIndentSize"), int):
                self._json_indent_size = max(
                    _MIN_JSON_INDENT_SIZE,
                    min(_MAX_JSON_INDENT_SIZE, data["jsonExportIndentSize"]),
                )
            if isinstance(data.get("mcpEnabled"), bool):
                self._mcp_enabled = data["mcpEnabled"]
            if isinstance(data.get("mcpHost"), str) and data["mcpHost"].strip():
                self._mcp_host = data["mcpHost"].strip()
            if isinstance(data.get("mcpPort"), int):
                self._mcp_port = max(
                    _MIN_MCP_PORT,
                    min(_MAX_MCP_PORT, data["mcpPort"]),
                )
            if "duplicateSettings" in data:
                try:
                    self._duplicate_settings = DuplicateSettings.from_dict(data["duplicateSettings"])
                except ValueError as exc:
                    self._duplicate_settings_error = str(exc)
            legacy_duplicates = data.get("duplicateSettings", {})
            legacy_retention = (
                legacy_duplicates.get("retentionDays", 30)
                if isinstance(legacy_duplicates, dict) else 30
            )
            try:
                self._recycle_bin_retention_days = self._validate_recycle_bin_retention(
                    data.get("recycleBinRetentionDays", legacy_retention)
                )
            except ValueError as exc:
                self._recycle_bin_retention_error = str(exc)
        except Exception:
            pass  # corrupt/missing file — use defaults

    def _save(self) -> bool:
        temporary_path: Path | None = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            serialized = json.dumps(
                {
                    "workerCount": self._worker_count,
                    "blacklist": self._blacklist,
                    "previewMaxSize": self._preview_max_size,
                    "libvipsExtensions": self._libvips_extensions,
                    "sortBy": self._sort_by,
                    "language": self._language,
                    "aiEnabled": self._ai_enabled,
                    "gpuAccelerationEnabled": self._gpu_acceleration_enabled,
                    "gpuConsentBackends": sorted(self._gpu_consent_backends),
                    "taggingEnabled": self._tagging_enabled,
                    "autoRepairDerivativeTags": self._auto_repair_derivative_tags,
                    "writeDescriptionToXpComment": self._write_description_to_xpcomment,
                    "derivativeExportFlavours": [
                        flavour.to_dict()
                        for flavour in self._derivative_export_flavours
                    ],
                    "jsonExportPretty": self._json_pretty,
                    "jsonExportIndentStyle": self._json_indent_style,
                    "jsonExportIndentSize": self._json_indent_size,
                    "mcpEnabled": self._mcp_enabled,
                    "mcpHost": self._mcp_host,
                    "mcpPort": self._mcp_port,
                    "duplicateSettings": self._duplicate_settings.to_dict(),
                    "recycleBinRetentionDays": self._recycle_bin_retention_days,
                },
                indent=2,
            )
            temporary_path = self._path.with_name(
                f".{self._path.name}.{uuid.uuid4().hex}.tmp"
            )
            temporary_path.write_text(serialized, encoding="utf-8")
            os.replace(temporary_path, self._path)
            self._last_save_error = ""
            return True
        except Exception as exc:  # noqa: BLE001 — settings writes are best-effort
            self._last_save_error = str(exc)
            return False
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
