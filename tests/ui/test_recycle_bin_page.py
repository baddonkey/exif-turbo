from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QMetaObject, QObject, QPoint, QPointF, QSize, Qt, QUrl
from PySide6.QtGui import QImage, QWheelEvent
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickImageProvider, QQuickItem, QQuickWindow
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.indexed_folder_repository import IndexedFolderRepository
from exif_turbo.data.recycle_bin_repository import RecycleBinRepository, RemovalSource
from exif_turbo.ui.models.settings_model import SettingsModel
from exif_turbo.ui.view_models.duplicate_controller import DuplicateController
from exif_turbo.ui.view_models.recycle_bin_controller import RecycleBinController
from tests.conftest import seed_content_hashes


def _visual_item(parent: QQuickItem, name: str) -> QQuickItem | None:
    if parent.objectName() == name:
        return parent
    for child in parent.childItems():
        found = _visual_item(child, name)
        if found is not None:
            return found
    return None


def _wheel(window: QQuickWindow, item: QQuickItem, delta: int, modifiers: Qt.KeyboardModifier) -> None:
    point = item.mapToScene(QPointF(item.width() / 2, item.height() / 2))
    global_point = QPointF(window.x() + point.x(), window.y() + point.y())
    event = QWheelEvent(
        point, global_point, QPoint(), QPoint(0, delta), Qt.MouseButton.NoButton,
        modifiers, Qt.ScrollPhase.NoScrollPhase, False,
    )
    QCoreApplication.sendEvent(window, event)
    QCoreApplication.processEvents()


class _PreviewProvider(QQuickImageProvider):
    def __init__(self) -> None:
        super().__init__(QQuickImageProvider.ImageType.Image)

    def requestImage(self, id: str, size: QSize, requestedSize: QSize) -> QImage:
        size.setWidth(1)
        size.setHeight(1)
        return QImage(1, 1, QImage.Format.Format_RGB32)


@pytest.mark.timeout(15)
def test_bin_page_hidden_refresh_keeps_large_bin_paged(tmp_path: Path, qtbot: QtBot) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    repository = RecycleBinRepository(images)
    images.upsert_image(str(tmp_path / "image.jpg"), "image.jpg", 0, 1, {}, "")
    template = repository.create_entry(
        tmp_path / "image.jpg", batch_id="batch", source="marked",
        image_size=1, sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    engine = QQmlEngine()
    engine.addImageProvider("preview", _PreviewProvider())
    engine.addImageProvider("recyclebin", _PreviewProvider())
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "exif_turbo" / "ui" / "qml" / "RecycleBinPage.qml"
    )))
    page = component.createWithInitialProperties({"binController": controller, "visible": False})
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    page.setWidth(1000)
    page.setHeight(700)
    window = QQuickWindow()
    window.resize(1000, 700)
    page.setParentItem(window.contentItem())
    window.show()
    qtbot.waitExposed(window)
    entries = [
        replace(template, id=str(number), original_path=str(tmp_path / f"{number}.jpg"))
        for number in range(250)
    ]

    # Act
    controller.model.set_entries(entries)
    QCoreApplication.processEvents()

    # Assert
    assert controller.model.rowCount() == controller.model.PAGE_SIZE
    item_count = page.findChild(QObject, "binItemCount")
    assert item_count is not None and item_count.property("text") == "Items: 250"
    entry_list = page.findChild(QObject, "recycleBinList")
    assert entry_list is not None and entry_list.property("count") == 0
    page.setVisible(True)
    qtbot.waitUntil(lambda: int(entry_list.property("count")) >= controller.model.PAGE_SIZE)
    assert controller.model.entryIdAt(0) == entries[0].id
    window.close()
    page.deleteLater()
    controller.detach()
    images.close()


