from __future__ import annotations

import ast
import gettext
import json
import re
from collections import Counter
from io import BytesIO
from pathlib import Path
from typing import Iterator

import pytest
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from PySide6.QtCore import QMetaObject, QObject, QPointF, QTranslator, QUrl
from PySide6.QtQml import QQmlComponent, QQmlEngine, QQmlExpression, qmlContext
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.indexed_folder_repository import IndexedFolderRepository
from exif_turbo.ui.models.settings_model import SettingsModel
from exif_turbo.ui.view_models.duplicate_controller import DuplicateController
from exif_turbo.ui.view_models.recycle_bin_controller import RecycleBinController
from tests.ui.test_duplicates_page import _Folders, _find_visual_item
from tests.ui.test_recycle_bin_page import _PreviewProvider
from tests.conftest import seed_content_hashes

_ROOT = Path(__file__).resolve().parents[2]
_SOURCE = _ROOT / "src" / "exif_turbo"


class _CatalogTranslator(QTranslator):
    def __init__(self, language: str) -> None:
        super().__init__()
        path = _SOURCE / "i18n" / "locales" / language / "LC_MESSAGES" / "exif_turbo.po"
        with path.open(encoding="utf-8") as source:
            catalog = read_po(source)
        output = BytesIO()
        write_mo(output, catalog)
        output.seek(0)
        self._catalog = gettext.GNUTranslations(output)

    def translate(
        self, context: str | None, source_text: str,
        disambiguation: str | None = None, n: int = -1,
    ) -> str:
        return self._catalog.gettext(source_text)


@pytest.fixture
def catalog_translator(qapp: QApplication, language: str) -> Iterator[_CatalogTranslator]:
    translator = _CatalogTranslator(language)
    qapp.installTranslator(translator)
    yield translator
    qapp.removeTranslator(translator)


@pytest.mark.parametrize("language", ["de", "fr", "it", "rm"])
def test_feature_page_catalogs_translate_strings_and_preserve_placeholders(language: str) -> None:
    # Arrange
    path = _SOURCE / "i18n" / "locales" / language / "LC_MESSAGES" / "exif_turbo.po"
    with path.open(encoding="utf-8") as source:
        catalog = read_po(source)
    pattern = re.compile(r'qsTr\("((?:[^"\\]|\\.)*)"\)')
    placeholders = re.compile(r"%\d+|\{[a-zA-Z_][a-zA-Z_0-9]*\}")
    strings = set()
    for filename in ("DuplicatesPage.qml", "RecycleBinPage.qml"):
        text = (_SOURCE / "ui" / "qml" / filename).read_text(encoding="utf-8")
        strings.update(json.loads(f'"{match.group(1)}"') for match in pattern.finditer(text))

    # Act / Assert
    for text in strings:
        message = catalog.get(text)
        assert message is not None and isinstance(message.string, str) and message.string, text
        assert Counter(placeholders.findall(text)) == Counter(placeholders.findall(message.string))


@pytest.mark.parametrize("language", ["de", "fr", "it", "rm"])
def test_feature_error_catalogs_translate_templates(language: str) -> None:
    # Arrange
    path = _SOURCE / "i18n" / "locales" / language / "LC_MESSAGES" / "exif_turbo.po"
    with path.open(encoding="utf-8") as source:
        catalog = read_po(source)
    files = [
        _SOURCE / "data" / "duplicate_review_repository.py",
        _SOURCE / "data" / "recycle_bin_repository.py",
        _SOURCE / "indexing" / "duplicate_apply.py",
        _SOURCE / "indexing" / "duplicate_scan.py",
        _SOURCE / "indexing" / "recycle_bin_storage.py",
        _SOURCE / "indexing" / "recycle_bin_reindexer.py",
        _SOURCE / "ui" / "view_models" / "duplicate_controller.py",
        _SOURCE / "ui" / "view_models" / "recycle_bin_controller.py",
        _SOURCE / "ui" / "workers" / "duplicate_worker.py",
        _SOURCE / "ui" / "workers" / "recycle_bin_worker.py",
    ]
    placeholders = re.compile(r"%\d+|\{[a-zA-Z_][a-zA-Z_0-9]*\}")
    strings: set[str] = set()
    for file in files:
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "_" and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                strings.add(node.args[0].value)

    # Act / Assert
    for text in strings:
        message = catalog.get(text)
        assert message is not None and isinstance(message.string, str) and message.string, text
        assert Counter(placeholders.findall(text)) == Counter(placeholders.findall(message.string))


