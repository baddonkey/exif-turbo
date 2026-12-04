from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QElapsedTimer, QEvent, Property, QMetaObject, QObject, QPointF, Qt, QUrl
from PySide6.QtGui import QMouseEvent
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.indexed_folder_repository import IndexedFolderRepository
from exif_turbo.ui.models.settings_model import SettingsModel
from exif_turbo.ui.view_models.duplicate_controller import DuplicateController
from tests.ui.test_recycle_bin_page import _PreviewProvider, _wheel


class _Folders(QObject):
    def __init__(self, *paths: Path, sets: list[dict[str, object]] | None = None) -> None:
        super().__init__()
        self._json = json.dumps([{"path": str(path), "name": path.name} for path in paths])
        self._sets_json = json.dumps(sets or [])

    @Property(str, constant=True)
    def searchFolderListJson(self) -> str:
        return self._json

    @Property(str, constant=True)
    def imageSetsJson(self) -> str:
        return self._sets_json


def _find_visual_item(root: QQuickItem, name: str) -> QQuickItem | None:
    if root.objectName() == name:
        return root
    for child in root.childItems():
        found = _find_visual_item(child, name)
        if found is not None:
            return found
    return None


def _event_clock_ms() -> int:
    # Synthetic mouse events must not predate earlier real or synthetic events.
    clock = QElapsedTimer()
    clock.start()
    return clock.msecsSinceReference()


def test_duplicates_page_confirms_and_applies_reviewed_group(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    for name in ("first.jpg", "second.jpg"):
        path = tmp_path / name
        path.write_bytes(b"identical")
        images.upsert_image(str(path), name, 0, 9, {}, "", folder_id=folder.id)
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options["likely"] = False
    settings.setDuplicateSettings(json.dumps(options))
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    app_controller = _Folders(tmp_path)
    engine = QQmlEngine()
    warnings: list[str] = []
    engine.warnings.connect(lambda errors: warnings.extend(error.toString() for error in errors))
    engine.addImageProvider("preview", _PreviewProvider())
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "exif_turbo" / "ui" / "qml" / "DuplicatesPage.qml"
    )))
    assert component.isReady(), [error.toString() for error in component.errors()]
    page = component.createWithInitialProperties({
        "duplicateController": controller, "appController": app_controller,
        "appSettings": settings,
    })
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(1100, 700)
    page.setParentItem(window.contentItem())
    page.setWidth(1100)
    page.setHeight(700)
    window.show()

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.startScan([str(tmp_path)])
    key = controller.model.data(controller.model.index(0), controller.model.GroupKeyRole)
    assert isinstance(key, str)
    controller.selectGroup(key)
    qtbot.waitUntil(lambda: bool(page.property("comparedPath")), timeout=3000)
    controller.setChoice(str(tmp_path / "first.jpg"), "keep")
    controller.setChoice(str(tmp_path / "second.jpg"), "bin")
    button = page.findChild(QObject, "duplicateApplyButton")
    dialog = page.findChild(QObject, "duplicateApplyDialog")
    assert button is not None and dialog is not None
    assert QMetaObject.invokeMethod(button, "click")
    qtbot.waitUntil(lambda: bool(dialog.property("visible")), timeout=3000)
    preview = json.loads(dialog.property("preview"))
    assert preview[0]["path"] == str(tmp_path / "second.jpg")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        assert QMetaObject.invokeMethod(dialog, "accept")

    # Assert
    assert (tmp_path / "first.jpg").exists()
    assert not (tmp_path / "second.jpg").exists()
    assert warnings == []
    window.close()
    page.deleteLater()
    controller.detach()
    folders.close()
    images.close()


