from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from PySide6.QtCore import Q_ARG, QCoreApplication, QElapsedTimer, QEvent, Property, QMetaObject, QObject, QPointF, QSizeF, Qt, QUrl
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from donkeylens.data.duplicate_review_repository import (
    DuplicateReviewRepository, ReviewFile, SavedReviewGroup,
)
from donkeylens.data.image_index_repository import ImageIndexRepository
from donkeylens.data.indexed_folder_repository import IndexedFolderRepository
from donkeylens.models.duplicate_evidence import VisualPairEvidence
from donkeylens.indexing.perceptual_hash import PERCEPTUAL_HASH_VERSION
from donkeylens.ui.models.settings_model import SettingsModel
from donkeylens.ui.view_models import duplicate_controller
from donkeylens.ui.view_models.duplicate_controller import DuplicateController
from tests.ui.test_recycle_bin_page import _PreviewProvider, _wheel
from tests.conftest import seed_content_hashes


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


@pytest.mark.parametrize("width", [760, 1300])
def test_duplicates_page_detection_labels_align_with_controls(
    tmp_path: Path, qtbot: QtBot, width: int,
) -> None:
    # Arrange
    controller = DuplicateController(tmp_path / "index.db", None, is_other_busy=lambda: False)
    settings = SettingsModel(tmp_path / "settings.json")
    app_controller = _Folders()
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "donkeylens" / "ui" / "qml" / "DuplicatesPage.qml"
    )))
    page = component.createWithInitialProperties({
        "duplicateController": controller, "appController": app_controller,
        "appSettings": settings,
    })
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(width, 850)
    page.setParentItem(window.contentItem())
    page.setSize(QSizeF(width, 850))
    window.show()
    detection = page.findChild(QQuickItem, "duplicateDetectionOptions")
    label = page.findChild(QQuickItem, "duplicateNearestNeighborsLabel")
    spinbox = page.findChild(QQuickItem, "duplicateNearestNeighbors")
    precision = page.findChild(QQuickItem, "duplicateVisualPrecision")
    likely_check = page.findChild(QQuickItem, "duplicateLikelyCheck")
    likely_precision = page.findChild(QQuickItem, "duplicateLikelyPrecision")
    assert detection is not None and label is not None and spinbox is not None and precision is not None
    assert likely_check is not None and likely_precision is not None

    def center(item: QQuickItem) -> QPointF:
        return item.mapToScene(QPointF(item.width() / 2, item.height() / 2))

    # Act
    qtbot.waitUntil(lambda: 0 < detection.width() <= width)
    assert QMetaObject.invokeMethod(detection, "forceLayout")
    qtbot.waitUntil(lambda: spinbox.width() > 0 and label.width() > 0)

    # Assert
    assert center(label).y() == pytest.approx(center(spinbox).y(), abs=1)
    assert center(likely_check).y() == pytest.approx(center(likely_precision).y(), abs=1)
    assert likely_precision.mapToScene(QPointF(0, 0)).x() == pytest.approx(
        likely_check.mapToScene(QPointF(likely_check.width(), 0)).x() + 6, abs=1,
    )
    for control in (spinbox, precision, likely_precision):
        assert control.mapToScene(QPointF(control.width(), 0)).x() <= width
    rows = (likely_precision.parentItem(), precision.parentItem(), spinbox.parentItem())
    assert all(row is not None for row in rows)
    if sum(row.implicitWidth() for row in rows if row is not None) + 2 * 6 <= detection.width():
        assert center(precision).y() == pytest.approx(center(spinbox).y(), abs=1)
    window.close()
    page.deleteLater()


