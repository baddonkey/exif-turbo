import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

Item {
    id: root
    required property var duplicateController
    required property var appController
    required property var appSettings
    signal openRecycleBinRequested()
    signal openFoldersRequested()
    property var folders: JSON.parse(appController.searchFolderListJson)
    property var scope: []
    property bool scopeInitialized: false
    property var details: JSON.parse(duplicateController.selectedGroupJson)
    property string comparedPath: ""
    property string errorText: ""
    property real referenceZoom: 1
    property real comparedZoom: 1
    readonly property var members: details.members || []
    readonly property var retryableEntries: JSON.parse(duplicateController.retryableEntriesJson)
    readonly property var reference: memberForPath(details.reference || "")
    readonly property var compared: memberForPath(comparedPath)
    readonly property string referencePath: details.reference || ""

    onReferencePathChanged: setComparisonZoom(0, 1)
    onComparedPathChanged: setComparisonZoom(1, 1)

    function memberForPath(path) {
        for (var i = 0; i < members.length; ++i)
            if (members[i].path === path) return members[i]
        return null
    }
    function resetScope() {
        var saved = JSON.parse(appSettings.duplicateSettingsJson).scopePaths
        scope = saved.filter(function(path) {
            return folders.some(function(folder) { return folder.path === path })
        })
        scopeInitialized = folders.length > 0
    }
    function updateScope(path, checked) {
        var next = scope.filter(function(item) { return item !== path })
        if (checked) next.push(path)
        scope = next
    }
    function saveOptions() {
        var options = JSON.parse(appSettings.duplicateSettingsJson)
        options.exact = exactCheck.checked
        options.likely = likelyCheck.checked
        options.visual = visualCheck.checked
        options.visualPrecision = precision.currentIndex === 0 ? "close" : "broad"
        options.retentionDays = [7, 30, 90, 0][retention.currentIndex]
        options.preferredFolder = preferred.currentIndex > 0 ? folders[preferred.currentIndex - 1].path : ""
        appSettings.setDuplicateSettings(JSON.stringify(options))
        return appSettings.duplicateSettingsError === ""
    }
    function saveScopeDefault() {
        var options = JSON.parse(appSettings.duplicateSettingsJson)
        options.scopePaths = scope
        appSettings.setDuplicateSettings(JSON.stringify(options))
    }
    function updateFilter() {
        duplicateController.model.setFilter(["", "exact", "likely", "visual"][typeFilter.currentIndex],
                                            pendingCheck.checked)
    }
    function openFolderFilter() { scopeCombo.popup.open() }
    function previewUrl(path) {
        return path ? "image://preview/" + encodeURIComponent(path) : ""
    }
    function setComparisonZoom(index, value) {
        if (index === 0 || (linkZoom && linkZoom.checked)) referenceZoom = value
        if (index === 1 || (linkZoom && linkZoom.checked)) comparedZoom = value
    }
    function reviewStatusText(status) {
        switch (status) {
        case "pending": return qsTr("Pending")
        case "reviewed": return qsTr("Reviewed")
        case "kept_all": return qsTr("Kept all")
        case "skipped": return qsTr("Skipped")
        default: return status
        }
    }
    function choiceText(choice) {
        switch (choice) {
        case "keep": return qsTr("Keep")
        case "bin": return qsTr("Move to bin")
        case "undecided": return qsTr("Undecided")
        default: return choice
        }
    }
    function progressText(stage) {
        switch (stage) {
        case "exact": return qsTr("Exact")
        case "likely": return qsTr("Likely")
        case "visual": return qsTr("Visual")
        default: return stage
        }
    }
    function memberText(member) {
        if (!member) return ""
        return qsTr("File: %1\nSize: %2 bytes\nChoice: %3\nSidecar: %4\nDescription: %5\nTags: %6\nSets: %7\nMetadata: %8")
            .arg(member.path).arg(member.size).arg(root.choiceText(member.choice))
            .arg(member.sidecar ? qsTr("yes") : qsTr("no"))
            .arg(member.description || "").arg((member.tags || []).join(", "))
            .arg((member.sets || []).join(", ")).arg(JSON.stringify(member.metadata))
    }
    onFoldersChanged: {
        if (!scopeInitialized) {
            resetScope()
        } else {
            scope = scope.filter(function(path) {
                return folders.some(function(folder) { return folder.path === path })
            })
        }
    }
    Component.onCompleted: resetScope()
    Connections {
        target: root.duplicateController
        function onOperationFailed(message) { root.errorText = message }
        function onOperationCompleted(result) { root.errorText = "" }
        function onSelectedGroupChanged() {
            if (root.comparedPath !== root.details.reference && root.memberForPath(root.comparedPath))
                return
            root.comparedPath = ""
            for (var i = 0; i < root.members.length; ++i) {
                if (root.members[i].path !== root.details.reference) {
                    root.comparedPath = root.members[i].path
                    break
                }
            }
        }
    }

    Flickable {
        id: pageScroll
        objectName: "duplicatePageScroll"
        anchors.fill: parent
        contentWidth: width
        contentHeight: pageContent.height + 24
        clip: true
        ScrollBar.vertical: ScrollBar {}
        ColumnLayout {
            id: pageContent
            objectName: "duplicatePageContent"
            x: 12
            y: 12
            width: pageScroll.width - 24
            height: Math.max(pageScroll.height - 24, implicitHeight)
            spacing: 6
            Label { text: qsTr("Duplicates"); font.pixelSize: 22; font.bold: true }
            Flow {
                objectName: "duplicateActions"
                Layout.fillWidth: true
                spacing: 6
                Button {
                    text: qsTr("Open Recycle Bin")
                    onClicked: root.openRecycleBinRequested()
                }
                Button {
                    text: qsTr("AI Full Scan…")
                    onClicked: root.openFoldersRequested()
                }
                Button {
                    text: qsTr("Load saved review")
                    enabled: !root.duplicateController.busy
                    onClicked: root.duplicateController.loadLatest()
                }
                Button {
                    objectName: "duplicateScanButton"
                    text: qsTr("Scan selected folders")
                    enabled: !root.duplicateController.busy && root.folders.length > 0
                    onClicked: {
                        if (root.saveOptions()) root.duplicateController.startScan(root.scope)
                    }
                }
                Button {
                    objectName: "duplicateApplyButton"
                    text: qsTr("Apply reviewed…")
                    enabled: !root.duplicateController.busy
                    onClicked: {
                        var preview = root.duplicateController.applyPreview()
                        if (preview !== "" && preview !== "[]") {
                            applyDialog.preview = preview
                            applyDialog.open()
                        } else if (preview === "[]") {
                            root.errorText = qsTr("No reviewed files are selected for removal.")
                        }
                    }
                }
            }
            GroupBox {
                title: qsTr("Scan scope and options")
                Layout.fillWidth: true
                ColumnLayout {
                    anchors.fill: parent
                    RowLayout {
                        ComboBox {
                            id: scopeCombo
                            objectName: "duplicateFolderCombo"
                            visible: root.folders.length > 1
                            enabled: !root.duplicateController.busy
                            implicitWidth: 200
                            model: []
                            displayText: {
                                if (root.scope.length === 0) return qsTr("All folders")
                                if (root.scope.length === 1) {
                                    for (var i = 0; i < root.folders.length; ++i)
                                        if (root.folders[i].path === root.scope[0]) return root.folders[i].name
                                }
                                return qsTr("%1 folders").arg(root.scope.length)
                            }
                            popup: Popup {
                                y: scopeCombo.height + 2
                                width: scopeCombo.width
                                padding: 6
                                closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
                                Column {
                                    width: parent.width
                                    CheckBox {
                                        objectName: "duplicateAllFolders"
                                        width: parent.width
                                        text: qsTr("All folders")
                                        checked: root.scope.length === 0
                                        onClicked: root.scope = []
                                    }
                                    Repeater {
                                        model: root.folders
                                        CheckBox {
                                            required property var modelData
                                            objectName: "duplicateFolder-" + modelData.name
                                            width: parent.width
                                            text: modelData.name + (modelData.status === "missing" ? qsTr(" (offline)") : "")
                                            checked: root.scope.indexOf(modelData.path) !== -1
                                            onClicked: root.updateScope(modelData.path, checked)
                                            ToolTip.text: modelData.path
                                            ToolTip.visible: hovered
                                            ToolTip.delay: 600
                                        }
                                    }
                                }
                            }
                        }
                        Button {
                            text: qsTr("Save scope as default")
                            enabled: !root.duplicateController.busy
                            onClicked: root.saveScopeDefault()
                        }
                    }
                    Flow {
                        objectName: "duplicateDetectionOptions"
                        Layout.fillWidth: true
                        spacing: 6
                        CheckBox { id: exactCheck; text: qsTr("Exact"); checked: JSON.parse(root.appSettings.duplicateSettingsJson).exact }
                        CheckBox { id: likelyCheck; text: qsTr("Likely"); checked: JSON.parse(root.appSettings.duplicateSettingsJson).likely }
                        CheckBox { id: visualCheck; text: qsTr("Visual (local AI)"); checked: JSON.parse(root.appSettings.duplicateSettingsJson).visual }
                        ComboBox {
                            id: precision
                            model: [qsTr("Close"), qsTr("Broader")]
                            currentIndex: JSON.parse(root.appSettings.duplicateSettingsJson).visualPrecision === "broad" ? 1 : 0
                            enabled: visualCheck.checked
                        }
                    }
                    Flow {
                        objectName: "duplicateRetentionOptions"
                        Layout.fillWidth: true
                        spacing: 6
                        Label { text: qsTr("Retention:") }
                        ComboBox {
                            id: retention
                            model: [qsTr("7 days"), qsTr("30 days"), qsTr("90 days"), qsTr("Manual")]
                            currentIndex: Math.max(0, [7, 30, 90, 0].indexOf(JSON.parse(root.appSettings.duplicateSettingsJson).retentionDays))
                        }
                        Label { text: qsTr("Preferred exact keeper:") }
                        ComboBox {
                            id: preferred
                            model: [qsTr("None")].concat(root.folders.map(function(folder) { return folder.name }))
                            currentIndex: {
                                var path = JSON.parse(root.appSettings.duplicateSettingsJson).preferredFolder
                                for (var i = 0; i < root.folders.length; ++i)
                                    if (root.folders[i].path === path) return i + 1
                                return 0
                            }
                        }
                    }
                    Label {
                        visible: visualCheck.checked
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        text: qsTr("Visual thresholds are experimental. Suggestions may miss matches or include unrelated images; review every file.")
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                ComboBox {
                    id: typeFilter
                    model: [qsTr("All matches"), qsTr("Exact"), qsTr("Likely"), qsTr("Visual")]
                    onCurrentIndexChanged: root.updateFilter()
                }
                CheckBox { id: pendingCheck; text: qsTr("Pending only"); onToggled: root.updateFilter() }
                Item { Layout.fillWidth: true }
                CheckBox {
                    id: linkZoom
                    objectName: "duplicateLinkZoom"
                    text: qsTr("Linked zoom")
                    checked: true
                    onToggled: if (checked) root.comparedZoom = root.referenceZoom
                }
            }
            RowLayout {
                visible: root.duplicateController.busy
                Layout.fillWidth: true
                Label { text: root.progressText(root.duplicateController.progressStage) }
                ProgressBar {
                    Layout.fillWidth: true
                    indeterminate: root.duplicateController.progressTotal === 0
                    to: Math.max(1, root.duplicateController.progressTotal)
                    value: root.duplicateController.progress
                }
                Button { text: qsTr("Cancel"); onClicked: root.duplicateController.cancel() }
            }
            Label {
                Layout.fillWidth: true
                visible: text.length > 0
                text: root.errorText || root.appSettings.duplicateSettingsError || root.duplicateController.report
                color: root.errorText || root.appSettings.duplicateSettingsError ? Material.color(Material.Red) : Material.foreground
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 300
                ListView {
                    id: groups
                    objectName: "duplicateGroupList"
                    Layout.preferredWidth: Math.max(260, Math.min(380, root.width * 0.27))
                    Layout.fillHeight: true
                    clip: true
                    model: root.duplicateController.model
                    ScrollBar.vertical: ScrollBar {}
                    delegate: ItemDelegate {
                        id: groupCard
                        required property string groupKey
                        required property string matchType
                        required property string reviewStatus
                        required property int fileCount
                        required property bool stale
                        required property string referencePath
                        required property string referenceFilename
                        required property string referenceDate
                        required property string referenceDimensions
                        required property real referenceSize
                        objectName: "duplicateGroup-" + groupKey
                        width: groups.width
                        height: Math.max(150, groupContent.implicitHeight + 20)
                        highlighted: root.details.key === groupKey
                        background: Rectangle {
                            anchors { fill: parent; margins: 3 }
                            radius: 7
                            color: groupCard.highlighted
                                   ? Qt.rgba(Material.accentColor.r, Material.accentColor.g, Material.accentColor.b, 0.12)
                                   : Material.background
                            border.color: groupCard.highlighted ? Material.accentColor : Material.dividerColor
                            border.width: 1
                        }
                        contentItem: RowLayout {
                            id: groupContent
                            spacing: 10
                            Image {
                                objectName: "duplicateGroupThumbnail"
                                Layout.preferredWidth: 100
                                Layout.preferredHeight: 120
                                source: root.previewUrl(groupCard.referencePath)
                                sourceSize.width: 182
                                sourceSize.height: 182
                                fillMode: Image.PreserveAspectFit
                                asynchronous: true
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                spacing: 2
                                Label {
                                    objectName: "duplicateGroupFilename"
                                    Layout.fillWidth: true
                                    text: groupCard.referenceFilename
                                    font.bold: true
                                    elide: Text.ElideMiddle
                                }
                                Label {
                                    Layout.fillWidth: true
                                    text: groupCard.referencePath
                                    font.pixelSize: 10
                                    opacity: 0.55
                                    elide: Text.ElideMiddle
                                    ToolTip.text: text
                                    ToolTip.visible: groupPathHover.hovered && truncated
                                    HoverHandler { id: groupPathHover }
                                }
                                Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor }
                                Label {
                                    objectName: "duplicateGroupText"
                                    Layout.fillWidth: true
                                    text: (groupCard.matchType === "exact" ? qsTr("Identical file contents")
                                           : groupCard.matchType === "likely" ? qsTr("Similar image structure")
                                           : qsTr("Similar visual content"))
                                          + " · " + groupCard.fileCount + "\n"
                                          + (groupCard.stale ? qsTr("Changed — rescan") : root.reviewStatusText(groupCard.reviewStatus))
                                    wrapMode: Text.Wrap
                                    Layout.preferredHeight: contentHeight
                                    Layout.minimumHeight: contentHeight
                                }
                                Label {
                                    Layout.fillWidth: true
                                    visible: groupCard.referenceDate !== ""
                                    text: qsTr("Date") + ": " + groupCard.referenceDate
                                    font.pixelSize: 10
                                    elide: Text.ElideRight
                                }
                                Label {
                                    Layout.fillWidth: true
                                    visible: groupCard.referenceDimensions !== ""
                                    text: qsTr("Dimensions") + ": " + groupCard.referenceDimensions
                                    font.pixelSize: 10
                                    elide: Text.ElideRight
                                }
                                Label {
                                    Layout.fillWidth: true
                                    visible: groupCard.referenceSize > 0
                                    text: qsTr("File size") + ": "
                                          + (groupCard.referenceSize >= 1073741824
                                             ? (groupCard.referenceSize / 1073741824).toFixed(1) + " GB"
                                             : groupCard.referenceSize >= 1048576
                                               ? (groupCard.referenceSize / 1048576).toFixed(1) + " MB"
                                               : Math.max(1, Math.round(groupCard.referenceSize / 1024)) + " KB")
                                    font.pixelSize: 10
                                }
                                Item { Layout.fillHeight: true }
                            }
                        }
                        onClicked: root.duplicateController.selectGroup(groupKey)
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Label {
                        visible: root.details.stale || false
                        text: qsTr("Files changed since review. Rescan before making decisions.")
                        color: Material.color(Material.Red)
                    }
                    Label {
                        visible: root.details.type === "exact" && preferred.currentIndex > 0
                        text: qsTr("For exact copies, the preferred folder suggests a reference; no file is automatically removed.")
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                    }
                    Repeater {
                        model: root.retryableEntries
                        Button {
                            required property var modelData
                            Layout.fillWidth: true
                            text: qsTr("Retry interrupted removal: %1").arg(modelData.path)
                            enabled: !root.duplicateController.busy
                            onClicked: {
                                retryDialog.entryId = modelData.id
                                retryDialog.path = modelData.path
                                retryDialog.open()
                            }
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Repeater {
                            model: [root.reference, root.compared]
                            ColumnLayout {
                                required property var modelData
                                required property int index
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                Label {
                                    Layout.fillWidth: true
                                    elide: Text.ElideMiddle
                                    text: (index === 0 ? qsTr("Reference: ") : qsTr("Compare: ")) + (modelData ? modelData.path : "")
                                }
                                ZoomableImage {
                                    objectName: "duplicatePreview-" + index
                                    Layout.fillWidth: true
                                    Layout.fillHeight: true
                                    source: root.previewUrl(modelData ? modelData.path : "")
                                    zoom: index === 0 ? root.referenceZoom : root.comparedZoom
                                    onZoomRequested: (value) => root.setComparisonZoom(index, value)
                                }
                                ScrollView {
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: 90
                                    clip: true
                                    TextArea {
                                        width: parent.width
                                        readOnly: true
                                        wrapMode: Text.WrapAnywhere
                                        text: root.memberText(modelData)
                                        textFormat: TextEdit.PlainText
                                    }
                                }
                                Flow {
                                    objectName: "duplicateComparisonActions-" + index
                                    Layout.fillWidth: true
                                    spacing: 4
                                    Button {
                                        text: qsTr("Pin reference")
                                        enabled: !!modelData && index !== 0 && !root.details.stale && !root.duplicateController.busy
                                        onClicked: root.duplicateController.pinReference(modelData.path)
                                    }
                                    Button {
                                        text: qsTr("Keep")
                                        enabled: !!modelData && !root.details.stale && !root.duplicateController.busy
                                        onClicked: root.duplicateController.setChoice(modelData.path, "keep")
                                    }
                                    Button {
                                        text: qsTr("Move to bin")
                                        enabled: !!modelData && !root.details.stale && !root.duplicateController.busy
                                        onClicked: root.duplicateController.setChoice(modelData.path, "bin")
                                    }
                                }
                            }
                        }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Label { text: qsTr("Compare:") }
                        ListView {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 90
                            orientation: ListView.Horizontal
                            clip: true
                            model: root.members
                            ScrollBar.horizontal: ScrollBar {}
                            delegate: Button {
                                required property var modelData
                                highlighted: root.comparedPath === modelData.path
                                enabled: modelData.path !== root.details.reference
                                onClicked: root.comparedPath = modelData.path
                                contentItem: ColumnLayout {
                                    Image {
                                        Layout.preferredWidth: 60
                                        Layout.preferredHeight: 50
                                        source: root.previewUrl(modelData.path)
                                        sourceSize.width: 96
                                        sourceSize.height: 96
                                        fillMode: Image.PreserveAspectFit
                                        asynchronous: true
                                    }
                                    Label {
                                        Layout.preferredWidth: 60
                                        text: modelData.filename
                                        elide: Text.ElideMiddle
                                    }
                                }
                            }
                        }
                        Button {
                            text: qsTr("Keep all")
                            enabled: root.members.length > 0 && !root.details.stale && !root.duplicateController.busy
                            onClicked: root.duplicateController.keepAll()
                        }
                        Button {
                            text: qsTr("Skip")
                            enabled: root.members.length > 0 && !root.details.stale && !root.duplicateController.busy
                            onClicked: root.duplicateController.skip()
                        }
                    }
                }
            }
        }
    }
    Dialog {
        id: retryDialog
        property string entryId: ""
        property string path: ""
        title: qsTr("Retry interrupted removal?")
        modal: true
        anchors.centerIn: parent
        standardButtons: Dialog.Yes | Dialog.Cancel
        Label {
            width: 440
            wrapMode: Text.Wrap
            text: qsTr("Retry moving %1 using the saved review choices? The keepers and file fingerprints will be checked again.").arg(retryDialog.path)
        }
        onAccepted: root.duplicateController.retryRemoval(entryId)
    }
    Dialog {
        id: applyDialog
        objectName: "duplicateApplyDialog"
        property string preview: ""
        title: qsTr("Confirm move to Recycle Bin")
        modal: true
        anchors.centerIn: parent
        width: Math.min(root.width - 40, 750)
        standardButtons: Dialog.Ok | Dialog.Cancel
        onOpened: standardButton(Dialog.Ok).text = qsTr("Move %1 files to Recycle Bin").arg(JSON.parse(preview).length)
        onAccepted: root.duplicateController.applyReviewed(preview)
        contentItem: ScrollView {
            implicitHeight: Math.min(root.height - 100, 400)
            TextArea {
                readOnly: true
                textFormat: TextEdit.PlainText
                wrapMode: Text.WrapAnywhere
                text: JSON.parse(applyDialog.preview || "[]").map(function(item) {
                    return qsTr("Move: %1\nKeep: %2\nSidecar: %3\nBytes: %4")
                        .arg(item.path).arg(item.keepers.join(", ")).arg(item.sidecar || qsTr("none")).arg(item.bytes)
                }).join("\n\n")
            }
        }
    }
}