def test_duplicates_page_choice_buttons_change_only_their_own_file(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    for name in ("first.jpg", "second.jpg", "third.jpg"):
        path = tmp_path / name
        path.write_bytes(b"identical")
        images.upsert_image(str(path), name, 0, 9, {}, "", folder_id=folder.id)
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options["likely"] = False
    settings.setDuplicateSettings(json.dumps(options))
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    engine = QQmlEngine()
    warnings: list[str] = []
    engine.warnings.connect(lambda errors: warnings.extend(error.toString() for error in errors))
    engine.addImageProvider("preview", _PreviewProvider())
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "exif_turbo" / "ui" / "qml" / "DuplicatesPage.qml"
    )))
    page = component.createWithInitialProperties({
        "duplicateController": controller, "appController": _Folders(tmp_path),
        "appSettings": settings,
    })
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(1100, 700)
    page.setParentItem(window.contentItem())
    page.setWidth(1100)
    page.setHeight(700)
    window.show()
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.startScan([str(tmp_path)])
    key = controller.model.data(controller.model.index(0), controller.model.GroupKeyRole)
    assert isinstance(key, str)
    controller.selectGroup(key)
    qtbot.waitUntil(lambda: bool(page.property("comparedPath")), timeout=3000)
    reference = json.loads(controller.selectedGroupJson)["reference"]
    compared = page.property("comparedPath")

    def choices() -> dict[str, str]:
        details = json.loads(controller.selectedGroupJson)
        return {member["path"]: member["choice"] for member in details["members"]}

    def click(name: str) -> None:
        button = _find_visual_item(page, name)
        assert button is not None and button.property("enabled"), name
        assert QMetaObject.invokeMethod(button, "click")

    third = next(path for path in choices() if path not in (reference, compared))
    initial = choices()

    # Act / Assert
    click("duplicateBin-1")
    assert choices() == {**initial, compared: "bin"}
    click("duplicateBin-0")
    assert choices() == {**initial, compared: "bin", reference: "bin"}
    page.setProperty("comparedPath", third)
    qtbot.waitUntil(lambda: _find_visual_item(page, "duplicateKeep-1") is not None)
    click("duplicateKeep-1")
    assert choices() == {reference: "bin", compared: "bin", third: "keep"}
    assert warnings == []
    window.close()
    page.deleteLater()
    controller.detach()
    folders.close()
    images.close()


def test_duplicates_page_backends_released_at_shutdown_no_qml_warnings(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    settings = SettingsModel(tmp_path / "settings.json")
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    engine = QQmlEngine()
    warnings: list[str] = []
    engine.warnings.connect(lambda errors: warnings.extend(error.toString() for error in errors))
    engine.addImageProvider("preview", _PreviewProvider())
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "exif_turbo" / "ui" / "qml" / "DuplicatesPage.qml"
    )))
    page = component.createWithInitialProperties({
        "duplicateController": controller, "appController": _Folders(tmp_path),
        "appSettings": settings,
    })
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]

    # Act
    for name in ("appSettings", "appController"):
        page.setProperty(name, None)
    QCoreApplication.processEvents()

    # Assert
    assert warnings == []
    page.deleteLater()
    controller.detach()
    folders.close()
    images.close()