@pytest.mark.parametrize("language", ["de", "fr", "it", "rm"])
@pytest.mark.parametrize(
    ("page_name", "actions_name"),
    [("DuplicatesPage.qml", "duplicateActions"), ("RecycleBinPage.qml", "binActions")],
)
def test_feature_actions_translated_at_minimum_width_do_not_overlap(
    tmp_path: Path, qtbot: QtBot, catalog_translator: _CatalogTranslator,
    page_name: str, actions_name: str, language: str,
) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    folders = IndexedFolderRepository(tmp_path / "index.db", key="")
    folder = folders.add(str(tmp_path))
    for name in ("first.jpg", "second.jpg"):
        image = tmp_path / name
        image.write_bytes(b"identical")
        images.upsert_image(str(image), name, 0, 9, {}, "", folder_id=folder.id)
        seed_content_hashes(images, [image])
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options["likely"] = False
    settings.setDuplicateSettings(json.dumps(options))
    duplicate = DuplicateController(tmp_path / "index.db", settings, is_other_busy=lambda: False)
    duplicate.attach(images, folders, "")
    recycle = RecycleBinController(tmp_path / "index.db")
    recycle.attach(images, "")
    folder_model = _Folders(tmp_path)
    engine = QQmlEngine()
    engine.addImageProvider("preview", _PreviewProvider())
    engine.addImageProvider("recyclebin", _PreviewProvider())
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(_SOURCE / "ui" / "qml" / page_name)))
    properties = (
        {"duplicateController": duplicate, "appController": folder_model, "appSettings": settings}
        if page_name == "DuplicatesPage.qml" else {"binController": recycle}
    )
    page = component.createWithInitialProperties(properties)
    assert isinstance(page, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(900, 600)
    page.setParentItem(window.contentItem())
    page.setWidth(900)
    page.setHeight(600)
    window.show()
    if page_name == "DuplicatesPage.qml":
        with qtbot.waitSignal(duplicate.operationCompleted, timeout=10000):
            duplicate.startScan([str(tmp_path)])
        group_key = duplicate.model.data(duplicate.model.index(0), duplicate.model.GroupKeyRole)
        assert isinstance(group_key, str)
        duplicate.selectGroup(group_key)
        if language == "fr":
            type_filter = _find_visual_item(page, "duplicateTypeFilter")
            assert type_filter is not None
            # Exercise the wider implicit size reported by Qt with Linux fonts in CI.
            filter_width = max(277, type_filter.implicitWidth())
            assert type_filter.setProperty("implicitWidth", filter_width)
            filter_flow = type_filter.parentItem()
            assert filter_flow is not None
            qtbot.waitUntil(lambda: filter_flow.width() + 1 >= filter_width)
    actions = page.findChild(QQuickItem, actions_name)
    assert actions is not None
    qtbot.waitUntil(lambda: actions.width() > 0 and actions.height() > 0)
    assert QMetaObject.invokeMethod(actions, "forceLayout")

    # Act
    controls = [child for child in actions.childItems() if child.isVisible() and child.width() > 0]

    # Assert
    assert controls
    expected_source = (
        "Scan selected folders" if page_name == "DuplicatesPage.qml" else "Clear selection"
    )
    expected = catalog_translator.translate("", expected_source)
    assert expected != expected_source
    assert expected in [child.property("text") for child in controls]
    prefix = "duplicate" if page_name == "DuplicatesPage.qml" else "bin"
    scroll = _find_visual_item(page, f"{prefix}PageScroll")
    content = _find_visual_item(page, f"{prefix}PageContent")
    assert scroll is not None and content is not None
    assert content.height() + 1 >= content.implicitHeight()
    assert float(scroll.property("contentHeight")) >= content.y() + content.height()
    if page_name == "DuplicatesPage.qml":
        group_text = _find_visual_item(page, "duplicateGroupText")
        assert group_text is not None
        qtbot.waitUntil(
            lambda: group_text.height() > 0
            and float(group_text.property("contentHeight")) <= group_text.height() + 1,
        )
        assert float(group_text.property("contentHeight")) <= group_text.height() + 1
        assert catalog_translator.translate("", "Pending") in str(group_text.property("text"))
    context = qmlContext(page)
    assert context is not None
    expressions = (
        [("reviewStatusText('pending')", "Pending"), ("choiceText('undecided')", "Undecided")]
        if page_name == "DuplicatesPage.qml" else [("stateText('restoring')", "Restoring")]
    )
    for expression, source_text in expressions:
        translated, is_undefined = QQmlExpression(context, page, expression).evaluate()
        assert not is_undefined
        assert translated == catalog_translator.translate("", source_text) != source_text
    names = [actions_name]
    if page_name == "DuplicatesPage.qml":
        names.extend([
            "duplicateDetectionOptions", "duplicateReviewOptions", "duplicateGroupFilters",
            "duplicateComparisonActions-0", "duplicateComparisonActions-1",
        ])
    for name in names:
        flow = _find_visual_item(page, name)
        assert flow is not None
        qtbot.waitUntil(lambda: flow.isVisible() and flow.width() > 0)
        assert QMetaObject.invokeMethod(flow, "forceLayout")
        items = [child for child in flow.childItems() if child.isVisible() and child.width() > 0]
        assert items
        for control in items:
            assert control.x() >= 0
            assert control.x() + control.width() <= flow.width() + 1
            if control.objectName() != "binSearchField":
                assert control.width() + 1 >= control.implicitWidth()
        for index, left in enumerate(items):
            for right in items[index + 1:]:
                assert (
                    left.x() + left.width() <= right.x() + 1
                    or right.x() + right.width() <= left.x() + 1
                    or left.y() + left.height() <= right.y() + 1
                    or right.y() + right.height() <= left.y() + 1
                )
    if page_name == "DuplicatesPage.qml":
        for side in (0, 1):
            keep = _find_visual_item(page, f"duplicateKeep-{side}")
            remove = _find_visual_item(page, f"duplicateBin-{side}")
            assert keep is not None and remove is not None
            assert keep.y() == remove.y()
        panes = [_find_visual_item(page, f"duplicateComparisonActions-{side}") for side in (0, 1)]
        skip = _find_visual_item(page, "duplicateSkip")
        label = _find_visual_item(page, "duplicateReferencePill")
        pill = label.parentItem() if label is not None else None
        apply = _find_visual_item(page, "duplicateApplyButton")
        assert panes[0] is not None and panes[1] is not None
        assert skip is not None and pill is not None and apply is not None
        assert pill.isVisible()
        assert skip.parentItem() is panes[0]
        pill_pos = pill.mapToItem(page, QPointF(0, 0))
        skip_pos = skip.mapToItem(page, QPointF(0, 0))
        assert (
            skip_pos.x() >= pill_pos.x() + pill.width() - 1
            or skip_pos.y() >= pill_pos.y() + pill.height() - 1
        )
        assert apply.mapToItem(page, QPointF(0, apply.height())).y() <= panes[0].mapToItem(page, QPointF(0, 0)).y()
        assert apply.property("text") == catalog_translator.translate("", "Apply reviewed")
    window.close()
    page.deleteLater()
    duplicate.detach()
    recycle.detach()
    folders.close()
    images.close()
