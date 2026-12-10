import QtQuick
import QtQuick.Controls

ToolButton {
    id: button
    property bool compact: false
    height: 25
    padding: 3
    display: compact ? AbstractButton.IconOnly : AbstractButton.TextBesideIcon
    text: qsTr("Find similar")
    icon.source: "../../assets/camera_icon.svg"
    icon.width: 16
    icon.height: 16
    font.pixelSize: 11
    ToolTip.text: text
    ToolTip.visible: hovered
    ToolTip.delay: 400
    Keys.onReturnPressed: button.clicked()
    Keys.onEnterPressed: button.clicked()
}
