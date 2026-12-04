import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import QtQuick.Dialogs

Item {
    id: root
    required property var binController
    property string activeEntryId: ""
    property string activePath: ""
    property string previewSource: ""
    property real previewZoom: 1
    property string errorText: ""
    readonly property var binModel: binController.model

    function updateFilter() {
        binModel.setFilter(searchField.text, ["", "duplicates", "marked"][sourceFilter.currentIndex])
    }
    function clearFilter() {
        searchField.text = ""
        sourceFilter.currentIndex = 0
        updateFilter()
    }
    function stateText(state) {
        switch (state) {
        case "staging": return qsTr("Staging")
        case "prepared": return qsTr("Prepared")
        case "binned": return qsTr("Recycle Bin")
        case "restoring": return qsTr("Restoring")
        case "restored_cleanup": return qsTr("Finalizing restore")
        case "purging": return qsTr("Purging")
        default: return state
        }
    }

    Connections {
        target: root.binController
        function onOperationFailed(message) {
            root.errorText = message
        }
        function onOperationCompleted(result) {
            root.errorText = ""
            root.activeEntryId = ""
            root.previewSource = ""
        }
    }

    Flickable {
        id: pageScroll
        objectName: "binPageScroll"
        anchors.fill: parent
        contentWidth: width
        contentHeight: pageContent.height + 32
        clip: true
        ScrollBar.vertical: ScrollBar {}
        ColumnLayout {
            id: pageContent
            objectName: "binPageContent"
            x: 16
            y: 16
            width: pageScroll.width - 32
            height: Math.max(pageScroll.height - 32, implicitHeight)
            spacing: 10

            Label {
                text: qsTr("Recycle Bin")
                font.pixelSize: 22
                font.bold: true
            }
            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: qsTr("Files in the Recycle Bin are not a backup. Media and sidecars are not encrypted by the database password.")
            }
            Flow {
                objectName: "binActions"
                Layout.fillWidth: true
                spacing: 6
                TextField {
                    id: searchField
                    objectName: "binSearchField"
                    width: Math.min(280, parent.width)
                    placeholderText: qsTr("Search filename or original folder")
                    onTextChanged: root.updateFilter()
                }
                ComboBox {
                    id: sourceFilter
                    objectName: "binSourceFilter"
                    model: [qsTr("All sources"), qsTr("Duplicates"), qsTr("Marked images")]
                    onCurrentIndexChanged: root.updateFilter()
                }
                Button {
                    text: qsTr("Restore selected (%1)").arg(root.binModel.selectedCount)
                    enabled: !root.binController.busy && root.binModel.selectedCount > 0
                    onClicked: root.binController.restoreSelected()
                }
                Button {
                    text: qsTr("Retry selected")
                    enabled: !root.binController.busy && root.binModel.selectedCount > 0
                    onClicked: root.binController.retrySelected()
                }
                Button {
                    objectName: "emptyRecycleBinButton"
                    text: qsTr("Empty Recycle Bin…")
                    enabled: !root.binController.busy
                    onClicked: {
                        var size = root.binController.heldBytes()
                        if (size === "") return
                        emptyDialog.entryIds = root.binModel.allEntryIds()
                        emptyDialog.bytes = size
                        emptyDialog.open()
                    }
                }
            }

            RowLayout {
                visible: root.binController.busy
                Layout.fillWidth: true
                Label { text: qsTr("Recycle Bin operation") }
                ProgressBar {
                    Layout.fillWidth: true
                    indeterminate: root.binController.progressTotal === 0
                    from: 0
                    to: Math.max(1, root.binController.progressTotal)
                    value: root.binController.progress
                }
                Button { text: qsTr("Cancel"); onClicked: root.binController.cancel() }
            }
            Label {
                Layout.fillWidth: true
                visible: text.length > 0
                text: root.errorText || root.binController.report
                color: root.errorText ? Material.color(Material.Red) : Material.foreground
                wrapMode: Text.WordWrap
                textFormat: Text.PlainText
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 300
                spacing: 12

                ListView {
                    id: entryList
                    objectName: "recycleBinList"
                    Layout.preferredWidth: Math.max(200, root.width * 0.7)
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    spacing: 4
                    model: root.binModel
                    ScrollBar.vertical: ScrollBar {}
                    delegate: ItemDelegate {
                        required property int index
                        required property string entryId
                        required property string filename
                        required property string originalPath
                        required property string source
                        required property string removedAt
                        required property string expiresAt
                        required property string entryState
                        required property string errorMessage
                        required property bool selected
                        objectName: "binEntry-" + entryId
                        width: entryList.width
                        height: Math.max(94, row.implicitHeight + 12)
                        highlighted: root.activeEntryId === entryId
                        onClicked: {
                            root.activeEntryId = entryId
                            root.activePath = originalPath
                            root.previewSource = "image://preview/" + encodeURIComponent(root.binController.previewPath(entryId))
                        }
                        contentItem: RowLayout {
                            id: row
                            CheckBox {
                                checked: selected
                                onToggled: root.binModel.setEntrySelected(entryId, checked)
                                Accessible.name: qsTr("Select %1").arg(filename)
                            }
                            Image {
                                Layout.preferredWidth: 72
                                Layout.preferredHeight: 72
                                fillMode: Image.PreserveAspectFit
                                sourceSize.width: 96
                                sourceSize.height: 96
                                asynchronous: true
                                source: "image://preview/" + encodeURIComponent(root.binController.previewPath(entryId))
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                Label { text: filename; font.bold: true; Layout.fillWidth: true; elide: Text.ElideMiddle }
                                Label {
                                    text: originalPath
                                    Layout.fillWidth: true
                                    elide: Text.ElideMiddle
                                    ToolTip.text: text
                                    ToolTip.visible: pathHover.hovered && truncated
                                    HoverHandler { id: pathHover }
                                }
                                Label {
                                    text: (source === "duplicates" ? qsTr("Duplicates") : qsTr("Marked images"))
                                          + " · " + removedAt + " · "
                                          + (expiresAt ? qsTr("Expires: %1").arg(expiresAt) : qsTr("Until emptied manually"))
                                    Layout.fillWidth: true
                                    elide: Text.ElideRight
                                }
                                Label {
                                    visible: entryState !== "binned" || errorMessage.length > 0
                                    text: root.stateText(entryState) + (errorMessage ? ": " + errorMessage : "")
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                    color: Material.color(Material.Red)
                                }
                            }
                        }
                    }
                }

                ColumnLayout {
                    Layout.preferredWidth: Math.max(240, root.width * 0.3)
                    Layout.fillHeight: true
                    Label {
                        text: root.activePath || qsTr("Select an entry to preview")
                        Layout.fillWidth: true
                        wrapMode: Text.WrapAnywhere
                    }
                    ZoomableImage {
                        objectName: "recycleBinPreview"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        source: root.previewSource
                        zoom: root.previewZoom
                        onZoomRequested: (value) => root.previewZoom = value
                        sourceSize.width: 1024
                        sourceSize.height: 1024
                    }
                    Button {
                        text: qsTr("Restore with a new name…")
                        enabled: root.activeEntryId !== "" && !root.binController.busy
                        onClicked: {
                            renameDialog.entryId = root.activeEntryId
                            renameDialog.open()
                        }
                    }
                    Button {
                        text: qsTr("Choose restore folder…")
                        enabled: root.activeEntryId !== "" && !root.binController.busy
                        onClicked: {
                            folderDialog.entryId = root.activeEntryId
                            folderDialog.open()
                        }
                    }
                }
            }
        }
    }

    Dialog {
        id: emptyDialog
        objectName: "emptyRecycleBinDialog"
        property var entryIds: []
        property string bytes: ""
        title: qsTr("Empty Recycle Bin?")
        anchors.centerIn: Overlay.overlay
        modal: true
        standardButtons: Dialog.Yes | Dialog.Cancel
        Label {
            width: 420
            wrapMode: Text.WordWrap
            text: qsTr("Permanently delete all %1 entries, including entries outside the current filter? Stored files total %2 bytes (logical size). This cannot be undone.")
                  .arg(emptyDialog.entryIds.length).arg(emptyDialog.bytes)
        }
        onAccepted: root.binController.emptyConfirmed(entryIds)
    }
    FileDialog {
        id: renameDialog
        property string entryId: ""
        title: qsTr("Restore with a new name")
        fileMode: FileDialog.SaveFile
        onAccepted: root.binController.restoreToUrl(entryId, selectedFile.toString())
    }
    FolderDialog {
        id: folderDialog
        property string entryId: ""
        title: qsTr("Choose restore folder")
        onAccepted: root.binController.restoreToFolder(entryId, selectedFolder.toString())
    }
}
