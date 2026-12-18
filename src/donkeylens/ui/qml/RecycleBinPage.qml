pragma ComponentBehavior: Bound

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
    readonly property color accent: Material.accentColor
    readonly property string monoFont: Qt.platform.os === "windows" ? "Consolas"
                                     : Qt.platform.os === "osx" ? "Menlo" : "monospace"

    function updateFilter() {
        binModel.setFilter(searchField.text, ["", "duplicates", "marked"][sourceFilter.currentIndex])
        Qt.callLater(root.ensureActive)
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
    function sizeText(bytes) {
        if (bytes <= 0) return ""
        if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(1) + " GB"
        if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + " MB"
        return Math.max(1, Math.round(bytes / 1024)) + " KB"
    }
    function dateText(iso) {
        if (!iso) return ""
        var date = new Date(iso)
        return isNaN(date.getTime()) ? iso : date.toLocaleString(Qt.locale(), Locale.ShortFormat)
    }
    function activate(row) {
        var entryId = binModel.entryIdAt(row)
        if (entryId === "") return
        if (entryId !== activeEntryId) {
            activeEntryId = entryId
            activePath = binModel.originalPathAt(row)
            previewSource = binController.previewSource(entryId)
        }
        entryList.currentIndex = row
    }
    // Keep the active row when it is still listed; otherwise show the first row.
    function ensureActive() {
        if (!root.visible) return
        var row = activeEntryId !== "" ? binModel.rowOfEntry(activeEntryId) : -1
        if (row < 0 && binModel.entryIdAt(0) !== "") row = 0
        if (row < 0) {
            activeEntryId = ""
            activePath = ""
            previewSource = ""
            entryList.currentIndex = -1
            return
        }
        activate(row)
    }

    onVisibleChanged: if (visible) Qt.callLater(root.ensureActive)
    Component.onCompleted: Qt.callLater(root.ensureActive)

    Connections {
        target: root.binController
        function onOperationFailed(message) {
            root.errorText = message
        }
        function onOperationCompleted(result) {
            root.errorText = ""
        }
    }
    Connections {
        target: root.binModel
        function onModelReset() { Qt.callLater(root.ensureActive) }
    }

    component ActionPill: Rectangle {
        id: pill
        property alias text: pillLabel.text
        signal clicked()
        width: pillLabel.implicitWidth + 24
        height: 26
        radius: 13
        opacity: enabled ? 1 : 0.45
        color: Qt.rgba(root.accent.r, root.accent.g, root.accent.b, pillArea.containsMouse && enabled ? 0.28 : 0.12)
        border.color: Qt.rgba(root.accent.r, root.accent.g, root.accent.b, pillArea.containsMouse && enabled ? 0.6 : 0.35)
        border.width: 1
        Label {
            id: pillLabel
            anchors.centerIn: parent
            font.pixelSize: 11
            color: root.accent
        }
        MouseArea {
            id: pillArea
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: pill.clicked()
        }
    }

    Flickable {
        id: pageScroll
        objectName: "binPageScroll"
        anchors.fill: parent
        contentWidth: width
        contentHeight: pageContent.height + 32
        clip: true
        interactive: contentHeight > height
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
                text: qsTr("Files in the Recycle Bin are not a backup. Media and sidecars are encrypted with a key protected by the database password.")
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
                CompactComboBox {
                    id: sourceFilter
                    objectName: "binSourceFilter"
                    model: [qsTr("All sources"), qsTr("Duplicate review"), qsTr("Moved manually")]
                    onCurrentIndexChanged: root.updateFilter()
                }
                Button {
                    text: qsTr("Restore selected (%1)").arg(root.binModel.selectedCount)
                    enabled: !root.binController.busy && root.binModel.selectedCount > 0
                    onClicked: root.binController.restoreSelected()
                }
                Button {
                    objectName: "deleteSelectedButton"
                    text: qsTr("Delete selected permanently (%1)").arg(root.binModel.selectedCount)
                    enabled: !root.binController.busy && root.binModel.selectedCount > 0
                    onClicked: {
                        var summary = root.binController.selectedPurgeSummary()
                        if (!summary.entryIds) return
                        deleteSelectedDialog.entryIds = summary.entryIds
                        deleteSelectedDialog.bytes = summary.bytes
                        deleteSelectedDialog.skippedCount = summary.skipped
                        deleteSelectedDialog.hiddenCount = summary.hidden
                        deleteSelectedDialog.open()
                    }
                }
                Button {
                    objectName: "clearBinSelectionButton"
                    text: qsTr("Clear selection")
                    enabled: root.binModel.selectedCount > 0
                    onClicked: root.binModel.clearSelection()
                }
                ToolSeparator {}
                Button {
                    objectName: "emptyRecycleBinButton"
                    text: qsTr("Empty Recycle Bin")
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

            Label {
                objectName: "binItemCount"
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                opacity: 0.75
                text: root.binModel.visibleCount === root.binModel.totalCount
                      ? qsTr("Items: %1")
                            .arg(Number(root.binModel.totalCount).toLocaleString(Qt.locale(), "f", 0))
                      : qsTr("%1 of %2 items")
                            .arg(Number(root.binModel.visibleCount).toLocaleString(Qt.locale(), "f", 0))
                            .arg(Number(root.binModel.totalCount).toLocaleString(Qt.locale(), "f", 0))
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

            // Hand-rolled split: SplitView skips layout while the page is hidden,
            // leaving zero-height panes when the tab is opened later.
            Item {
                id: binSplit
                objectName: "binSplit"
                property real listWidth: -1
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 360

                Rectangle {
                    id: listPane
                    x: 0
                    height: parent.height
                    width: Math.max(
                        Math.min(420, binSplit.width / 2),
                        Math.min(binSplit.width - 245,
                                 binSplit.listWidth < 0 ? binSplit.width / 2 : binSplit.listWidth))
                    color: Material.background
                    clip: true

                    ListView {
                        id: entryList
                        objectName: "recycleBinList"
                        anchors.fill: parent
                        clip: true
                        // Hidden views must not fetch rows while the database is unlocking.
                        model: root.visible ? root.binModel : null
                        currentIndex: -1
                        highlightMoveDuration: 0
                        ScrollBar.vertical: ScrollBar {}
                        // QAbstractItemModel.fetchMore() pages in more rows as the user scrolls.
                        cacheBuffer: 420

                        delegate: ItemDelegate {
                            id: card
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
                            required property int imageBytes
                            readonly property bool isActive: ListView.isCurrentItem
                            readonly property bool actionsEnabled: !root.binController.busy && entryState === "binned"
                            // Interrupted duplicate removals are retried from duplicate review instead.
                            readonly property bool retryable: entryState !== "binned"
                                && !(source === "duplicates" && (entryState === "staging" || entryState === "prepared"))
                            objectName: "binEntry-" + entryId
                            width: entryList.width
                            height: 210
                            padding: 0
                            onClicked: {
                                root.activate(index)
                                entryList.forceActiveFocus()
                            }

                            background: Item {
                                Rectangle {
                                    anchors { fill: parent; leftMargin: 6; rightMargin: 6; topMargin: 3; bottomMargin: 3 }
                                    radius: 7
                                    color: card.isActive
                                           ? Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.12)
                                           : Material.background
                                    border.color: card.isActive
                                                  ? Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.45)
                                                  : Material.dividerColor
                                    border.width: 1
                                }
                                Rectangle {
                                    x: 6; y: 12
                                    width: 3
                                    height: parent.height - 24
                                    radius: 2
                                    color: card.isActive ? root.accent : "transparent"
                                }
                            }

                            contentItem: RowLayout {
                                spacing: 14
                                Item { Layout.preferredWidth: 2 }
                                Image {
                                    Layout.preferredWidth: 182
                                    Layout.preferredHeight: 182
                                    Layout.alignment: Qt.AlignVCenter
                                    source: root.binController.previewSource(card.entryId)
                                    sourceSize.width: 364
                                    sourceSize.height: 364
                                    fillMode: Image.PreserveAspectFit
                                    smooth: true
                                    asynchronous: true
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Layout.fillHeight: true
                                    Layout.topMargin: 10
                                    Layout.bottomMargin: entryActions.height + 12
                                    Layout.rightMargin: 14
                                    spacing: 0
                                    Label {
                                        Layout.fillWidth: true
                                        text: card.filename
                                        font.pixelSize: 13
                                        font.weight: Font.DemiBold
                                        elide: Text.ElideRight
                                    }
                                    Item { implicitHeight: 2 }
                                    Label {
                                        Layout.fillWidth: true
                                        text: card.originalPath
                                        font.pixelSize: 10
                                        font.family: root.monoFont
                                        opacity: 0.45
                                        elide: Text.ElideMiddle
                                        ToolTip.text: text
                                        ToolTip.visible: pathHover.hovered && truncated
                                        HoverHandler { id: pathHover }
                                    }
                                    Item { implicitHeight: 8 }
                                    Rectangle {
                                        Layout.fillWidth: true
                                        implicitHeight: 1
                                        color: Material.dividerColor
                                    }
                                    Item { implicitHeight: 6 }
                                    Repeater {
                                        model: [
                                            { label: qsTr("Source"), value: card.source === "duplicates" ? qsTr("Duplicate review") : qsTr("Moved manually") },
                                            { label: qsTr("Removed"), value: root.dateText(card.removedAt) },
                                            { label: qsTr("Expires"), value: card.expiresAt ? root.dateText(card.expiresAt) : qsTr("Until emptied manually") },
                                            { label: qsTr("File size"), value: root.sizeText(card.imageBytes) },
                                        ]
                                        delegate: RowLayout {
                                            id: metadataRow
                                            required property var modelData
                                            visible: modelData.value !== ""
                                            Layout.fillWidth: true
                                            spacing: 8
                                            Label {
                                                text: metadataRow.modelData.label
                                                font.pixelSize: 10
                                                opacity: 0.45
                                                Layout.preferredWidth: 68
                                            }
                                            Label {
                                                text: metadataRow.modelData.value
                                                font.pixelSize: 11
                                                Layout.fillWidth: true
                                                elide: Text.ElideRight
                                            }
                                        }
                                    }
                                    Label {
                                        visible: card.entryState !== "binned" || card.errorMessage.length > 0
                                        text: root.stateText(card.entryState) + (card.errorMessage ? ": " + card.errorMessage : "")
                                        font.pixelSize: 11
                                        elide: Text.ElideRight
                                        Layout.fillWidth: true
                                        color: Material.color(Material.Red)
                                    }
                                    Item { Layout.fillHeight: true }
                                }
                            }

                            CheckBox {
                                id: entryCheck
                                anchors { right: parent.right; bottom: parent.bottom; rightMargin: 14; bottomMargin: 4 }
                                z: 2
                                padding: 4
                                checked: card.selected
                                onToggled: root.binModel.setEntrySelected(card.entryId, checked)
                                Accessible.name: qsTr("Select %1").arg(card.filename)
                                ToolTip.text: checked ? qsTr("Deselect image") : qsTr("Select image")
                                ToolTip.visible: hovered
                                ToolTip.delay: 600
                            }
                            Flow {
                                id: entryActions
                                objectName: "binEntryActions"
                                anchors {
                                    left: parent.left; leftMargin: 212
                                    right: entryCheck.left; rightMargin: 4
                                    bottom: parent.bottom; bottomMargin: 8
                                }
                                z: 2
                                spacing: 6
                                layoutDirection: Qt.RightToLeft
                                ActionPill {
                                    objectName: "binRetryEntry"
                                    text: qsTr("Retry")
                                    visible: card.retryable
                                    enabled: !root.binController.busy
                                    onClicked: root.binController.retryEntry(card.entryId)
                                }
                                ActionPill {
                                    text: qsTr("Choose restore folder")
                                    visible: card.entryState === "binned"
                                    enabled: card.actionsEnabled
                                    onClicked: {
                                        root.activate(card.index)
                                        folderDialog.entryId = card.entryId
                                        folderDialog.open()
                                    }
                                }
                                ActionPill {
                                    text: qsTr("Restore with a new name")
                                    visible: card.entryState === "binned"
                                    enabled: card.actionsEnabled
                                    onClicked: {
                                        root.activate(card.index)
                                        renameDialog.entryId = card.entryId
                                        renameDialog.open()
                                    }
                                }
                                ActionPill {
                                    objectName: "binRestoreEntry"
                                    text: qsTr("Restore")
                                    visible: card.entryState === "binned"
                                    enabled: card.actionsEnabled
                                    onClicked: root.binController.restoreEntry(card.entryId)
                                }
                            }
                        }
                    }
                    Label {
                        anchors.centerIn: parent
                        visible: entryList.count === 0
                        text: root.binModel.totalCount === 0 ? qsTr("The Recycle Bin is empty") : qsTr("No entries match the filter")
                        opacity: 0.6
                    }
                }

                Rectangle {
                    id: splitHandle
                    objectName: "binSplitHandle"
                    x: listPane.width
                    height: parent.height
                    width: 5
                    color: handleArea.pressed ? root.accent : Material.dividerColor
                    MouseArea {
                        id: handleArea
                        property real startX: 0
                        property real startWidth: 0
                        anchors.fill: parent
                        anchors.leftMargin: -3
                        anchors.rightMargin: -3
                        cursorShape: Qt.SplitHCursor
                        onPressed: (mouse) => {
                            startX = mapToItem(binSplit, mouse.x, 0).x
                            startWidth = listPane.width
                        }
                        onPositionChanged: (mouse) => {
                            if (pressed)
                                binSplit.listWidth = startWidth + mapToItem(binSplit, mouse.x, 0).x - startX
                        }
                    }
                }

                Rectangle {
                    x: splitHandle.x + splitHandle.width
                    width: parent.width - x
                    height: parent.height
                    color: Material.background
                    clip: true
                    ZoomableImage {
                        objectName: "recycleBinPreview"
                        anchors.fill: parent
                        anchors.margins: 8
                        source: root.previewSource
                        zoom: root.previewZoom
                        onZoomRequested: (value) => root.previewZoom = value
                        sourceSize.width: 2048
                        sourceSize.height: 2048
                    }
                    Label {
                        anchors.centerIn: parent
                        visible: root.previewSource === ""
                        text: qsTr("Select an entry to preview")
                        opacity: 0.6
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
        // An explicit width breaks the implicitWidth loop between the dialog and its button box.
        width: 460
        standardButtons: Dialog.Yes | Dialog.Cancel
        Label {
            width: emptyDialog.availableWidth
            wrapMode: Text.WordWrap
            text: qsTr("Permanently delete all %1 entries, including entries outside the current filter? Stored files total %2 bytes (logical size). This cannot be undone.")
                  .arg(emptyDialog.entryIds.length).arg(emptyDialog.bytes)
        }
        onAccepted: root.binController.emptyConfirmed(entryIds)
    }
    Dialog {
        id: deleteSelectedDialog
        objectName: "deleteSelectedDialog"
        property var entryIds: []
        property string bytes: ""
        property int skippedCount: 0
        property int hiddenCount: 0
        readonly property int expectedCount: entryIds.length
        readonly property bool confirmed:
            expectedCount > 0 && parseInt(deleteCountField.text, 10) === expectedCount
        title: qsTr("Delete selected permanently?")
        anchors.centerIn: Overlay.overlay
        modal: true
        width: 460
        standardButtons: Dialog.Yes | Dialog.Cancel
        onOpened: {
            deleteCountField.text = ""
            deleteCountField.forceActiveFocus()
            refreshYesEnabled()
        }
        onConfirmedChanged: refreshYesEnabled()
        function refreshYesEnabled() {
            var yesButton = standardButton(Dialog.Yes)
            if (yesButton) yesButton.enabled = confirmed
        }
        ColumnLayout {
            width: parent.width
            spacing: 12
            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: qsTr("Permanently delete %1 selected entries? Stored files total %2 bytes (logical size). This cannot be undone.")
                      .arg(deleteSelectedDialog.expectedCount).arg(deleteSelectedDialog.bytes)
            }
            Label {
                objectName: "deleteSelectedHiddenNote"
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                visible: deleteSelectedDialog.hiddenCount > 0
                text: qsTr("%1 selected entries are hidden by the current filter and are included.")
                      .arg(deleteSelectedDialog.hiddenCount)
            }
            Label {
                objectName: "deleteSelectedSkippedNote"
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                visible: deleteSelectedDialog.skippedCount > 0
                text: qsTr("%1 selected entries have an interrupted operation and are skipped; use Retry on them first.")
                      .arg(deleteSelectedDialog.skippedCount)
            }
            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                visible: deleteSelectedDialog.expectedCount > 0
                text: qsTr("To confirm, type the number %1 below:").arg(deleteSelectedDialog.expectedCount)
            }
            TextField {
                id: deleteCountField
                objectName: "deleteSelectedCountField"
                Layout.fillWidth: true
                visible: deleteSelectedDialog.expectedCount > 0
                placeholderText: qsTr("Enter %1").arg(deleteSelectedDialog.expectedCount)
                inputMethodHints: Qt.ImhDigitsOnly
                validator: IntValidator { bottom: 0 }
                onAccepted: if (deleteSelectedDialog.confirmed) deleteSelectedDialog.accept()
            }
        }
        onAccepted: if (confirmed) root.binController.deleteSelectedConfirmed(entryIds)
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