def test_duplicates_page_likely_precision_changes_scan_threshold_and_persists(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    reviews = DuplicateReviewRepository(images)
    for name, value in (
        ("a", 0), ("b", 1), ("c", 3), ("d", (1 << 6) - 1), ("e", (1 << 10) - 1),
    ):
        path = tmp_path / f"{name}.jpg"
        content = name.encode()
        path.write_bytes(content)
        images.upsert_image(str(path), path.name, 0, len(content), {}, "", folder_id=folder.id)
        seed_content_hashes(images, [path])
        reviews.save_perceptual_hash(
            str(path), hashlib.sha256(content).hexdigest(), value, PERCEPTUAL_HASH_VERSION,
        )
    settings_path = tmp_path / "settings.json"
    settings = SettingsModel(settings_path)
    options = json.loads(settings.duplicateSettingsJson)
    options["exact"] = False
    settings.setDuplicateSettings(json.dumps(options))
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    app_controller = _Folders(tmp_path)
    engine = QQmlEngine()
    engine.addImageProvider("preview", _PreviewProvider())
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "donkeylens" / "ui" / "qml" / "DuplicatesPage.qml"
    )))
    page = component.createWithInitialProperties({
        "duplicateController": controller, "appController": app_controller,
        "appSettings": settings,
    })
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(1100, 850)
    page.setParentItem(window.contentItem())
    page.setSize(window.size())
    window.show()
    precision = page.findChild(QObject, "duplicateLikelyPrecision")
    scan = page.findChild(QObject, "duplicateScanButton")
    assert precision is not None and scan is not None
    assert precision.property("currentIndex") == 2

    # Act / Assert
    for index, (level, distance, expected_pairs) in enumerate((
        ("super_strict", 1, 2), ("strict", 4, 5), ("balanced", 8, 8), ("broad", 12, 10),
    )):
        precision.setProperty("currentIndex", index)
        with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as completed:
            assert QMetaObject.invokeMethod(scan, "click")
        qtbot.waitUntil(lambda: not controller.busy)
        result = completed.args[0]
        assert not result.issues
        assert len(result.groups) == expected_pairs
        assert json.loads(result.scope_key)["maximum_distance"] == distance
        assert SettingsModel(settings_path).duplicate_settings.likely_precision == level
        assert settings.duplicate_settings.minimum_similarity == 0.90
    options = json.loads(settings.duplicateSettingsJson)
    options["exact"] = True
    options["likely"] = False
    settings.setDuplicateSettings(json.dumps(options))
    qtbot.waitUntil(lambda: not precision.property("enabled"))
    window.close()
    page.deleteLater()
    controller.detach()
    folders.close()
    images.close()


def test_duplicates_page_shows_error_report_link_and_opens_default_editor(
    tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    controller = DuplicateController(tmp_path / "index.db", None, is_other_busy=lambda: False)
    settings = SettingsModel(tmp_path / "settings.json")
    app_controller = _Folders()
    opened: list[QUrl] = []

    def open_url(url: QUrl) -> bool:
        opened.append(url)
        return False

    monkeypatch.setattr(duplicate_controller.QDesktopServices, "openUrl", open_url)
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "donkeylens" / "ui" / "qml" / "DuplicatesPage.qml"
    )))
    page = component.createWithInitialProperties({
        "duplicateController": controller, "appController": app_controller,
        "appSettings": settings,
    })
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(1100, 850)
    page.setParentItem(window.contentItem())
    page.setSize(window.size())
    window.show()
    link = page.findChild(QQuickItem, "duplicateErrorReportLink")
    status = page.findChild(QObject, "duplicateStatus")
    assert link is not None and status is not None
    assert not link.property("visible")

    # Act
    controller.startScan([])
    qtbot.waitUntil(lambda: bool(link.property("visible")) and link.width() > 0)
    assert QMetaObject.invokeMethod(link, "linkActivated", Q_ARG(str, "report"))

    # Assert
    qtbot.waitUntil(lambda: bool(opened))
    assert opened == [QUrl(controller.errorReportUrl)]
    assert "Duplicate review is locked" in Path(opened[0].toLocalFile()).read_text(encoding="utf-8")
    assert not status.property("visible")
    fallback = page.findChild(QObject, "duplicateErrorReportError")
    assert fallback is not None and fallback.property("visible")
    assert "Unable to open error report" in fallback.property("text")
    window.close()
    page.deleteLater()


