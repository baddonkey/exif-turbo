import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material

// Button whose label wraps instead of overflowing when space is limited.
Button {
    id: control
    property real maxContentWidth: Number.POSITIVE_INFINITY

    implicitWidth: Math.max(implicitBackgroundWidth + leftInset + rightInset,
                            Math.min(label.implicitWidth, Math.max(0, maxContentWidth))
                            + leftPadding + rightPadding)
    implicitHeight: Math.max(implicitBackgroundHeight + topInset + bottomInset,
                             label.implicitHeight + topPadding + bottomPadding)
    contentItem: Label {
        id: label
        text: control.text
        font: control.font
        wrapMode: Text.Wrap
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        color: !control.enabled ? control.Material.hintTextColor
               : control.highlighted ? control.Material.primaryHighlightedTextColor
               : control.Material.foreground
    }
}
