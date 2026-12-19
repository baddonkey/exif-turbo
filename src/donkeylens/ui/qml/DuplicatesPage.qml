pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

Item {
    id: root
    required property var duplicateController
    required property var appController
    required property var appSettings
    // Guarded: appSettings becomes null while the app shuts down.
    readonly property var duplicateSettings: appSettings
        ? JSON.parse(appSettings.duplicateSettingsJson)
        : ({ scopeMode: "folders", scopePaths: [], scopeSets: [], exact: true, likely: true, likelyPrecision: "balanced", visual: false, visualPrecision: "close", preferredFolder: "", nearestNeighbors: 5 })
    readonly property string duplicateSettingsError: appSettings ? appSettings.duplicateSettingsError : ""
    readonly property var likelyPrecisionKeys: ["super_strict", "strict", "balanced", "broad"]
    readonly property var likelyPrecisionLabels: [qsTr("Super Strict"), qsTr("Strict"), qsTr("Balanced"), qsTr("Broad")]
    // Strictest first; keys must match VISUAL_PRECISION_SIMILARITY in duplicate_settings.py.
    readonly property var visualPrecisionKeys: [
        "maximum_strict", "extreme_strict",
        "ultra_strict", "extra_strict", "identical", "very_strict", "strict",
        "moderately_strict", "close", "moderately_broad", "broad", "loose"
    ]
    readonly property var visualPrecisionLabels: [
        qsTr("Nearly identical (0.9999)"), qsTr("Nearly identical (0.999)"),
        qsTr("Nearly identical (0.99)"), qsTr("Extremely close match (0.98)"),
        qsTr("Nearly identical (0.97)"), qsTr("Very close match (0.96)"),
        qsTr("Very close match (0.94)"), qsTr("Close match (0.92)"),
        qsTr("Close match (0.90)"), qsTr("Broader match (0.85)"),
        qsTr("Broader match (0.80)"), qsTr("Loose match (0.70)")
    ]
    signal openRecycleBinRequested()
    property var folders: appController ? JSON.parse(appController.searchFolderListJson) : []
    property var scope: []
    property bool scopeInitialized: false
    property var imageSets: appController && appController.imageSetsJson
        ? JSON.parse(appController.imageSetsJson) : []
    property var setScope: []
    property bool setScopeInitialized: false
    property string scopeMode: duplicateSettings.scopeMode || "folders"
    // Without any image sets, scanning by sets is impossible, so fall back to folders.
    readonly property string activeScopeMode: imageSets.length > 0 ? scopeMode : "folders"
    property var details: duplicateController ? JSON.parse(duplicateController.selectedGroupJson) : ({})
    readonly property var family: duplicateController ? JSON.parse(duplicateController.selectedFamilyJson) : ({})
    property string comparedPath: ""
    property real referenceZoom: 1
    property real comparedZoom: 1
    property ZoomableImage referencePreview: null
    property ZoomableImage comparedPreview: null
    readonly property var members: details.members || []
    readonly property var retryableEntries: duplicateController ? JSON.parse(duplicateController.retryableEntriesJson) : []
    readonly property var reference: memberForPath(details.reference || "")
    readonly property var compared: memberForPath(comparedPath)
    readonly property string referencePath: details.reference || ""
    readonly property bool hasBinChoices: family.key
        ? family.queuedCount > 0
        : members.some(function(member) { return member.choice === "bin" })

    onReferencePathChanged: setComparisonZoom(0, 1)
    onComparedPathChanged: setComparisonZoom(1, 1)
    onDuplicateSettingsChanged: neighborSpinBox.value = root.duplicateSettings.nearestNeighbors
    onDuplicateSettingsErrorChanged: {
        if (duplicateSettingsError) duplicateController.recordError(duplicateSettingsError)
    }

    function memberForPath(path) {
        for (var i = 0; i < members.length; ++i)
            if (members[i].path === path) return members[i]
        return null
    }
    function evidenceImageName(imageId) {
        for (var i = 0; i < members.length; ++i)
            if (members[i].imageId === imageId) return members[i].path
        return qsTr("Image %1").arg(imageId)
    }
    function resetScope() {
        var saved = root.duplicateSettings.scopePaths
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
    function knownSetIds(ids) {
        return ids.filter(function(id) {
            return imageSets.some(function(imageSet) { return imageSet.id === id })
        })
    }
    function resetSetScope() {
        setScope = knownSetIds(root.duplicateSettings.scopeSets || [])
        setScopeInitialized = imageSets.length > 0
    }
    function updateSetScope(id, checked) {
        var next = setScope.filter(function(item) { return item !== id })
        if (checked) next.push(id)
        setScope = next
    }
    function saveOptions() {
        var options = JSON.parse(appSettings.duplicateSettingsJson)
        options.exact = exactCheck.checked
        options.likely = likelyCheck.checked
        options.likelyPrecision = likelyPrecisionKeys[likelyPrecision.currentIndex]
        options.visual = visualCheck.checked
        options.visualPrecision = visualPrecisionKeys[precision.currentIndex]
        options.nearestNeighbors = neighborSpinBox.value
        options.preferredFolder = preferred.currentIndex > 0 ? folders[preferred.currentIndex - 1].path : ""
        appSettings.setDuplicateSettings(JSON.stringify(options))
        return appSettings.duplicateSettingsError === ""
    }
    function saveScopeDefault() {
        var options = JSON.parse(appSettings.duplicateSettingsJson)
        options.scopeMode = activeScopeMode
        options.scopePaths = scope
        options.scopeSets = setScope
        appSettings.setDuplicateSettings(JSON.stringify(options))
    }
    function startScan() {
        if (!saveOptions()) return
        if (activeScopeMode === "sets") {
            // "All sets" means images in any set, not the whole library.
            var ids = setScope.length > 0 ? setScope
                    : imageSets.map(function(imageSet) { return imageSet.id })
            duplicateController.startScan([], ids)
        } else {
            duplicateController.startScan(scope, [])
        }
    }
    function confirmApplyReviewed() {
        var preview = duplicateController.applyPreview()
        if (preview !== "" && preview !== "[]") {
            applyDialog.preview = preview
            applyDialog.open()
        } else if (preview === "[]") {
            duplicateController.recordError(qsTr("No reviewed files are selected for removal."))
        }
    }
    function updateFilter() {
        duplicateController.model.setFilter(["", "exact", "likely", "visual"][typeFilter.currentIndex],
                                            pendingCheck.checked)
    }
    function openFolderFilter() { scopeCombo.popup.open() }
    function openSetFilter() { setScopeCombo.popup.open() }
    function previewUrl(path) {
        return path ? "image://preview/" + encodeURIComponent(path) : ""
    }
    function setComparisonZoom(index, value) {
        if (index === 0 || (linkZoom && linkZoom.checked)) referenceZoom = value
        if (index === 1 || (linkZoom && linkZoom.checked)) comparedZoom = value
    }
    function syncComparisonPan(index, centerX, centerY) {
        if (!linkZoom || !linkZoom.checked) return
        var other = index === 0 ? comparedPreview : referencePreview
        if (other) other.setPanCenter(centerX, centerY)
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
    onFoldersChanged: {
        if (!scopeInitialized) {
            resetScope()
        } else {
            scope = scope.filter(function(path) {
                return folders.some(function(folder) { return folder.path === path })
            })
        }
    }
    Component.onCompleted: {
        resetScope()
        resetSetScope()
    }
    onImageSetsChanged: {
        if (!setScopeInitialized) resetSetScope()
        else setScope = knownSetIds(setScope)
    }
    Connections {
        target: root.duplicateController
        function onSelectedGroupChanged() {
            var row = root.duplicateController.model.rowOf(root.details.key || "")
            groups.currentIndex = row
            if (row >= 0) groups.positionViewAtIndex(row, ListView.Contain)
            if (root.details.compared) {
                root.comparedPath = root.details.compared
                return
            }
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

    function formatSize(bytes) {
        if (!(bytes > 0)) return ""
        if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(1) + " GB"
        if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + " MB"
        return Math.max(1, Math.round(bytes / 1024)) + " KB"
    }
    function memberDimensions(member) {
        var exif = (member && member.metadata) || {}
        var w = exif["EXIF:ExifImageWidth"] || exif["File:ImageWidth"] || exif["PNG:ImageWidth"] || ""
        var h = exif["EXIF:ExifImageHeight"] || exif["File:ImageHeight"] || exif["PNG:ImageHeight"] || ""
        return w && h ? w + " × " + h : ""
    }
    function folderOf(path) {
        var cut = Math.max(path.lastIndexOf("/"), path.lastIndexOf("\\"))
        return cut > 0 ? path.substring(0, cut) : ""
    }
    function matchText(type) {
        return type === "exact" ? qsTr("Identical file contents")
             : type === "likely" ? qsTr("Similar image structure")
             : qsTr("Similar visual content")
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
            y: 8
            width: pageScroll.width - 24
            height: Math.max(pageScroll.height - 20, implicitHeight)
            spacing: 6
            RowLayout {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                spacing: 6
                Flow {
                    objectName: "duplicateActions"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    spacing: 6
                    CompactComboBox {
                        id: scopeModeCombo
                        objectName: "duplicateScopeMode"
                        visible: root.imageSets.length > 0
                        enabled: !root.duplicateController.busy
                        model: [qsTr("Folders"), qsTr("Sets")]
                        currentIndex: root.activeScopeMode === "sets" ? 1 : 0
                        onActivated: function(index) { root.scopeMode = index === 1 ? "sets" : "folders" }
                    }
                    CompactComboBox {
                        id: scopeCombo
                        objectName: "duplicateFolderCombo"
                        visible: root.activeScopeMode === "folders" && root.folders.length > 1
                        enabled: !root.duplicateController.busy
                        implicitContentWidthPolicy: ComboBox.ContentItemImplicitWidth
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
                            width: Math.max(scopeCombo.width, 240)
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
                    CompactComboBox {
                        id: setScopeCombo
                        objectName: "duplicateSetCombo"
                        visible: root.activeScopeMode === "sets"
                        enabled: !root.duplicateController.busy
                        implicitContentWidthPolicy: ComboBox.ContentItemImplicitWidth
                        implicitWidth: 200
                        model: []
                        displayText: {
                            if (root.setScope.length === 0) return qsTr("All sets")
                            if (root.setScope.length === 1) {
                                for (var i = 0; i < root.imageSets.length; ++i)
                                    if (root.imageSets[i].id === root.setScope[0]) return root.imageSets[i].name
                            }
                            return qsTr("%1 sets").arg(root.setScope.length)
                        }
                        popup: Popup {
                            y: setScopeCombo.height + 2
                            width: Math.max(setScopeCombo.width, 240)
                            padding: 6
                            closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
                            Column {
                                width: parent.width
                                CheckBox {
                                    objectName: "duplicateAllSets"
                                    width: parent.width
                                    text: qsTr("All sets")
                                    checked: root.setScope.length === 0
                                    onClicked: root.setScope = []
                                }
                                Repeater {
                                    model: root.imageSets
                                    CheckBox {
                                        required property var modelData
                                        objectName: "duplicateSet-" + modelData.name
                                        width: parent.width
                                        text: modelData.name
                                        checked: root.setScope.indexOf(modelData.id) !== -1
                                        onClicked: root.updateSetScope(modelData.id, checked)
                                    }
                                }
                            }
                        }
                    }
                    Button {
                        objectName: "duplicateScanButton"
                        highlighted: true
                        Material.accent: Material.Blue
                        text: root.activeScopeMode === "sets" ? qsTr("Scan selected sets")
                                                              : qsTr("Scan selected folders")
                        enabled: !root.duplicateController.busy && root.folders.length > 0
                        onClicked: root.startScan()
                    }
                    Button {
                        objectName: "duplicateRefresh"
                        text: qsTr("Refresh")
                        enabled: !root.duplicateController.busy
                        ToolTip.visible: hovered
                        ToolTip.delay: 500
                        ToolTip.text: qsTr("Re-check the files of the last saved review")
                        onClicked: root.duplicateController.loadLatest()
                    }
                    Button {
                        objectName: "duplicateResetReview"
                        text: qsTr("Reset review")
                        enabled: !root.duplicateController.busy
                        ToolTip.visible: hovered
                        ToolTip.delay: 500
                        ToolTip.text: qsTr("Clear all decisions and start the review from scratch")
                        onClicked: resetDialog.open()
                    }
                    Button {
                        objectName: "duplicateApplyButton"
                        text: qsTr("Apply reviewed")
                        enabled: !root.duplicateController.busy
                        onClicked: root.confirmApplyReviewed()
                    }
                    Button {
                        text: qsTr("Open Recycle Bin")
                        onClicked: root.openRecycleBinRequested()
                    }
                }
            }
            Frame {
                objectName: "duplicateOptionsPanel"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                ColumnLayout {
                    anchors.fill: parent
                    spacing: 0
                    Flow {
                        id: detectionFlow
                        objectName: "duplicateDetectionOptions"
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        spacing: 6
                        RowLayout {
                            id: detectionMethods
                            width: Math.min(implicitWidth, detectionFlow.width)
                            height: Math.max(implicitHeight, neighborOptions.implicitHeight)
                            spacing: 6
                            CheckBox { id: exactCheck; text: qsTr("Exact"); checked: root.duplicateSettings.exact }
                            CheckBox {
                                id: likelyCheck
                                objectName: "duplicateLikelyCheck"
                                text: qsTr("Likely")
                                checked: root.duplicateSettings.likely
                            }
                            CompactComboBox {
                                id: likelyPrecision
                                Layout.fillWidth: true
                                Layout.minimumWidth: 0
                                objectName: "duplicateLikelyPrecision"
                                model: root.likelyPrecisionLabels
                                currentIndex: Math.max(0, root.likelyPrecisionKeys.indexOf(root.duplicateSettings.likelyPrecision))
                                enabled: likelyCheck.checked && !root.duplicateController.busy
                            }
                        }
                        RowLayout {
                            width: Math.min(implicitWidth, detectionFlow.width)
                            height: Math.max(implicitHeight, neighborOptions.implicitHeight)
                            spacing: 6
                            CheckBox { id: visualCheck; text: qsTr("Visual (local AI)"); checked: root.duplicateSettings.visual }
                            CompactComboBox {
                                id: precision
                                Layout.fillWidth: true
                                Layout.minimumWidth: 0
                                objectName: "duplicateVisualPrecision"
                                model: root.visualPrecisionLabels
                                currentIndex: Math.max(0, root.visualPrecisionKeys.indexOf(root.duplicateSettings.visualPrecision))
                                enabled: visualCheck.checked
                            }
                        }
                        RowLayout {
                            id: neighborOptions
                            width: Math.min(implicitWidth, detectionFlow.width)
                            height: Math.max(implicitHeight, detectionMethods.implicitHeight)
                            spacing: 6
                            Label {
                                objectName: "duplicateNearestNeighborsLabel"
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap
                                text: qsTr("Nearest-neighbor candidates")
                            }
                            SpinBox {
                                id: neighborSpinBox
                                objectName: "duplicateNearestNeighbors"
                                from: 1
                                to: 1000
                                value: root.duplicateSettings.nearestNeighbors
                                enabled: visualCheck.checked && !root.duplicateController.busy
                            }
                        }
                    }
                    Label {
                        Layout.fillWidth: true
                        visible: visualCheck.checked
                        wrapMode: Text.Wrap
                        text: qsTr("Distinct candidate images per query image considered before applying the similarity threshold.")
                    }
                    Flow {
                        objectName: "duplicateReviewOptions"
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        spacing: 16
                        RowLayout {
                            spacing: 6
                            Label { text: qsTr("Preferred exact keeper:") }
                            CompactComboBox {
                                id: preferred
                                model: [qsTr("None")].concat(root.folders.map(function(folder) { return folder.name }))
                                currentIndex: {
                                    var path = root.duplicateSettings.preferredFolder
                                    for (var i = 0; i < root.folders.length; ++i)
                                        if (root.folders[i].path === path) return i + 1
                                    return 0
                                }
                            }
                        }
                        Button {
                            text: qsTr("Save scope as default")
                            enabled: !root.duplicateController.busy
                            onClicked: root.saveScopeDefault()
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
            Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 1; color: Material.dividerColor }
            RowLayout {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.fillHeight: true
                Layout.minimumHeight: 380
                spacing: 12
                ColumnLayout {
                    readonly property real listWidth: Math.max(260, Math.min(380, root.width * 0.27),
                                                               typeFilter.implicitWidth, pendingCheck.implicitWidth)
                    Layout.minimumWidth: listWidth
                    Layout.preferredWidth: listWidth
                    Layout.maximumWidth: listWidth
                    Layout.fillHeight: true
                    spacing: 2
                    Flow {
                        objectName: "duplicateGroupFilters"
                        Layout.fillWidth: true
                        spacing: 6
                        CompactComboBox {
                            id: typeFilter
                            objectName: "duplicateTypeFilter"
                            model: [qsTr("All matches"), qsTr("Exact"), qsTr("Likely"), qsTr("Visual")]
                            onCurrentIndexChanged: root.updateFilter()
                        }
                        CheckBox { id: pendingCheck; text: qsTr("Pending only"); onToggled: root.updateFilter() }
                    }
                    Label {
                        objectName: "duplicateGroupCount"
                        readonly property var groupModel: root.duplicateController.model
                        Layout.fillWidth: true
                        Layout.leftMargin: 4
                        visible: groupModel.totalCount > 0
                        text: groupModel.visibleCount === groupModel.totalCount
                              ? qsTr("Exact groups: %1 · Similar groups: %2")
                                    .arg(Number(groupModel.exactCount).toLocaleString(Qt.locale(), "f", 0))
                                    .arg(Number(groupModel.familyCount).toLocaleString(Qt.locale(), "f", 0))
                              : qsTr("%1 of %2 review items")
                                    .arg(Number(groupModel.visibleCount).toLocaleString(Qt.locale(), "f", 0))
                                    .arg(Number(groupModel.totalCount).toLocaleString(Qt.locale(), "f", 0))
                        font.pixelSize: 11
                        opacity: 0.7
                    }
                    ListView {
                        id: groups
                        objectName: "duplicateGroupList"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        model: root.duplicateController.model
                        activeFocusOnTab: true
                        keyNavigationEnabled: false
                        function moveSelection(step) {
                            var row = model.rowOf(root.family.key || root.details.key || "")
                            var next = row < 0 ? 0 : row + step
                            if (next >= count) model.loadMore()
                            if (count === 0) return
                            next = Math.max(0, Math.min(next, count - 1))
                            if (next !== row)
                                root.duplicateController.selectFamily(model.groupKeyAt(next))
                        }
                        Keys.onUpPressed: moveSelection(-1)
                        Keys.onDownPressed: moveSelection(1)
                        ScrollBar.vertical: ScrollBar {}
                        onAtYEndChanged: if (atYEnd && count > 0) root.duplicateController.model.loadMore()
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
                            required property bool isFamily
                            required property int matchCount
                            required property int pendingCount
                            required property int staleCount
                            objectName: "duplicateGroup-" + groupKey
                            width: groups.width
                            height: Math.max(150, groupContent.implicitHeight + 20)
                            highlighted: root.details.key === groupKey || root.family.key === groupKey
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
                                    Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 1; color: Material.dividerColor }
                                    Label {
                                        objectName: "duplicateGroupText"
                                        Layout.fillWidth: true
                                        text: groupCard.isFamily
                                              ? qsTr("Group: %1 files").arg(groupCard.fileCount)
                                                + "\n" + (groupCard.stale ? qsTr("Changed — rescan") : root.reviewStatusText(groupCard.reviewStatus))
                                              : root.matchText(groupCard.matchType) + " · " + groupCard.fileCount + "\n"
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
                                        text: qsTr("File size") + ": " + root.formatSize(groupCard.referenceSize)
                                        font.pixelSize: 10
                                    }
                                    Item { Layout.fillHeight: true }
                                }
                            }
                            onClicked: {
                                root.duplicateController.selectFamily(groupKey)
                                groups.forceActiveFocus()
                            }
                        }
                    }
                }
                Rectangle { Layout.fillHeight: true; Layout.preferredWidth: 1; color: Material.dividerColor }
                ColumnLayout {
                    objectName: "duplicateDetailPane"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.fillHeight: true
                    spacing: 6
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 12
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 0
                            Label {
                                objectName: "duplicateDetailTitle"
                                Layout.fillWidth: true
                                text: root.reference ? root.reference.filename : ""
                                font.pixelSize: 20
                                font.bold: true
                                elide: Text.ElideMiddle
                            }
                            Label {
                                Layout.fillWidth: true
                                visible: root.members.length > 0
                                text: root.matchText(root.details.type) + " · "
                                      + qsTr("%1 files").arg(root.family.fileCount || root.members.length) + " · "
                                      + root.reviewStatusText(root.details.status || "")
                                opacity: 0.7
                                elide: Text.ElideRight
                            }
                        }
                        CheckBox {
                            id: linkZoom
                            objectName: "duplicateLinkZoom"
                            Layout.alignment: Qt.AlignTop
                            text: qsTr("Link zoom and pan")
                            checked: true
                            onToggled: if (checked) {
                                root.comparedZoom = root.referenceZoom
                                if (root.referencePreview && root.comparedPreview)
                                    root.comparedPreview.setPanCenter(root.referencePreview.panCenterX(),
                                                                      root.referencePreview.panCenterY())
                            }
                        }
                    }
                    Label {
                        objectName: "duplicatePairEvidence"
                        visible: !!root.details.evidence || root.details.type === "visual"
                        Layout.fillWidth: true
                        wrapMode: Text.WrapAnywhere
                        font.pixelSize: 11
                        text: root.details.evidence
                              ? qsTr("AI similarity: %1; distance: %2\n%3: %4 / %5: %6\nProfile: %7; revision: %8")
                                    .arg((1 - root.details.evidence.distance).toFixed(4))
                                    .arg(Number(root.details.evidence.distance).toFixed(4))
                                    .arg(root.evidenceImageName(root.details.evidence.first_image_id))
                                    .arg(root.details.evidence.first_view)
                                    .arg(root.evidenceImageName(root.details.evidence.second_image_id))
                                    .arg(root.details.evidence.second_view)
                                    .arg(root.details.evidence.profile)
                                    .arg(root.details.evidence.revision)
                              : qsTr("No saved AI score for this comparison.")
                    }
                    Label {
                        objectName: "duplicateScanEvidence"
                        visible: !!root.details.evidence && !!root.details.scanMetadata
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        font.pixelSize: 11
                        text: root.details.scanMetadata
                              ? qsTr("Scan settings: %1 neighbors; minimum similarity %2; probe fraction %3.")
                                    .arg(root.details.scanMetadata.nearest_neighbors)
                                    .arg(root.details.scanMetadata.minimum_similarity)
                                    .arg(root.details.scanMetadata.nprobe)
                              : ""
                    }
                    Label {
                        visible: root.details.stale || false
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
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
                    Label {
                        objectName: "duplicateFamilySummary"
                        visible: !!root.family.key
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        text: qsTr("Group: %1 files").arg(root.family.fileCount || 0)
                    }
                    Label {
                        objectName: "duplicateFamilyWarning"
                        visible: !!root.family.key
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        font.pixelSize: 11
                        opacity: 0.7
                        text: qsTr("The reference is kept. For each other image, choose Keep or Move to bin. Nothing moves until Apply reviewed.")
                    }
                    RowLayout {
                        visible: !!root.family.key
                        Layout.fillWidth: true
                        Label { text: qsTr("Files:"); font.bold: true }
                        ListView {
                            objectName: "duplicateFamilyFiles"
                            Layout.fillWidth: true
                            Layout.preferredHeight: 94
                            orientation: ListView.Horizontal
                            spacing: 4
                            clip: true
                            model: root.family.files || []
                            ScrollBar.horizontal: ScrollBar {}
                            delegate: ItemDelegate {
                                id: familyFile
                                required property var modelData
                                required property int index
                                objectName: "duplicateFamilyFile-" + index
                                width: 100
                                height: 88
                                highlighted: root.comparedPath === modelData.path
                                enabled: modelData.path !== root.details.reference
                                onClicked: root.duplicateController.selectComparedFile(modelData.path)
                                ToolTip.text: modelData.path
                                ToolTip.visible: hovered
                                contentItem: ColumnLayout {
                                    Image {
                                        Layout.fillWidth: true
                                        Layout.fillHeight: true
                                        source: root.previewUrl(familyFile.modelData.path)
                                        sourceSize.width: 96
                                        sourceSize.height: 64
                                        fillMode: Image.PreserveAspectFit
                                        asynchronous: true
                                    }
                                    Label {
                                        Layout.fillWidth: true
                                        text: familyFile.modelData.filename
                                        font.pixelSize: 10
                                        elide: Text.ElideMiddle
                                    }
                                    Label {
                                        Layout.fillWidth: true
                                        text: root.details.reference === familyFile.modelData.path
                                              ? qsTr("Reference · kept")
                                              : root.choiceText(familyFile.modelData.choice)
                                        font.pixelSize: 10
                                        elide: Text.ElideRight
                                    }
                                }
                            }
                        }
                        Button {
                            objectName: "duplicateMoreFamilyFiles"
                            visible: root.family.filesMore || false
                            text: qsTr("More files")
                            onClicked: root.duplicateController.loadMoreFamilyFiles()
                        }
                    }
                    ListView {
                        objectName: "duplicateMemberStrip"
                        visible: root.members.length > 2
                        Layout.fillWidth: true
                        Layout.preferredHeight: 86
                        orientation: ListView.Horizontal
                        spacing: 6
                        clip: true
                        model: root.members
                        ScrollBar.horizontal: ScrollBar {}
                        delegate: ItemDelegate {
                            id: memberChip
                            required property var modelData
                            readonly property bool current: root.comparedPath === modelData.path
                            width: 84
                            height: 80
                            padding: 4
                            enabled: modelData.path !== root.details.reference
                            onClicked: root.duplicateController.selectComparedFile(modelData.path)
                            ToolTip.text: modelData.path
                            ToolTip.visible: hovered
                            ToolTip.delay: 600
                            background: Rectangle {
                                radius: 6
                                color: memberChip.current
                                       ? Qt.rgba(Material.accentColor.r, Material.accentColor.g, Material.accentColor.b, 0.12)
                                       : "transparent"
                                border.color: memberChip.current ? Material.accentColor : Material.dividerColor
                                border.width: memberChip.current ? 2 : 1
                            }
                            contentItem: ColumnLayout {
                                spacing: 2
                                Image {
                                    Layout.fillWidth: true
                                    Layout.fillHeight: true
                                    source: root.previewUrl(memberChip.modelData.path)
                                    sourceSize.width: 128
                                    sourceSize.height: 128
                                    fillMode: Image.PreserveAspectFit
                                    asynchronous: true
                                    opacity: memberChip.enabled ? 1 : 0.5
                                }
                                Label {
                                    Layout.fillWidth: true
                                    text: memberChip.modelData.filename
                                    font.pixelSize: 10
                                    horizontalAlignment: Text.AlignHCenter
                                    elide: Text.ElideMiddle
                                }
                            }
                        }
                    }
                    GridLayout {
                        objectName: "duplicateComparison"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        columns: 2
                        columnSpacing: 12
                        rowSpacing: 6
                        // Separate repeaters keep one preview alive while the other side changes.
                        Repeater {
                            model: [{ member: root.reference, side: 0 }]
                            delegate: previewPane
                        }
                        Repeater {
                            model: [{ member: root.compared, side: 1 }]
                            delegate: previewPane
                        }
                        Repeater {
                            model: [{ member: root.reference, side: 0 }]
                            delegate: comparisonPane
                        }
                        Repeater {
                            model: [{ member: root.compared, side: 1 }]
                            delegate: comparisonPane
                        }
                    }
                    RowLayout {
                        visible: root.hasBinChoices && !root.details.stale
                        Layout.fillWidth: true
                        Label {
                            objectName: "duplicateStagingHint"
                            Layout.fillWidth: true
                            wrapMode: Text.Wrap
                            text: root.details.status === "reviewed"
                                  ? qsTr("Marked for the Recycle Bin. No files have moved yet.")
                                  : qsTr("Marked for the Recycle Bin. Finish reviewing this group before applying.")
                        }
                        Button {
                            objectName: "duplicateApplyStaged"
                            visible: root.details.status === "reviewed"
                            enabled: !root.duplicateController.busy
                            text: qsTr("Apply reviewed")
                            ToolTip.visible: hovered
                            ToolTip.delay: 500
                            ToolTip.text: qsTr("Review all files marked for the Recycle Bin in completed groups.")
                            onClicked: root.confirmApplyReviewed()
                        }
                    }
                }
            }
            Rectangle {
                visible: duplicateStatusRow.visible
                Layout.fillWidth: true
                Layout.preferredHeight: 1
                color: Material.dividerColor
            }
            RowLayout {
                id: duplicateStatusRow
                visible: root.duplicateController.report !== ""
                    || root.duplicateController.errorReportUrl !== ""
                    || root.duplicateController.errorReportError !== ""
                Layout.fillWidth: true
                spacing: 12
                Label {
                    objectName: "duplicateStatus"
                    Layout.fillWidth: true
                    visible: text !== ""
                    text: root.duplicateController.report
                    opacity: 0.75
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                }
                Label {
                    objectName: "duplicateErrorReportLink"
                    visible: root.duplicateController.errorReportUrl !== ""
                    text: "<a href='report'>" + qsTr("Open error report") + "</a>"
                    textFormat: Text.RichText
                    linkColor: Material.accentColor
                    onLinkActivated: root.duplicateController.openErrorReport()
                }
                Label {
                    objectName: "duplicateErrorReportError"
                    visible: text !== ""
                    Layout.fillWidth: true
                    text: root.duplicateController.errorReportError
                    color: Material.color(Material.Red)
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                }
            }
        }
    }
    Component {
        id: previewPane
        ZoomableImage {
            id: preview
            required property var modelData
            readonly property var member: modelData.member
            readonly property int side: modelData.side
            objectName: "duplicatePreview-" + side
            Layout.fillWidth: true
            Layout.preferredWidth: 1
            Layout.fillHeight: true
            Layout.minimumHeight: 160
            source: root.previewUrl(member ? member.path : "")
            zoom: side === 0 ? root.referenceZoom : root.comparedZoom
            onZoomRequested: (value) => root.setComparisonZoom(preview.side, value)
            onPanMoved: (centerX, centerY) => root.syncComparisonPan(preview.side, centerX, centerY)
            Component.onCompleted: {
                if (side === 0) root.referencePreview = this
                else root.comparedPreview = this
            }
            Component.onDestruction: {
                if (root.referencePreview === this) root.referencePreview = null
                if (root.comparedPreview === this) root.comparedPreview = null
            }
        }
    }
    Component {
        id: comparisonPane
        ColumnLayout {
            id: pane
            required property var modelData
            readonly property var member: modelData.member
            readonly property int side: modelData.side
            readonly property bool canDecide: !!member && !root.details.stale
                                             && !(root.family.staleCount > 0)
                                             && !root.duplicateController.busy
            Layout.fillWidth: true
            Layout.preferredWidth: 1
            Layout.alignment: Qt.AlignBottom
            spacing: 2
            RowLayout {
                Layout.fillWidth: true
                spacing: 6
                Label {
                    Layout.fillWidth: true
                    text: pane.member ? pane.member.filename : ""
                    font.pixelSize: 16
                    font.bold: true
                    elide: Text.ElideMiddle
                }
            }
            Label {
                Layout.fillWidth: true
                text: pane.member ? root.folderOf(pane.member.path) : ""
                opacity: 0.7
                elide: Text.ElideMiddle
                ToolTip.text: pane.member ? pane.member.path : ""
                ToolTip.visible: folderHover.hovered && truncated
                HoverHandler { id: folderHover }
            }
            Label {
                Layout.fillWidth: true
                text: pane.member
                      ? [root.memberDimensions(pane.member), root.formatSize(pane.member.size),
                         pane.member.sidecar ? qsTr("Sidecar") + ": " + qsTr("yes") : ""]
                        .filter(function(part) { return part !== "" }).join(" · ")
                      : ""
                opacity: 0.7
                elide: Text.ElideRight
            }
            Label {
                Layout.fillWidth: true
                visible: !!pane.member && (pane.member.sets || []).length > 0
                text: pane.member ? qsTr("Sets") + ": " + (pane.member.sets || []).join(", ") : ""
                opacity: 0.7
                elide: Text.ElideRight
            }
            Flow {
                id: paneActions
                objectName: "duplicateComparisonActions-" + pane.side
                Layout.fillWidth: true
                Layout.topMargin: 4
                spacing: 6
                WrappingButton {
                    id: keepButton
                    objectName: "duplicateKeep-" + pane.side
                    visible: pane.side !== 0
                    maxContentWidth: paneActions.width - leftPadding - rightPadding
                    text: qsTr("Keep")
                    highlighted: !!pane.member && pane.member.choice === "keep"
                    enabled: pane.canDecide && pane.side !== 0
                    onClicked: root.duplicateController.setChoice(pane.member.path, "keep")
                }
                WrappingButton {
                    objectName: "duplicateBin-" + pane.side
                    visible: pane.side !== 0
                    maxContentWidth: Math.max(keepButton.width, paneActions.width - keepButton.width - paneActions.spacing)
                                     - leftPadding - rightPadding
                    text: qsTr("Move to bin")
                    highlighted: !!pane.member && pane.member.choice === "bin"
                    enabled: pane.canDecide
                    ToolTip.visible: hovered
                    ToolTip.delay: 500
                    ToolTip.text: qsTr("Mark this file for the Recycle Bin. Files only move after you confirm Apply reviewed.")
                    onClicked: root.duplicateController.setChoice(pane.member.path, "bin")
                }
                Item {
                    // Matches the button height so the pill is vertically centred in the row.
                    visible: pane.side === 0 && !!pane.member
                    implicitWidth: referencePill.implicitWidth
                    implicitHeight: keepButton.height
                    Label {
                        id: referencePill
                        objectName: "duplicateReferencePill"
                        anchors.verticalCenter: parent.verticalCenter
                        text: qsTr("Reference · kept")
                        font.pixelSize: 12
                        color: Material.accentColor
                        leftPadding: 10
                        rightPadding: 10
                        topPadding: 4
                        bottomPadding: 4
                        background: Rectangle {
                            radius: height / 2
                            color: "transparent"
                            border.color: Material.accentColor
                        }
                    }
                }
                Button {
                    objectName: "duplicateSkip"
                    visible: pane.side === 0
                    text: qsTr("Skip")
                    enabled: pane.canDecide
                    onClicked: root.duplicateController.skip()
                }
                Button {
                    objectName: "duplicateKeepAll"
                    visible: pane.side === 0 && (root.family.fileCount || root.members.length) > 2
                    text: qsTr("Keep all")
                    enabled: pane.canDecide
                    onClicked: root.duplicateController.keepAll()
                }
                Button {
                    objectName: pane.side === 1 ? "duplicatePinReference" : ""
                    visible: pane.side !== 0
                    flat: true
                    text: qsTr("Use as reference")
                    enabled: pane.canDecide
                    onClicked: root.duplicateController.pinReference(pane.member.path)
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
        id: resetDialog
        objectName: "duplicateResetDialog"
        title: qsTr("Reset review?")
        modal: true
        anchors.centerIn: parent
        standardButtons: Dialog.Ok | Dialog.Cancel
        onOpened: standardButton(Dialog.Ok).text = qsTr("Reset review")
        Label {
            width: Math.min(root.width - 80, 440)
            wrapMode: Text.Wrap
            text: qsTr("All Keep, Move to bin, Keep all and Skip decisions and pinned references in this review are cleared, and every group becomes pending again. No files are moved or deleted.")
        }
        onAccepted: root.duplicateController.resetReview()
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