@pytest.mark.parametrize(("width", "height"), [(1100, 850), (1700, 1100)])
def test_duplicates_page_keeps_reference_and_reviews_other_group_images_individually(
    tmp_path: Path, qtbot: QtBot, width: int, height: int,
) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    folders = IndexedFolderRepository(tmp_path / "index.db", key="")
    reviews = DuplicateReviewRepository(images)
    paths = [str(tmp_path / f"{name}.jpg") for name in "abc"]
    members = []
    for number, path in enumerate(paths):
        content = str(number).encode()
        Path(path).write_bytes(content)
        images.upsert_image(path, Path(path).name, 0, 1, {}, "")
        members.append(ReviewFile(path, hashlib.sha256(content).hexdigest(), None))
    groups = []
    for pair in (members[:2], members[1:]):
        review = reviews.get_or_create("visual", pair, pair[0].path)
        groups.append(SavedReviewGroup(
            review, tuple(pair),
            evidence=VisualPairEvidence(1, 2, 0.02, "crop", "full", "test-profile", 7),
        ))
    controller = DuplicateController(tmp_path / "index.db", None, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    controller.model.set_groups(groups)
    settings = SettingsModel(tmp_path / "settings.json")
    app_controller = _Folders(tmp_path)
    engine = QQmlEngine()
    warnings: list[str] = []
    engine.warnings.connect(lambda errors: warnings.extend(error.toString() for error in errors))
    engine.addImageProvider("preview", _PreviewProvider())
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "donkeylens" / "ui" / "qml" / "DuplicatesPage.qml"
    )))
    page = component.createWithInitialProperties({
        "duplicateController": controller, "appController": app_controller,
        "appSettings": settings,
    })
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(width, height)
    page.setParentItem(window.contentItem())
    page.setSize(window.size())
    window.show()

    # Act
    controller.selectFamily(groups[0].review.key)
    qtbot.waitUntil(lambda: _find_visual_item(page, "duplicateFamilyFile-2") is not None)
    summary = page.findChild(QObject, "duplicateFamilySummary")
    assert summary is not None and summary.property("visible")
    assert summary.property("text") == "Group: 3 files"
    comparison = page.findChild(QQuickItem, "duplicateComparison")
    family_files = page.findChild(QQuickItem, "duplicateFamilyFiles")
    detail_pane = page.findChild(QQuickItem, "duplicateDetailPane")
    assert comparison is not None and family_files is not None and detail_pane is not None
    qtbot.waitUntil(lambda: comparison.height() > 0 and family_files.height() > 0)
    comparison_bottom = comparison.mapToScene(QPointF(0, comparison.height())).y()
    assert family_files.mapToScene(QPointF(0, family_files.height())).y() <= comparison.mapToScene(QPointF()).y()
    assert comparison_bottom == pytest.approx(
        detail_pane.mapToScene(QPointF(0, detail_pane.height())).y(), abs=1,
    )
    for side in (0, 1):
        preview = _find_visual_item(page, f"duplicatePreview-{side}")
        actions = _find_visual_item(page, f"duplicateComparisonActions-{side}")
        assert preview is not None and actions is not None
        assert family_files.mapToScene(QPointF(0, family_files.height())).y() <= preview.mapToScene(QPointF()).y()
        assert actions.mapToScene(QPointF(0, actions.height())).y() == pytest.approx(
            comparison_bottom, abs=1,
        )
        assert actions.mapToScene(QPointF()).x() == pytest.approx(
            preview.mapToScene(QPointF()).x(), abs=1,
        )
    assert page.findChild(QObject, "duplicateFamilyMatches") is None
    assert page.findChild(QObject, "duplicateStageFamilyRemoval") is None
    evidence = page.findChild(QObject, "duplicatePairEvidence")
    assert evidence is not None and evidence.property("visible")
    assert "0.9800" in evidence.property("text")
    assert "test-profile" in evidence.property("text")
    chip = _find_visual_item(page, "duplicateFamilyFile-2")
    assert chip is not None and QMetaObject.invokeMethod(chip, "click")
    compared = json.loads(controller.selectedGroupJson)

    # Assert
    assert compared["reference"] == paths[0] and compared["compared"] == paths[2]
    assert {member["path"] for member in compared["members"]} == {paths[0], paths[2]}
    assert compared["evidence"] is None
    reference_keep = _find_visual_item(page, "duplicateKeep-0")
    reference_bin = _find_visual_item(page, "duplicateBin-0")
    keep_other = _find_visual_item(page, "duplicateKeep-1")
    assert reference_keep is not None and not reference_keep.property("visible")
    assert reference_bin is not None and not reference_bin.property("visible")
    reference_label = _find_visual_item(page, "duplicateReferencePill")
    assert reference_label is not None and reference_label.property("visible")
    assert reference_label.property("text") == "Reference · kept"
    assert keep_other is not None and QMetaObject.invokeMethod(keep_other, "click")
    assert json.loads(controller.selectedGroupJson)["compared"] == paths[1]
    assert json.loads(controller.applyPreview()) == []
    bin_other = _find_visual_item(page, "duplicateBin-1")
    assert bin_other is not None and QMetaObject.invokeMethod(bin_other, "click")
    one_target = json.loads(controller.applyPreview())
    assert len(one_target) == 1 and one_target[0]["path"] == paths[1]
    final_chip = _find_visual_item(page, "duplicateFamilyFile-2")
    assert final_chip is not None and QMetaObject.invokeMethod(final_chip, "click")
    bin_last = _find_visual_item(page, "duplicateBin-1")
    assert bin_last is not None and QMetaObject.invokeMethod(bin_last, "click")
    selected = json.loads(controller.selectedGroupJson)
    assert selected["reference"] == paths[0]
    assert [member["choice"] for member in selected["members"]] == ["keep", "bin"]
    apply_button = page.findChild(QQuickItem, "duplicateApplyStaged")
    dialog = page.findChild(QObject, "duplicateApplyDialog")
    assert apply_button is not None and apply_button.isVisible() and dialog is not None
    assert QMetaObject.invokeMethod(apply_button, "click")
    qtbot.waitUntil(lambda: bool(dialog.property("visible")))
    assert {item["path"] for item in json.loads(dialog.property("preview"))} == set(paths[1:])
    assert QMetaObject.invokeMethod(dialog, "reject")
    assert all(Path(path).exists() for path in paths)
    assert set(reviews.get(groups[0].review.key).choices.values()) == {"undecided"}
    assert set(reviews.get(groups[1].review.key).choices.values()) == {"undecided"}
    assert warnings == []
    window.close()
    page.deleteLater()
    controller.detach()
    folders.close()
    images.close()


