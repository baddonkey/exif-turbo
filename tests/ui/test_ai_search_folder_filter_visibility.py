from __future__ import annotations

import os
from contextlib import closing
from pathlib import Path
from threading import Event
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QCoreApplication, QMetaObject, QMimeData, QObject, QPoint, QPointF, QSize, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QGuiApplication, QImage
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from exif_turbo.data.ai_vec1_repository import AiVec1Repository
from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.indexing.ai_indexer_service import AiIndexerService
from exif_turbo.ui.models.checked_filter_proxy_model import CheckedFilterProxyModel
from exif_turbo.ui.models.exif_list_model import ExifListModel
from exif_turbo.ui.models.folder_list_model import FolderListModel
from exif_turbo.ui.models.search_list_model import SearchListModel
from exif_turbo.ui.models.settings_model import SettingsModel
from exif_turbo.ui.providers.preview_image_provider import PreviewImageProvider
from exif_turbo.ui.providers.raw_image_provider import RawImageProvider
from exif_turbo.ui.providers.thumb_image_provider import ThumbnailImageProvider
from exif_turbo.ui.view_models.app_controller import AppController
from tests.ui.test_folder_management import (
    _PAUSE_MS,
    _QML_PATH,
    _wait_for_folder_idle,
    folder_demo_db,  # noqa: F401 - pytest fixture
)