def test_duplicates_page_zoom_and_pan_preserve_linked_comparison(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    for name in ("first.jpg", "second.jpg", "third.jpg"):
        path = tmp_path / name
        path.write_bytes(b"identical")
        images.upsert_image(
            str(path), name, 0, 9,
            {"File:ImageWidth": 1024, "File:ImageHeight": 1536,
             "ExifIFD:DateTimeOriginal": "2026:12:04 01:02:03"},
            "", folder_id=folder.id,
        )
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options["likely"] = False
    settings.setDuplicateSettings(json.dumps(options))
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    engine = QQmlEngine()
    engine.addImageProvider("preview", _PreviewProvider())
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "exif_turbo" / "ui" / "qml" / "DuplicatesPage.qml"
    )))
    page = component.createWithInitialProperties({
        "duplicateController": controller, "appController": _Folders(tmp_path),
        "appSettings": settings,
    })
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(1400, 1100)
    page.setParentItem(window.contentItem())
    page.setWidth(window.width())
    page.setHeight(window.height())
    window.show()
    qtbot.waitExposed(window)
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.startScan([str(tmp_path)])
    key = controller.model.data(controller.model.index(0), controller.model.GroupKeyRole)
    assert isinstance(key, str)
    card = _find_visual_item(page, f"duplicateGroup-{key}")
    assert card is not None
    assert QMetaObject.invokeMethod(card, "click")
    qtbot.waitUntil(lambda: bool(page.property("comparedPath")))
    thumbnail = _find_visual_item(card, "duplicateGroupThumbnail")
    filename = _find_visual_item(card, "duplicateGroupFilename")
    assert thumbnail is not None and filename is not None
    assert thumbnail.property("source").toString().startswith("image://preview/")
    assert filename.property("text") in ("first.jpg", "second.jpg", "third.jpg")
    assert card.property("highlighted")
    assert card.property("referenceDimensions") == "1024 × 1536"
    assert card.property("referenceDate") == "2026:12:04 01:02:03"
    assert card.property("referenceSize") == 9
    reference = _find_visual_item(page, "duplicatePreview-0")
    compared = _find_visual_item(page, "duplicatePreview-1")
    assert reference is not None and compared is not None
    flick = _find_visual_item(reference, "zoomImageFlick")
    assert flick is not None
    qtbot.waitUntil(lambda: flick.width() > 0 and flick.height() > 0)

    # Act
    _wheel(window, flick, 120, Qt.KeyboardModifier.ControlModifier)
    _wheel(window, flick, 120, Qt.KeyboardModifier.ControlModifier)

    # Assert
    assert float(reference.property("zoom")) == pytest.approx(1.44)
    assert float(compared.property("zoom")) == pytest.approx(1.44)
    link = page.findChild(QObject, "duplicateLinkZoom")
    assert link is not None
    assert QMetaObject.invokeMethod(link, "click")
    _wheel(window, flick, 120, Qt.KeyboardModifier.ControlModifier)
    assert float(reference.property("zoom")) == pytest.approx(1.728)
    assert float(compared.property("zoom")) == pytest.approx(1.44)
    assert QMetaObject.invokeMethod(link, "click")
    assert float(compared.property("zoom")) == pytest.approx(1.728)
    before = float(flick.property("contentX"))
    start = flick.mapToScene(QPointF(flick.width() * 0.7, flick.height() * 0.4)).toPoint()
    middle = flick.mapToScene(QPointF(flick.width() * 0.5, flick.height() * 0.4)).toPoint()
    end = flick.mapToScene(QPointF(flick.width() * 0.3, flick.height() * 0.4)).toPoint()
    timestamp = _event_clock_ms()
    for step, (event_type, pos, button, buttons) in enumerate((
        (QEvent.Type.MouseButtonPress, start, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton),
        (QEvent.Type.MouseMove, middle, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton),
        (QEvent.Type.MouseMove, end, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton),
        (QEvent.Type.MouseButtonRelease, end, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton),
    )):
        scene = QPointF(pos)
        global_pos = QPointF(window.x() + pos.x(), window.y() + pos.y())
        event = QMouseEvent(event_type, scene, global_pos, button, buttons, Qt.KeyboardModifier.NoModifier)
        event.setTimestamp(timestamp + step * 30)
        QCoreApplication.sendEvent(window, event)
    qtbot.waitUntil(lambda: float(flick.property("contentX")) > before, timeout=3000)
    qtbot.waitUntil(lambda: not flick.property("moving"), timeout=3000)
    compared_flick = _find_visual_item(compared, "zoomImageFlick")
    assert compared_flick is not None

    def center_x(item: QQuickItem) -> float:
        return (float(item.property("contentX")) + item.width() / 2) / float(item.property("contentWidth"))

    def drag(start_x: float, end_x: float) -> None:
        timestamp = _event_clock_ms()
        points = [flick.mapToScene(QPointF(flick.width() * x, flick.height() * 0.4)).toPoint()
                  for x in (start_x, (start_x + end_x) / 2, end_x)]
        for step, (event_type, pos, button, buttons) in enumerate((
            (QEvent.Type.MouseButtonPress, points[0], Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton),
            (QEvent.Type.MouseMove, points[1], Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton),
            (QEvent.Type.MouseMove, points[2], Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton),
            (QEvent.Type.MouseButtonRelease, points[2], Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton),
        )):
            global_pos = QPointF(window.x() + pos.x(), window.y() + pos.y())
            event = QMouseEvent(event_type, QPointF(pos), global_pos, button, buttons,
                                Qt.KeyboardModifier.NoModifier)
            event.setTimestamp(timestamp + step * 30)
            QCoreApplication.sendEvent(window, event)
        qtbot.waitUntil(lambda: not flick.property("moving"), timeout=3000)

    assert center_x(compared_flick) == pytest.approx(center_x(flick), abs=0.002)
    assert QMetaObject.invokeMethod(link, "click")
    linked_center = center_x(compared_flick)
    drag(0.3, 0.6)
    assert center_x(flick) < linked_center - 0.01
    assert center_x(compared_flick) == pytest.approx(linked_center)
    assert QMetaObject.invokeMethod(link, "click")
    assert center_x(compared_flick) == pytest.approx(center_x(flick), abs=0.002)
    fraction = (float(flick.property("contentX")) + flick.width() / 2) / float(flick.property("contentWidth"))
    _wheel(window, flick, 120, Qt.KeyboardModifier.ControlModifier)
    assert (float(flick.property("contentX")) + flick.width() / 2) / float(
        flick.property("contentWidth")
    ) == pytest.approx(fraction, abs=0.002)
    assert center_x(compared_flick) == pytest.approx(center_x(flick), abs=0.002)
    point = flick.mapToScene(QPointF(flick.width() / 2, flick.height() / 2)).toPoint()
    QTest.mouseClick(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
    QTest.mouseDClick(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
    QTest.mouseRelease(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
    assert float(reference.property("zoom")) == pytest.approx(1.0)
    assert float(compared.property("zoom")) == pytest.approx(1.0)
    assert float(flick.property("contentX")) == pytest.approx(0.0)
    _wheel(window, flick, 120, Qt.KeyboardModifier.ControlModifier)
    paths = [str(tmp_path / name) for name in ("first.jpg", "second.jpg", "third.jpg")]
    alternative = next(path for path in paths if path not in (
        json.loads(controller.selectedGroupJson)["reference"], page.property("comparedPath")
    ))
    page.setProperty("comparedPath", alternative)
    assert float(reference.property("zoom")) == pytest.approx(1.0)
    assert float(compared.property("zoom")) == pytest.approx(1.0)
    window.close()
    page.deleteLater()
    controller.detach()
    folders.close()
    images.close()


def test_duplicates_page_set_mode_scans_only_set_members(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    names = ("first.jpg", "second.jpg", "third.jpg", "fourth.jpg")
    for name in names:
        path = tmp_path / name
        path.write_bytes(b"identical")
        images.upsert_image(str(path), name, 0, 9, {}, "", folder_id=folder.id)
    holiday = images.create_image_set("Holiday")
    images.add_images_to_set(holiday, [str(tmp_path / "first.jpg"), str(tmp_path / "third.jpg")])
    trip = images.create_image_set("Trip")
    images.add_images_to_set(trip, [str(tmp_path / "second.jpg")])
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options["likely"] = False
    settings.setDuplicateSettings(json.dumps(options))
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    app_controller = _Folders(tmp_path, sets=images.list_image_sets())
    engine = QQmlEngine()
    engine.addImageProvider("preview", _PreviewProvider())
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "exif_turbo" / "ui" / "qml" / "DuplicatesPage.qml"
    )))
    page = component.createWithInitialProperties({
        "duplicateController": controller, "appController": app_controller,
        "appSettings": settings,
    })
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(1100, 700)
    page.setParentItem(window.contentItem())
    page.setWidth(1100)
    page.setHeight(700)
    window.show()
    mode = page.findChild(QObject, "duplicateScopeMode")
    combo = page.findChild(QObject, "duplicateSetCombo")
    scan_button = page.findChild(QObject, "duplicateScanButton")
    assert mode is not None and combo is not None and scan_button is not None
    assert mode.property("visible") and not combo.property("visible")
    page.setProperty("scopeMode", "sets")
    assert combo.property("visible")
    assert combo.property("displayText") == "All sets"
    assert scan_button.property("text") == "Scan selected sets"

    def scanned_paths() -> set[str]:
        assert controller.model.rowCount() == 1
        key = controller.model.data(controller.model.index(0), controller.model.GroupKeyRole)
        controller.selectGroup(key)
        return {member["path"] for member in json.loads(controller.selectedGroupJson)["members"]}

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        assert QMetaObject.invokeMethod(scan_button, "click")
    all_sets = scanned_paths()
    assert QMetaObject.invokeMethod(page, "openSetFilter")
    qtbot.waitUntil(lambda: _find_visual_item(window.contentItem(), "duplicateSet-Holiday") is not None)
    holiday_box = _find_visual_item(window.contentItem(), "duplicateSet-Holiday")
    assert holiday_box is not None
    assert QMetaObject.invokeMethod(holiday_box, "click")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        assert QMetaObject.invokeMethod(scan_button, "click")
    holiday_only = scanned_paths()
    assert QMetaObject.invokeMethod(page, "saveScopeDefault")

    # Assert
    assert all_sets == {str(tmp_path / name) for name in ("first.jpg", "second.jpg", "third.jpg")}
    assert combo.property("displayText") == "Holiday"
    assert holiday_only == {str(tmp_path / "first.jpg"), str(tmp_path / "third.jpg")}
    saved = json.loads(settings.duplicateSettingsJson)
    assert saved["scopeMode"] == "sets"
    assert saved["scopeSets"] == [holiday]
    window.close()
    page.deleteLater()
    controller.detach()
    folders.close()
    images.close()


def test_duplicates_page_reset_review_clears_all_group_decisions(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    for name, content in (("a1.jpg", b"one"), ("a2.jpg", b"one"), ("b1.jpg", b"two"), ("b2.jpg", b"two")):
        path = tmp_path / name
        path.write_bytes(content)
        images.upsert_image(str(path), name, 0, len(content), {}, "", folder_id=folder.id)
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options["likely"] = False
    settings.setDuplicateSettings(json.dumps(options))
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    engine = QQmlEngine()
    engine.addImageProvider("preview", _PreviewProvider())
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "exif_turbo" / "ui" / "qml" / "DuplicatesPage.qml"
    )))
    page = component.createWithInitialProperties({
        "duplicateController": controller, "appController": _Folders(tmp_path),
        "appSettings": settings,
    })
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(1100, 700)
    page.setParentItem(window.contentItem())
    page.setWidth(1100)
    page.setHeight(700)
    window.show()
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.startScan([str(tmp_path)])
    keys = [
        controller.model.data(controller.model.index(row), controller.model.GroupKeyRole)
        for row in range(controller.model.rowCount())
    ]
    assert len(keys) == 2
    controller.selectGroup(keys[0])
    first = json.loads(controller.selectedGroupJson)
    other = next(m["path"] for m in first["members"] if m["path"] != first["reference"])
    controller.pinReference(other)
    controller.setChoice(first["reference"], "bin")
    controller.setChoice(other, "keep")
    controller.selectGroup(keys[1])
    controller.skip()
    button = page.findChild(QObject, "duplicateResetReview")
    dialog = page.findChild(QObject, "duplicateResetDialog")
    assert button is not None and dialog is not None

    # Act
    assert QMetaObject.invokeMethod(button, "click")
    qtbot.waitUntil(lambda: bool(dialog.property("visible")), timeout=3000)
    assert QMetaObject.invokeMethod(dialog, "accept")

    # Assert
    for key in keys:
        controller.selectGroup(key)
        details = json.loads(controller.selectedGroupJson)
        assert details["status"] == "pending"
        assert {member["choice"] for member in details["members"]} == {"undecided"}
    controller.selectGroup(keys[0])
    assert json.loads(controller.selectedGroupJson)["reference"] == first["reference"]
    window.close()
    page.deleteLater()
    controller.detach()
    folders.close()
    images.close()


