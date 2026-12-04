from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QImage
from PySide6.QtQml import QQmlComponent, QQmlEngine, QQmlExpression, qmlContext
from PySide6.QtQuick import QQuickImageProvider, QQuickItem, QQuickWindow
from pytestqt.qtbot import QtBot

from tests.ui.test_duplicates_page import _find_visual_item

_QML_DIR = Path(__file__).resolve().parents[2] / "src" / "exif_turbo" / "ui" / "qml"


class _ShapedPreviewProvider(QQuickImageProvider):
    """Serves a wide image for id "wide" and a tall image for anything else."""

    def __init__(self) -> None:
        super().__init__(QQuickImageProvider.ImageType.Image)

    def requestImage(self, id: str, size: QSize, requestedSize: QSize) -> QImage:
        width, height = (400, 100) if id == "wide" else (100, 400)
        size.setWidth(width)
        size.setHeight(height)
        image = QImage(width, height, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.gray)
        return image


def _evaluate(item: QQuickItem, expression: str) -> object:
    context = qmlContext(item)
    assert context is not None
    value, is_undefined = QQmlExpression(context, item, expression).evaluate()
    return value


def _image_point_at_view_center(view: QQuickItem) -> tuple[float, float]:
    flick = _find_visual_item(view, "zoomImageFlick")
    image = _find_visual_item(view, "zoomImage")
    assert flick is not None and image is not None
    painted_w = float(image.property("paintedWidth"))
    painted_h = float(image.property("paintedHeight"))
    offset_x = (image.width() - painted_w) / 2
    offset_y = (image.height() - painted_h) / 2
    center_x = float(flick.property("contentX")) + flick.width() / 2
    center_y = float(flick.property("contentY")) + flick.height() / 2
    return (center_x - offset_x) / painted_w, (center_y - offset_y) / painted_h


def test_zoomable_image_linked_pan_different_aspect_ratios_centers_same_image_point(
    qtbot: QtBot,
) -> None:
    # Arrange
    engine = QQmlEngine()
    engine.addImageProvider("shape", _ShapedPreviewProvider())
    engine.addImportPath(str(_QML_DIR))
    component = QQmlComponent(engine)
    component.setData(b"""
import QtQuick
Item {
    width: 400; height: 200
    ZoomableImage { objectName: "wide"; x: 0; width: 200; height: 200; zoom: 4
                    source: "image://shape/wide" }
    ZoomableImage { objectName: "tall"; x: 200; width: 200; height: 200; zoom: 4
                    source: "image://shape/tall" }
}
""", QUrl.fromLocalFile(str(_QML_DIR / "scene.qml")))
    root = component.create()
    assert isinstance(root, QQuickItem), [error.toString() for error in component.errors()]
    window = QQuickWindow()
    window.resize(400, 200)
    root.setParentItem(window.contentItem())
    window.show()
    wide = _find_visual_item(root, "wide")
    tall = _find_visual_item(root, "tall")
    assert wide is not None and tall is not None
    for view in (wide, tall):
        image = _find_visual_item(view, "zoomImage")
        assert image is not None
        qtbot.waitUntil(lambda image=image: float(image.property("paintedWidth")) > 0)

    # Act
    _evaluate(wide, "setPanCenter(0.3, 0.6)")
    center_x = float(_evaluate(wide, "panCenterX()"))
    center_y = float(_evaluate(wide, "panCenterY()"))
    _evaluate(tall, f"setPanCenter({center_x!r}, {center_y!r})")

    # Assert
    assert _image_point_at_view_center(wide) == pytest.approx((0.3, 0.6), abs=0.002)
    assert _image_point_at_view_center(tall) == pytest.approx((0.3, 0.6), abs=0.002)
    window.close()
    root.deleteLater()