def test_ai_search_mode_keeps_folder_filter_visible(
    qtbot: QtBot,
    folder_demo_db: tuple[Path, Path, Path, Path],
) -> None:
    # Arrange
    db_path, base, alpha_dir, beta_dir = folder_demo_db

    search_model = SearchListModel(cache_dir=base / "thumbs")
    exif_model = ExifListModel()
    folder_model = FolderListModel()
    settings_model = SettingsModel(base / "settings.json")
    controller = AppController(db_path, search_model, exif_model, folder_model)

    engine = QQmlApplicationEngine()
    engine.addImageProvider("preview", PreviewImageProvider())
    engine.addImageProvider("raw", RawImageProvider())
    ctx = engine.rootContext()
    ctx.setContextProperty("controller", controller)
    ctx.setContextProperty("searchModel", search_model)
    ctx.setContextProperty("exifModel", exif_model)
    ctx.setContextProperty("folderListModel", folder_model)
    ctx.setContextProperty("settingsModel", settings_model)
    ctx.setContextProperty("thirdPartyLicensesHtml", "")
    ctx.setContextProperty("userManualUrl", "")
    engine.load(QUrl.fromLocalFile(str(_QML_PATH)))

    qtbot.waitUntil(lambda: bool(engine.rootObjects()), timeout=5000)
    root = engine.rootObjects()[0]

    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock("")
    qtbot.wait(_PAUSE_MS)

    with qtbot.waitSignal(controller.indexedFoldersChanged, timeout=3000):
        controller.addIndexedFolder(QUrl.fromLocalFile(str(alpha_dir)).toString())
    qtbot.wait(_PAUSE_MS)
    with qtbot.waitSignal(controller.indexedFoldersChanged, timeout=3000):
        controller.addIndexedFolder(QUrl.fromLocalFile(str(beta_dir)).toString())
    qtbot.wait(_PAUSE_MS)

    folder_combo = root.findChild(QQuickItem, "folderMultiCombo")
    assert folder_combo is not None
    assert folder_combo.property("visible") is True

    # Act
    controller.setAiSearchMode(True)
    root.setProperty("_aiSearchMode", True)
    qtbot.wait(_PAUSE_MS)

    # Assert
    assert folder_combo.property("visible") is True


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_image_search_replacement_and_escape_preserve_committed_query(
    qtbot: QtBot,
    folder_demo_db: tuple[Path, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    theme: str,
) -> None:
    # Arrange
    extension_value = os.environ.get("EXIF_TURBO_VEC1_EXTENSION")
    if not extension_value:
        pytest.skip("EXIF_TURBO_VEC1_EXTENSION is not configured")
    extension = Path(extension_value)
    if not extension.is_file():
        pytest.fail("EXIF_TURBO_VEC1_EXTENSION does not point to a file")
    monkeypatch.setattr(
        "exif_turbo.data.ai_search_session.bundled_vec1_extension", lambda: extension
    )
    db_path, base, alpha_dir, beta_dir = folder_demo_db
    search_model = SearchListModel(cache_dir=base / "thumbs")
    exif_model = ExifListModel()
    folder_model = FolderListModel()
    controller = AppController(db_path, search_model, exif_model, folder_model)
    filter_proxy = CheckedFilterProxyModel()
    filter_proxy.setSourceModel(search_model)
    controller.set_filter_proxy(filter_proxy)
    settings_model = SettingsModel(base / "settings.json")
    settings_model._theme = theme
    engine = QQmlApplicationEngine()
    engine.addImageProvider("preview", PreviewImageProvider())
    engine.addImageProvider("raw", RawImageProvider())
    for name, value in (
        ("controller", controller), ("searchModel", search_model), ("exifModel", exif_model),
        ("folderListModel", folder_model), ("settingsModel", settings_model),
        ("filteredSearchModel", filter_proxy),
        ("thirdPartyLicensesHtml", ""), ("userManualUrl", ""),
    ):
        engine.rootContext().setContextProperty(name, value)
    engine.addImageProvider("thumb", ThumbnailImageProvider())
    engine.load(QUrl.fromLocalFile(str(_QML_PATH)))
    root = engine.rootObjects()[0]
    assert isinstance(root, QQuickWindow)
    root.resize(root.minimumWidth(), root.minimumHeight())
    started, release = Event(), Event()

    def encode(_self: AiIndexerService, image: Image.Image) -> np.ndarray:
        pixel = image.getpixel((0, 0))
        vector = np.zeros(512, dtype=np.float32)
        if pixel == (255, 0, 0):
            started.set()
            if not release.wait(10):
                raise RuntimeError("Timed out waiting for simulated inference")
        vector[int(pixel == (0, 0, 255))] = 1
        return vector

    monkeypatch.setattr(AiIndexerService, "encode_image", encode)
    try:
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.unlock("")
        for folder in (alpha_dir, beta_dir):
            with qtbot.waitSignal(controller.indexedFoldersChanged, timeout=5000):
                controller.addIndexedFolder(QUrl.fromLocalFile(str(folder)).toString())
        _wait_for_folder_idle(qtbot, controller)
        first, second = alpha_dir / "canon_0.jpg", beta_dir / "nikon_1.jpg"
        with closing(AiVec1Repository(db_path, "", extension)) as vectors:
            vectors.load()
            vectors.add_images(np.eye(2, 512, dtype=np.float32), [str(first), str(second)])
            vectors.save()

        red, blue = base / "red.png", base / "blue.png"
        Image.new("RGB", (8, 8), "red").save(red)
        Image.new("RGB", (8, 8), "blue").save(blue)
        controller.setAiEnabled(True)
        controller.setAiSearchMode(True)
        root.setProperty("_aiSearchMode", True)
        camera = root.findChild(QQuickItem, "searchByImageButton")
        field = root.findChild(QQuickItem, "searchField")
        remove = root.findChild(QQuickItem, "removeImageSearchButton")
        popup = root.findChild(QObject, "searchByImagePopup")
        assert camera is not None and field is not None and remove is not None and popup is not None
        root.requestActivate()
        camera.forceActiveFocus()
        qtbot.waitUntil(camera.hasActiveFocus)
        QTest.keyClick(root, Qt.Key.Key_Space)
        qtbot.waitUntil(lambda: popup.property("opened") is True)
        assert 0 <= popup.property("x") <= root.width() - popup.property("width")
        QTest.keyClick(root, Qt.Key.Key_Escape)
        qtbot.waitUntil(lambda: not popup.property("opened") and camera.hasActiveFocus())

        field.forceActiveFocus()
        QGuiApplication.clipboard().setText("prior AI draft")
        QTest.keyClick(root, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        assert field.property("text") == "prior AI draft"
        assert controller.searchByImageUrls([QUrl.fromLocalFile(str(first))])
        assert controller.imageSearchLabel == first.name
        qtbot.waitUntil(lambda: not controller.imageSearchPending)
        assert controller.totalResults == 0
        assert "No similar photos found." in controller.imageSearchMessage
        assert not controller.searchByImageUrls([QUrl("https://example.invalid/photo.jpg")])
        assert not controller.searchByImageUrls([QUrl.fromLocalFile(str(red)), QUrl.fromLocalFile(str(blue))])
        assert controller.imageSearchLabel == first.name

        # Act
        if theme == "dark":
            camera.forceActiveFocus()
            QTest.keyClick(root, Qt.Key.Key_Space)
            qtbot.waitUntil(lambda: popup.property("opened") is True)
            pos = QPointF(
                popup.property("x") + popup.property("width") / 2,
                popup.property("y") + popup.property("height") / 2,
            )
        else:
            pos = camera.mapToScene(QPointF(2, 2))
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(red))])
        enter = QDragEnterEvent(
            pos.toPoint(), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        QCoreApplication.sendEvent(root, enter)
        assert enter.isAccepted()
        drop = QDropEvent(
            pos, Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        QCoreApplication.sendEvent(root, drop)
        assert drop.isAccepted()
        qtbot.waitUntil(started.is_set)
        if theme == "light":
            controller.cancelImageSearch()
            assert not controller.imageSearchPending
        assert controller.imageSearchLabel == (first.name if theme == "light" else red.name)
        camera.forceActiveFocus()
        QTest.keyClick(root, Qt.Key.Key_Space)
        qtbot.waitUntil(lambda: popup.property("opened") is True)
        QGuiApplication.clipboard().setImage(QImage(str(blue)))
        QTest.keyClick(root, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        qtbot.waitUntil(lambda: controller.imageSearchPending and not popup.property("opened"))
        assert controller.imageSearchLabel == "Pasted image"
        assert controller.imageSearchThumbnail.startswith("data:image/png;base64,")
        release.set()
        qtbot.waitUntil(lambda: not controller.imageSearchPending, timeout=5000)
        assert controller.imageSearchLabel == "Pasted image"
        assert controller.totalResults == 1 and search_model.get_path(0) == str(second)
        if theme == "light":
            visible_counts: list[int] = []

            def record_count() -> None:
                visible_counts.append(search_model.rowCount())

            with closing(AiVec1Repository(db_path, "", extension)) as vectors:
                vectors.load()
                vectors.upsert_images(np.eye(2, 512, dtype=np.float32)[1:], [str(first)])
                vectors.save()
            search_model.modelReset.connect(record_count)
            try:
                controller._image_search_timer.timeout.emit()
                qtbot.waitUntil(lambda: not controller.imageSearchPending and controller.totalResults == 2)
            finally:
                search_model.modelReset.disconnect(record_count)
            assert visible_counts == [2]
        assert remove.isVisible()
        assert QMetaObject.invokeMethod(remove, "clicked")

        # Assert
        assert controller.imageSearchLabel == ""
        assert controller.totalResults == 0
        assert field.property("text") == "prior AI draft"

        if theme == "dark":
            tabs = root.findChild(QQuickItem, "mainTabBar")
            browse_button = root.findChild(QQuickItem, "browseFindSimilarButton")
            assert tabs is not None and browse_button is not None
            tabs.setProperty("currentIndex", root.property("browseTab"))
            with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
                controller.browseFolder(str(beta_dir))
            with closing(ImageIndexRepository(db_path, key="")) as metadata:
                image_id = metadata.conn.execute(
                    "SELECT id FROM images WHERE path = ?", (str(second),)
                ).fetchone()[0]
            assert controller.selectResultById(image_id) >= 0
            qtbot.waitUntil(browse_button.isVisible)
            assert QMetaObject.invokeMethod(browse_button, "clicked")
            qtbot.waitUntil(lambda: controller.imageSearchLabel == second.name)
            assert tabs.property("currentIndex") == root.property("searchTab")
            assert field.property("text") == "prior AI draft"
    finally:
        release.set()
        QGuiApplication.clipboard().clear()
        controller.close()
        engine.deleteLater()


def test_ai_search_folder_filter_change_keeps_search_field_text(
    qtbot: QtBot,
    folder_demo_db: tuple[Path, Path, Path, Path],
) -> None:
    # Arrange
    db_path, base, alpha_dir, beta_dir = folder_demo_db

    search_model = SearchListModel(cache_dir=base / "thumbs")
    exif_model = ExifListModel()
    folder_model = FolderListModel()
    settings_model = SettingsModel(base / "settings.json")
    controller = AppController(db_path, search_model, exif_model, folder_model)

    engine = QQmlApplicationEngine()
    engine.addImageProvider("preview", PreviewImageProvider())
    engine.addImageProvider("raw", RawImageProvider())
    ctx = engine.rootContext()
    ctx.setContextProperty("controller", controller)
    ctx.setContextProperty("searchModel", search_model)
    ctx.setContextProperty("exifModel", exif_model)
    ctx.setContextProperty("folderListModel", folder_model)
    ctx.setContextProperty("settingsModel", settings_model)
    ctx.setContextProperty("thirdPartyLicensesHtml", "")
    ctx.setContextProperty("userManualUrl", "")
    engine.load(QUrl.fromLocalFile(str(_QML_PATH)))

    qtbot.waitUntil(lambda: bool(engine.rootObjects()), timeout=5000)
    root = engine.rootObjects()[0]

    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock("")
    qtbot.wait(_PAUSE_MS)

    with qtbot.waitSignal(controller.indexedFoldersChanged, timeout=3000):
        controller.addIndexedFolder(QUrl.fromLocalFile(str(alpha_dir)).toString())
    qtbot.wait(_PAUSE_MS)
    with qtbot.waitSignal(controller.indexedFoldersChanged, timeout=3000):
        controller.addIndexedFolder(QUrl.fromLocalFile(str(beta_dir)).toString())
    qtbot.wait(_PAUSE_MS)

    search_field = root.findChild(QQuickItem, "searchField")
    assert search_field is not None

    controller.setAiSearchMode(True)
    root.setProperty("_aiSearchMode", True)
    search_field.setProperty("text", "boats")
    qtbot.wait(_PAUSE_MS)

    # Act
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.setSearchFolderFilter(str(alpha_dir))
    qtbot.wait(_PAUSE_MS)

    # Assert
    assert search_field.property("text") == "boats"

    controller.close()
    engine.deleteLater()
    qtbot.wait(200)


def test_ai_search_select_all_marks_only_ai_results(
    qtbot: QtBot,
    folder_demo_db: tuple[Path, Path, Path, Path],
) -> None:
    # Arrange
    db_path, base, alpha_dir, beta_dir = folder_demo_db
    ai_result_paths = [str(alpha_dir / "canon_0.jpg"), str(beta_dir / "nikon_1.jpg")]

    search_model = SearchListModel(cache_dir=base / "thumbs")
    exif_model = ExifListModel()
    folder_model = FolderListModel()
    settings_model = SettingsModel(base / "settings.json")
    controller = AppController(db_path, search_model, exif_model, folder_model)

    engine = QQmlApplicationEngine()
    engine.addImageProvider("preview", PreviewImageProvider())
    engine.addImageProvider("raw", RawImageProvider())
    ctx = engine.rootContext()
    ctx.setContextProperty("controller", controller)
    ctx.setContextProperty("searchModel", search_model)
    ctx.setContextProperty("exifModel", exif_model)
    ctx.setContextProperty("folderListModel", folder_model)
    ctx.setContextProperty("settingsModel", settings_model)
    ctx.setContextProperty("thirdPartyLicensesHtml", "")
    ctx.setContextProperty("userManualUrl", "")
    engine.load(QUrl.fromLocalFile(str(_QML_PATH)))

    qtbot.waitUntil(lambda: bool(engine.rootObjects()), timeout=5000)
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock("")
    _wait_for_folder_idle(qtbot, controller)

    for folder in (alpha_dir, beta_dir):
        with qtbot.waitSignal(controller.indexedFoldersChanged, timeout=3000):
            controller.addIndexedFolder(QUrl.fromLocalFile(str(folder)).toString())
        _wait_for_folder_idle(qtbot, controller)

    controller.setAiSearchMode(True)
    fake_rows = [
        (1, ai_result_paths[0], "canon_0.jpg", "{}", 123, 1.0),
        (5, ai_result_paths[1], "nikon_1.jpg", "{}", 123, 1.0),
    ]
    with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
        def _emit_ai_results(worker: object) -> None:
            worker.results_ready.emit(fake_rows, len(fake_rows), [], worker._serial)  # type: ignore[attr-defined]

        mocked_run.side_effect = _emit_ai_results
        with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
            controller.aiSearch("boats", "normal")

    assert search_model.rowCount() == len(ai_result_paths)

    # Act
    controller.selectAll()
    qtbot.waitUntil(lambda: controller.isBusy is False, timeout=5000)

    repo = ImageIndexRepository(db_path, key="")
    marked_paths = set(repo.get_marked_paths())
    repo.close()

    # Assert
    assert marked_paths == set(ai_result_paths)

    controller.close()
    engine.deleteLater()
    qtbot.wait(200)


def test_clear_search_button_in_ai_mode_triggers_empty_ai_search(
    qtbot: QtBot,
    folder_demo_db: tuple[Path, Path, Path, Path],
) -> None:
    # Arrange
    db_path, base, alpha_dir, beta_dir = folder_demo_db

    search_model = SearchListModel(cache_dir=base / "thumbs")
    exif_model = ExifListModel()
    folder_model = FolderListModel()
    settings_model = SettingsModel(base / "settings.json")
    controller = AppController(db_path, search_model, exif_model, folder_model)

    engine = QQmlApplicationEngine()
    engine.addImageProvider("preview", PreviewImageProvider())
    engine.addImageProvider("raw", RawImageProvider())
    ctx = engine.rootContext()
    ctx.setContextProperty("controller", controller)
    ctx.setContextProperty("searchModel", search_model)
    ctx.setContextProperty("exifModel", exif_model)
    ctx.setContextProperty("folderListModel", folder_model)
    ctx.setContextProperty("settingsModel", settings_model)
    ctx.setContextProperty("thirdPartyLicensesHtml", "")
    ctx.setContextProperty("userManualUrl", "")
    engine.load(QUrl.fromLocalFile(str(_QML_PATH)))

    qtbot.waitUntil(lambda: bool(engine.rootObjects()), timeout=5000)
    root = engine.rootObjects()[0]
    qml_window: QQuickWindow = root  # type: ignore[assignment]

    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock("")
    qtbot.wait(_PAUSE_MS)

    with qtbot.waitSignal(controller.indexedFoldersChanged, timeout=3000):
        controller.addIndexedFolder(QUrl.fromLocalFile(str(alpha_dir)).toString())
    qtbot.wait(_PAUSE_MS)
    with qtbot.waitSignal(controller.indexedFoldersChanged, timeout=3000):
        controller.addIndexedFolder(QUrl.fromLocalFile(str(beta_dir)).toString())
    qtbot.wait(_PAUSE_MS)

    search_field = root.findChild(QQuickItem, "searchField")
    clear_mouse = root.findChild(QQuickItem, "clearSearchMouse")
    assert search_field is not None
    assert clear_mouse is not None

    controller.setAiSearchMode(True)
    root.setProperty("_aiSearchMode", True)

    with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
        def _emit_results(worker: object) -> None:
            worker.results_ready.emit([], 0, [], worker._serial)  # type: ignore[attr-defined]

        mocked_run.side_effect = _emit_results

        with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
            controller.aiSearch("boats", "normal")
        qtbot.wait(_PAUSE_MS)
        assert controller._last_ai_query == "boats"  # type: ignore[attr-defined]

        # Act
        search_field.setProperty("text", "boats")
        click_pos = clear_mouse.mapToScene(
            QPointF(clear_mouse.width() / 2.0, clear_mouse.height() / 2.0)
        )
        with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
            QTest.mouseClick(
                qml_window,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
                QPoint(int(click_pos.x()), int(click_pos.y())),
            )
        qtbot.wait(_PAUSE_MS)

    # Assert
    assert search_field.property("text") == ""
    assert controller._last_ai_query == ""  # type: ignore[attr-defined]

    controller.close()
    engine.deleteLater()
    qtbot.wait(200)

def test_search_field_context_menu_pastes_text_and_image(
    qtbot: QtBot,
    folder_demo_db: tuple[Path, Path, Path, Path],
) -> None:
    # Arrange
    db_path, base, _alpha_dir, _beta_dir = folder_demo_db
    search_model = SearchListModel(cache_dir=base / "thumbs")
    controller = AppController(db_path, search_model, ExifListModel(), FolderListModel())
    engine = QQmlApplicationEngine()
    engine.addImageProvider("preview", PreviewImageProvider())
    engine.addImageProvider("raw", RawImageProvider())
    for name, value in (
        ("controller", controller), ("searchModel", search_model), ("exifModel", ExifListModel()),
        ("folderListModel", FolderListModel()), ("settingsModel", SettingsModel(base / "settings.json")),
        ("thirdPartyLicensesHtml", ""), ("userManualUrl", ""),
    ):
        engine.rootContext().setContextProperty(name, value)
    engine.load(QUrl.fromLocalFile(str(_QML_PATH)))
    qtbot.waitUntil(lambda: bool(engine.rootObjects()), timeout=5000)
    root = engine.rootObjects()[0]
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
        controller.unlock("")
    field = root.findChild(QQuickItem, "searchField")
    menu = root.findChild(QObject, "searchFieldMenu")
    paste = root.findChild(QObject, "searchFieldPasteItem")
    assert field is not None and menu is not None and paste is not None
    controller.setAiEnabled(True)
    controller.setAiSearchMode(True)
    root.setProperty("_aiSearchMode", True)
    qtbot.waitExposed(root)
    qtbot.wait(_PAUSE_MS)

    def choose_paste() -> None:
        QTest.mouseClick(root, Qt.MouseButton.RightButton, pos=field.mapToScene(QPointF(5, 5)).toPoint())
        qtbot.waitUntil(lambda: menu.property("opened") is True)
        QMetaObject.invokeMethod(paste, "triggered")
        menu.close()
        qtbot.waitUntil(lambda: menu.property("visible") is False)

    # Act
    QGuiApplication.clipboard().setText("red deer")
    choose_paste()
    pasted_text = field.property("text")
    QGuiApplication.clipboard().setImage(QImage(QSize(8, 8), QImage.Format.Format_RGB32))
    choose_paste()

    # Assert
    assert pasted_text == "red deer"
    qtbot.waitUntil(lambda: controller.imageSearchLabel == "Pasted image" or controller.imageSearchMessage != "")
    controller.close()


def _find_items(item: QQuickItem, object_name: str) -> list[QQuickItem]:
    """Return descendants by objectName, including ListView delegates findChildren misses."""
    found: list[QQuickItem] = []
    for child in item.childItems():
        if child.objectName() == object_name:
            found.append(child)
        found.extend(_find_items(child, object_name))
    return found


def test_browse_button_after_image_search_opens_target_folder(
    qtbot: QtBot,
    folder_demo_db: tuple[Path, Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    extension_value = os.environ.get("EXIF_TURBO_VEC1_EXTENSION")
    if not extension_value:
        pytest.skip("EXIF_TURBO_VEC1_EXTENSION is not configured")
    extension = Path(extension_value)
    monkeypatch.setattr("exif_turbo.data.ai_search_session.bundled_vec1_extension", lambda: extension)
    db_path, base, alpha_dir, beta_dir = folder_demo_db
    search_model = SearchListModel(cache_dir=base / "thumbs")
    controller = AppController(db_path, search_model, ExifListModel(), FolderListModel())
    filter_proxy = CheckedFilterProxyModel()
    filter_proxy.setSourceModel(search_model)
    controller.set_filter_proxy(filter_proxy)
    engine = QQmlApplicationEngine()
    engine.addImageProvider("thumb", ThumbnailImageProvider())
    for name, value in (
        ("controller", controller), ("searchModel", search_model), ("filteredSearchModel", filter_proxy),
        ("exifModel", ExifListModel()), ("folderListModel", FolderListModel()),
        ("settingsModel", SettingsModel(base / "settings.json")),
        ("thirdPartyLicensesHtml", ""), ("userManualUrl", ""),
    ):
        engine.rootContext().setContextProperty(name, value)
    engine.load(QUrl.fromLocalFile(str(_QML_PATH)))
    root = engine.rootObjects()[0]
    assert isinstance(root, QQuickWindow)
    with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
        controller.unlock("")
    for folder in (alpha_dir, beta_dir):
        with qtbot.waitSignal(controller.indexedFoldersChanged, timeout=5000):
            controller.addIndexedFolder(QUrl.fromLocalFile(str(folder)).toString())
    _wait_for_folder_idle(qtbot, controller)
    images = sorted(alpha_dir.glob("*.jpg")) + sorted(beta_dir.glob("*.jpg"))
    vectors = np.zeros((len(images), 512), dtype=np.float32)
    vectors[:, 0] = 1
    with closing(AiVec1Repository(db_path, "", extension)) as repository:
        repository.load()
        repository.add_images(vectors, [str(path) for path in images])
        repository.save()
    controller.setAiEnabled(True)
    controller.setAiSearchMode(True)
    root.setProperty("_aiSearchMode", True)
    qtbot.waitExposed(root)
    controller.selectResult(0)
    assert controller.searchByPreview("normal", search_model.get_image_id(0))
    qtbot.waitUntil(lambda: not controller.imageSearchPending and controller.totalResults > 0, timeout=5000)
    qtbot.wait(_PAUSE_MS)
    target_id = search_model.get_image_id(1)
    target_folder = str(Path(search_model.get_path(1)).parent)
    nav_areas = _find_items(root.contentItem(), "browseNavArea")
    assert len(nav_areas) > 1

    # Act
    QMetaObject.invokeMethod(nav_areas[1], "navigateToBrowse")

    # Assert
    qtbot.waitUntil(lambda: root.property("_browseJumpLoading") is False, timeout=5000)
    assert controller._folder_filter == target_folder
    assert controller.totalResults > 0
    assert search_model.get_image_id(controller._current_result_row) == target_id
    controller.close()
