"""pytest-qt integration tests for AppController.

Each test opens the full QML window, drives it through the controller, and
pauses long enough for the window to be visible on screen.

Run with:
    pytest tests/ui/ -v -s
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from threading import Event, Thread, get_ident
from types import SimpleNamespace
from typing import Generator

import pytest
from PIL import Image
from PySide6.QtCore import Q_ARG, QCoreApplication, QMetaObject, QObject, QPoint, QPointF, QThread, Qt, QUrl
from PySide6.QtGui import QWheelEvent
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtQml import QQmlApplicationEngine, qmlEngine
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from exif_turbo.config import database_data_dir
from exif_turbo.data.duplicate_review_repository import (
    DuplicateReviewRepository, ReviewFile, SavedReviewGroup,
)
from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.models.image_sidecar import ImageSidecar, SidecarSource
from exif_turbo.models.image_tag import ImageTag, TagProvenance
from exif_turbo.tagging.sidecar_repository import FilesystemSidecarRepository
from exif_turbo.ui.models.checked_filter_proxy_model import CheckedFilterProxyModel
from exif_turbo.ui.models.exif_list_model import ExifListModel
from exif_turbo.ui.models.folder_list_model import FolderListModel
from exif_turbo.ui.models.search_list_model import SearchListModel
from exif_turbo.ui.models.settings_model import SettingsModel
from exif_turbo.ui.providers.preview_image_provider import PreviewImageProvider
from exif_turbo.ui.providers.raw_image_provider import RawImageProvider
from exif_turbo.ui.view_models.app_controller import AppController
from exif_turbo.ui.workers.ai_search_worker import AiSearchWorker
from exif_turbo.ui.workers.bulk_op_worker import BulkOpWorker
from exif_turbo.ui.workers.image_set_membership_worker import ImageSetMembershipWorker
from tests.ui.test_feature_translated_layout import _CatalogTranslator, catalog_translator
from tests.ui.test_duplicates_page import _find_visual_item

# How long to leave the window visible between steps (ms).
_PAUSE_MS = 700
_TEST_PASSWORD = "test-controller-passphrase"

_QML_PATH = (
    Path(__file__).resolve().parents[2]
    / "src" / "exif_turbo" / "ui" / "qml" / "Main.qml"
)

# Five cameras with distinct makes so tests can filter each group.
_CAMERAS = [
    ("canon_r5.jpg",  "Canon",     "EOS R5",      "2024:01:15 10:30:00"),
    ("nikon_z9.jpg",  "Nikon",     "Z 9",         "2024:02:20 14:00:00"),
    ("sony_a7iv.jpg", "Sony",      "A7 IV",       "2024:03:10 08:45:00"),
    ("canon_5d.jpg",  "Canon",     "5D Mark IV",  "2024:04:05 16:20:00"),
    ("fuji_xt5.jpg",  "Fujifilm",  "X-T5",        "2024:05:01 11:00:00"),
]
_COLORS = [
    (220,  50,  50),
    ( 50, 100, 200),
    (200,  50, 100),
    ( 50, 200, 100),
    (180, 120,  30),
]


def test_hybrid_mode_button_opens_browse_all_and_relevance_sort(
    qtbot: QtBot, window: tuple[AppController, SearchListModel, QQuickWindow]
) -> None:
    controller, model, root = window
    controller.unlock(_TEST_PASSWORD)
    qtbot.waitUntil(
        lambda: not controller.isLocked and not controller.isSearching
        and controller.totalResults == 5,
        timeout=10000,
    )
    controller.setAiEnabled(True)
    button = root.findChild(QQuickItem, "hybridSearchModeButton")
    assert button is not None
    overlay = root.findChild(QQuickItem, "searchBusyOverlay")
    assert overlay is not None
    qtbot.waitUntil(lambda: button.isVisible() and button.width() > 0 and not overlay.isVisible())

    center = button.mapToScene(QPointF(button.width() / 2, button.height() / 2))
    QTest.mouseMove(root, QPoint(int(center.x()), int(center.y())))
    qtbot.waitUntil(lambda: bool(button.property("hovered")))
    QTest.mouseClick(
        root, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        QPoint(int(center.x()), int(center.y())),
    )
    qtbot.waitUntil(
        lambda: controller.isHybridSearchMode and not controller.isSearching
        and controller.totalResults == 5,
        timeout=10000,
    )

    assert model.rowCount() == 5
    assert controller.hybridSortBy == ""
    sort_combo = root.findChild(QQuickItem, "sortCombo")
    assert sort_combo is not None and sort_combo.isVisible()


def test_hybrid_view_buttons_save_and_restore_search_state(
    qtbot: QtBot, window: tuple[AppController, SearchListModel, QQuickWindow]
) -> None:
    controller, _, root = window
    controller.unlock(_TEST_PASSWORD)
    qtbot.waitUntil(
        lambda: not controller.isLocked and not controller.isSearching
        and controller.totalResults == 5,
        timeout=10000,
    )
    controller.setAiEnabled(True)
    controller.setHybridSearchMode(True)
    search_field = root.findChild(QQuickItem, "searchField")
    assert search_field is not None
    search_field.setProperty("text", 'tags:="wildlife"')
    controller.hybridSearch('tags:="wildlife"', "broad")
    qtbot.waitUntil(lambda: not controller.isSearching, timeout=10000)
    set_id = controller.createImageSet("Hybrid view")
    tab_bar = root.findChild(QQuickItem, "mainTabBar")
    sets_page = root.findChild(QQuickItem, "setsPage")
    assert tab_bar is not None and sets_page is not None
    tab_bar.setProperty("currentIndex", 2)
    sets_page.setProperty("selectedSetId", set_id)

    def click(name: str) -> None:
        button = root.findChild(QQuickItem, name)
        assert button is not None
        qtbot.waitUntil(lambda: button.isVisible() and button.isEnabled(), timeout=10000)
        def hover() -> bool:
            center = button.mapToScene(QPointF(button.width() / 2, button.height() / 2))
            QTest.mouseMove(root, QPoint(int(center.x()), int(center.y())))
            return bool(button.property("hovered"))

        qtbot.waitUntil(hover, timeout=10000)
        center = button.mapToScene(QPointF(button.width() / 2, button.height() / 2))
        position = QPoint(int(center.x()), int(center.y()))
        QTest.mouseClick(root, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, position)

    click("saveHybridSearchViewButton")
    controller.setHybridSearchMode(False)
    controller.search("")
    qtbot.waitUntil(lambda: not controller.isSearching, timeout=10000)
    click("restoreHybridSearchViewButton")
    qtbot.waitUntil(
        lambda: controller.isHybridSearchMode and not controller.isSearching
        and tab_bar.property("currentIndex") == 0,
        timeout=10000,
    )

    search_field = root.findChild(QQuickItem, "searchField")
    assert search_field is not None
    assert search_field.property("text") == 'tags:="wildlife"'
    assert controller.hybridPrecision == "broad"
    assert root.property("_aiSearchPrecision") == "broad"


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def demo_db(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Real indexed DB with five camera images; created once for the whole module."""
    base = tmp_path_factory.mktemp("ui_demo")
    img_dir = base / "images"
    img_dir.mkdir()

    repo = ImageIndexRepository(base / "demo.db", key=_TEST_PASSWORD)
    for (fname, make, model, date), color in zip(_CAMERAS, _COLORS):
        img_path = img_dir / fname
        Image.new("RGB", (32, 32), color=color).save(str(img_path), format="JPEG")
        stat = img_path.stat()
        metadata = {
            "FileName": fname,
            "Make": make,
            "Model": model,
            "DateTimeOriginal": date,
        }
        text = f"{fname} {make} {model} {date}"
        repo.upsert_image(
            str(img_path), fname, stat.st_mtime, stat.st_size, metadata, text
        )

    repo.commit()
    repo.close()
    return base / "demo.db", base


@pytest.fixture
def window(
    qtbot: QtBot,
    demo_db: tuple[Path, Path],
    tmp_path: Path,
) -> Generator[tuple[AppController, SearchListModel, QQuickWindow], None, None]:
    """Load the full QML window backed by the demo DB; one fresh window per test."""
    template_db, base = demo_db
    db_path = tmp_path / template_db.name
    shutil.copy2(template_db, db_path)

    search_model = SearchListModel(cache_dir=base / "thumbs")
    exif_model = ExifListModel()
    folder_model = FolderListModel()
    settings_model = SettingsModel(base / "settings.json")
    controller = AppController(db_path, search_model, exif_model, folder_model)
    filter_proxy = CheckedFilterProxyModel()
    filter_proxy.setSourceModel(search_model)
    controller.set_filter_proxy(filter_proxy)

    engine = QQmlApplicationEngine()
    engine.addImageProvider("preview", PreviewImageProvider())
    engine.addImageProvider("raw", RawImageProvider())
    ctx = engine.rootContext()
    ctx.setContextProperty("controller", controller)
    ctx.setContextProperty("searchModel", search_model)
    ctx.setContextProperty("filteredSearchModel", filter_proxy)
    ctx.setContextProperty("exifModel", exif_model)
    ctx.setContextProperty("folderListModel", folder_model)
    ctx.setContextProperty("settingsModel", settings_model)
    ctx.setContextProperty("thirdPartyLicensesHtml", "")
    ctx.setContextProperty("userManualUrl", "")
    engine.load(QUrl.fromLocalFile(str(_QML_PATH)))

    qtbot.waitUntil(lambda: bool(engine.rootObjects()), timeout=5000)
    root: QQuickWindow = engine.rootObjects()[0]  # type: ignore[assignment]
    root.setVisible(True)
    try:
        qtbot.waitExposed(root, timeout=3000)
    except Exception:
        qtbot.wait(100)

    yield controller, search_model, root

    controller.close()
    engine.deleteLater()
    qtbot.wait(200)


# ── Tests ─────────────────────────────────────────────────────────────────────