def test_duplicates_page_folder_filter_supports_subset_and_all(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    paths = [tmp_path / name for name in ("Originals", "Exports", "Archive")]
    for path in paths:
        path.mkdir()
        folders.add(str(path))
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options["scopePaths"] = [str(paths[2])]
    settings.setDuplicateSettings(json.dumps(options))
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    app_controller = _Folders(*paths)
    engine = QQmlEngine()
    engine.addImageProvider("preview", _PreviewProvider())
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "exif_turbo" / "ui" / "qml" / "DuplicatesPage.qml"
    )))
    page = component.createWithInitialProperties({
        "duplicateController": controller, "appController": app_controller,
        "appSettings": settings,
    })
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(1100, 700)
    page.setParentItem(window.contentItem())
    page.setWidth(1100)
    page.setHeight(700)
    window.show()
    combo = page.findChild(QObject, "duplicateFolderCombo")
    assert combo is not None
    assert QMetaObject.invokeMethod(page, "openFolderFilter")
    qtbot.waitUntil(lambda: _find_visual_item(window.contentItem(), "duplicateFolder-Originals") is not None)
    originals = _find_visual_item(window.contentItem(), "duplicateFolder-Originals")
    exports = _find_visual_item(window.contentItem(), "duplicateFolder-Exports")
    all_folders = _find_visual_item(window.contentItem(), "duplicateAllFolders")
    assert originals is not None and exports is not None and all_folders is not None
    assert combo.property("displayText") == "Archive"

    # Act
    assert QMetaObject.invokeMethod(all_folders, "click")
    assert QMetaObject.invokeMethod(originals, "click")
    assert QMetaObject.invokeMethod(exports, "click")

    # Assert
    assert combo.property("displayText") == "2 folders"
    assert QMetaObject.invokeMethod(page, "saveScopeDefault")
    assert set(json.loads(settings.duplicateSettingsJson)["scopePaths"]) == {
        str(paths[0]), str(paths[1])
    }
    assert QMetaObject.invokeMethod(all_folders, "click")
    assert combo.property("displayText") == "All folders"
    assert set(json.loads(settings.duplicateSettingsJson)["scopePaths"]) == {
        str(paths[0]), str(paths[1])
    }
    window.close()
    page.deleteLater()
    controller.detach()
    folders.close()
    images.close()
