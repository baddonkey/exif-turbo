import QtQuick
import QtQuick.Controls

Item {
    id: root
    property alias source: image.source
    property alias sourceSize: image.sourceSize
    property real zoom: 1.0
    readonly property real maximumZoom: 16.0
    signal zoomRequested(real value)
    // Emitted after a user pan, zoom or reset; centre is a 0..1 fraction of the image.
    signal panMoved(real centerX, real centerY)

    clip: true

    // Pan centre in image coordinates (0..1 of the painted picture, excluding letterbox margins),
    // so linked views show the same point of the picture even when aspect ratios differ.
    function _paintedWidth() { return image.paintedWidth > 0 ? image.paintedWidth : flick.contentWidth }
    function _paintedHeight() { return image.paintedHeight > 0 ? image.paintedHeight : flick.contentHeight }
    function panCenterX() {
        var painted = _paintedWidth()
        return (flick.contentX + flick.width / 2 - (flick.contentWidth - painted) / 2) / Math.max(1, painted)
    }
    function panCenterY() {
        var painted = _paintedHeight()
        return (flick.contentY + flick.height / 2 - (flick.contentHeight - painted) / 2) / Math.max(1, painted)
    }

    // Apply a pan from a linked view without emitting panMoved back.
    function setPanCenter(centerX, centerY) {
        var paintedW = _paintedWidth()
        var paintedH = _paintedHeight()
        var x = centerX * paintedW + (flick.contentWidth - paintedW) / 2 - flick.width / 2
        var y = centerY * paintedH + (flick.contentHeight - paintedH) / 2 - flick.height / 2
        flick.contentX = Math.max(0, Math.min(x, flick.contentWidth - flick.width))
        flick.contentY = Math.max(0, Math.min(y, flick.contentHeight - flick.height))
    }

    function notifyPan() { panMoved(panCenterX(), panCenterY()) }

    function reset() {
        zoomRequested(1.0)
        flick.contentX = 0
        flick.contentY = 0
        notifyPan()
    }

    function zoomAround(factor, x, y) {
        var oldZoom = root.zoom
        var newZoom = Math.max(1.0, Math.min(root.maximumZoom, oldZoom * factor))
        if (newZoom === oldZoom) return
        var actualFactor = newZoom / oldZoom
        var oldX = flick.contentX
        var oldY = flick.contentY
        var newWidth = Math.max(flick.width, root.width * newZoom)
        var newHeight = Math.max(flick.height, root.height * newZoom)
        zoomRequested(newZoom)
        flick.contentX = Math.max(0, Math.min((oldX + x) * actualFactor - x, newWidth - flick.width))
        flick.contentY = Math.max(0, Math.min((oldY + y) * actualFactor - y, newHeight - flick.height))
        notifyPan()
    }

    onZoomChanged: {
        flick.contentX = Math.max(0, Math.min(flick.contentX, flick.contentWidth - flick.width))
        flick.contentY = Math.max(0, Math.min(flick.contentY, flick.contentHeight - flick.height))
    }

    Flickable {
        id: flick
        objectName: "zoomImageFlick"
        anchors.fill: parent
        contentWidth: Math.max(width, root.width * root.zoom)
        contentHeight: Math.max(height, root.height * root.zoom)
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        // Only user drags/flicks count as pans; programmatic moves stay silent.
        onContentXChanged: if (moving) root.notifyPan()
        onContentYChanged: if (moving) root.notifyPan()

        Image {
            id: image
            objectName: "zoomImage"
            width: flick.contentWidth
            height: flick.contentHeight
            fillMode: Image.PreserveAspectFit
            smooth: true
            asynchronous: true
            onSourceChanged: root.reset()
        }

        WheelHandler {
            acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
            acceptedModifiers: Qt.ControlModifier
            onWheel: (event) => {
                if (event.phase === Qt.ScrollMomentum) { event.accepted = true; return }
                if (event.angleDelta.y === 0) return
                root.zoomAround(Math.pow(1.2, event.angleDelta.y / 120.0),
                                event.x - flick.contentX, event.y - flick.contentY)
                event.accepted = true
            }
        }

        TapHandler {
            onDoubleTapped: root.reset()
        }
    }

    PinchHandler {
        target: null
        grabPermissions: PointerHandler.CanTakeOverFromHandlersOfDifferentType
                       | PointerHandler.CanTakeOverFromItems
                       | PointerHandler.ApprovesTakeOverByHandlersOfSameType
        scaleAxis.minimum: 0.001
        scaleAxis.maximum: 99.0
        property real previousScale: 1.0
        onActiveChanged: {
            if (active) previousScale = scale
        }
        onScaleChanged: {
            var factor = scale / previousScale
            previousScale = scale
            root.zoomAround(factor, centroid.position.x, centroid.position.y)
        }
    }

    Rectangle {
        anchors { bottom: parent.bottom; right: parent.right; margins: 8 }
        width: zoomLabel.implicitWidth + 16
        height: 22
        radius: 4
        color: Qt.rgba(0, 0, 0, 0.55)
        visible: root.zoom > 1.05
        Label {
            id: zoomLabel
            anchors.centerIn: parent
            text: Math.round(root.zoom * 100) + "%"
            font.pixelSize: 11
            color: "#ffffff"
        }
    }
}