def test_bin_page_filters_by_filename_and_source(tmp_path: Path, qtbot: QtBot) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    repository = RecycleBinRepository(images)
    entries: list[tuple[str, RemovalSource]] = [
        ("original.jpg", "duplicates"), ("export.jpg", "marked")
    ]
    for name, source in entries:
        path = tmp_path / name
        images.upsert_image(str(path), name, 0, 5, {}, "")
        repository.create_entry(
            path, batch_id="batch", source=source, image_size=5, sidecar_size=None,
            removed_at=datetime.now(timezone.utc), retention=None,
        )
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    engine = QQmlEngine()
    warnings: list[str] = []
    engine.warnings.connect(lambda errors: warnings.extend(error.toString() for error in errors))
    engine.addImageProvider("preview", _PreviewProvider())
    engine.addImageProvider("recyclebin", _PreviewProvider())
    component = QQmlComponent(
        engine,
        QUrl.fromLocalFile(str(
            Path(__file__).resolve().parents[2]
            / "src" / "exif_turbo" / "ui" / "qml" / "RecycleBinPage.qml"
        )),
    )
    assert component.isReady(), [error.toString() for error in component.errors()]
    page = component.createWithInitialProperties({"binController": controller})
    assert page is not None, [error.toString() for error in component.errors()]
    page.setProperty("width", 1000)
    page.setProperty("height", 700)
    entry_list = page.findChild(QObject, "recycleBinList")
    assert entry_list is not None
    qtbot.waitUntil(lambda: entry_list.property("count") == 2, timeout=3000)
    search = page.findChild(QObject, "binSearchField")
    source_filter = page.findChild(QObject, "binSourceFilter")
    item_count = page.findChild(QObject, "binItemCount")
    assert search is not None and source_filter is not None and item_count is not None
    assert item_count.property("text") == "Items: 2"

    # Act
    search.setProperty("text", "original")
    source_filter.setProperty("currentIndex", 1)

    # Assert
    assert controller.model.rowCount() == 1
    assert controller.model.data(
        controller.model.index(0), controller.model.FilenameRole
    ) == "original.jpg"
    assert item_count.property("text") == "1 of 2 items"
    search.setProperty("text", "no-matching-file")
    assert item_count.property("text") == "0 of 2 items"
    search.setProperty("text", "")
    assert item_count.property("text") == "1 of 2 items"
    source_filter.setProperty("currentIndex", 0)
    assert item_count.property("text") == "Items: 2"
    controller.model.set_entries([])
    assert item_count.property("text") == "Items: 0"
    assert warnings == []
    page.deleteLater()
    controller.detach()
    images.close()