def test_duplicates_page_arrow_keys_select_visible_results_and_keep_details_in_sync(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    reviews = DuplicateReviewRepository(images)
    groups: list[SavedReviewGroup] = []
    for number, match_type in enumerate(("exact", "likely", "exact")):
        members = []
        for suffix in ("a", "b"):
            path = tmp_path / f"{number}{suffix}.jpg"
            content = str(number).encode()
            path.write_bytes(content)
            images.upsert_image(str(path), path.name, 0, len(content), {}, "")
            seed_content_hashes(images, [path])
            members.append(ReviewFile(str(path), hashlib.sha256(content).hexdigest(), None))
        review = reviews.get_or_create(match_type, members, members[0].path)
        groups.append(SavedReviewGroup(review, tuple(members)))
    controller = DuplicateController(db_path, None, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    controller.model.set_groups(groups)
    settings = SettingsModel(tmp_path / "settings.json")
    app_controller = _Folders(tmp_path)
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(__file__).resolve().parents[2]
        / "src" / "donkeylens" / "ui" / "qml" / "DuplicatesPage.qml"
    )))
    page = component.createWithInitialProperties({
        "duplicateController": controller, "appController": app_controller,
        "appSettings": settings,
    })
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    page.setSize(QSizeF(1100, 850))
    result_list = page.findChild(QQuickItem, "duplicateGroupList")
    assert result_list is not None

    def selected_key() -> str:
        return json.loads(controller.selectedGroupJson).get("key", "")

    def press(key: Qt.Key, expected: str) -> None:
        # Exercise the QML key handler without native window focus or rendering.
        event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
        QCoreApplication.sendEvent(result_list, event)
        qtbot.waitUntil(lambda: selected_key() == expected)
        assert result_list.property("currentIndex") == controller.model.rowOf(expected)

    # Act / Assert
    controller.selectGroup(groups[0].review.key)
    assert selected_key() == groups[0].review.key
    press(Qt.Key_Down, groups[1].review.key)
    press(Qt.Key_Down, groups[2].review.key)
    press(Qt.Key_Down, groups[2].review.key)
    press(Qt.Key_Up, groups[1].review.key)
    press(Qt.Key_Up, groups[0].review.key)
    press(Qt.Key_Up, groups[0].review.key)
    controller.selectGroup(groups[2].review.key)
    press(Qt.Key_Up, groups[1].review.key)
    controller.model.setFilter("exact", False)
    press(Qt.Key_Down, groups[0].review.key)
    press(Qt.Key_Down, groups[2].review.key)
    controller.model.setFilter("visual", False)
    press(Qt.Key_Up, "")
    press(Qt.Key_Down, "")
    page.deleteLater()
    controller.detach()
    folders.close()
    images.close()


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
        seed_content_hashes(images, [path])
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
        / "src" / "donkeylens" / "ui" / "qml" / "DuplicatesPage.qml"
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
    assert controller.model.rowCount() == 0
    result_list = page.findChild(QQuickItem, "duplicateGroupList")
    assert result_list is not None
    qtbot.waitUntil(lambda: result_list.property("count") == 0)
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
        seed_content_hashes(images, [path])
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
        / "src" / "donkeylens" / "ui" / "qml" / "DuplicatesPage.qml"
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
    errors: list[str] = []
    controller.operationFailed.connect(errors.append)
    staging_hint = page.findChild(QQuickItem, "duplicateStagingHint")
    apply_staged = page.findChild(QQuickItem, "duplicateApplyStaged")
    dialog = page.findChild(QObject, "duplicateApplyDialog")
    assert staging_hint is not None and apply_staged is not None and dialog is not None
    assert not staging_hint.isVisible()

    # Act / Assert
    click("duplicateBin-1")
    assert choices() == {**initial, compared: "bin"}
    assert staging_hint.isVisible()
    assert "Finish reviewing" in staging_hint.property("text")
    assert not apply_staged.isVisible()
    reference_bin = _find_visual_item(page, "duplicateBin-0")
    assert reference_bin is not None and not reference_bin.property("visible")
    assert page.property("comparedPath") == third
    qtbot.waitUntil(lambda: _find_visual_item(page, "duplicateKeep-1") is not None)
    click("duplicateKeep-1")
    assert choices() == {reference: "keep", compared: "bin", third: "keep"}
    assert staging_hint.isVisible() and "No files have moved" in staging_hint.property("text")
    assert apply_staged.isVisible()
    click("duplicateApplyStaged")
    qtbot.waitUntil(lambda: bool(dialog.property("visible")))
    assert [item["path"] for item in json.loads(dialog.property("preview"))] == [compared]
    assert QMetaObject.invokeMethod(dialog, "reject")
    assert Path(compared).exists()
    assert page.property("comparedPath") == third
    click("duplicatePinReference")
    assert json.loads(controller.selectedGroupJson)["reference"] == third, errors
    assert page.property("comparedPath") == reference
    click("duplicateBin-1")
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
        / "src" / "donkeylens" / "ui" / "qml" / "DuplicatesPage.qml"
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
        seed_content_hashes(images, [path])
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
        / "src" / "donkeylens" / "ui" / "qml" / "DuplicatesPage.qml"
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
        seed_content_hashes(images, [path])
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
        / "src" / "donkeylens" / "ui" / "qml" / "DuplicatesPage.qml"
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
        seed_content_hashes(images, [path])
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
        / "src" / "donkeylens" / "ui" / "qml" / "DuplicatesPage.qml"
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
        assert all(
            member["choice"] == ("keep" if member["path"] == details["reference"] else "undecided")
            for member in details["members"]
        )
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
        / "src" / "donkeylens" / "ui" / "qml" / "DuplicatesPage.qml"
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