def test_recycle_bin_retention_control_saves_database_setting(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    engine = qmlEngine(root)
    assert engine is not None
    settings = engine.rootContext().contextProperty("settingsModel")
    assert isinstance(settings, SettingsModel)
    previous = settings.recycle_bin_retention_days
    settings.setRecycleBinRetentionDays(90)
    controller.unlock(_TEST_PASSWORD)
    qtbot.waitUntil(lambda: not controller.isLocked, timeout=10000)
    tab_bar = root.findChild(QQuickItem, "mainTabBar")
    retention = root.findChild(QObject, "settingsRecycleBinRetention")
    assert tab_bar is not None and retention is not None
    tab_bar.setProperty("currentIndex", 7)
    qtbot.waitUntil(lambda: retention.property("currentIndex") == 2)

    # Act
    retention.setProperty("currentIndex", 3)
    assert QMetaObject.invokeMethod(retention, "activated", Q_ARG(int, 3))

    # Assert
    assert settings.recycle_bin_retention_days == 0
    assert not settings.recycleBinRetentionError
    assert "retentionDays" not in json.loads(settings.duplicateSettingsJson)
    settings.setRecycleBinRetentionDays(previous)


@pytest.mark.parametrize("language", ["de", "fr", "it", "rm"])
def test_duplicate_settings_translated_and_visible_without_clipping(
    qtbot: QtBot, catalog_translator: _CatalogTranslator,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    engine = qmlEngine(root)
    assert engine is not None
    engine.retranslate()
    controller.unlock(_TEST_PASSWORD)
    qtbot.waitUntil(lambda: not controller.isLocked, timeout=10000)
    root.showNormal()
    root.resize(900, 600)
    tab_bar = root.findChild(QQuickItem, "mainTabBar")
    assert tab_bar is not None

    # Act
    tab_bar.setProperty("currentIndex", 7)
    settings = root.findChild(QQuickItem, "duplicateDetectionSettings")
    assert settings is not None
    qtbot.waitUntil(lambda: settings.isVisible() and settings.width() > 0)

    # Assert
    for name in (
        "duplicateScopeSettings", "duplicateDetectionSettings",
        "duplicateKeeperSettings", "recycleBinSettings",
    ):
        flow = root.findChild(QQuickItem, name)
        assert flow is not None and flow.isVisible()
        assert QMetaObject.invokeMethod(flow, "forceLayout")
        for item in flow.childItems():
            if item.isVisible() and item.width() > 0:
                assert item.x() + item.width() <= flow.width() + 1
                assert item.width() + 1 >= item.implicitWidth()
    for index in range(8):
        tab = _find_visual_item(root.contentItem(), f"mainTab-{index}")
        assert tab is not None
        assert tab.width() + 1 >= float(tab.property("implicitContentWidth"))
    last_tab = _find_visual_item(root.contentItem(), "mainTab-7")
    assert last_tab is not None
    qtbot.waitUntil(
        lambda: last_tab.mapToItem(tab_bar, QPointF(0, 0)).x() + last_tab.width() <= tab_bar.width() + 1,
        timeout=3000,
    )
    position = last_tab.mapToItem(tab_bar, QPointF(0, 0))
    assert position.x() >= -1
    assert position.x() + last_tab.width() <= tab_bar.width() + 1
    assert catalog_translator.translate("", "Exact copies") in [
        item.property("text") for item in settings.childItems()
    ]
    exact = root.findChild(QQuickItem, "duplicateExactSetting")
    assert exact is not None
    before = bool(exact.property("checked"))
    assert QMetaObject.invokeMethod(exact, "click")
    qtbot.waitUntil(lambda: bool(exact.property("checked")) != before)
    assert QMetaObject.invokeMethod(exact, "click")
    qtbot.waitUntil(lambda: bool(exact.property("checked")) == before)


def test_settings_model_released_at_shutdown_duplicate_bindings_no_warnings(
    qtbot: QtBot, window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    engine = qmlEngine(root)
    assert engine is not None
    controller.unlock(_TEST_PASSWORD)
    qtbot.waitUntil(lambda: not controller.isLocked, timeout=10000)
    tab_bar = root.findChild(QQuickItem, "mainTabBar")
    assert tab_bar is not None
    tab_bar.setProperty("currentIndex", 7)
    qtbot.waitUntil(lambda: root.findChild(QQuickItem, "duplicateExactSetting") is not None)
    warnings: list[str] = []
    engine.warnings.connect(lambda errors: warnings.extend(error.toString() for error in errors))

    # Act
    engine.rootContext().setContextProperty("settingsModel", None)
    qtbot.wait(50)

    # Assert
    assert [warning for warning in warnings if "duplicateSettings" in warning] == []


def test_duplicates_tab_after_database_reopened_reloads_saved_review(
    qtbot: QtBot, window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    controller.unlock(_TEST_PASSWORD)
    qtbot.waitUntil(lambda: not controller.isLocked, timeout=10000)
    root.findChild(QQuickItem, "mainTabBar").setProperty("currentIndex", root.property("duplicatesTab"))
    qtbot.waitUntil(lambda: root.property("_duplicatesInitialized") is True, timeout=5000)
    duplicates = controller._duplicates
    assert controller._repo is not None and controller._folder_repo is not None

    # Act
    duplicates.detach()
    duplicates.attach(controller._repo, controller._folder_repo, _TEST_PASSWORD)

    # Assert
    assert root.property("_duplicatesInitialized") is False
    qtbot.waitUntil(lambda: root.property("_duplicatesInitialized") is True, timeout=5000)


def test_duplicate_busy_overlay_blocks_input_and_shows_progress_after_delay(
    qtbot: QtBot, window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    controller.unlock(_TEST_PASSWORD)
    qtbot.waitUntil(lambda: not controller.isLocked and not controller.isSearching, timeout=10000)
    duplicates = controller._duplicates
    popup = root.findChild(QObject, "duplicateBusyOverlay")
    pane = root.findChild(QQuickItem, "duplicateProgressPane")
    assert popup is not None and pane is not None
    assert not popup.property("visible")

    # Act
    duplicates._worker = object()  # type: ignore[assignment]
    duplicates.busyChanged.emit()
    qtbot.waitUntil(lambda: bool(popup.property("opened")), timeout=2000)
    shown_immediately = pane.isVisible()
    qtbot.waitUntil(pane.isVisible, timeout=5000)
    duplicates._worker = None
    duplicates.busyChanged.emit()

    # Assert
    assert popup.property("modal") is True
    assert not shown_immediately
    qtbot.waitUntil(lambda: not popup.property("visible"), timeout=2000)
    assert not pane.isVisible()


def test_duplicate_busy_overlay_shows_step_counts_time_and_found_groups(
    qtbot: QtBot, window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    controller.unlock(_TEST_PASSWORD)
    qtbot.waitUntil(lambda: not controller.isLocked and not controller.isSearching, timeout=10000)
    duplicates = controller._duplicates
    pane = root.findChild(QQuickItem, "duplicateProgressPane")
    assert pane is not None
    duplicates._worker = object()  # type: ignore[assignment]
    duplicates._steps = ("exact", "likely")
    duplicates.busyChanged.emit()
    qtbot.waitUntil(pane.isVisible, timeout=5000)

    # Act
    duplicates._stage, duplicates._done, duplicates._total = "likely", 1234, 5000
    duplicates._groups_found, duplicates._remaining = 7, 95
    assert controller._repo is not None
    reviews = DuplicateReviewRepository(controller._repo)
    members = [ReviewFile(f"{name}.jpg", name * 64, None) for name in "abcde"]
    groups = []
    for pair in (members[:2], members[1:3]):
        review = reviews.get_or_create("visual", pair, pair[0].path)
        groups.append(SavedReviewGroup(review, tuple(pair)))
    exact = reviews.get_or_create("exact", members[3:], members[3].path)
    groups.append(SavedReviewGroup(exact, tuple(members[3:])))
    duplicates.model.set_groups(groups)
    duplicates.progressChanged.emit()
    qtbot.wait(50)

    # Assert
    def text(name: str) -> str:
        label = root.findChild(QQuickItem, name)
        assert label is not None
        return str(label.property("text"))

    assert text("duplicateProgressStep") == "Step 2 of 2"
    assert text("duplicateProgressStage") == "Comparing similar images…"
    assert re.fullmatch(r"1\D?234 of 5\D?000 files \(24%\)", text("duplicateProgressCount"))
    assert text("duplicateProgressTime").endswith("about 1:35 left in this step")
    assert text("duplicateProgressGroups") == (
        "Matches: 2 · Similar groups: 1\nExact groups: 1 · Unique files: 5 (provisional)"
    )
    duplicates._worker = None
    duplicates._steps = ()
    duplicates.busyChanged.emit()


def test_maintenance_completion_keeps_worker_alive_until_native_join(
    qtbot: QtBot, tmp_path: Path,
) -> None:
    # Arrange
    controller = AppController(tmp_path / "maintenance.db",
                               SearchListModel(cache_dir=tmp_path / "thumbs"),
                               ExifListModel(), FolderListModel())
    held_during_join: list[bool] = []

    class RecordingThread(QThread):
        def wait(self, *args: object) -> bool:
            held_during_join.append(controller._maint_worker is self)
            return True

    worker = RecordingThread()
    controller._maint_worker = worker  # type: ignore[assignment]

    # Act
    controller._clear_maint_busy()

    # Assert
    assert held_during_join == [True]
    assert controller._maint_worker is None
    controller.close()


@pytest.mark.parametrize("outcome", ["finished", "failed", "canceled"])
def test_bulk_completion_keeps_worker_alive_until_native_join(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str,
) -> None:
    # Arrange
    controller = AppController(
        tmp_path / "bulk.db", SearchListModel(cache_dir=tmp_path / "thumbs"),
        ExifListModel(), FolderListModel(),
    )
    joining = Event()
    release = Event()
    held_during_join: list[bool] = []
    workers: list[BulkOpWorker] = []

    class DelayedBulkWorker(BulkOpWorker):
        def run(self) -> None:
            if outcome == "finished":
                self.finished.emit()
            elif outcome == "failed":
                self.failed.emit("test failure")
            else:
                self.canceled.emit()
            release.wait(5)

        def wait(self, *args: object) -> bool:
            held_during_join.append(controller._bulk_worker is self)
            joining.set()
            return super().wait()

    def create_worker(*args: object, **kwargs: object) -> DelayedBulkWorker:
        worker = DelayedBulkWorker(*args, **kwargs)  # type: ignore[arg-type]
        workers.append(worker)
        return worker

    monkeypatch.setattr("exif_turbo.ui.view_models.app_controller.BulkOpWorker", create_worker)
    releaser = Thread(target=lambda: (joining.wait(2), release.set()))
    releaser.start()
    try:
        # Act
        controller._start_bulk_op("select_all", "Selecting")
        qtbot.waitUntil(lambda: not controller.isBusy, timeout=5000)
        releaser.join(timeout=5)

        # Assert
        assert held_during_join == [True]
        assert controller._bulk_worker is None
    finally:
        release.set()
        releaser.join(timeout=5)
        for worker in workers:
            worker.wait()
        controller.close()


def test_unlock_shows_all_images(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, search_model, _ = window

    # Act
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    qtbot.wait(_PAUSE_MS)

    # Assert
    assert not controller.isLocked
    assert controller.totalResults == 5
    assert search_model.rowCount() == 5


def test_unlock_existing_database_leaves_obsolete_ai_artifacts_untouched(
    qtbot: QtBot, tmp_path: Path,
) -> None:
    # Arrange
    db_path = tmp_path / "existing.db"
    ImageIndexRepository(db_path, key=_TEST_PASSWORD).close()
    old_index = database_data_dir(db_path) / "ai_index.faiss.enc"
    old_index.parent.mkdir(parents=True, exist_ok=True)
    original = b"obsolete-ai-index"
    old_index.write_bytes(original)
    controller = AppController(db_path, SearchListModel(cache_dir=tmp_path / "thumbs"),
                               ExifListModel(), FolderListModel())

    # Act
    controller._do_unlock(_TEST_PASSWORD)

    # Assert
    assert not controller.isLocked
    assert old_index.read_bytes() == original
    controller.close()


def test_close_unlocked_controller_releases_password(qtbot: QtBot, tmp_path: Path) -> None:
    # Arrange
    controller = AppController(tmp_path / "index.db", SearchListModel(cache_dir=tmp_path / "thumbs"),
                               ExifListModel(), FolderListModel())
    controller._do_unlock(_TEST_PASSWORD)

    # Act
    controller.close()

    # Assert
    assert controller._key == ""
    assert controller.isLocked


def test_unlock_rejects_empty_password(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    # Arrange
    db_path = tmp_path / "new.db"
    controller = AppController(
        db_path,
        SearchListModel(cache_dir=tmp_path / "thumbs"),
        ExifListModel(),
        FolderListModel(),
        allow_plaintext_db=False,
    )

    # Act
    controller.unlock("")

    # Assert
    assert controller.isLocked
    assert controller.unlockError != ""
    assert not db_path.exists()
    controller.close()


def test_main_menu_disabled_during_blocking_busy_operation(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    main_menu = root.findChild(QObject, "mainMenuBar")
    assert main_menu is not None
    assert bool(main_menu.property("enabled"))

    # Act
    controller._is_busy = True
    controller.isBusyChanged.emit()
    qtbot.waitUntil(lambda: not bool(main_menu.property("enabled")))

    controller._is_busy = False
    controller.isBusyChanged.emit()

    # Assert
    qtbot.waitUntil(lambda: bool(main_menu.property("enabled")))


def test_selection_and_action_menu_entries_disabled_outside_search_browse(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    tab_bar = root.findChild(QObject, "mainTabBar")
    action_names = [
        "selectAllAction",
        "deselectAllAction",
        "invertSelectionAction",
        "selectMissingThumbnailsAction",
        "exportJsonAction",
        "derivativeResultsAction",
        "derivativeMarkedAction",
        "deleteMarkedAction",
    ]
    actions = [root.findChild(QObject, name) for name in action_names]
    assert tab_bar is not None
    assert all(action is not None for action in actions)

    # Act
    tab_bar.setProperty("currentIndex", 2)

    # Assert
    qtbot.waitUntil(
        lambda: all(not bool(action.property("enabled")) for action in actions)
    )

    for tab_index in (0, 1):
        tab_bar.setProperty("currentIndex", tab_index)
        qtbot.waitUntil(
            lambda: bool(root.findChild(QObject, "selectAllAction").property("enabled"))
            and bool(root.findChild(QObject, "exportJsonAction").property("enabled"))
        )


def test_sets_actions_follow_selected_set_and_preserve_search_scope(
    qtbot: QtBot,
    demo_db: tuple[Path, Path],
    tmp_path: Path,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    assert controller._repo is not None
    image_paths = [str(demo_db[1] / "images" / camera[0]) for camera in _CAMERAS]
    first_id = controller.createImageSet("First action scope")
    second_id = controller.createImageSet("Second action scope")
    controller._repo.add_images_to_set(first_id, [image_paths[0]])
    controller._repo.add_images_to_set(second_id, [image_paths[2]])
    controller._repo.clear_all_marks()
    controller._repo.mark_images(image_paths[:2], True)
    controller._query_text = "unrelated search"
    controller._search_image_set_id = first_id
    tab_bar = root.findChild(QObject, "mainTabBar")
    sets_page = root.findChild(QObject, "setsPage")
    export_action = root.findChild(QObject, "exportJsonAction")
    delete_action = root.findChild(QObject, "deleteMarkedAction")
    assert tab_bar is not None
    assert sets_page is not None
    assert export_action is not None
    assert delete_action is not None

    # Act / Assert
    tab_bar.setProperty("currentIndex", 2)
    sets_page.setProperty("selectedSetId", first_id)
    qtbot.waitUntil(lambda: controller.actionMarkedCount == 1)
    assert controller.actionImageCount == 1
    assert bool(export_action.property("enabled"))
    assert bool(delete_action.property("enabled"))
    sets_page.setProperty("selectedSetId", second_id)
    qtbot.waitUntil(lambda: controller._action_image_set_id == second_id)
    assert controller.actionMarkedCount == 0
    assert bool(export_action.property("enabled"))
    assert not bool(delete_action.property("enabled"))
    qtbot.waitUntil(lambda: "Second action scope" in str(export_action.property("text")))
    controller.renameImageSet(second_id, "Renamed action scope")
    qtbot.waitUntil(lambda: "Renamed action scope" in str(export_action.property("text")))
    output_path = tmp_path / "selected-set.json"
    controller.exportMarkedMetadataJson(QUrl.fromLocalFile(str(output_path)).toString())
    qtbot.waitUntil(lambda: not controller.isBusy, timeout=5000)
    assert [record["path"] for record in json.loads(output_path.read_text())] == [image_paths[2]]
    sets_page.setProperty("selectedSetId", -1)
    qtbot.waitUntil(lambda: not bool(export_action.property("enabled")))
    assert controller.actionImageCount == 0
    assert not bool(delete_action.property("enabled"))
    tab_bar.setProperty("currentIndex", 0)
    qtbot.waitUntil(lambda: controller._action_image_set_id is None)
    assert controller._search_image_set_id == first_id
    assert "Renamed action scope" not in str(export_action.property("text"))


@pytest.fixture
def ai_search_window(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[AppController, SearchListModel, QQuickWindow, list[str]]:
    """Main window showing a completed AI search for "forest"."""
    controller, model, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    assert controller._repo is not None
    rows = list(reversed(controller._repo.search_images("", 2, 0)))

    def emit_ai_results(worker: AiSearchWorker) -> None:
        worker.results_ready.emit(rows, len(rows), [], worker._serial)

    monkeypatch.setattr(AiSearchWorker, "run", emit_ai_results)
    toolbar = root.findChild(QObject, "searchToolbar")
    assert toolbar is not None
    toolbar.aiSearchModeRequested.emit(True)
    toolbar.setProperty("queryText", "forest")
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
        toolbar.searchRequested.emit("forest")
    return controller, model, root, [row[1] for row in rows]


def test_sets_current_results_round_trip_keeps_ai_search_without_restore(
    qtbot: QtBot,
    ai_search_window: tuple[AppController, SearchListModel, QQuickWindow, list[str]],
) -> None:
    # Arrange
    controller, model, root, ai_paths = ai_search_window
    toolbar = root.findChild(QObject, "searchToolbar")
    tab_bar = root.findChild(QObject, "mainTabBar")
    create_button = root.findChild(QObject, "createImageSetButton")
    create_dialog = root.findChild(QObject, "createSetDialog")
    name_field = root.findChild(QObject, "createSetNameField")
    confirm_button = root.findChild(QObject, "confirmCreateSetButton")
    target_scope = root.findChild(QObject, "imageSetTargetScope")
    add_button = root.findChild(QObject, "addImageSetMembersButton")
    sets_page = root.findChild(QObject, "setsPage")
    assert toolbar is not None
    assert tab_bar is not None
    assert create_button is not None
    assert create_dialog is not None
    assert name_field is not None
    assert confirm_button is not None
    assert target_scope is not None
    assert add_button is not None
    assert sets_page is not None
    assert controller._repo is not None
    set_ids: list[int] = []

    # Act
    for name in ("First AI set", "Second AI set"):
        tab_bar.setProperty("currentIndex", 2)
        create_button.clicked.emit()
        qtbot.waitUntil(lambda: bool(create_dialog.property("visible")))
        name_field.setProperty("text", name)
        confirm_button.clicked.emit()
        set_ids.append(int(sets_page.property("selectedSetId")))
        target_scope.setProperty("currentIndex", 2)
        with qtbot.waitSignal(controller.imageSetOperationChanged, timeout=5000):
            add_button.clicked.emit()
        qtbot.waitUntil(lambda: not controller.imageSetOperationRunning, timeout=5000)
        with qtbot.assertNotEmitted(controller.totalResultsChanged, wait=300):
            tab_bar.setProperty("currentIndex", 0)

    # Assert
    for set_id in set_ids:
        members = controller._repo.get_image_set_members(set_id, limit=100)
        assert {member["path"] for member in members} == set(ai_paths)
    assert root.property("_restoreSearchPosition") is False
    assert toolbar.property("queryText") == "forest"
    assert controller.isAiSearchMode
    assert [model.get_path(row) for row in range(model.rowCount())] == ai_paths


def test_browse_then_sets_then_search_restores_saved_ai_search(
    qtbot: QtBot,
    ai_search_window: tuple[AppController, SearchListModel, QQuickWindow, list[str]],
) -> None:
    # Arrange
    controller, model, root, ai_paths = ai_search_window
    toolbar = root.findChild(QObject, "searchToolbar")
    tab_bar = root.findChild(QObject, "mainTabBar")
    assert toolbar is not None
    assert tab_bar is not None
    tab_bar.setProperty("currentIndex", 1)
    tab_bar.setProperty("currentIndex", 2)

    # Act
    tab_bar.setProperty("currentIndex", 0)

    # Assert
    assert controller.hasSearchStateSnapshot is False
    assert toolbar.property("queryText") == "forest"
    assert controller.isAiSearchMode
    assert [model.get_path(row) for row in range(model.rowCount())] == ai_paths


def test_sets_tab_displays_and_manages_database_sets(
    qtbot: QtBot,
    tmp_path: Path,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    set_id = controller.createImageSet("Family")
    tab_bar = root.findChild(QObject, "mainTabBar")
    sets_page = root.findChild(QObject, "setsPage")
    assert set_id > 0
    assert tab_bar is not None
    assert sets_page is not None

    # Act
    tab_bar.setProperty("currentIndex", 2)
    qtbot.waitUntil(lambda: bool(sets_page.property("visible")))
    edit_filter_button = root.findChild(QObject, "editSetFilterButton")
    filter_dialog = root.findChild(QObject, "imageSetFilterDialog")
    assert edit_filter_button is not None
    assert filter_dialog is not None
    edit_filter_button.clicked.emit()
    qtbot.waitUntil(lambda: bool(filter_dialog.property("visible")))
    filter_root = root.findChild(QObject, "imageSetFilterRoot")
    assert filter_root is not None
    filter_root.setProperty(
        "value",
        {
            "op": "and",
            "conditions": [
                {
                    "op": "or",
                    "conditions": [
                        {"field": "text", "operator": "matches", "value": "wildlife"}
                    ],
                }
            ],
        },
    )
    filter_tree = filter_root.property("value")
    assert filter_tree["conditions"][0]["op"] == "or"
    child_repeater = filter_root.findChild(QObject, "imageSetFilterChildRepeater")
    assert child_repeater is not None
    assert child_repeater.property("count") == 1
    filter_dialog.reject()
    image_path = str(tmp_path / "marked.jpg")
    assert controller._repo is not None
    controller._repo.upsert_image(image_path, "marked.jpg", 1.0, 100, {}, "marked")
    controller._repo.mark_image(image_path, True)
    started = controller.changeImageSetMembers(set_id, "marked", True)
    qtbot.waitUntil(lambda: not controller.imageSetOperationRunning, timeout=5000)
    filter_saved = controller.setImageSetFilterJson(
        set_id,
        '{"op":"and","conditions":[{"field":"text","operator":"matches","value":"marked"}]}',
    )
    reapply_started = controller.reapplyImageSetFilter(set_id, "replace", False)
    qtbot.waitUntil(lambda: not controller.imageSetOperationRunning, timeout=5000)
    reapply_progress_total = controller.imageSetOperationProgressTotal
    empty_dialog = root.findChild(QObject, "emptyReplaceDialog")
    assert empty_dialog is not None
    empty_filter_saved = controller.setImageSetFilterJson(
        set_id,
        '{"op":"and","conditions":[{"field":"text","operator":"matches","value":"no-such-image"}]}',
    )
    with qtbot.waitSignal(
        controller.imageSetEmptyReplaceConfirmationRequired, timeout=5000
    ):
        empty_replace_started = controller.reapplyImageSetFilter(
            set_id, "replace", False
        )
    qtbot.waitUntil(lambda: not controller.imageSetOperationRunning, timeout=5000)
    qtbot.waitUntil(lambda: bool(empty_dialog.property("visible")), timeout=5000)
    members_before_confirm = controller.imageSetMembersJson(set_id, 10, 0)
    empty_dialog.reject()
    set_list = root.findChild(QQuickItem, "setList")
    rename_dialog = root.findChild(QObject, "renameSetDialog")
    rename_field = root.findChild(QObject, "renameSetNameField")
    confirm_rename_button = root.findChild(QObject, "confirmRenameSetButton")
    delete_dialog = root.findChild(QObject, "deleteSetDialog")
    assert set_list is not None

    def find_set_action(item: QQuickItem, object_name: str) -> QQuickItem | None:
        if item.objectName() == object_name:
            return item
        for child in item.childItems():
            found = find_set_action(child, object_name)
            if found is not None:
                return found
        return None

    rename_button = find_set_action(set_list, "setRowRenameButton")
    delete_button = find_set_action(set_list, "setRowDeleteButton")
    assert rename_button is not None
    assert delete_button is not None
    assert rename_dialog is not None
    assert rename_field is not None
    assert confirm_rename_button is not None
    assert delete_dialog is not None
    rename_button.clicked.emit()
    qtbot.waitUntil(lambda: bool(rename_dialog.property("visible")))
    rename_field.setProperty("text", "Family Photos")
    confirm_rename_button.clicked.emit()
    qtbot.waitUntil(lambda: not bool(rename_dialog.property("visible")))
    renamed = '"name": "Family Photos"' in controller.imageSetsJson
    delete_button = find_set_action(set_list, "setRowDeleteButton")
    assert delete_button is not None
    delete_button.clicked.emit()
    qtbot.waitUntil(lambda: bool(delete_dialog.property("visible")))
    set_existed_before_delete_confirmation = (
        '"id": ' + str(set_id) in controller.imageSetsJson
    )
    delete_dialog.accept()

    # Assert
    assert started is True
    assert filter_saved is True
    assert reapply_started is True
    assert empty_filter_saved is True
    assert empty_replace_started is True
    assert '"filename": "marked.jpg"' in members_before_confirm
    assert reapply_progress_total == 1
    assert renamed is True
    assert set_existed_before_delete_confirmation is True
    assert '"id": ' + str(set_id) not in controller.imageSetsJson


def test_sets_plus_button_creates_set_through_name_dialog(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    tab_bar = root.findChild(QObject, "mainTabBar")
    create_button = root.findChild(QObject, "createImageSetButton")
    create_dialog = root.findChild(QObject, "createSetDialog")
    name_field = root.findChild(QObject, "createSetNameField")
    confirm_button = root.findChild(QObject, "confirmCreateSetButton")
    assert tab_bar is not None
    assert create_button is not None
    assert create_dialog is not None
    assert name_field is not None
    assert confirm_button is not None

    # Act
    tab_bar.setProperty("currentIndex", 2)
    create_button.clicked.emit()
    qtbot.waitUntil(lambda: bool(create_dialog.property("visible")))
    name_field.setProperty("text", "Created from dialog")
    confirm_button.clicked.emit()

    # Assert
    qtbot.waitUntil(lambda: "Created from dialog" in controller.imageSetsJson)
    qtbot.waitUntil(lambda: not bool(create_dialog.property("visible")))


def test_sets_member_double_click_toggles_shared_tagging_drawer(
    qtbot: QtBot,
    demo_db: tuple[Path, Path],
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    set_id = controller.createImageSet("Tagging drawer set")
    target_set_id = controller.createImageSet("Other tagging target")
    image_path = str(demo_db[1] / "images" / _CAMERAS[0][0])
    assert controller._repo is not None
    controller._repo.add_images_to_set(set_id, [image_path])
    tab_bar = root.findChild(QObject, "mainTabBar")
    sets_page = root.findChild(QQuickItem, "setsPage")
    member_list = root.findChild(QQuickItem, "imageSetMemberList")
    tagging_button = root.findChild(QObject, "taggingWorkbenchButton")
    drawer = root.findChild(QObject, "taggingDrawer")
    copy_target = root.findChild(QObject, "copyTagsTarget")
    assert tab_bar is not None
    assert sets_page is not None
    assert member_list is not None
    assert tagging_button is not None
    assert drawer is not None
    assert copy_target is not None

    # Act / Assert
    tab_bar.setProperty("currentIndex", 2)
    sets_page.setProperty("selectedSetId", set_id)
    content = member_list.property("contentItem")
    qtbot.waitUntil(lambda: any(
        item.objectName() == "imageSetMemberDelegate" for item in content.childItems()
    ))
    delegate = next(
        item for item in content.childItems()
        if item.objectName() == "imageSetMemberDelegate"
    )
    delegate.doubleClicked.emit()
    qtbot.waitUntil(lambda: bool(drawer.property("opened")))
    assert controller.selectedSetMemberPath == image_path
    assert bool(delegate.property("highlighted"))
    assert bool(tagging_button.property("visible"))
    assert bool(drawer.property("hasSelection"))
    assert drawer.property("selectedFilename") == _CAMERAS[0][0]
    assert bool(drawer.property("setMode"))
    delegate.doubleClicked.emit()
    qtbot.waitUntil(lambda: not bool(drawer.property("opened")))
    assert controller.selectedSetMemberPath == image_path
    tagging_button.clicked.emit()
    qtbot.waitUntil(lambda: bool(drawer.property("opened")))
    copy_target.setProperty("currentIndex", 1)
    assert copy_target.property("currentValue") == "set"
    assert "Tagging drawer set" in str(copy_target.property("currentText"))
    for target_index in range(int(copy_target.property("count"))):
        copy_target.setProperty("currentIndex", target_index)
        if copy_target.property("currentValue") == f"set:{target_set_id}":
            break
    assert copy_target.property("currentValue") == f"set:{target_set_id}"
    assert "Other tagging target" in str(copy_target.property("currentText"))
    controller.renameImageSet(target_set_id, "Renamed tagging target")
    qtbot.waitUntil(lambda: "Renamed tagging target" in str(copy_target.property("currentText")))
    assert copy_target.property("currentValue") == f"set:{target_set_id}"
    qtbot.waitUntil(lambda: sets_page.width() < root.width() - 300)
    controller.removeImageSetMember(set_id, image_path)
    qtbot.waitUntil(lambda: not bool(drawer.property("hasSelection")))
    tab_bar.setProperty("currentIndex", 0)
    qtbot.waitUntil(lambda: not bool(drawer.property("opened")))
    tagging_button.clicked.emit()
    qtbot.waitUntil(lambda: bool(drawer.property("opened")))
    for target_index in range(int(copy_target.property("count"))):
        copy_target.setProperty("currentIndex", target_index)
        if copy_target.property("currentValue") == f"set:{target_set_id}":
            break
    assert copy_target.property("currentValue") == f"set:{target_set_id}"
    controller.deleteImageSet(target_set_id)
    qtbot.waitUntil(lambda: int(copy_target.property("currentIndex")) == -1)
    copy_button = root.findChild(QObject, "copyTagsButton")
    assert copy_button is not None
    assert not bool(copy_button.property("enabled"))


def _send_member_list_wheel(member_list: QQuickItem, window: QQuickWindow) -> None:
    scene_pos = member_list.mapToScene(
        QPointF(float(member_list.property("width")) / 2, float(member_list.property("height")) / 2)
    )
    global_pos = QPointF(window.x() + scene_pos.x(), window.y() + scene_pos.y())
    event = QWheelEvent(
        scene_pos,
        global_pos,
        QPoint(0, -3),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QCoreApplication.sendEvent(window, event)
    QCoreApplication.processEvents()


def test_sets_member_list_scrolls_and_navigates_across_pages(
    qtbot: QtBot,
    tmp_path: Path,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    set_id = controller.createImageSet("Keyboard navigation set")
    assert controller._repo is not None
    member_paths = [
        str(tmp_path / f"set_member_{index:03d}.jpg")
        for index in range(405)
    ]
    controller._repo.upsert_images_batch([
        (path, Path(path).name, float(index), 1, {}, Path(path).name, None, None)
        for index, path in enumerate(member_paths)
    ])
    assert controller._repo.add_images_to_set(set_id, member_paths) == 405

    tab_bar = root.findChild(QObject, "mainTabBar")
    sets_page = root.findChild(QObject, "setsPage")
    member_list = root.findChild(QQuickItem, "imageSetMemberList")
    scroll_bar = root.findChild(QObject, "imageSetMemberScrollBar")
    assert tab_bar is not None
    assert sets_page is not None
    assert member_list is not None
    assert scroll_bar is not None

    # Act
    tab_bar.setProperty("currentIndex", 2)
    sets_page.setProperty("selectedSetId", set_id)
    qtbot.waitUntil(lambda: int(member_list.property("count")) == 200)
    qtbot.waitUntil(lambda: float(scroll_bar.property("size")) < 1.0)
    content_item = scroll_bar.property("contentItem")
    assert content_item is not None
    qtbot.waitUntil(lambda: float(content_item.property("opacity")) > 0.0)

    root.requestActivate()
    member_list.setProperty("currentIndex", 0)
    controller.selectImageSetMember(member_paths[0])
    member_list.forceActiveFocus()
    qtbot.waitUntil(lambda: bool(member_list.hasActiveFocus()))
    QTest.keyClick(root, Qt.Key.Key_Down)
    assert int(member_list.property("currentIndex")) == 1
    QTest.keyClick(root, Qt.Key.Key_Down)
    assert int(member_list.property("currentIndex")) == 2
    QTest.keyClick(root, Qt.Key.Key_Up)
    assert int(member_list.property("currentIndex")) == 1
    QTest.keyClick(root, Qt.Key.Key_PageDown)
    assert int(member_list.property("currentIndex")) > 1
    QTest.keyClick(root, Qt.Key.Key_PageUp)
    assert int(member_list.property("currentIndex")) == 1

    content_height = float(member_list.property("contentHeight"))
    list_height = float(member_list.property("height"))
    content_y = content_height - list_height - (68 * 3) - 5
    member_list.setProperty("contentY", content_y)
    qtbot.waitUntil(lambda: float(member_list.property("contentY")) == pytest.approx(content_y))
    assert int(member_list.property("count")) == 200
    _send_member_list_wheel(member_list, root)
    qtbot.waitUntil(lambda: int(member_list.property("count")) == 400)
    qtbot.waitUntil(lambda: float(member_list.property("contentY")) >= content_y)
    assert float(member_list.property("contentY")) > content_y

    member_list.setProperty("currentIndex", 399)
    controller.selectImageSetMember(member_paths[399])
    QTest.keyClick(root, Qt.Key.Key_Down)

    # Assert
    assert int(member_list.property("count")) == 405
    assert int(member_list.property("currentIndex")) == 400
    assert controller.selectedSetMemberPath == member_paths[400]
    assert not bool(sets_page.property("memberHasMore"))


def test_sets_list_hover_does_not_show_selection(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    first_set_id = controller.createImageSet("Selected set")
    hovered_set_id = controller.createImageSet("Hovered set")
    tab_bar = root.findChild(QObject, "mainTabBar")
    sets_page = root.findChild(QObject, "setsPage")
    set_list = root.findChild(QQuickItem, "setList")
    assert tab_bar is not None
    assert sets_page is not None
    assert set_list is not None

    tab_bar.setProperty("currentIndex", 2)
    sets_page.setProperty("selectedSetId", first_set_id)
    content = set_list.property("contentItem")
    qtbot.waitUntil(lambda: sum(
        item.objectName() == "setListDelegate" for item in content.childItems()
    ) == 2)
    delegates = [
        item for item in content.childItems()
        if item.objectName() == "setListDelegate"
    ]
    selected_delegate = next(item for item in delegates if item.property("highlighted"))
    hovered_delegate = next(item for item in delegates if not item.property("highlighted"))
    hover_pos = hovered_delegate.mapToScene(QPointF(
        float(hovered_delegate.property("width")) / 2,
        float(hovered_delegate.property("height")) / 2,
    ))

    # Act
    QTest.mouseMove(root, QPoint(int(hover_pos.x()), int(hover_pos.y())))
    qtbot.wait(50)

    # Assert
    assert not bool(hovered_delegate.property("hovered"))
    assert not bool(hovered_delegate.property("highlighted"))
    assert bool(selected_delegate.property("highlighted"))
    hovered_delegate.clicked.emit()
    qtbot.waitUntil(lambda: int(sets_page.property("selectedSetId")) == hovered_set_id)
    assert bool(hovered_delegate.property("highlighted"))


def test_set_member_list_hover_does_not_highlight_unselected_member(
    qtbot: QtBot,
    demo_db: tuple[Path, Path],
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    set_id = controller.createImageSet("Member hover set")
    member_paths = [
        str(demo_db[1] / "images" / filename)
        for filename, _, _, _ in _CAMERAS[:2]
    ]
    assert controller._repo is not None
    assert controller._repo.add_images_to_set(set_id, member_paths) == 2
    tab_bar = root.findChild(QObject, "mainTabBar")
    sets_page = root.findChild(QObject, "setsPage")
    member_list = root.findChild(QQuickItem, "imageSetMemberList")
    assert tab_bar is not None
    assert sets_page is not None
    assert member_list is not None

    tab_bar.setProperty("currentIndex", 2)
    sets_page.setProperty("selectedSetId", set_id)
    qtbot.waitUntil(lambda: int(member_list.property("count")) == 2)
    selected_path = member_paths[0]
    controller.selectImageSetMember(selected_path)
    content = member_list.property("contentItem")
    qtbot.waitUntil(lambda: sum(
        item.objectName() == "imageSetMemberDelegate" for item in content.childItems()
    ) == 2)
    delegates = [
        item for item in content.childItems()
        if item.objectName() == "imageSetMemberDelegate"
    ]
    selected_delegate = next(
        item for item in delegates if item.property("modelData")["path"] == selected_path
    )
    hovered_delegate = next(
        item for item in delegates if item.property("modelData")["path"] != selected_path
    )
    hover_pos = hovered_delegate.mapToScene(QPointF(
        float(hovered_delegate.property("width")) / 2,
        float(hovered_delegate.property("height")) / 2,
    ))

    # Act
    QTest.mouseMove(root, QPoint(int(hover_pos.x()), int(hover_pos.y())))
    qtbot.wait(50)

    # Assert
    assert not bool(hovered_delegate.property("hovered"))
    assert not bool(hovered_delegate.property("highlighted"))
    assert bool(selected_delegate.property("highlighted"))
    hovered_path = hovered_delegate.property("modelData")["path"]
    hovered_delegate.clicked.emit()
    qtbot.waitUntil(lambda: controller.selectedSetMemberPath == hovered_path)
    assert bool(hovered_delegate.property("highlighted"))


def test_sets_operation_running_shows_progress_and_cancel_controls(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    tab_bar = root.findChild(QObject, "mainTabBar")
    progress_row = root.findChild(QObject, "imageSetOperationProgressRow")
    progress_bar = root.findChild(QObject, "imageSetOperationProgressBar")
    cancel_button = root.findChild(QObject, "cancelImageSetOperationButton")
    assert tab_bar is not None
    assert progress_row is not None
    assert progress_bar is not None
    assert cancel_button is not None
    tab_bar.setProperty("currentIndex", 2)
    worker = ImageSetMembershipWorker(
        controller._db_path, _TEST_PASSWORD, 1, "marked", True
    )
    controller._image_set_worker = worker

    # Act / Assert
    try:
        controller.imageSetOperationChanged.emit()
        qtbot.waitUntil(lambda: bool(progress_row.property("visible")))
        assert bool(progress_bar.property("indeterminate"))
        controller._on_image_set_worker_progress(500, 1001)
        qtbot.waitUntil(lambda: float(progress_bar.property("value")) == 500)
        assert float(progress_bar.property("to")) == 1001
        assert not bool(progress_bar.property("indeterminate"))
        assert bool(cancel_button.property("enabled"))
        cancel_button.clicked.emit()
        assert worker._cancel_event.is_set()
        controller._on_image_set_worker_canceled(500, 500, 0)
        assert "500" in controller.imageSetStatus
    finally:
        controller._image_set_worker = None
        controller.imageSetOperationChanged.emit()
    qtbot.waitUntil(lambda: not bool(progress_row.property("visible")))


def test_set_member_search_button_preserves_selection_and_scrolls_into_view(
    qtbot: QtBot,
    demo_db: tuple[Path, Path],
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, search_model, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    root.showNormal()
    root.resize(1200, 900)
    image_paths = [str(demo_db[1] / "images" / camera[0]) for camera in _CAMERAS]
    image_path = search_model.get_path(search_model.rowCount() - 1)
    assert image_path in image_paths
    set_id = controller.createImageSet("Search member set")
    assert controller._repo is not None
    controller._repo.add_images_to_set(set_id, image_paths)
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.search("no-image-can-match-this-query")

    tab_bar = root.findChild(QObject, "mainTabBar")
    sets_page = root.findChild(QQuickItem, "setsPage")
    member_list = root.findChild(QQuickItem, "imageSetMemberList")
    results_list = root.findChild(QQuickItem, "resultsList")
    assert tab_bar is not None
    assert sets_page is not None
    assert member_list is not None
    assert results_list is not None

    tab_bar.setProperty("currentIndex", 2)
    sets_page.setProperty("selectedSetId", set_id)
    qtbot.waitUntil(lambda: member_list.height() > 0.0)
    content = member_list.property("contentItem")
    target_index = next(
        index
        for index, member in enumerate(
            json.loads(controller.imageSetMembersJson(set_id, 200, 0))
        )
        if member["path"] == image_path
    )
    qtbot.waitUntil(
        lambda: any(
            item.objectName() == "imageSetMemberDelegate"
            and int(item.property("index")) == target_index
            for item in content.childItems()
        )
    )
    delegate = next(
        item for item in content.childItems()
        if item.objectName() == "imageSetMemberDelegate"
        and int(item.property("index")) == target_index
    )
    search_button = delegate.findChild(QObject, "openImageSetMemberInSearchButton")
    assert isinstance(search_button, QQuickItem)
    restore_state_changes: list[bool] = []
    getattr(root, "_restoreSearchPositionChanged").connect(
        lambda: restore_state_changes.append(
            bool(root.property("_restoreSearchPosition"))
        )
    )
    restore_ready: list[bool] = []
    controller.searchRestoreReady.connect(
        lambda: restore_ready.append(True)
    )

    # Act
    click_pos = search_button.mapToScene(
        QPointF(search_button.width() / 2.0, search_button.height() / 2.0)
    )
    QTest.mouseClick(
        root,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(int(click_pos.x()), int(click_pos.y())),
    )

    # Assert
    qtbot.waitUntil(
        lambda: tab_bar.property("currentIndex") == 0
        and controller.searchImageSetId == set_id
        and controller._search_model.get_path(controller.currentResultRow) == image_path
    )
    qtbot.waitUntil(lambda: bool(restore_ready))
    assert True in restore_state_changes
    assert controller._query_text == ""
    assert Path(image_path).name in controller._details_plain_text

    def assert_selected_result_is_visible() -> None:
        current_item = results_list.property("currentItem")
        assert current_item is not None
        assert int(results_list.property("currentIndex")) == controller.currentProxyResultRow
        assert controller.currentProxyResultRow > 0
        viewport_top = float(results_list.property("contentY"))
        viewport_bottom = viewport_top + float(results_list.property("height"))
        item_top = float(current_item.property("y"))
        item_bottom = item_top + float(current_item.property("height"))
        assert item_top >= viewport_top
        assert item_bottom <= viewport_bottom

    qtbot.waitUntil(assert_selected_result_is_visible, timeout=3000)


def test_sets_reapply_group_filter_changes_update_enabled_state(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    set_id = controller.createImageSet("Filter actions")
    sets_page = root.findChild(QObject, "setsPage")
    assert sets_page is not None
    sets_page.setProperty("selectedSetId", set_id)
    controls = [
        root.findChild(QObject, name)
        for name in (
            "reapplySetFilterGroup",
            "addSetFilterMatchesButton",
            "replaceSetFilterMatchesButton",
        )
    ]
    assert all(control is not None for control in controls)

    # Act / Assert
    for expected_enabled in (False, True, False):
        if expected_enabled:
            assert controller.setImageSetFilterJson(
                set_id,
                '{"op":"and","conditions":[{"field":"text",'
                '"operator":"matches","value":"Canon"}]}',
            )
        else:
            controller.clearImageSetFilter(set_id)
        qtbot.waitUntil(
            lambda: all(
                bool(control.property("enabled")) == expected_enabled
                for control in controls
                if control is not None
            )
        )


def test_sets_action_separators_wrapping_hides_row_end_diamonds(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    tab_bar = root.findChild(QObject, "mainTabBar")
    add_group = root.findChild(QQuickItem, "addSetActionGroup")
    filter_group = root.findChild(QQuickItem, "filterSetActionGroup")
    reapply_group = root.findChild(QQuickItem, "reapplySetFilterGroup")
    filter_separator = root.findChild(QQuickItem, "filterActionSeparator")
    reapply_separator = root.findChild(QQuickItem, "reapplyActionSeparator")
    save_view_button = root.findChild(QQuickItem, "saveHybridSearchViewButton")
    assert tab_bar is not None
    assert add_group is not None
    assert filter_group is not None
    assert reapply_group is not None
    assert filter_separator is not None
    assert reapply_separator is not None
    assert save_view_button is not None
    tab_bar.setProperty("currentIndex", 2)
    root.showNormal()
    root.resize(1028, 749)
    sets_page = root.findChild(QObject, "setsPage")
    assert sets_page is not None
    sets_page.setProperty("setListPaneWidth", 220)
    save_view_flow = save_view_button.parentItem()
    assert save_view_flow is not None
    save_view_group = save_view_flow.parentItem()
    assert save_view_group is not None
    save_view_group.setVisible(False)
    for group in (add_group, filter_group, reapply_group):
        group.setWidth(200)

    # Act / Assert
    qtbot.waitUntil(
        lambda: abs(reapply_group.y() - add_group.y()) < 2
        and bool(filter_separator.property("visible"))
        and bool(reapply_separator.property("visible")),
        timeout=10000,
    )
    assert bool(reapply_separator.property("visible"))
    for separator, button_name in (
        (filter_separator, "editSetFilterButton"),
        (reapply_separator, "addSetFilterMatchesButton"),
    ):
        button = root.findChild(QQuickItem, button_name)
        assert button is not None
        diamond = separator.childItems()[0]
        diamond_center = diamond.mapToScene(QPointF(diamond.width() / 2, diamond.height() / 2))
        button_center = button.mapToScene(QPointF(button.width() / 2, button.height() / 2))
        assert diamond_center.y() == pytest.approx(button_center.y(), abs=0.5)
    root.resize(900, 900)
    sets_page.setProperty("setListPaneWidth", 400)
    qtbot.waitUntil(
        lambda: abs(filter_group.y() - add_group.y()) < 2
        and reapply_group.y() > filter_group.y()
        and bool(filter_separator.property("visible"))
        and not bool(reapply_separator.property("visible")),
        timeout=10000,
    )

    sets_page.setProperty("setListPaneWidth", 600)
    qtbot.waitUntil(lambda: filter_group.y() > add_group.y(), timeout=10000)
    qtbot.waitUntil(lambda: reapply_group.y() > filter_group.y(), timeout=10000)
    assert not bool(filter_separator.property("visible"))
    assert not bool(reapply_separator.property("visible"))


def test_sets_splitter_width_stays_when_selection_changes(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    first_id = controller.createImageSet("First")
    second_id = controller.createImageSet("Second")
    tab_bar = root.findChild(QObject, "mainTabBar")
    sets_page = root.findChild(QObject, "setsPage")
    set_list_pane = root.findChild(QObject, "setListPane")
    assert tab_bar is not None
    assert sets_page is not None
    assert set_list_pane is not None
    tab_bar.setProperty("currentIndex", 2)
    qtbot.waitUntil(lambda: bool(sets_page.property("visible")))
    qtbot.waitUntil(lambda: float(sets_page.property("width")) > 500)

    # Act
    sets_page.setProperty("setListPaneWidth", 340.0)
    qtbot.waitUntil(
        lambda: abs(float(set_list_pane.property("width")) - 340.0) < 1
    )
    width_before_selection_change = float(set_list_pane.property("width"))
    sets_page.setProperty("selectedSetId", first_id)
    sets_page.setProperty("selectedSetId", second_id)
    qtbot.wait(50)
    width_after_selection_change = float(set_list_pane.property("width"))

    # Assert
    assert abs(width_after_selection_change - width_before_selection_change) < 1


def test_derivative_export_tab_shows_seeded_flavours(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    tab_bar = root.findChild(QObject, "mainTabBar")
    export_page = root.findChild(QObject, "derivativeExportPage")
    flavour_list = root.findChild(QObject, "derivativeFlavourList")
    assert tab_bar is not None
    assert export_page is not None
    assert flavour_list is not None

    # Act
    tab_bar.setProperty("currentIndex", root.property("derivativeExportTab"))

    # Assert
    qtbot.waitUntil(lambda: bool(export_page.property("visible")))
    assert flavour_list.property("count") == 6


def test_derivative_export_duplicate_uses_unique_name_suffix_and_id(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    page = root.findChild(QObject, "derivativeExportPage")
    duplicate_button = root.findChild(QObject, "duplicateDerivativeFlavourButton")
    assert page is not None
    assert duplicate_button is not None
    settings = page.property("appSettings")
    original = settings.derivative_export_flavours[1]
    page.setProperty("selectedFlavourId", original.flavour_id)

    # Act
    duplicate_button.setProperty("enabled", True)
    duplicate_button.clicked.emit()

    # Assert
    duplicated = settings.derivative_export_flavours
    assert len(duplicated) == 7
    assert duplicated[1].flavour_id != original.flavour_id
    assert duplicated[1].name != original.name
    assert duplicated[1].filename_suffix != original.filename_suffix
    assert len(duplicated[1].filename_suffix) <= 40


def test_derivative_export_dialog_metadata_overrides_reset_on_reopen(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    dialog = root.findChild(QObject, "derivativeExportDialog")
    assert dialog is not None
    dialog.setProperty("sampleSourcePath", "D:/Pictures/DSC_1234.MOV")
    settings = dialog.property("appSettings")
    assert settings is not None
    saved_mode = settings.derivative_export_flavours[1].metadata_mode

    # Act
    assert QMetaObject.invokeMethod(dialog, "openForScope", Q_ARG("QVariant", "results"))
    rows = list(dialog.property("rows").toVariant())
    preview = root.findChild(QObject, "derivativeExportPreview")
    assert preview is not None
    assert "DSC_1234_original.MOV" in str(preview.property("text"))
    changed_rows = [dict(row) for row in rows]
    changed_rows[1]["effective_metadata_mode"] = "custom"
    dialog.setProperty("rows", changed_rows)
    dialog.reject()
    assert QMetaObject.invokeMethod(dialog, "openForScope", Q_ARG("QVariant", "results"))
    reopened_rows = list(dialog.property("rows").toVariant())

    # Assert
    assert reopened_rows[1]["effective_metadata_mode"] == saved_mode.value
    assert settings.derivative_export_flavours[1].metadata_mode is saved_mode
    dialog.reject()


def test_derivative_export_folder_picker_converts_local_file_url(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
    tmp_path: Path,
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    dialog = root.findChild(QObject, "derivativeExportDialog")
    assert dialog is not None
    output_directory = tmp_path / "Derivative Output"

    # Act
    assert QMetaObject.invokeMethod(
        dialog,
        "setOutputFolderUrl",
        Q_ARG("QVariant", QUrl.fromLocalFile(str(output_directory)).toString()),
    )

    # Assert
    assert dialog.property("outputDirectoryText") == str(output_directory)


def test_derivative_export_disables_export_for_duplicate_preview_names(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    dialog = root.findChild(QObject, "derivativeExportDialog")
    assert dialog is not None
    settings = dialog.property("appSettings")
    flavours = [flavour.to_dict() for flavour in settings.derivative_export_flavours]
    duplicate = dict(flavours[1])
    duplicate["id"] = "duplicate-web-jpeg"
    duplicate["name"] = "Second Web JPEG"
    flavours.append(duplicate)
    rows = [dict(flavour, selected=index == 1 or index == len(flavours) - 1)
            for index, flavour in enumerate(flavours)]
    dialog.setProperty("rows", rows)
    dialog.setProperty("outputDirectoryText", "C:\\Output")
    export_button = root.findChild(QObject, "derivativeExportStartButton")
    assert export_button is not None

    # Act
    # Assert
    assert dialog.property("canExport") is False
    assert export_button.property("enabled") is False


def test_search_image_set_filter_limits_results_and_can_be_cleared(
    qtbot: QtBot,
    tmp_path: Path,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, search_model, root = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    assert controller._repo is not None
    member_path = tmp_path / "member.jpg"
    other_path = tmp_path / "other.jpg"
    Image.new("RGB", (8, 8), color="red").save(member_path)
    Image.new("RGB", (8, 8), color="blue").save(other_path)
    for path in (member_path, other_path):
        controller._repo.upsert_image(
            str(path), path.name, 1.0, path.stat().st_size, {}, "shared query"
        )
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.search("shared query")
    set_id = controller.createImageSet("Search scope")
    controller._repo.add_images_to_set(set_id, [str(member_path)])
    set_combo = root.findChild(QObject, "searchSetCombo")
    assert set_combo is not None

    # Act
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.setSearchImageSetFilter(set_id)
    assert set_combo.property("currentValue") == set_id
    filtered_total = controller._total_results
    filtered_paths = [search_model.get_path(row) for row in range(search_model.rowCount())]
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.setSearchImageSetFilter(-1)
    all_sets_total = controller._total_results
    all_sets_paths = [search_model.get_path(row) for row in range(search_model.rowCount())]
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.setSearchImageSetFilter(-2)
    ignored_total = controller._total_results
    ignored_paths = [search_model.get_path(row) for row in range(search_model.rowCount())]
    assert set_combo.property("currentValue") == -2
    controller.enterBrowseTab("")
    assert controller.searchImageSetId == -2
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.leaveBrowseTab()
    assert controller.searchImageSetId == -2
    unfiltered_total = controller._total_results

    # Assert
    assert filtered_total == 1
    assert all_sets_total == 1
    assert ignored_total == 2
    assert unfiltered_total > filtered_total
    assert filtered_paths == [str(member_path)]
    assert all_sets_paths == [str(member_path)]
    assert set(ignored_paths) == {str(member_path), str(other_path)}
    assert set_combo.property("currentValue") == -2


def test_search_set_filter_loads_persisted_sets_after_unlock(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, _, root = window
    repository = ImageIndexRepository(controller._db_path, key=_TEST_PASSWORD)
    repository.create_image_set("Previously saved")
    repository.close()
    set_combo = root.findChild(QObject, "searchSetCombo")
    assert set_combo is not None

    # Act
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    assert "Previously saved" in controller.imageSetsJson
    qtbot.waitUntil(lambda: int(set_combo.property("count")) == 3, timeout=3000)

    # Assert
    assert set_combo.property("currentValue") == -2


def test_do_unlock_rejects_empty_password_directly(
    tmp_path: Path,
) -> None:
    # Arrange
    db_path = tmp_path / "new.db"
    controller = AppController(
        db_path,
        SearchListModel(cache_dir=tmp_path / "thumbs"),
        ExifListModel(),
        FolderListModel(),
        allow_plaintext_db=False,
    )

    # Act
    controller._do_unlock("")

    # Assert
    assert controller.isLocked
    assert controller.unlockError != ""
    assert not db_path.exists()
    controller.close()


def test_plaintext_database_requests_new_passphrase(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    # Arrange
    db_path = tmp_path / "legacy.db"
    repository = ImageIndexRepository(db_path, key="")
    repository.close()
    controller = AppController(
        db_path,
        SearchListModel(cache_dir=tmp_path / "thumbs"),
        ExifListModel(),
        FolderListModel(),
        allow_plaintext_db=False,
    )

    # Act / Assert
    assert controller.isNewDatabase
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=15_000):
        controller.unlock(_TEST_PASSWORD)
    assert not controller.isLocked
    assert not controller.isNewDatabase
    assert not db_path.read_bytes().startswith(b"SQLite format 3\x00")
    controller.close()


def test_unlock_migrates_controlled_tags_before_initial_search(
    qtbot: QtBot,
    demo_db: tuple[Path, Path],
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, search_model, _ = window
    db_path = controller._db_path
    image_path = demo_db[1] / "images" / _CAMERAS[0][0]
    sidecar_repository = FilesystemSidecarRepository()
    sidecar = ImageSidecar(
        source=SidecarSource(filename=image_path.name),
        updated_at="2026-08-09T12:30:00Z",
        schema_version=2,
        tags=(
            ImageTag(
                concept_id="wikidata:Q42",
                label="Douglas Adams",
                vocabulary="wikidata",
                category="subject",
                provenance=TagProvenance(
                    method="manual",
                    accepted_at="2026-08-09T12:30:00Z",
                    vocabulary_checksum=f"sha256:{'a' * 64}",
                ),
            ),
        ),
        free_tags=("Family",),
    )
    revision = sidecar_repository.write(image_path, sidecar, expected_revision=None)
    repo = ImageIndexRepository(db_path, key=_TEST_PASSWORD)
    with repo.conn:
        repo.conn.execute(
            "DELETE FROM completed_migrations WHERE name = ?",
            ("custom-only-tagging-v1",),
        )
    repo.replace_custom_tags_and_sidecar_state(
        str(image_path),
        sidecar,
        sidecar_path=str(sidecar_repository.sidecar_path(image_path)),
        sidecar_mtime_ns=revision.mtime_ns,
        sidecar_size=revision.size,
        sidecar_checksum=revision.sha256,
        sync_status="synced",
    )
    repo.close()

    # Act
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
        controller.unlock(_TEST_PASSWORD)

    # Assert
    loaded = sidecar_repository.read(image_path)
    assert loaded is not None
    assert loaded.sidecar.tags == ()
    assert loaded.sidecar.free_tags == ("Family",)
    assert controller.totalResults == 5
    assert search_model.rowCount() == 5
    assert controller._repo is not None
    assert controller._repo.get_free_tags(str(image_path)) == ("Family",)


def test_search_canon_returns_two_results(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, search_model, _ = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=15_000):
        controller.unlock(_TEST_PASSWORD)

    # Act
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=15_000):
        controller.search("Canon")
    qtbot.wait(_PAUSE_MS)

    # Assert
    assert controller.totalResults == 2
    assert search_model.rowCount() == 2


def test_search_exact_model_name_returns_one_result(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, search_model, _ = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)

    # Act
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.search("Z 9")
    qtbot.wait(_PAUSE_MS)

    # Assert
    assert controller.totalResults == 1
    assert search_model.rowCount() == 1


def test_clear_search_restores_all_results(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange — unlock and narrow the results first
    controller, search_model, _ = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)
    controller.search("Fujifilm")
    qtbot.wait(_PAUSE_MS)

    # Act — clear the query
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.search("")
    qtbot.wait(_PAUSE_MS)

    # Assert
    assert controller.totalResults == 5
    assert search_model.rowCount() == 5


def test_search_no_match_returns_empty_results(
    qtbot: QtBot,
    window: tuple[AppController, SearchListModel, QQuickWindow],
) -> None:
    # Arrange
    controller, search_model, _ = window
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock(_TEST_PASSWORD)

    # Act
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.search("Hasselblad")
    qtbot.wait(_PAUSE_MS)

    # Assert
    assert controller.totalResults == 0
    assert search_model.rowCount() == 0


# ── Debounce tests (no QML window needed) ─────────────────────────────────────


@pytest.fixture
def bare_controller(
    qtbot: QtBot,
    tmp_path: Path,
    demo_db: tuple[Path, Path],
) -> Generator[AppController, None, None]:
    """Lightweight AppController backed by the demo DB — no QML engine."""
    db_path, base = demo_db
    search_model = SearchListModel(cache_dir=base / "thumbs")
    exif_model = ExifListModel()
    folder_model = FolderListModel()
    ctrl = AppController(db_path, search_model, exif_model, folder_model)
    yield ctrl
    ctrl.onAppClosing()
    if ctrl._thumb_worker and ctrl._thumb_worker.isRunning():
        ctrl._thumb_worker.wait(3000)
    if ctrl._index_worker and ctrl._index_worker.isRunning():
        ctrl._index_worker.wait(3000)
    ctrl.close()
    qtbot.wait(100)


@pytest.mark.parametrize(
    "worker_attribute",
    ["_search_worker", "_year_counts_worker", "_load_more_worker", "_folder_tree_worker", "_ai_search_worker"],
)
def test_close_running_query_worker_stops_thread(
    qtbot: QtBot,
    bare_controller: AppController,
    worker_attribute: str,
) -> None:
    worker = QThread()
    setattr(bare_controller, worker_attribute, worker)
    with qtbot.waitSignal(worker.started):
        worker.start()

    bare_controller.close()

    assert not worker.isRunning()
    assert getattr(bare_controller, worker_attribute) is None


def test_close_finishing_search_worker_stops_thread(
    qtbot: QtBot,
    bare_controller: AppController,
) -> None:
    worker = QThread()
    bare_controller._finishing_search_workers.add(worker)
    with qtbot.waitSignal(worker.started):
        worker.start()

    bare_controller.close()

    assert not worker.isRunning()
    assert not bare_controller._finishing_search_workers


def test_query_worker_finished_deletes_on_gui_thread(
    qtbot: QtBot,
    bare_controller: AppController,
) -> None:
    worker = QThread()
    destruction_threads: list[int] = []
    worker.destroyed.connect(
        lambda: destruction_threads.append(get_ident())
    )
    worker.finished.connect(bare_controller._on_search_worker_done)
    bare_controller._finishing_search_workers.add(worker)
    with qtbot.waitSignal(worker.started):
        worker.start()

    worker.quit()
    qtbot.waitUntil(lambda: bool(destruction_threads), timeout=5000)

    assert destruction_threads == [get_ident()]
    assert not bare_controller._finishing_search_workers


def test_close_late_search_result_does_not_restart_workers(
    qtbot: QtBot,
    bare_controller: AppController,
) -> None:
    with qtbot.waitSignal(bare_controller.totalResultsChanged, timeout=5000):
        bare_controller.unlock(_TEST_PASSWORD)
    updates: list[bool] = []
    bare_controller.loadedResultsChanged.connect(lambda: updates.append(True))
    bare_controller.close()

    bare_controller._on_search_finished(
        [], 0, [], bare_controller._search_coordinator.serial
    )

    assert updates == []
    assert bare_controller._year_counts_worker is None


@pytest.mark.parametrize(
    "callback", ["unlock", "year_counts", "search_failure", "year_counts_finished"]
)
def test_close_late_callback_keeps_controller_closed(
    bare_controller: AppController,
    callback: str,
) -> None:
    updates: list[bool] = []
    bare_controller.loadedResultsChanged.connect(lambda: updates.append(True))
    bare_controller._pending_year_counts_serial = 1
    bare_controller.close()

    if callback == "unlock":
        bare_controller._do_unlock(_TEST_PASSWORD)
    elif callback == "year_counts":
        bare_controller._schedule_year_counts_reload(1)
    elif callback == "search_failure":
        bare_controller._on_search_failed("late failure")
    else:
        bare_controller._on_year_counts_finished()

    assert bare_controller._repo is None
    assert bare_controller._year_counts_worker is None
    assert updates == []


def test_unlock_explicit_plaintext_opt_in_opens_database(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    controller = AppController(
        tmp_path / "plaintext.db",
        SearchListModel(cache_dir=tmp_path / "thumbs"),
        ExifListModel(),
        FolderListModel(),
        allow_plaintext_db=True,
    )

    with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
        controller.unlock("")

    assert not controller.isLocked
    assert controller.unlockError == ""


def test_selectResult_thumb_source_updates_synchronously(
    qtbot: QtBot,
    bare_controller: AppController,
) -> None:
    # Arrange — unlock so the search model is populated
    with qtbot.waitSignal(bare_controller.totalResultsChanged, timeout=3000):
        bare_controller.unlock(_TEST_PASSWORD)

    fired: list[int] = []
    bare_controller.selectedThumbSourceChanged.connect(lambda: fired.append(1))

    # Act — no event-loop spin after this call
    bare_controller.selectResult(0)

    # Assert — signal was emitted synchronously (inside selectResult, not deferred)
    assert len(fired) == 1


def test_app_controller_default_ai_disabled(
    demo_db: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    # Arrange
    db_path, _ = demo_db
    settings_model = SettingsModel(tmp_path / "settings.json")
    search_model = SearchListModel(cache_dir=tmp_path / "thumbs")
    controller = AppController(
        db_path,
        search_model,
        ExifListModel(),
        FolderListModel(),
    )

    # Assert
    assert settings_model.aiEnabled is False
    assert controller.aiEnabled is False

    controller.close()


def test_app_controller_ai_full_rescan_starts_force_scan(tmp_path: Path) -> None:
    # Arrange
    search_model = SearchListModel(cache_dir=tmp_path / "thumbs")
    controller = AppController(
        tmp_path / "app.db",
        search_model,
        ExifListModel(),
        FolderListModel(),
    )
    controller._folder_repo = SimpleNamespace(
        get_by_id=lambda folder_id: SimpleNamespace(
            id=folder_id,
            path="C:/photos",
            display_name="Holiday Photos",
        ),
        close=lambda: None,
    )
    class _FakeSignal:
        def connect(self, callback) -> None:  # type: ignore[no-untyped-def]
            self._callback = callback

    class _FakeAiScanWorker:
        instances: list["_FakeAiScanWorker"] = []

        def __init__(self, db_path, folder_id, folder_path, key="", *, force_rebuild=False):  # type: ignore[no-untyped-def]
            self.db_path = db_path
            self.folder_id = folder_id
            self.folder_path = folder_path
            self.key = key
            self.force_rebuild = force_rebuild
            self.progress = _FakeSignal()
            self.finished = _FakeSignal()
            self.failed = _FakeSignal()
            self.canceled = _FakeSignal()
            self.started = False
            self.__class__.instances.append(self)

        def start(self, priority) -> None:  # type: ignore[no-untyped-def]
            self.started = True

        def isRunning(self) -> bool:
            return False

        def cancel(self) -> None:
            return None

    import exif_turbo.ui.view_models.app_controller as _mod

    original_worker = _mod.AiScanWorker
    _mod.AiScanWorker = _FakeAiScanWorker  # type: ignore[assignment]
    try:
        # Act
        controller.aiFullRescanFolder(7)
    finally:
        _mod.AiScanWorker = original_worker  # type: ignore[assignment]

    # Assert
    assert len(_FakeAiScanWorker.instances) == 1
    worker = _FakeAiScanWorker.instances[0]
    assert worker.folder_id == 7
    assert worker.force_rebuild is True
    assert worker.started is True
    assert controller.isAiScanning is True
    assert controller.aiScanFolderId == 7
    assert controller.aiScanFolderName == "Holiday Photos"
    assert controller.aiScanIsFullRescan is True

    controller.close()


@pytest.mark.parametrize(
    ("handler_name", "arguments"),
    (
        ("_on_ai_scan_finished", (600, 0)),
        ("_on_ai_scan_failed", ("model failed",)),
        ("_on_ai_scan_canceled", (600,)),
    ),
)
def test_app_controller_ai_scan_stops_resets_progress_to_idle(
    bare_controller: AppController,
    handler_name: str,
    arguments: tuple[object, ...],
) -> None:
    # Arrange
    bare_controller._is_ai_scanning = True
    bare_controller._ai_scan_folder_id = 7
    bare_controller._ai_scan_folder_name = "Holiday Photos"
    bare_controller._ai_scan_is_full_rescan = True
    bare_controller._ai_scan_current = 600
    bare_controller._ai_scan_total = 1000
    bare_controller._ai_scan_current_file = "C:/photos/image.jpg"

    # Act
    getattr(bare_controller, handler_name)(*arguments)

    # Assert
    assert bare_controller.isAiScanning is False
    assert bare_controller.aiScanFolderName == ""
    assert bare_controller.aiScanCurrent == 0
    assert bare_controller.aiScanTotal == 0
    assert bare_controller.aiScanCurrentFile == ""


def test_refresh_sidecars_for_folder_starts_folder_maintenance(
    bare_controller: AppController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    bare_controller._folder_repo = SimpleNamespace(
        get_by_id=lambda folder_id: SimpleNamespace(
            id=folder_id,
            path="C:/photos",
        ),
        close=lambda: None,
    )
    calls: list[tuple[str, int | None, str | None]] = []

    def record_operation(
        operation: str,
        _label: str,
        *,
        folder_id: int | None = None,
        folder_path: str | None = None,
        **_kwargs: object,
    ) -> None:
        calls.append((operation, folder_id, folder_path))

    monkeypatch.setattr(
        bare_controller,
        "_start_maintenance_op",
        record_operation,
    )

    # Act
    bare_controller.refreshSidecarsForFolder(7)

    # Assert
    assert calls == [("refresh_sidecars", 7, "C:/photos")]


def test_scan_folder_runs_basic_incremental_workflow_without_ai(
    bare_controller: AppController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    folder = SimpleNamespace(id=7, enabled=True)
    bare_controller._folder_repo = SimpleNamespace(
        get_by_id=lambda _folder_id: folder,
        close=lambda: None,
    )
    calls: list[tuple[str, int, bool | None]] = []
    monkeypatch.setattr(
        bare_controller,
        "_start_managed_folder_indexing",
        lambda current, *, force: calls.append(("scan", current.id, force)),
    )
    monkeypatch.setattr(
        bare_controller,
        "refreshSidecarsForFolder",
        lambda folder_id: calls.append(("tags", folder_id, None)),
    )
    monkeypatch.setattr(
        bare_controller,
        "buildPreviewsForFolder",
        lambda folder_id: calls.append(("previews", folder_id, None)),
    )

    # Act
    bare_controller.scanFolder(7)
    bare_controller._advance_folder_workflow()
    bare_controller._advance_folder_workflow()
    bare_controller._advance_folder_workflow()

    # Assert
    assert calls == [
        ("scan", 7, False),
        ("tags", 7, None),
        ("previews", 7, None),
    ]
    assert bare_controller.folderWorkflowRunning is False


def test_full_rescan_all_runs_full_workflow_for_each_enabled_folder(
    bare_controller: AppController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    folders = {
        folder_id: SimpleNamespace(id=folder_id, enabled=True)
        for folder_id in (7, 8)
    }
    bare_controller._folder_repo = SimpleNamespace(
        get_enabled_folders=lambda: list(folders.values()),
        get_by_id=folders.get,
        close=lambda: None,
    )
    bare_controller._ai_enabled = True
    calls: list[tuple[str, int, bool | None]] = []
    monkeypatch.setattr(
        bare_controller,
        "_start_managed_folder_indexing",
        lambda current, *, force: calls.append(("scan", current.id, force)),
    )
    monkeypatch.setattr(
        bare_controller,
        "refreshSidecarsForFolder",
        lambda folder_id: calls.append(("tags", folder_id, None)),
    )
    monkeypatch.setattr(
        bare_controller,
        "_clear_previews_for_folder",
        lambda folder_id: (
            calls.append(("clear", folder_id, None)) or True
        ),
    )
    monkeypatch.setattr(
        bare_controller,
        "buildPreviewsForFolder",
        lambda folder_id: calls.append(("previews", folder_id, None)),
    )
    monkeypatch.setattr(
        bare_controller,
        "_start_ai_scan",
        lambda folder_id, *, force_rebuild: calls.append(
            ("ai", folder_id, force_rebuild)
        ),
    )

    # Act
    bare_controller.fullRescanAllFolders()
    for _stage in range(4):
        bare_controller._advance_folder_workflow()

    # Assert
    assert calls == [
        ("scan", 7, True),
        ("tags", 7, None),
        ("clear", 7, None),
        ("previews", 7, None),
        ("ai", 7, True),
        ("scan", 8, True),
    ]
    assert bare_controller.folderWorkflowRunning is True


def test_add_indexed_folder_runs_full_workflow_when_idle(
    bare_controller: AppController,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Arrange
    folder = SimpleNamespace(
        id=17,
        path=str(tmp_path),
        display_name=tmp_path.name,
        enabled=True,
        status="new",
    )
    bare_controller._repo = SimpleNamespace(close=lambda: None)
    bare_controller._folder_repo = SimpleNamespace(
        exists=lambda _path: False,
        add=lambda _path: folder,
        get_by_id=lambda folder_id: folder if folder_id == folder.id else None,
        close=lambda: None,
    )
    monkeypatch.setattr(bare_controller._folder_model, "add_folder", lambda _folder: None)
    bare_controller._ai_enabled = True
    calls: list[tuple[str, int, bool | None]] = []
    monkeypatch.setattr(
        bare_controller,
        "_start_managed_folder_indexing",
        lambda current, *, force: calls.append(("scan", current.id, force)),
    )
    monkeypatch.setattr(
        bare_controller,
        "refreshSidecarsForFolder",
        lambda folder_id: calls.append(("tags", folder_id, None)),
    )
    monkeypatch.setattr(
        bare_controller,
        "_clear_previews_for_folder",
        lambda folder_id: calls.append(("clear", folder_id, None)) or True,
    )
    monkeypatch.setattr(
        bare_controller,
        "buildPreviewsForFolder",
        lambda folder_id: calls.append(("previews", folder_id, None)),
    )
    monkeypatch.setattr(
        bare_controller,
        "_start_ai_scan",
        lambda folder_id, *, force_rebuild: calls.append(
            ("ai", folder_id, force_rebuild)
        ),
    )

    # Act
    bare_controller.addIndexedFolder(QUrl.fromLocalFile(str(tmp_path)).toString())
    for _stage in range(4):
        bare_controller._advance_folder_workflow()

    # Assert
    assert calls == [
        ("scan", folder.id, True),
        ("tags", folder.id, None),
        ("clear", folder.id, None),
        ("previews", folder.id, None),
        ("ai", folder.id, True),
    ]


def test_add_indexed_folder_waits_for_active_operation_to_finish(
    bare_controller: AppController,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Arrange
    folder = SimpleNamespace(
        id=17,
        path=str(tmp_path),
        display_name=tmp_path.name,
        enabled=True,
        status="new",
    )
    bare_controller._repo = SimpleNamespace(close=lambda: None)
    bare_controller._folder_repo = SimpleNamespace(
        exists=lambda _path: False,
        add=lambda _path: folder,
        get_by_id=lambda folder_id: folder if folder_id == folder.id else None,
        close=lambda: None,
    )
    monkeypatch.setattr(bare_controller._folder_model, "add_folder", lambda _folder: None)
    bare_controller._is_busy = True
    bare_controller._maint_worker = QThread(bare_controller)  # type: ignore[assignment]
    scans: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        bare_controller,
        "_start_managed_folder_indexing",
        lambda current, *, force: scans.append((current.id, force)),
    )

    # Act
    bare_controller.addIndexedFolder(QUrl.fromLocalFile(str(tmp_path)).toString())

    # Assert
    assert scans == []
    assert bare_controller._folder_workflow_queue == [(folder.id, True)]
    bare_controller._on_maint_finished()
    assert scans == [(folder.id, True)]
    assert bare_controller._active_folder_workflow == (folder.id, True)


def test_full_scan_preview_clear_failure_advances_to_next_folder(
    bare_controller: AppController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    folders = {
        folder_id: SimpleNamespace(id=folder_id, enabled=True)
        for folder_id in (7, 8)
    }
    bare_controller._folder_repo = SimpleNamespace(
        get_by_id=folders.get,
        close=lambda: None,
    )
    calls: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        bare_controller,
        "_start_managed_folder_indexing",
        lambda folder, *, force: calls.append((folder.id, force)),
    )
    monkeypatch.setattr(
        bare_controller,
        "refreshSidecarsForFolder",
        lambda _folder_id: None,
    )
    monkeypatch.setattr(
        bare_controller,
        "_clear_previews_for_folder",
        lambda _folder_id: False,
    )
    bare_controller._queue_folder_workflows([7, 8], force=True)
    bare_controller._advance_folder_workflow()

    # Act
    bare_controller._advance_folder_workflow()

    # Assert
    assert calls == [(7, True), (8, True)]
    assert bare_controller._active_folder_workflow == (8, True)


def test_remove_folder_during_indexing_is_rejected(
    bare_controller: AppController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    bare_controller._repo = SimpleNamespace(close=lambda: None)
    bare_controller._folder_repo = SimpleNamespace(close=lambda: None)
    bare_controller._is_indexing = True
    calls: list[str] = []
    monkeypatch.setattr(
        bare_controller,
        "_start_maintenance_op",
        lambda *_args, **_kwargs: calls.append("remove"),
    )

    # Act
    bare_controller.removeIndexedFolder(7)

    # Assert
    assert calls == []
    assert "current folder operation" in bare_controller.statusText


def test_ai_search_empty_without_filters_uses_normal_search_pipeline(
    bare_controller: AppController,
    monkeypatch,
) -> None:
    # Arrange
    bare_controller.setAiSearchMode(True)
    calls: list[tuple[str, str, str] | str] = []

    monkeypatch.setattr(
        bare_controller,
        "_run_search",
        lambda: calls.append("run_search"),
    )
    monkeypatch.setattr(
        bare_controller,
        "_start_ai_search_worker",
        lambda query, precision: calls.append(("ai_worker", query, precision)),
    )

    # Act
    bare_controller.aiSearch("   ", "normal")

    # Assert
    assert calls == ["run_search"]


def test_selectResult_image_source_is_empty_before_debounce_fires(
    qtbot: QtBot,
    bare_controller: AppController,
) -> None:
    # Arrange
    with qtbot.waitSignal(bare_controller.totalResultsChanged, timeout=3000):
        bare_controller.unlock(_TEST_PASSWORD)

    # Act — call selectResult but do NOT advance the event loop
    bare_controller.selectResult(0)

    # Assert — full preview has not loaded yet (timer has not fired)
    assert bare_controller.selectedImageSource == ""


def test_selectResult_image_source_set_after_debounce_fires(
    qtbot: QtBot,
    bare_controller: AppController,
) -> None:
    # Arrange
    with qtbot.waitSignal(bare_controller.totalResultsChanged, timeout=3000):
        bare_controller.unlock(_TEST_PASSWORD)

    # Act — wait for the debounce timer to fire
    with qtbot.waitSignal(bare_controller.selectedImageSourceChanged, timeout=1000):
        bare_controller.selectResult(0)

    # Assert — full preview source is now set
    assert bare_controller.selectedImageSource != ""


def test_selectResult_rapid_calls_use_last_path(
    qtbot: QtBot,
    bare_controller: AppController,
) -> None:
    # Arrange — need at least 2 results
    with qtbot.waitSignal(bare_controller.totalResultsChanged, timeout=3000):
        bare_controller.unlock(_TEST_PASSWORD)
    assert bare_controller.totalResults >= 2

    path_1 = bare_controller._search_model.get_path(0)
    path_2 = bare_controller._search_model.get_path(1)
    assert path_1 != path_2

    # Act — select row 0 then immediately row 1; only one timer fire expected
    with qtbot.waitSignal(bare_controller.selectedImageSourceChanged, timeout=1000):
        bare_controller.selectResult(0)
        bare_controller.selectResult(1)

    # Assert — final source encodes path_2, not path_1
    import urllib.parse
    encoded_2 = urllib.parse.quote(path_2, safe="")
    src = bare_controller.selectedImageSource
    # Scheme depends on whether a cached preview exists for this image —
    # the bare_controller fixture has no preview cache so it falls back to raw.
    # The URI may carry a ``?m=<mtime>&s=<size>`` query when DB stamps are
    # known; just assert the encoded path appears between scheme and query.
    path_part = src.split("?", 1)[0]
    assert path_part.endswith(encoded_2)
    assert src.startswith("image://preview/") or src.startswith("image://raw/")


def test_selectResult_details_show_stored_sha256_with_change_warning(
    qtbot: QtBot,
    bare_controller: AppController,
) -> None:
    # Arrange
    with qtbot.waitSignal(bare_controller.totalResultsChanged, timeout=3000):
        bare_controller.unlock(_TEST_PASSWORD)
    path = bare_controller._search_model.get_path(0)
    digest = "a" * 64
    info = os.stat(path)
    bare_controller._repo.set_content_hashes([(path, digest, info.st_size, info.st_mtime_ns)])

    # Act
    bare_controller.selectResult(0)
    fresh = bare_controller.detailsHtml
    card_sha = bare_controller._search_model.data(
        bare_controller._search_model.index(0, 0), SearchListModel.Sha256Role,
    )
    bare_controller._repo.set_content_hashes([(path, digest, info.st_size, info.st_mtime_ns + 1)])
    bare_controller.selectResult(0)
    stale = bare_controller.detailsHtml
    bare_controller.selectResult(1)
    unhashed = bare_controller.detailsHtml

    # Assert
    assert "File:SHA256" in fresh and digest in fresh
    assert "file changed since hashing" not in fresh
    assert card_sha == digest
    assert digest in stale and "file changed since hashing" in stale
    assert "File:SHA256" not in unhashed
    # The demo DB is module-scoped — leave no hash behind for other tests.
    bare_controller._repo.conn.execute(
        "UPDATE images SET content_sha256 = NULL, content_sha256_size = NULL, "
        "content_sha256_mtime_ns = NULL"
    )
    bare_controller._repo.commit()


def test_clear_details_cancels_pending_preview(
    qtbot: QtBot,
    bare_controller: AppController,
) -> None:
    # Arrange — arm the debounce timer without letting it fire
    with qtbot.waitSignal(bare_controller.totalResultsChanged, timeout=3000):
        bare_controller.unlock(_TEST_PASSWORD)
    bare_controller.selectResult(0)
    assert bare_controller._preview_delay_timer.isActive()

    # Act
    bare_controller._clear_details()

    # Assert — timer is stopped and pending path is cleared
    assert not bare_controller._preview_delay_timer.isActive()
    assert bare_controller._pending_preview_path == ""
    assert bare_controller.selectedImageSource == ""


def test_clearStatus_with_status_message_clears_text_and_error_flag(
    bare_controller: AppController,
) -> None:
    # Arrange
    bare_controller._set_status("Temporary warning", error=True)
    assert bare_controller.statusText == "Temporary warning"
    assert bare_controller.statusIsError is True

    # Act
    bare_controller.clearStatus()

    # Assert
    assert bare_controller.statusText == ""
    assert bare_controller.statusIsError is False


def test_folder_operation_status_formats_folder_operation_and_detail(
    bare_controller: AppController,
) -> None:
    # Arrange / Act
    bare_controller._set_folder_operation_status(
        "Holiday Photos", "Previews", "2 / 2 built"
    )

    # Assert
    assert bare_controller.statusText == "Holiday Photos, Previews: 2 / 2 built"
    assert bare_controller.statusFolderName == "Holiday Photos"


def test_regular_status_clears_folder_name_context(
    bare_controller: AppController,
) -> None:
    # Arrange
    bare_controller._set_folder_operation_status(
        "Holiday Photos", "Previews", "2 / 2 built"
    )

    # Act
    bare_controller._set_status("Folder list reloaded.")

    # Assert
    assert bare_controller.statusText == "Folder list reloaded."
    assert bare_controller.statusFolderName == ""


def test_year_counts_finished_latest_request_clears_loading_state(
    bare_controller: AppController,
) -> None:
    # Arrange
    bare_controller._year_counts_worker = SimpleNamespace(_serial=7)
    bare_controller._year_counts_loading_serial = 7
    bare_controller._set_year_counts_loading(True)

    # Act
    bare_controller._on_year_counts_finished()

    # Assert
    assert bare_controller.isLoadingYearCounts is False


def test_year_counts_worker_finished_joins_and_releases_thread(
    qtbot: QtBot,
    bare_controller: AppController,
) -> None:
    worker = QThread()
    worker._serial = 1
    bare_controller._year_counts_worker = worker
    bare_controller._year_counts_loading_serial = 1
    worker.started.connect(worker.quit)
    worker.finished.connect(bare_controller._on_year_counts_finished)

    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()

    assert bare_controller._year_counts_worker is None
    assert bare_controller.isLoadingYearCounts is False


def test_year_counts_finished_with_queued_request_keeps_loading_state(
    bare_controller: AppController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    scheduled: list[int] = []
    bare_controller._year_counts_worker = SimpleNamespace(_serial=7)
    bare_controller._pending_year_counts_serial = 8
    bare_controller._year_counts_loading_serial = 8
    bare_controller._set_year_counts_loading(True)
    monkeypatch.setattr(
        bare_controller,
        "_schedule_year_counts_reload",
        lambda serial: scheduled.append(serial),
    )

    # Act
    bare_controller._on_year_counts_finished()

    # Assert
    assert bare_controller.isLoadingYearCounts is True
    assert scheduled == [8]


def test_index_progress_with_folder_context_updates_standard_status(
    bare_controller: AppController,
) -> None:
    # Arrange
    bare_controller._scanning_folder_name = "Holiday Photos"
    bare_controller._last_progress_update = 0.0

    # Act
    bare_controller._on_index_progress(2, 8, "C:/photos/two.jpg")

    # Assert
    assert bare_controller.statusText == "Holiday Photos, Indexing: 2 / 8"


def test_preview_completion_with_folder_context_updates_standard_status(
    bare_controller: AppController,
) -> None:
    # Arrange
    bare_controller._preview_build_folder_id = 0
    bare_controller._preview_build_folder_name = "Holiday Photos"

    # Act
    bare_controller._on_preview_done(2, 2)

    # Assert
    assert bare_controller.statusText == "Holiday Photos, Previews: 2 / 2 built"


def test_preview_completion_joins_worker_before_clearing_reference(
    bare_controller: AppController,
) -> None:
    # Arrange
    wait_observations: list[bool] = []
    worker = SimpleNamespace()

    def wait() -> None:
        wait_observations.append(bare_controller._preview_worker is worker)

    worker.wait = wait
    bare_controller._preview_worker = worker  # type: ignore[assignment]
    bare_controller._preview_build_folder_id = 0
    bare_controller._preview_build_folder_name = "Holiday Photos"

    # Act
    bare_controller._on_preview_done(2, 2)

    # Assert
    assert wait_observations == [True]
    assert bare_controller._preview_worker is None


def test_ai_scan_failure_with_folder_context_updates_standard_error_status(
    bare_controller: AppController,
) -> None:
    # Arrange
    bare_controller._ai_scan_folder_name = "Holiday Photos"

    # Act
    bare_controller._on_ai_scan_failed("model unavailable")

    # Assert
    assert bare_controller.statusText == (
        "Holiday Photos, AI-Scan: Failed: model unavailable"
    )
    assert bare_controller.statusIsError is True


def test_maintenance_progress_with_folder_context_updates_standard_status(
    bare_controller: AppController,
) -> None:
    # Arrange
    bare_controller._maint_folder_name = "Holiday Photos"
    bare_controller._maint_status_operation = "Refresh Tags"

    # Act
    bare_controller._on_maint_progress(4, 10, "Refreshing")

    # Assert
    assert bare_controller.statusText == "Holiday Photos, Refresh Tags: 4 / 10"
    assert bare_controller.isRefreshingTags is False


def test_refresh_tags_activity_exposes_folder_progress_and_current_file(
    bare_controller: AppController,
) -> None:
    # Arrange
    bare_controller._maint_operation = "refresh_sidecars"
    bare_controller._maint_folder_name = "Holiday Photos"
    bare_controller._maint_status_operation = "Refresh Tags"

    # Act
    bare_controller._on_maint_progress(4, 10, "C:/photos/four.jpg")

    # Assert
    assert bare_controller.isRefreshingTags is True
    assert bare_controller.refreshTagsFolderName == "Holiday Photos"
    assert bare_controller.refreshTagsCurrent == 4
    assert bare_controller.refreshTagsTotal == 10
    assert bare_controller.refreshTagsCurrentFile == "C:/photos/four.jpg"


def test_cancel_refresh_tags_cancels_active_sidecar_worker(
    bare_controller: AppController,
) -> None:
    # Arrange
    canceled: list[bool] = []
    bare_controller._maint_operation = "refresh_sidecars"
    bare_controller._maint_worker = SimpleNamespace(
        cancel=lambda: canceled.append(True)
    )

    # Act
    bare_controller.cancelRefreshTags()
    bare_controller._maint_worker = None

    # Assert
    assert canceled == [True]


def test_search_with_existing_status_clears_notification(
    qtbot: QtBot,
    bare_controller: AppController,
) -> None:
    # Arrange
    with qtbot.waitSignal(bare_controller.totalResultsChanged, timeout=3000):
        bare_controller.unlock(_TEST_PASSWORD)
    bare_controller._set_status("Old message", error=True)

    # Act
    bare_controller.search("Canon")

    # Assert
    assert bare_controller.statusText == ""
    assert bare_controller.statusIsError is False


def test_on_search_failed_recompute_error_clears_busy_and_loading_state(
    bare_controller: AppController,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    bare_controller._set_search_busy_ui(True)
    bare_controller._loading = True

    def _boom() -> None:
        raise RuntimeError("recompute failed")

    monkeypatch.setattr(bare_controller, "_recompute_checked_in_results", _boom)

    # Act
    bare_controller._on_search_failed("unknown special query: malongo*")

    # Assert
    assert bare_controller.isSearching is False
    assert bare_controller._loading is False
    assert bare_controller.totalResults == 0
    assert bare_controller.checkedCount == 0
    assert bare_controller.checkedInResultsCount == 0


def test_selectResult_with_existing_status_clears_notification(
    qtbot: QtBot,
    bare_controller: AppController,
) -> None:
    # Arrange
    with qtbot.waitSignal(bare_controller.totalResultsChanged, timeout=3000):
        bare_controller.unlock(_TEST_PASSWORD)
    bare_controller._set_status("Old message", error=True)

    # Act
    bare_controller.selectResult(0)

    # Assert
    assert bare_controller.statusText == ""
    assert bare_controller.statusIsError is False