@pytest.mark.parametrize("size", [(900, 600), (1472, 768)])
def test_bin_page_duplicate_moved_while_hidden_appears_when_opened(
    tmp_path: Path, qtbot: QtBot, size: tuple[int, int],
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    path = tmp_path / "A longer filename for a duplicate image (1).png"
    keeper = tmp_path / "A longer filename for a duplicate image.png"
    for image in (keeper, path):
        image.write_bytes(b"image")
        images.upsert_image(str(image), image.name, 0, 5, {}, "", folder_id=folder.id)
        seed_content_hashes(images, [image])
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options["likely"] = False
    settings.setDuplicateSettings(json.dumps(options))
    duplicate = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    duplicate.attach(images, folders, "")
    duplicate.operationCompleted.connect(lambda result: controller.refresh())
    engine = QQmlEngine()
    warnings: list[str] = []
    engine.warnings.connect(lambda errors: warnings.extend(error.toString() for error in errors))
    engine.addImageProvider("preview", _PreviewProvider())
    engine.addImageProvider("recyclebin", _PreviewProvider())
    component = QQmlComponent(
        engine, QUrl.fromLocalFile(str(
            Path(__file__).resolve().parents[2]
            / "src" / "exif_turbo" / "ui" / "qml" / "RecycleBinPage.qml"
        )),
    )
    page = component.createWithInitialProperties({"binController": controller})
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(*size)
    page.setParentItem(window.contentItem())
    page.setWidth(window.width())
    page.setHeight(window.height())
    window.widthChanged.connect(page.setWidth)
    window.heightChanged.connect(page.setHeight)
    page.setVisible(False)
    window.show()
    qtbot.waitExposed(window)
    with qtbot.waitSignal(duplicate.operationCompleted, timeout=10000):
        duplicate.startScan([str(tmp_path)])
    key = duplicate.model.data(duplicate.model.index(0), duplicate.model.GroupKeyRole)
    assert isinstance(key, str)
    duplicate.selectGroup(key)
    duplicate.setChoice(str(keeper), "keep")
    duplicate.setChoice(str(path), "bin")
    with qtbot.waitSignal(duplicate.operationCompleted, timeout=10000) as completed:
        duplicate.applyReviewed(duplicate.applyPreview())
    assert len(completed.args[0].moved) == 1
    entry_id = controller.model.all_ids()[0]

    # Act
    page.setVisible(True)
    qtbot.waitUntil(lambda: _visual_item(page, f"binEntry-{entry_id}") is not None, timeout=3000)
    entry = _visual_item(page, f"binEntry-{entry_id}")
    entry_list = _visual_item(page, "recycleBinList")

    # Assert
    assert entry is not None and entry_list is not None
    assert entry.isVisible() and entry_list.width() > 200
    assert entry.width() > 200 and entry.height() > 0
    assert entry.property("filename") == path.name
    assert QMetaObject.invokeMethod(entry, "click")
    assert page.property("activePath") == str(path)
    preview = _visual_item(page, "recycleBinPreview")
    assert preview is not None
    flick = _visual_item(preview, "zoomImageFlick")
    assert flick is not None and flick.width() > 0 and flick.height() > 0
    image = _visual_item(preview, "zoomImage")
    assert image is not None
    qtbot.waitUntil(lambda: float(image.property("paintedWidth")) > 0)
    point = flick.mapToScene(QPointF(flick.width() / 2, flick.height() / 2)).toPoint()
    assert 0 <= point.x() < window.width() and 0 <= point.y() < window.height(), (point, window.size())
    _wheel(window, flick, 120, Qt.KeyboardModifier.ControlModifier)
    assert float(preview.property("zoom")) == pytest.approx(1.2)
    _wheel(window, flick, -120, Qt.KeyboardModifier.NoModifier)
    assert float(flick.property("contentY")) > 0
    qtbot.waitUntil(lambda: not flick.property("moving"), timeout=3000)
    point = flick.mapToScene(QPointF(flick.width() / 2, flick.height() / 2)).toPoint()
    assert 0 <= point.x() < window.width() and 0 <= point.y() < window.height(), (point, window.size())
    QTest.mouseClick(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
    QTest.mouseDClick(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
    QTest.mouseRelease(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
    assert float(preview.property("zoom")) == pytest.approx(1.0)
    assert float(flick.property("contentY")) == pytest.approx(0.0)
    _wheel(window, flick, 120, Qt.KeyboardModifier.ControlModifier)
    page.setProperty("previewSource", "image://preview/another-image")
    assert float(preview.property("zoom")) == pytest.approx(1.0)
    assert warnings == []
    window.close()
    page.deleteLater()
    duplicate.detach()
    controller.detach()
    folders.close()
    images.close()


def test_bin_page_empty_confirmation_covers_filtered_out_entries(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    for name in ("first.jpg", "second.jpg"):
        path = tmp_path / name
        path.write_bytes(b"image")
        images.upsert_image(str(path), name, 0, 5, {}, "")
        images.mark_image(str(path), True)
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.start("move_marked")
    engine = QQmlEngine()
    engine.addImageProvider("preview", _PreviewProvider())
    engine.addImageProvider("recyclebin", _PreviewProvider())
    component = QQmlComponent(
        engine,
        QUrl.fromLocalFile(str(
            Path(__file__).resolve().parents[2]
            / "src" / "exif_turbo" / "ui" / "qml" / "RecycleBinPage.qml"
        )),
    )
    page = component.createWithInitialProperties({"binController": controller})
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(1000, 700)
    page.setParentItem(window.contentItem())
    page.setWidth(1000)
    page.setHeight(700)
    window.show()
    search = page.findChild(QObject, "binSearchField")
    button = page.findChild(QObject, "emptyRecycleBinButton")
    dialog = page.findChild(QObject, "emptyRecycleBinDialog")
    assert search is not None and button is not None and dialog is not None
    search.setProperty("text", "first")
    assert controller.model.rowCount() == 1

    # Act
    assert QMetaObject.invokeMethod(button, "click")
    qtbot.waitUntil(lambda: bool(dialog.property("visible")), timeout=3000)
    assert dialog.property("bytes") == "10"
    assert controller.model.totalCount == 2
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        assert QMetaObject.invokeMethod(dialog, "accept")

    # Assert
    assert controller.model.totalCount == 0
    window.close()
    page.deleteLater()
    controller.detach()
    images.close()


def test_bin_page_delete_selected_requires_typed_count_and_keeps_unselected(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    for name in ("first.jpg", "second.jpg"):
        path = tmp_path / name
        path.write_bytes(b"image")
        images.upsert_image(str(path), name, 0, 5, {}, "")
        images.mark_image(str(path), True)
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.start("move_marked")
    ids = {Path(entry.original_path).name: entry.id for entry in RecycleBinRepository(images).list_entries()}
    engine = QQmlEngine()
    engine.addImageProvider("recyclebin", _PreviewProvider())
    component = QQmlComponent(
        engine,
        QUrl.fromLocalFile(str(
            Path(__file__).resolve().parents[2]
            / "src" / "exif_turbo" / "ui" / "qml" / "RecycleBinPage.qml"
        )),
    )
    page = component.createWithInitialProperties({"binController": controller})
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(1200, 760)
    page.setParentItem(window.contentItem())
    page.setWidth(1200)
    page.setHeight(760)
    window.show()
    button = page.findChild(QObject, "deleteSelectedButton")
    dialog = page.findChild(QObject, "deleteSelectedDialog")
    count_field = page.findChild(QObject, "deleteSelectedCountField")
    search = page.findChild(QObject, "binSearchField")
    assert button is not None and dialog is not None and count_field is not None and search is not None
    assert not button.property("enabled")
    controller.model.setEntrySelected(ids["first.jpg"], True)
    search.setProperty("text", "second")

    # Act
    assert QMetaObject.invokeMethod(button, "click")
    qtbot.waitUntil(lambda: bool(dialog.property("visible")), timeout=3000)
    unconfirmed = dialog.property("confirmed")
    count_field.setProperty("text", "1")
    confirmed = dialog.property("confirmed")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        assert QMetaObject.invokeMethod(dialog, "accept")

    # Assert
    assert dialog.property("hiddenCount") == 1 and dialog.property("bytes") == "5"
    assert unconfirmed is False and confirmed is True
    assert controller.model.all_ids() == (ids["second.jpg"],)
    assert controller.model.selectedCount == 0
    window.close()
    page.deleteLater()
    controller.detach()
    images.close()


def test_bin_page_shown_selects_first_row_with_in_row_actions_and_clear_selection(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    for name in ("first.jpg", "second.jpg"):
        path = tmp_path / name
        path.write_bytes(b"image")
        images.upsert_image(str(path), name, 0, 5, {}, "")
        images.mark_image(str(path), True)
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.start("move_marked")
    engine = QQmlEngine()
    engine.addImageProvider("recyclebin", _PreviewProvider())
    component = QQmlComponent(
        engine,
        QUrl.fromLocalFile(str(
            Path(__file__).resolve().parents[2]
            / "src" / "exif_turbo" / "ui" / "qml" / "RecycleBinPage.qml"
        )),
    )
    page = component.createWithInitialProperties({"binController": controller})
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(1200, 760)
    page.setParentItem(window.contentItem())
    page.setWidth(1200)
    page.setHeight(760)
    first_id = controller.model.entryIdAt(0)

    # Act
    window.show()
    qtbot.waitUntil(lambda: page.property("activeEntryId") == first_id, timeout=3000)
    controller.model.setEntrySelected(first_id, True)
    clear = page.findChild(QObject, "clearBinSelectionButton")
    assert clear is not None
    assert QMetaObject.invokeMethod(clear, "click")

    # Assert
    assert page.property("previewSource") == f"image://recyclebin/{first_id}"
    assert controller.model.selectedCount == 0
    entry = _visual_item(page, f"binEntry-{first_id}")
    assert entry is not None
    actions = _visual_item(entry, "binEntryActions")
    assert actions is not None and actions.width() > 0
    right = actions.mapToItem(entry, QPointF(actions.width(), 0)).x()
    assert actions.mapToItem(entry, QPointF(0, 0)).x() > entry.width() / 3
    assert entry.width() - 80 < right <= entry.width()
    window.close()
    page.deleteLater()
    controller.detach()
    images.close()


def test_bin_page_interrupted_entry_shows_only_retry_pill(tmp_path: Path, qtbot: QtBot) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    for name in ("stuck.jpg", "normal.jpg"):
        path = tmp_path / name
        path.write_bytes(b"image")
        images.upsert_image(str(path), name, 0, 5, {}, "")
        images.mark_image(str(path), True)
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.start("move_marked")
    entries = {Path(entry.original_path).name: entry.id for entry in RecycleBinRepository(images).list_entries()}
    RecycleBinRepository(images).transition(
        entries["stuck.jpg"], "binned", "restoring", destination=tmp_path / "restored.jpg",
    )
    controller.refresh()
    engine = QQmlEngine()
    engine.addImageProvider("recyclebin", _PreviewProvider())
    component = QQmlComponent(
        engine,
        QUrl.fromLocalFile(str(
            Path(__file__).resolve().parents[2]
            / "src" / "exif_turbo" / "ui" / "qml" / "RecycleBinPage.qml"
        )),
    )
    page = component.createWithInitialProperties({"binController": controller})
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(1200, 760)
    page.setParentItem(window.contentItem())
    page.setWidth(1200)
    page.setHeight(760)

    # Act
    window.show()
    qtbot.waitUntil(lambda: _visual_item(page, f"binEntry-{entries['normal.jpg']}") is not None, timeout=3000)
    stuck = _visual_item(page, f"binEntry-{entries['stuck.jpg']}")
    normal = _visual_item(page, f"binEntry-{entries['normal.jpg']}")

    # Assert
    assert stuck is not None and normal is not None
    assert _visual_item(stuck, "binRetryEntry").isVisible()
    assert not _visual_item(stuck, "binRestoreEntry").isVisible()
    assert not _visual_item(normal, "binRetryEntry").isVisible()
    assert _visual_item(normal, "binRestoreEntry").isVisible()
    window.close()
    page.deleteLater()
    controller.detach()
    images.close()
