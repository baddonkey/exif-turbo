import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material

// ComboBox that matches the height of a Material Button and fits its widest entry,
// so it lines up with buttons in toolbars and never clips translated labels.
ComboBox {
    implicitContentWidthPolicy: ComboBox.WidestTextWhenCompleted
    topInset: 6
    bottomInset: 6
    implicitHeight: 52
}
