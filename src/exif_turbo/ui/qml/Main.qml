import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import QtQuick.Dialogs
import QtWebEngine

ApplicationWindow {
    id: root
    width: 1200
    height: 800
    minimumWidth: 900
    minimumHeight: 600
    title: "exif-turbo"

    Material.theme: {
        if (settingsModel?.theme === "dark")  return Material.Dark
        if (settingsModel?.theme === "light") return Material.Light
        return Material.System
    }
    Material.accent: Material.Blue
    Material.primary: Material.Blue

    // Resolved accent colour — safe to use from bare Rectangle children.
    readonly property color _accentColor: Material.accentColor
    readonly property string monoFont: "Courier New"
    readonly property int searchTab: 0
    readonly property int browseTab: 1
    readonly property int setsTab: 2
    readonly property int duplicatesTab: 3
    readonly property int recycleBinTab: 4
    readonly property int indexedFoldersTab: 5
    readonly property int derivativeExportTab: 6
    readonly property int settingsTab: 7
    property bool _demoMode: false
    property bool _duplicatesInitialized: false
    readonly property var _featureController: controller
    readonly property var _featureSettings: settingsModel
    // Colours for the third-party licenses WebEngineView HTML template.
    // Use rgb() to avoid Qt's #AARRGGBB string format being misread by CSS as #RRGGBBAA.
    readonly property string _licenseLinkColor: settingsModel?.theme === "dark" ? "#64B5F6" : "#1565C0"
    function _toRgb(c) {
        return "rgb(" + Math.round(c.r * 255) + "," + Math.round(c.g * 255) + "," + Math.round(c.b * 255) + ")"
    }
    function _nativePathToFileUrl(nativePath) {
        return "file:///" + nativePath.replace(/\\/g, '/')
    }
    // Guarded: settingsModel becomes null while the app shuts down.
    readonly property var duplicateSettings: root._featureSettings
        ? JSON.parse(root._featureSettings.duplicateSettingsJson)
        : ({ scopeMode: "folders", scopePaths: [], scopeSets: [], exact: true, likely: true, likelyPrecision: "balanced", visual: false, visualPrecision: "close", preferredFolder: "", nearestNeighbors: 5 })
    readonly property string duplicateSettingsError: root._featureSettings ? root._featureSettings.duplicateSettingsError : ""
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
    function _setDuplicateSetting(name, value) {
        var options = JSON.parse(root._featureSettings.duplicateSettingsJson)
        options[name] = value
        root._featureSettings.setDuplicateSettings(JSON.stringify(options))
    }
    function _suggestedPreviewUrl() {
        var p = controller ? controller.pendingPreviewPath : ""
        if (!p) return ""
        var fwd = p.replace(/\\/g, '/')
        var stem = fwd.replace(/.*\//, '').replace(/\.[^.]*$/, '')
        var dir  = fwd.replace(/\/[^/]*$/, '/')
        return "file:///" + dir + stem + "_preview.jpg"
    }
    function _suggestedOriginalUrl() {
        var p = controller ? controller.pendingPreviewPath : ""
        return p ? _nativePathToFileUrl(p) : ""
    }
    function _refreshSearchSetOptions() {
        searchSetOptionsModel.clear()
        searchSetOptionsModel.append({ id: -2, name: qsTr("Ignore") })
        searchSetOptionsModel.append({ id: -1, name: qsTr("All sets") })
        if (controller) {
            try {
                var storedSets = JSON.parse(controller.imageSetsJson)
                for (var i = 0; i < storedSets.length; i++)
                    searchSetOptionsModel.append({
                        id: storedSets[i].id,
                        name: storedSets[i].name
                    })
            } catch (error) {
            }
        }
    }
    // Automation helper: used by the screenshot script to open the folder filter popup
    function openFolderFilterPopup() { folderMultiCombo.popup.open() }
    // Automation helper: used by the screenshot script to close the folder filter popup
    function closeFolderFilterPopup() { folderMultiCombo.popup.close() }
    // Automation helper: used by the tagging acceptance script.
    function openTaggingSettingsForAutomation() {
        taggingDrawer.close()
        copyTaggingDrawer.close()
        mainTabBar.currentIndex = root.settingsTab
        Qt.callLater(function() {
            settingsScroll.contentItem.contentY = Math.max(0, taggingSettingsSection.y - 120)
        })
    }
    readonly property string _licenseBgColor: _toRgb(Material.background)
    readonly property string _licenseTextColor: _toRgb(Material.foreground)
    readonly property string _licenseBorderColor: _toRgb(Qt.darker(Material.background, 1.4))
    readonly property string _licenseHeaderBg: _toRgb(Qt.darker(Material.background, 1.1))

    Component.onCompleted: {
        _refreshSearchSetOptions()
        showMaximized()
    }

    ListModel {
        id: searchSetOptionsModel
    }

    Timer {
        interval: 500
        repeat: true
        running: !root._isLocked && mainTabBar.currentIndex === root.duplicatesTab && !root._duplicatesInitialized
        onTriggered: {
            const app = root._featureController
            if (app && !app.isBusy && !app.isIndexing && !app.isBuildingThumbs
                    && !app.isBuildingPreviews && !app.isAiScanning
                    && !app.recycleBin.busy && !app.duplicates.busy) {
                root._duplicatesInitialized = true
                app.duplicates.loadLatest()
            }
        }
    }

    onClosing: (close) => { if (controller) controller.onAppClosing() }

    // Reopening the database (unlock, password change, reset) clears the
    // review, so load it again on the next visit to the Duplicates tab.
    Connections {
        target: root._featureController?.duplicates ?? null
        function onAttached() { root._duplicatesInitialized = false }
    }

    // ── Keyboard shortcuts ────────────────────────────────────────────────
    function navigateResultList(view, event, browse) {
        var step
        switch (event.key) {
        case Qt.Key_Down: step = 1; break
        case Qt.Key_Up: step = -1; break
        case Qt.Key_PageDown: step = Math.max(1, Math.floor(view.height / 210)); break
        case Qt.Key_PageUp: step = -Math.max(1, Math.floor(view.height / 210)); break
        default: return
        }
        event.accepted = true
        if (!controller || view.count === 0)
            return
        var next = Math.max(0, Math.min(view.currentIndex + step, view.count - 1))
        if (next === view.currentIndex)
            return
        root._previewNavigating = true
        controller.selectResult(next)
        view.positionViewAtIndex(next, ListView.Contain)
        if (browse && step > 0)
            root._scheduleBrowseDirectionalPrefetch(1)
    }

    Shortcut {
        sequences: [ StandardKey.Find ]
        onActivated: {
            if (mainTabBar.currentIndex === root.browseTab) {
                browseFindBarVisible = !browseFindBarVisible
                if (browseFindBarVisible) { browseFindField.forceActiveFocus(); browseFindField.selectAll() }
            } else {
                findBarVisible = !findBarVisible
                if (findBarVisible) { findField.forceActiveFocus(); findField.selectAll() }
            }
        }
    }
    Shortcut { sequences: [ StandardKey.FindNext ];     onActivated: controller.findNext(mainTabBar.currentIndex === root.browseTab ? browseFindField.text : findField.text) }
    Shortcut { sequences: [ StandardKey.FindPrevious ]; onActivated: controller.findPrev(mainTabBar.currentIndex === root.browseTab ? browseFindField.text : findField.text) }
    Shortcut {
        sequences: [ StandardKey.MoveToNextPage ]
        enabled: mainTabBar.currentIndex === root.searchTab && controller && controller.currentResultRow < resultsList.count - 1
        onActivated: {
            var step = Math.max(1, Math.floor(resultsList.height / 210))
            var next = Math.min(controller.currentResultRow + step, resultsList.count - 1)
            controller.selectResult(next)
            resultsList.positionViewAtIndex(next, ListView.Contain)
        }
    }
    Shortcut {
        sequences: [ StandardKey.MoveToPreviousPage ]
        enabled: mainTabBar.currentIndex === root.searchTab && controller && controller.currentResultRow > 0
        onActivated: {
            var step = Math.max(1, Math.floor(resultsList.height / 210))
            var prev = Math.max(controller.currentResultRow - step, 0)
            controller.selectResult(prev)
            resultsList.positionViewAtIndex(prev, ListView.Contain)
        }
    }
    Shortcut {
        sequences: [ StandardKey.MoveToNextLine ]
        enabled: mainTabBar.currentIndex === root.searchTab && controller && controller.currentResultRow < resultsList.count - 1
        onActivated: {
            var next = controller.currentResultRow + 1
            root._previewNavigating = true
            controller.selectResult(next)
            resultsList.positionViewAtIndex(next, ListView.Contain)
        }
    }
    Shortcut {
        sequences: [ StandardKey.MoveToPreviousLine ]
        enabled: mainTabBar.currentIndex === root.searchTab && controller && controller.currentResultRow > 0
        onActivated: {
            var prev = controller.currentResultRow - 1
            root._previewNavigating = true
            controller.selectResult(prev)
            resultsList.positionViewAtIndex(prev, ListView.Contain)
        }
    }

    // ── Browse-tab navigation (mirror of the Search-tab shortcuts) ────────
    Shortcut {
        sequences: [ StandardKey.MoveToNextPage ]
        enabled: mainTabBar.currentIndex === root.browseTab && controller && controller.currentResultRow < browseImageList.count - 1
        onActivated: {
            var step = Math.max(1, Math.floor(browseImageList.height / 210))
            var next = Math.min(controller.currentResultRow + step, browseImageList.count - 1)
            controller.selectResult(next)
            browseImageList.positionViewAtIndex(next, ListView.Contain)
            root._scheduleBrowseDirectionalPrefetch(1)
        }
    }
    Shortcut {
        sequences: [ StandardKey.MoveToPreviousPage ]
        enabled: mainTabBar.currentIndex === root.browseTab && controller && controller.currentResultRow > 0
        onActivated: {
            var step = Math.max(1, Math.floor(browseImageList.height / 210))
            var prev = Math.max(controller.currentResultRow - step, 0)
            controller.selectResult(prev)
            browseImageList.positionViewAtIndex(prev, ListView.Contain)
        }
    }
    Shortcut {
        sequences: [ StandardKey.MoveToNextLine ]
        enabled: mainTabBar.currentIndex === root.browseTab && controller && controller.currentResultRow < browseImageList.count - 1
        onActivated: {
            var next = controller.currentResultRow + 1
            root._previewNavigating = true
            controller.selectResult(next)
            browseImageList.positionViewAtIndex(next, ListView.Contain)
            root._scheduleBrowseDirectionalPrefetch(1)
        }
    }
    Shortcut {
        sequences: [ StandardKey.MoveToPreviousLine ]
        enabled: mainTabBar.currentIndex === root.browseTab && controller && controller.currentResultRow > 0
        onActivated: {
            var prev = controller.currentResultRow - 1
            root._previewNavigating = true
            controller.selectResult(prev)
            browseImageList.positionViewAtIndex(prev, ListView.Contain)
        }
    }

    // ── Space: toggle mark on focused row (Search + Browse) ──────────────
    Shortcut {
        sequence: "Space"
        enabled: controller && (mainTabBar.currentIndex === root.searchTab || mainTabBar.currentIndex === root.browseTab)
                 && !searchToolbar.imageControlsFocused && !findSimilarButton.activeFocus && !browseFindSimilarButton.activeFocus
        onActivated: controller.toggleChecked(controller.currentResultRow)
    }
    Shortcut {
        sequence: "Ctrl+T"
        enabled: !_isLocked && (root._searchOrBrowseActive || mainTabBar.currentIndex === root.setsTab)
        onActivated: taggingDrawer.opened ? taggingDrawer.close() : taggingDrawer.openTaggingPanel()
    }

    property bool findBarVisible: false
    property bool browseFindBarVisible: false
    property bool _previewNavigating: false
    property bool _aiSearchMode: false
    readonly property bool _hybridSearchMode: controller ? controller.isHybridSearchMode : false
    property string _aiSearchPrecision: "normal"
    property var _searchModeDrafts: ({})
    property bool _keepSearchModeDrafts: false
    readonly property bool _aiEnabled: controller ? controller.aiEnabled : true
    readonly property bool _searchOrBrowseActive:
        mainTabBar.currentIndex === root.searchTab || mainTabBar.currentIndex === root.browseTab

    function _searchModeKey(): string {
        return _aiSearchMode ? "ai" : _hybridSearchMode ? "hybrid" : "exif"
    }

    function _saveSearchModeDraft(): void {
        _searchModeDrafts[_searchModeKey()] = searchToolbar.queryText
    }

    function _restoreSearchModeDraft(): void {
        if (_keepSearchModeDrafts)
            searchToolbar.queryText = _searchModeDrafts[_searchModeKey()] ?? ""
    }

    function _findSimilar(imageId: int): void {
        const wasAi = root._aiSearchMode
        root._saveSearchModeDraft()
        if (!root._featureController.searchByPreview(root._aiSearchPrecision, imageId))
            return
        root._aiSearchMode = true
        if (!wasAi) {
            root._keepSearchModeDrafts = true
            root._restoreSearchModeDraft()
        }
    }
    readonly property bool _actionsActive: _searchOrBrowseActive
        || (mainTabBar.currentIndex === root.setsTab && setsPage.selectedSet !== null
            && !controller.imageSetOperationRunning)


    // ── Null-safe proxies ─────────────────────────────────────────────────
    readonly property bool   _isLocked:            controller ? controller.isLocked           : true
    // After unlock, reclaim window focus so macOS doesn't leave the menu bar focused.
    Connections {
        target: controller
        function onIsLockedChanged() {
            if (!controller.isLocked) {
                root._refreshSearchSetOptions()
                root.requestActivate()
                searchToolbar.focusQuery()
            }
        }
        function onClipboardCopyDone(message) {
            clipboardToast.show(message)
        }
        function onFolderTreeChanged() {
            root._scrollBrowseTreeToFolder()
        }
        function onFolderFilterChanged() {
            root._scrollBrowseTreeToFolder()
        }
        function onImageSetsChanged() {
            root._refreshSearchSetOptions()
        }
        // Called after every search finishes (Browse folder load or Search tab restore).
        // Called after every search finishes (Browse folder load or Search tab restore).
        function onLoadedResultsChanged() {
            // A prefetch page (if any) has landed; allow the next one.
            root._browsePrefetchInFlight = false
            // Browse tab: jump to the pending target image once folder results are loaded.
            if (mainTabBar.currentIndex === root.browseTab && root._pendingBrowseTargetId !== -1) {
                root._applyPendingBrowseJump()
                root._scrollBrowseTreeToFolder()
                return
            }
            // Search tab: while restore is pending, try again when rows change.
            if (mainTabBar.currentIndex === root.searchTab && root._restoreSearchPosition) {
                root._tryRestoreSearchPosition()
            }
        }
        function onSearchRestoreReady() {
            // Search tab: restore row visibility after returning from Browse tab.
            if (!root._restoreSearchPosition || mainTabBar.currentIndex !== root.searchTab) return
            root._searchRestoreAttempts = 0
            root._tryRestoreSearchPosition()
        }
    }

    Connections {
        target: settingsModel
        function onLanguageChanged() {
            root._refreshSearchSetOptions()
        }
    }

    // ── Preview context menu (right-click on either preview pane) ─────────
    Menu {
        id: previewContextMenu
        width: Math.max(
            _copyImageMenuItem.leftPadding + _copyImageMenuItem.contentItem.implicitWidth + _copyImageMenuItem.rightPadding,
            _savePreviewMenuItem.leftPadding + _savePreviewMenuItem.contentItem.implicitWidth + _savePreviewMenuItem.rightPadding,
            _saveOriginalMenuItem.leftPadding + _saveOriginalMenuItem.contentItem.implicitWidth + _saveOriginalMenuItem.rightPadding,
            _recreateThumbMenuItem.leftPadding + _recreateThumbMenuItem.contentItem.implicitWidth + _recreateThumbMenuItem.rightPadding,
            _recreatePreviewMenuItem.leftPadding + _recreatePreviewMenuItem.contentItem.implicitWidth + _recreatePreviewMenuItem.rightPadding
        )
        MenuItem {
            id: _copyImageMenuItem
            text: qsTr("Copy Image to Clipboard")
            enabled: _selectedImageSource !== ""
            onTriggered: {
                if (controller) {
                    controller.clearStatus()
                    controller.copyPreviewToClipboard()
                }
            }
        }
        MenuItem {
            id: _savePreviewMenuItem
            text: qsTr("Save Preview As\u2026")
            enabled: _selectedImageSource !== ""
            onTriggered: {
                if (controller) controller.clearStatus()
                savePreviewDialog.currentFile = _suggestedPreviewUrl()
                savePreviewDialog.open()
            }
        }
        MenuItem {
            id: _saveOriginalMenuItem
            text: qsTr("Save Original As\u2026")
            enabled: _selectedImageSource !== ""
            onTriggered: {
                if (controller) controller.clearStatus()
                saveOriginalDialog.currentFile = _suggestedOriginalUrl()
                saveOriginalDialog.open()
            }
        }
        MenuSeparator {}
        MenuItem {
            id: _recreateThumbMenuItem
            text: qsTr("Recreate Thumbnail")
            enabled: _selectedImageSource !== ""
            onTriggered: {
                if (controller) {
                    controller.clearStatus()
                    controller.recreateThumbnail()
                }
            }
        }
        MenuItem {
            id: _recreatePreviewMenuItem
            text: qsTr("Recreate Preview")
            enabled: _selectedImageSource !== ""
            onTriggered: {
                if (controller) {
                    controller.clearStatus()
                    controller.recreatePreview()
                }
            }
        }
    }

    // ── Clipboard copy toast ──────────────────────────────────────────────
    Rectangle {
        id: clipboardToast
        anchors { bottom: parent.bottom; horizontalCenter: parent.horizontalCenter; bottomMargin: 32 }
        width: clipboardToastLabel.implicitWidth + 32
        height: 36
        radius: 18
        color: Qt.rgba(0.1, 0.1, 0.1, 0.88)
        z: 9999
        opacity: 0.0
        visible: opacity > 0.0

        function show(message) {
            clipboardToastLabel.text = message
            opacity = 1.0
            clipboardToastTimer.restart()
        }

        Behavior on opacity { NumberAnimation { duration: 180 } }

        Timer {
            id: clipboardToastTimer
            interval: 2000
            onTriggered: clipboardToast.opacity = 0.0
        }

        Label {
            id: clipboardToastLabel
            anchors.centerIn: parent
            font.pixelSize: 13
            color: "#ffffff"
        }
    }

    readonly property bool   _isNewDatabase:       controller ? controller.isNewDatabase      : false
    readonly property bool   _isIndexing:          controller ? controller.isIndexing         : false
    readonly property bool   _isBuildingThumbs:    controller ? controller.isBuildingThumbs   : false
    readonly property bool   _isBuildingPreviews:  controller ? controller.isBuildingPreviews : false
    readonly property int    _previewCurrent:      controller ? controller.previewCurrent     : 0
    readonly property int    _previewTotal:        controller ? controller.previewTotal       : 0
    readonly property string _previewCurrentFile:  controller ? controller.previewCurrentFile : ""
    readonly property string _unlockError:         controller ? controller.unlockError        : ""
    readonly property string _statusText:          controller ? controller.statusText         : ""
    readonly property string _statusFolderName:    controller ? controller.statusFolderName   : ""
    readonly property int    _indexCurrent:        controller ? controller.indexCurrent       : 0
    readonly property int    _indexTotal:          controller ? controller.indexTotal         : 0
    readonly property string _indexCurrentFile:    controller ? controller.indexCurrentFile   : ""
    readonly property int    _thumbCurrent:        controller ? controller.thumbCurrent       : 0
    readonly property int    _thumbTotal:          controller ? controller.thumbTotal         : 0
    readonly property string _thumbCurrentFile:    controller ? controller.thumbCurrentFile   : ""
    readonly property string _selectedImageSource: controller ? controller.selectedImageSource : ""
    readonly property string _selectedThumbSource: controller ? controller.selectedThumbSource : ""
    readonly property int    _indexQueuePosition:  controller ? controller.indexQueuePosition  : 0
    readonly property int    _indexQueueTotal:     controller ? controller.indexQueueTotal     : 0
    readonly property string _detailsHtml:         controller ? controller.detailsHtml        : ""
    readonly property string _geoLocationUrl:       controller ? controller.geoLocationUrl     : ""
    readonly property string _geoGoogleMapsUrl:     controller ? controller.geoGoogleMapsUrl   : ""
    readonly property string _geoWikipediaUrl:      controller ? controller.geoWikipediaUrl    : ""
    readonly property bool   _checkedOnlyFilter:   controller ? controller.checkedOnlyFilter  : false
    readonly property string _sortBy:                  controller ? controller.sortBy              : ""
    readonly property string _extFilter:               controller ? controller.extFilter           : ""
    readonly property string _availableFormats:        controller ? controller.availableFormats    : "[]"
    readonly property string _folderTreeJson:          controller ? controller.folderTree          : "[]"
    readonly property string _folderFilter:            controller ? controller.folderFilter        : ""
    readonly property string _searchFolderFilters:     controller ? controller.searchFolderFilters : "[]"
    readonly property string _searchFolderListJson:    controller ? controller.searchFolderListJson : "[]"
    readonly property int    _indexedFolderCount:      controller ? controller.indexedFolderCount  : 0
    readonly property int    _totalResults:       controller ? controller.totalResults        : 0
    readonly property bool   _derivativeAvailable: controller ? controller.freeTaggingAvailable : false
    readonly property bool   _isExportingDerivatives: controller ? controller.isExportingDerivatives : false
    readonly property int    _derivativeCurrent: controller ? controller.derivativeCurrent : 0
    readonly property int    _derivativeTotal: controller ? controller.derivativeTotal : 0
    readonly property string _derivativeSummary: controller ? controller.derivativeResultSummary : ""
    readonly property string _searchError:        controller ? controller.searchError         : ""
    readonly property string _appVersion:         controller ? controller.appVersion          : ""
    readonly property bool   _isBusy:             controller ? controller.isBusy             : false
    readonly property bool   _isRefreshingTags:   controller ? controller.isRefreshingTags   : false
    readonly property bool   _busyBlocksUi:       _isBusy && !_isRefreshingTags
    readonly property bool   _isAiScanning:       controller ? controller.isAiScanning       : false
    readonly property bool   _folderOperationActive: _isIndexing || _isBuildingThumbs
                                                   || _isRefreshingTags || _isBuildingPreviews
                                                   || _isAiScanning
    readonly property bool   _isSearching:        controller ? controller.isSearching        : false
    readonly property bool   _aiFeatureAvailable: settingsModel ? settingsModel.aiFeatureAvailable : false
    readonly property string _busyLabel:          controller ? controller.busyLabel          : ""
    readonly property string _busyDetail:         controller ? controller.busyDetail         : ""
    readonly property int    _bulkProgress:       controller ? controller.bulkProgress       : 0
    readonly property int    _bulkProgressTotal:  controller ? controller.bulkProgressTotal  : 0
    readonly property bool   _isUnlocking:        controller ? controller.isUnlocking        : false

    readonly property double _dateFrom:   controller ? controller.dateFrom   : -1
    readonly property double _dateTo:     controller ? controller.dateTo     : -1
    readonly property string _yearCounts: controller ? controller.yearCounts : "[]"
    readonly property bool _isLoadingYearCounts: controller ? controller.isLoadingYearCounts : false
    readonly property var    _years: {
        try { return JSON.parse(_yearCounts) } catch(e) { return [] }
    }

    // Settings model null-safe proxies
    readonly property int    _workerCount:         settingsModel ? settingsModel.workerCount   : 4
    readonly property int    _minWorkers:          settingsModel ? settingsModel.minWorkers    : 1
    readonly property int    _maxWorkers:          settingsModel ? settingsModel.maxWorkers    : 16
    readonly property int    _defaultWorkers:      settingsModel ? settingsModel.defaultWorkers : 1
    readonly property int    _cpuCount:             settingsModel ? settingsModel.cpuCount        : 1

    // ── Browse / Search cross-tab navigation state ─────────────────────────
    // contentY of resultsList captured when entering Browse; -1 = nothing saved
    property real   _savedSearchScrollY:    -1.0
    // DB image id to locate and scroll to once Browse results finish loading; -1 = none
    property int    _pendingBrowseTargetId: -1
    // Proxy row to scroll to once the Browse ListView has caught up to a
    // pending target selection.
    property int    _pendingBrowseScrollRow: -1
    readonly property bool _browseJumpLoading: mainTabBar.currentIndex === root.browseTab
                                              && (root._pendingBrowseTargetId !== -1
                                                  || root._pendingBrowseScrollRow !== -1)
    // Browse infinite-scroll prefetch state.
    readonly property int _browsePageSize: 50
    readonly property int _browseRowHeight: 210
    property real   _lastBrowseContentY: 0.0
    property bool   _suspendBrowsePrefetch: false
    // Guards against issuing more than one prefetch page per directional step.
    // A single Key_Down both scrolls the list (triggering onContentYChanged)
    // and schedules an explicit directional prefetch; without this flag both
    // paths call loadMore(), and the controller's pending-request replay turns
    // that into two appended pages instead of one.  Cleared on the next
    // loadedResultsChanged once the in-flight page has landed.
    property bool   _browsePrefetchInFlight: false
    // One-shot flag: restore resultsList position after the next search load
    property bool   _restoreSearchPosition: false
    property int    _searchRestoreAttempts: 0
    readonly property int _maxSearchRestoreAttempts: 8

    // Parsed format list — updated reactively when _availableFormats changes
    readonly property var _formats: {
        try { return JSON.parse(_availableFormats) } catch(e) { return [] }
    }

    // Parsed folder tree — updated reactively when _folderTreeJson changes
    readonly property var _folderTree: {
        try { return JSON.parse(_folderTreeJson) } catch(e) { return [] }
    }

    // Parsed folder filter (single active path, or "" for All)
    readonly property var _searchFolderFiltersArray: {
        try { return JSON.parse(_searchFolderFilters) } catch(e) { return [] }
    }

    // Parsed list of indexed folders for the folder combo
    readonly property var _searchFolderList: {
        try { return JSON.parse(_searchFolderListJson) } catch(e) { return [] }
    }

    function _scrollBrowseTreeToFolder() {
        if (mainTabBar.currentIndex !== root.browseTab || root._folderFilter === "" || root._folderTree.length === 0)
            return
        for (var i = 0; i < root._folderTree.length; i++) {
            if (root._folderTree[i].path === root._folderFilter) {
                var capturedTreeIdx = i
                Qt.callLater(function() {
                    browseTreeList.positionViewAtIndex(capturedTreeIdx, ListView.Contain)
                })
                return
            }
        }
    }

    function _tryRestoreSearchPosition() {
        if (!root._restoreSearchPosition || mainTabBar.currentIndex !== root.searchTab)
            return
        var row = controller.currentProxyResultRow
        if (row < 0) {
            if (root._searchRestoreAttempts < root._maxSearchRestoreAttempts) {
                root._searchRestoreAttempts += 1
                Qt.callLater(root._tryRestoreSearchPosition)
            }
            return
        }
        root._restoreSearchPosition = false
        root._searchRestoreAttempts = 0
        Qt.callLater(function() {
            resultsList.positionViewAtIndex(row, ListView.Contain)
            if (root._savedSearchScrollY >= 0.0) {
                var maxY = Math.max(0, resultsList.contentHeight - resultsList.height)
                var targetY = Math.min(root._savedSearchScrollY, maxY)
                if (targetY >= 0.0) {
                    resultsList.contentY = targetY
                }
            }
            root._savedSearchScrollY = -1.0
        })
    }

    function _browseVisibleRowCount() {
        return Math.max(1, Math.ceil(browseImageList.height / root._browseRowHeight))
    }

    function _scheduleBrowseDirectionalPrefetch(direction) {
        Qt.callLater(function() {
            if (mainTabBar.currentIndex !== root.browseTab || root._folderFilter === "")
                return
            if (direction > 0)
                root._maybeLoadNextBrowsePage()
        })
    }

    // Runs on the window, not the result card: switching tabs can reset the
    // result model (e.g. leaving an image search), which destroys the card
    // and would abort a script still running in its context.
    function _browseToResult(row, targetId, folder) {
        // Select this card BEFORE switching tabs so enterBrowseTab snapshots
        // the row of this image (not the previously selected card) for
        // restoration on return.
        controller.selectResult(row)
        root._pendingBrowseTargetId = targetId
        mainTabBar.currentIndex = root.browseTab
        controller.browseFolder(folder, targetId)
    }

    function _applyPendingBrowseJump() {
        if (mainTabBar.currentIndex !== root.browseTab || root._pendingBrowseTargetId === -1)
            return
        var proxyRow = controller.selectResultById(root._pendingBrowseTargetId)
        if (proxyRow < 0) {
            if (browseImageList.count < root._totalResults) {
                Qt.callLater(function() {
                    if (mainTabBar.currentIndex === root.browseTab && root._pendingBrowseTargetId !== -1)
                        controller.loadMore()
                })
            }
            return
        }
        root._pendingBrowseTargetId = -1
        root._pendingBrowseScrollRow = proxyRow
        root._flushPendingBrowseScroll()
    }

    function _flushPendingBrowseScroll() {
        if (mainTabBar.currentIndex !== root.browseTab)
            return
        var proxyRow = root._pendingBrowseScrollRow
        if (proxyRow < 0)
            return
        if (browseImageList.count <= proxyRow)
            return
        if (browseImageList.currentIndex !== proxyRow)
            browseImageList.currentIndex = proxyRow
        Qt.callLater(function() {
            Qt.callLater(function() {
                if (mainTabBar.currentIndex !== root.browseTab || root._pendingBrowseScrollRow !== proxyRow)
                    return
                root._suspendBrowsePrefetch = true
                browseImageList.forceLayout()
                var targetY = browseImageList.originY + proxyRow * root._browseRowHeight
                var maximumY = browseImageList.originY
                             + Math.max(0, browseImageList.contentHeight - browseImageList.height)
                browseImageList.contentY = Math.min(targetY, maximumY)
                Qt.callLater(function() {
                    root._suspendBrowsePrefetch = false
                    // Keep loading while the jump target is effectively pinned
                    // at the bottom edge of loaded rows. This preserves room
                    // for immediate downward wheel navigation.
                    var maxY = Math.max(0, browseImageList.contentHeight - browseImageList.height)
                    var rowsBelow = browseImageList.count - 1 - proxyRow
                    var needsBuffer = (browseImageList.contentY >= (maxY - 1.0))
                                   || (rowsBelow < root._browseVisibleRowCount())
                    if (needsBuffer && browseImageList.count < root._totalResults) {
                        // loadMore may be busy; controller queues follow-up
                        // requests and replays them after current load ends.
                        controller.loadMore()
                        return
                    }
                    root._pendingBrowseScrollRow = -1
                })
            })
        })
    }

    function _maybeLoadNextBrowsePage() {
        // Normal browsing prefetch path. This complements the jump-time buffer
        // logic above and is driven by user scroll position.
        if (mainTabBar.currentIndex !== root.browseTab || root._folderFilter === "")
            return
        if (root._pendingBrowseTargetId !== -1)
            return
        if (browseImageList.count <= 0 || browseImageList.count >= root._totalResults)
            return
        var firstVisibleRow = Math.max(0, Math.floor(browseImageList.contentY / root._browseRowHeight))
        var lastVisibleRow = firstVisibleRow + root._browseVisibleRowCount() - 1
        var remainingRowsBelow = browseImageList.count - 1 - lastVisibleRow
        if (remainingRowsBelow > root._browsePageSize)
            return
        if (root._browsePrefetchInFlight)
            return
        if (controller.loadMore())
            root._browsePrefetchInFlight = true
    }

    // ── Dialogs ───────────────────────────────────────────────────────────

    // ExifTool-missing warning — shown once after unlock if exiftool is not found
    Dialog {
        id: exiftoolMissingDialog
        title: qsTr("ExifTool not found")
        standardButtons: Dialog.Ok
        anchors.centerIn: Overlay.overlay
        width: 420
        modal: true

        Connections {
            target: controller
            function onExiftoolMissingChanged() {
                if (controller.exiftoolMissing)
                    exiftoolMissingDialog.open()
            }
        }

        ColumnLayout {
            width: parent.width
            spacing: 12

            Label {
                Layout.fillWidth: true
                text: qsTr("ExifTool was not found on your system. Indexing is disabled until ExifTool is installed and available on your PATH.")
                wrapMode: Text.WordWrap
                font.pixelSize: 13
            }

            Label {
                Layout.fillWidth: true
                text: qsTr("Download ExifTool from:")
                font.pixelSize: 13
            }

            Label {
                Layout.fillWidth: true
                text: "<a href='https://exiftool.org/' style='color: " + Material.accent + ";'>https://exiftool.org/</a>"
                font.pixelSize: 13
                textFormat: Text.RichText
                onLinkActivated: (link) => controller.openUrl(link)
                HoverHandler { cursorShape: Qt.PointingHandCursor }
            }

            Label {
                Layout.fillWidth: true
                text: qsTr("After installing ExifTool, restart exif-turbo.")
                font.pixelSize: 12
                opacity: 0.7
                wrapMode: Text.WordWrap
            }
        }
    }

    Dialog {
        id: aboutDialog
        title: qsTr("About exif-turbo")
        standardButtons: Dialog.Ok
        anchors.centerIn: Overlay.overlay
        width: 340

        Label {
            text: "exif-turbo" + (_appVersion ? " v" + _appVersion : "") + "\n\n" +
                  qsTr("Cross-platform image EXIF metadata\nsearch and indexing tool.") +
                  "\n\n" + qsTr("License: MIT")
        }
    }

    Dialog {
        id: thirdPartyDialog
        objectName: "thirdPartyDialog"
        title: qsTr("Third-Party Licenses")
        standardButtons: Dialog.Close
        modal: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(root.width * 0.85, 820)
        height: Math.min(root.height * 0.85, 640)

        WebEngineView {
            id: licensesWeb
            objectName: "licensesWeb"
            anchors.fill: parent
            settings.showScrollBars: true

            property string licenseHtml: thirdPartyLicensesHtml
                .split("TEXTCOLOR").join(root._licenseTextColor)
                .split("BGCOLOR").join(root._licenseBgColor)
                .split("LINKCOLOR").join(root._licenseLinkColor)
                .split("BORDERCOLOR").join(root._licenseBorderColor)
                .split("HEADERBG").join(root._licenseHeaderBg)
                .split("CODEBG").join(root._licenseBorderColor)

            onLicenseHtmlChanged: loadHtml(licenseHtml)
            Component.onCompleted: loadHtml(licenseHtml)

            onNavigationRequested: (request) => {
                // navigationType 0 = LinkClickedNavigation
                if (request.navigationType === WebEngineNavigationRequest.LinkClickedNavigation) {
                    controller.openUrl(request.url.toString())
                    request.action = WebEngineNavigationRequest.IgnoreRequest
                    request.accepted = false
                }
                // all other types (OtherNavigation = loadHtml) are allowed
            }
        }
    }

    // ── Menu bar ──────────────────────────────────────────────────────────
    menuBar: MenuBar {
        objectName: "mainMenuBar"
        enabled: !_busyBlocksUi

        Menu {
            title: qsTr("&File")
            Action {
                text: qsTr("E&xit")
                shortcut: "Ctrl+Q"
                onTriggered: Qt.quit()
            }
        }
        Menu {
            id: selectMenu
            title: qsTr("&Select")
            // Auto-size to the widest item label so long entries (e.g.
            // "Select Images Without Thumbnail") are never truncated.
            TextMetrics {
                id: selectMenuMetrics
                font: selectMenu.font
                text: selectMissingItem.text
            }
            implicitWidth: selectMenuMetrics.width + 64

            Action {
                objectName: "selectAllAction"
                text: qsTr("Select &All")
                enabled: !_isLocked && root._searchOrBrowseActive
                onTriggered: if (!_isLocked) controller.selectAll()
            }
            Action {
                objectName: "deselectAllAction"
                text: qsTr("&Deselect All")
                enabled: !_isLocked && root._searchOrBrowseActive
                onTriggered: if (!_isLocked) controller.deselectAll()
            }
            Action {
                objectName: "invertSelectionAction"
                text: qsTr("&Invert Selection")
                enabled: !_isLocked && root._searchOrBrowseActive
                onTriggered: if (!_isLocked) controller.invertSelection()
            }
            MenuSeparator {}
            Action {
                id: selectMissingItem
                objectName: "selectMissingThumbnailsAction"
                text: qsTr("Select Images Without &Thumbnail")
                enabled: !_isLocked && root._searchOrBrowseActive
                onTriggered: if (!_isLocked) controller.selectMissingThumbnails()
            }
        }
        Menu {
            id: actionMenu
            title: qsTr("&Action")
            // Auto-size to the widest item label so long entries (e.g. "Delete
            // Marked Images… (1234 selected)") are never truncated.  Width is
            // measured via TextMetrics on the live action texts.
            TextMetrics {
                id: actionMenuMetrics
                font: actionMenu.font
                text: {
                    const a = exportJsonItem.text
                    const b = deleteMarkedItem.text
                    const c = derivativeResultsItem.text
                    const d = derivativeMarkedItem.text
                    const ab = a.length > b.length ? a : b
                    const cd = c.length > d.length ? c : d
                    return ab.length > cd.length ? ab : cd
                }
            }
            implicitWidth: actionMenuMetrics.width + 64

            Action {
                id: exportJsonItem
                objectName: "exportJsonAction"
                readonly property int _cnt: controller ? controller.actionMarkedCount : 0
                text: _cnt > 0
                      ? qsTr("Export Metadata as &JSON (%1 selected)").arg(_cnt)
                                            : mainTabBar.currentIndex === root.setsTab && setsPage.selectedSet
                                                ? qsTr("Export Metadata as &JSON (%1)").arg(
                                                        setsPage.selectedSet.name.replace(/&/g, "&&"))
                      : qsTr("Export Metadata as &JSON (all results)")
                enabled: !_isLocked && root._actionsActive
                         && (mainTabBar.currentIndex !== root.setsTab || controller.actionImageCount > 0)
                onTriggered: if (!_isLocked) exportJsonDialog.open()
            }
            MenuSeparator {}
            Action {
                id: derivativeResultsItem
                objectName: "derivativeResultsAction"
                text: qsTr("Generate Tagged Derivatives for Current &Results...")
                enabled: !_isLocked && root._actionsActive
                         && _derivativeAvailable && controller.actionImageCount > 0
                         && !_isExportingDerivatives
                onTriggered: {
                    derivativeExportDialog.openForScope("results")
                }
            }
            Action {
                id: derivativeMarkedItem
                objectName: "derivativeMarkedAction"
                readonly property int _cnt: controller ? controller.actionMarkedCount : 0
                text: qsTr("Generate Tagged Derivatives for &Marked Images (%1 selected)").arg(_cnt)
                enabled: !_isLocked && root._actionsActive
                         && _derivativeAvailable && _cnt > 0
                         && !_isExportingDerivatives
                onTriggered: {
                    derivativeExportDialog.openForScope("marked")
                }
            }
            MenuSeparator {}
            Action {
                id: deleteMarkedItem
                objectName: "deleteMarkedAction"
                readonly property int _cnt: controller ? controller.actionMarkedCount : 0
                text: qsTr("Move &Marked Images to Recycle Bin (%1 selected)").arg(_cnt)
                enabled: !_isLocked && root._actionsActive && _cnt > 0
                onTriggered: if (!_isLocked && _cnt > 0) deleteMarkedDialog.open()
            }
        }
        Menu {
            title: qsTr("&Help")
            Action {
                text: qsTr("&User Manual")
                enabled: typeof userManualUrl !== "undefined" && userManualUrl !== ""
                onTriggered: controller.openUrl(userManualUrl)
            }
            Action {
                text: qsTr("Third-Party &Licenses")
                onTriggered: thirdPartyDialog.open()
            }
            Action {
                text: qsTr("&About")
                onTriggered: aboutDialog.open()
            }
        }
    }

    // ── Export-metadata file dialog ───────────────────────────────────────
    FileDialog {
        id: exportJsonDialog
        title: qsTr("Export Metadata as JSON")
        fileMode: FileDialog.SaveFile
        nameFilters: [qsTr("JSON files (*.json)"), qsTr("All files (*)")]
        defaultSuffix: "json"
        onAccepted: controller.exportMarkedMetadataJson(selectedFile)
    }

    DerivativeExportDialog {
        id: derivativeExportDialog
        appSettings: settingsModel
        sampleSourcePath: controller ? controller.pendingPreviewPath : ""
        onExportRequested: (scope, outputUrl, flavoursJson, preserveFolderStructure) => {
            derivativeProgressDialog.open()
            if (scope === "marked")
                controller.generateDerivativesForMarked(
                    outputUrl, flavoursJson, preserveFolderStructure
                )
            else
                controller.generateDerivativesForCurrentResults(
                    outputUrl, flavoursJson, preserveFolderStructure
                )
        }
    }

    Dialog {
        id: derivativeProgressDialog
        title: _isExportingDerivatives
               ? qsTr("Generating Tagged Derivatives")
               : qsTr("Derivative Generation Complete")
        anchors.centerIn: Overlay.overlay
        modal: true
        closePolicy: Popup.NoAutoClose
        width: 480

        ColumnLayout {
            width: parent.width
            spacing: 12

            ProgressBar {
                Layout.fillWidth: true
                visible: _isExportingDerivatives
                indeterminate: _derivativeTotal === 0
                from: 0
                to: Math.max(1, _derivativeTotal)
                value: _derivativeCurrent
            }
            Label {
                Layout.fillWidth: true
                visible: _isExportingDerivatives && _derivativeTotal > 0
                text: qsTr("%1 / %2 outputs").arg(_derivativeCurrent).arg(_derivativeTotal)
                horizontalAlignment: Text.AlignHCenter
            }
            Label {
                Layout.fillWidth: true
                visible: !_isExportingDerivatives
                text: _derivativeSummary
                wrapMode: Text.WordWrap
            }
        }

        footer: DialogButtonBox {
            Button {
                text: _isExportingDerivatives ? qsTr("Cancel") : qsTr("Close")
                DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
                onClicked: {
                    if (_isExportingDerivatives)
                        controller.cancelDerivativeExport()
                    else
                        derivativeProgressDialog.close()
                }
            }
        }
    }

    // ── Save-preview file dialog ──────────────────────────────────────────
    FileDialog {
        id: savePreviewDialog
        title: qsTr("Save Preview As\u2026")
        fileMode: FileDialog.SaveFile
        nameFilters: ["JPEG (*.jpg *.jpeg)", "PNG (*.png)", qsTr("All files (*)")]
        defaultSuffix: "jpg"
        onAccepted: { if (controller) controller.doSavePreview(selectedFile.toString()) }
    }

    // ── Save-original file dialog ─────────────────────────────────────────
    FileDialog {
        id: saveOriginalDialog
        title: qsTr("Save Original As\u2026")
        fileMode: FileDialog.SaveFile
        nameFilters: [qsTr("All files (*)")]
        onAccepted: { if (controller) controller.doSaveOriginal(selectedFile.toString()) }
    }

    // ── Delete-marked confirmation dialog ─────────────────────────────────
    Dialog {
        id: deleteMarkedDialog
        title: qsTr("Move Marked Images to Recycle Bin")
        standardButtons: Dialog.Yes | Dialog.Cancel
        anchors.centerIn: Overlay.overlay
        modal: true
        width: 460

        readonly property int expectedCount: controller ? controller.actionMarkedCount : 0
        readonly property bool _confirmed:
            parseInt(confirmCountField.text, 10) === expectedCount && expectedCount > 0

        onOpened: {
            confirmCountField.text = ""
            confirmCountField.forceActiveFocus()
            _refreshYesEnabled()
        }
        on_ConfirmedChanged: _refreshYesEnabled()

        function _refreshYesEnabled() {
            const yesBtn = standardButton(Dialog.Yes)
            if (yesBtn) yesBtn.enabled = _confirmed
        }

        ColumnLayout {
            width: parent.width
            spacing: 12

            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: qsTr("Move %1 marked image file(s) and their sidecars to the Recycle Bin?")
                    .arg(deleteMarkedDialog.expectedCount)
            }

            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: qsTr("To confirm, type the number %1 below:")
                    .arg(deleteMarkedDialog.expectedCount)
            }

            TextField {
                id: confirmCountField
                Layout.fillWidth: true
                placeholderText: qsTr("Enter %1").arg(deleteMarkedDialog.expectedCount)
                inputMethodHints: Qt.ImhDigitsOnly
                validator: IntValidator { bottom: 0 }
                onAccepted: if (deleteMarkedDialog._confirmed) deleteMarkedDialog.accept()
            }
        }

        onAccepted: {
            if (_confirmed) controller.deleteMarkedImages()
        }
    }

    // ── Toolbar (hidden — search moved into Search tab) ─────────────────
    header: ToolBar {
        implicitHeight: 0
        visible: false
    }

    // ── Lock screen ───────────────────────────────────────────────────────
    // Use a Loader so the password TextFields are *destroyed* (not just hidden)
    // after unlock. If they remain in the component tree with echoMode:Password,
    // macOS AutoFill service detects them and injects an "AutoFill" entry into
    // every native menu bar menu.
    Loader {
        anchors.fill: parent
        z: 100
        active: _isLocked
        sourceComponent: Component {
            Pane {
                id: lockOverlay
                anchors.fill: parent

                Pane {
                    anchors.centerIn: parent
                    width: 380
                    padding: 28
                    Material.elevation: 4

                    ColumnLayout {
                        width: parent.width
                        spacing: 16

                        Label {
                            Layout.alignment: Qt.AlignHCenter
                            text: "exif-turbo"
                            font.pixelSize: 28
                            font.weight: Font.Bold
                            color: Material.accent
                        }

                        Label {
                            Layout.alignment: Qt.AlignHCenter
                            text: _appVersion ? "v" + _appVersion : ""
                            font.pixelSize: 12
                            opacity: 0.45
                            visible: _appVersion !== ""
                            Layout.topMargin: -10
                        }

                        Label {
                            Layout.alignment: Qt.AlignHCenter
                            text: _isNewDatabase
                                  ? qsTr("Create a passphrase for your new database")
                                  : qsTr("Enter the database password")
                            font.pixelSize: 14
                            opacity: 0.7
                            wrapMode: Text.WordWrap
                            horizontalAlignment: Text.AlignHCenter
                        }

                        // New-database hint banner
                        Label {
                            Layout.fillWidth: true
                            visible: _isNewDatabase
                            text: qsTr("This passphrase encrypts your entire image index. Use at least 12 characters. There is no way to recover a lost passphrase.")
                            font.pixelSize: 12
                            wrapMode: Text.WordWrap
                            opacity: 0.85
                            topPadding: 8; bottomPadding: 8; leftPadding: 8; rightPadding: 8
                            background: Rectangle {
                                radius: 6
                                color: Qt.rgba(Material.accentColor.r, Material.accentColor.g, Material.accentColor.b, 0.10)
                                border.color: Qt.rgba(Material.accentColor.r, Material.accentColor.g, Material.accentColor.b, 0.30)
                                border.width: 1
                            }
                        }

                        TextField {
                            id: passwordField
                            Layout.fillWidth: true
                            placeholderText: _isNewDatabase ? qsTr("New passphrase") : qsTr("Password")
                            echoMode: TextInput.Password
                            font.pixelSize: 14
                            Keys.onReturnPressed: _isNewDatabase ? confirmField.forceActiveFocus() : controller.unlock(text)
                            Component.onCompleted: forceActiveFocus()
                        }

                        TextField {
                            id: confirmField
                            Layout.fillWidth: true
                            visible: _isNewDatabase
                            placeholderText: qsTr("Confirm passphrase")
                            echoMode: TextInput.Password
                            font.pixelSize: 14
                            Keys.onReturnPressed: lockOverlay._tryCreate()
                        }

                        // Mismatch / error label
                        Label {
                            Layout.fillWidth: true
                            text: _unlockError !== "" ? _unlockError
                                             : (_isNewDatabase && Array.from(passwordField.text).length > 0 && Array.from(passwordField.text).length < 12
                                                 ? qsTr("Passphrase must be at least 12 characters.")
                                                 : (_isNewDatabase && confirmField.text.length > 0 && passwordField.text !== confirmField.text
                                                     ? qsTr("Passphrases do not match") : ""))
                            color: "#f44336"
                            font.pixelSize: 12
                            visible: text !== ""
                            wrapMode: Text.WordWrap
                        }

                        Button {
                            Layout.fillWidth: true
                            text: _isNewDatabase ? qsTr("Create Database") : qsTr("Unlock")
                            highlighted: true
                            implicitHeight: 44
                            font.pixelSize: 14
                            enabled: !_isUnlocking && (_isNewDatabase
                                     ? (Array.from(passwordField.text).length >= 12 && passwordField.text === confirmField.text)
                                     : passwordField.text.length >= 1)
                            onClicked: _isNewDatabase ? lockOverlay._tryCreate() : controller.unlock(passwordField.text)
                        }

                        // Unlock-in-progress indicator
                        RowLayout {
                            Layout.alignment: Qt.AlignHCenter
                            visible: _isUnlocking
                            spacing: 10

                            BusyIndicator {
                                running: _isUnlocking
                                implicitWidth: 28
                                implicitHeight: 28
                            }

                            Label {
                                text: qsTr("Unlocking…")
                                font.pixelSize: 13
                                opacity: 0.75
                            }
                        }
                    }
                }

                function _tryCreate() {
                    if (Array.from(passwordField.text).length < 12) return
                    if (passwordField.text !== confirmField.text) return
                    controller.unlock(passwordField.text)
                }
            }
        }
    }

    // ── Tab bar background (full-width row behind the buttons) ───────────
    // ── Busy overlay (blocks UI during bulk operations) ───────────────────
    Rectangle {
        id: busyOverlay
        anchors.fill: parent
        z: 60
        visible: _busyBlocksUi
        color: Qt.rgba(0, 0, 0, 0.45)

        // Swallow all mouse/touch events so the UI is fully blocked
        MouseArea { anchors.fill: parent; hoverEnabled: true }

        Pane {
            objectName: "bulkProgressPane"
            anchors.centerIn: parent
            width: 320
            Material.elevation: 8
            padding: 28

            ColumnLayout {
                anchors.fill: parent
                spacing: 18

                BusyIndicator {
                    Layout.alignment: Qt.AlignHCenter
                    running: _isBusy
                }

                Label {
                    Layout.fillWidth: true
                    text: _busyLabel
                    font.pixelSize: 14
                    font.weight: Font.Medium
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                }

                Label {
                    objectName: "bulkProgressDetail"
                    Layout.fillWidth: true
                    Layout.minimumHeight: 54
                    Layout.preferredHeight: 54
                    Layout.maximumHeight: 54
                    visible: _busyDetail.length > 0
                    text: _busyDetail
                    font.pixelSize: 12
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    wrapMode: Text.WrapAnywhere
                    maximumLineCount: 3
                    elide: Text.ElideRight
                    opacity: 0.7
                }

                ProgressBar {
                    Layout.fillWidth: true
                    indeterminate: _bulkProgressTotal === 0
                    from: 0
                    to: Math.max(1, _bulkProgressTotal)
                    value: _bulkProgress
                }

                Label {
                    Layout.alignment: Qt.AlignHCenter
                    visible: _bulkProgressTotal > 0
                    text: _bulkProgress + " / " + _bulkProgressTotal
                    font.pixelSize: 12
                    opacity: 0.7
                }

                Button {
                    Layout.alignment: Qt.AlignHCenter
                    text: qsTr("Cancel")
                    highlighted: true
                    Material.accent: Material.Red
                    implicitWidth: 120
                    implicitHeight: 36
                    visible: controller ? controller.busyCancelable : true
                    onClicked: controller.cancelBulkOp()
                }

                Label {
                    Layout.fillWidth: true
                    visible: controller ? !controller.busyCancelable : false
                    text: qsTr("This step cannot be canceled\u2026")
                    font.pixelSize: 12
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                    opacity: 0.6
                }
            }
        }
    }

    // ── Tab bar background (full-width row behind the buttons) ───────────
    // ── Search-in-progress overlay (dims UI and blocks input) ────────────
    Rectangle {
        objectName: "searchBusyOverlay"
        anchors.fill: parent
        z: 55
        visible: _isSearching || root._browseJumpLoading
        color: Qt.rgba(0, 0, 0, 0.25)
        MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.BusyCursor
        }
    }

    // ── Duplicate scan/apply overlay ──────────────────────────────────────
    // Blocks mouse and keyboard input while a duplicate worker runs. Short
    // runs only show the busy cursor; after 3 s a real progress pane appears.
    readonly property var _duplicates: root._featureController?.duplicates ?? null
    readonly property bool _duplicatesBusy: _duplicates ? _duplicates.busy : false
    Popup {
        id: duplicateBusyPopup
        objectName: "duplicateBusyOverlay"
        parent: Overlay.overlay
        x: 0; y: 0
        width: parent ? parent.width : 0
        height: parent ? parent.height : 0
        padding: 0
        modal: true
        dim: false
        focus: true
        closePolicy: Popup.NoAutoClose
        visible: root._duplicatesBusy
        property bool showProgress: false
        property double startedAt: 0
        property int elapsedSeconds: 0
        onOpened: {
            showProgress = false
            startedAt = Date.now()
            elapsedSeconds = 0
            duplicateProgressDelay.restart()
        }
        onClosed: { duplicateProgressDelay.stop(); showProgress = false }
        Timer {
            id: duplicateProgressDelay
            interval: 3000
            onTriggered: duplicateBusyPopup.showProgress = true
        }
        Timer {
            interval: 1000
            repeat: true
            running: duplicateBusyPopup.visible
            onTriggered: duplicateBusyPopup.elapsedSeconds = Math.floor((Date.now() - duplicateBusyPopup.startedAt) / 1000)
        }
        background: Rectangle {
            color: duplicateBusyPopup.showProgress ? Qt.rgba(0, 0, 0, 0.25) : "transparent"
        }
        contentItem: Item {
            focus: true
            Keys.onPressed: function(event) { event.accepted = true }
            MouseArea {
                anchors.fill: parent
                hoverEnabled: true
                acceptedButtons: Qt.AllButtons
                cursorShape: Qt.BusyCursor
                onWheel: function(wheel) { wheel.accepted = true }
            }
            Pane {
                objectName: "duplicateProgressPane"
                visible: duplicateBusyPopup.showProgress
                anchors.centerIn: parent
                width: 400
                Material.elevation: 8
                padding: 28
                background: Rectangle {
                    color: Material.dialogColor
                    radius: 8
                    border.color: Material.dividerColor
                }
                ColumnLayout {
                    anchors.fill: parent
                    spacing: 10
                    Label {
                        objectName: "duplicateProgressStep"
                        Layout.fillWidth: true
                        visible: !!root._duplicates && root._duplicates.progressSteps > 1
                                 && root._duplicates.progressStep > 0
                        text: root._duplicates
                            ? qsTr("Step %1 of %2").arg(root._duplicates.progressStep).arg(root._duplicates.progressSteps)
                            : ""
                        font.pixelSize: 11
                        opacity: 0.7
                        horizontalAlignment: Text.AlignHCenter
                    }
                    Label {
                        objectName: "duplicateProgressStage"
                        Layout.fillWidth: true
                        text: root._duplicateStageText(root._duplicates ? root._duplicates.progressStage : "")
                        font.pixelSize: 14
                        font.weight: Font.Medium
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.WordWrap
                    }
                    ProgressBar {
                        objectName: "duplicateProgressBar"
                        Layout.fillWidth: true
                        indeterminate: !root._duplicates || root._duplicates.progressTotal === 0
                        from: 0
                        to: root._duplicates ? Math.max(1, root._duplicates.progressTotal) : 1
                        value: root._duplicates ? root._duplicates.progress : 0
                    }
                    Label {
                        objectName: "duplicateProgressCount"
                        Layout.alignment: Qt.AlignHCenter
                        visible: !!root._duplicates && root._duplicates.progressTotal > 0
                        text: root._duplicates && root._duplicates.progressTotal > 0
                            ? qsTr("%1 of %2 files (%3%)")
                                .arg(root._formatCount(root._duplicates.progress))
                                .arg(root._formatCount(root._duplicates.progressTotal))
                                .arg(Math.floor(100 * root._duplicates.progress / root._duplicates.progressTotal))
                            : ""
                        font.pixelSize: 12
                    }
                    Label {
                        objectName: "duplicateProgressTime"
                        Layout.alignment: Qt.AlignHCenter
                        text: {
                            var elapsed = qsTr("Elapsed %1").arg(root._formatDuration(duplicateBusyPopup.elapsedSeconds))
                            var remaining = root._duplicates ? root._duplicates.remainingSeconds : -1
                            return remaining >= 0
                                ? elapsed + " · " + qsTr("about %1 left in this step").arg(root._formatDuration(remaining))
                                : elapsed
                        }
                        font.pixelSize: 12
                        opacity: 0.7
                    }
                    Label {
                        objectName: "duplicateProgressGroups"
                        Layout.fillWidth: true
                        Layout.alignment: Qt.AlignHCenter
                        visible: !!root._duplicates && root._duplicates.progressStep > 0
                        text: root._duplicates
                            ? qsTr("Matches: %1 · Similar groups: %2\nExact groups: %3 · Unique files: %4 (provisional)")
                                .arg(root._formatCount(root._duplicates.model.matchCount))
                                .arg(root._formatCount(root._duplicates.model.familyCount))
                                .arg(root._formatCount(root._duplicates.model.exactCount))
                                .arg(root._formatCount(root._duplicates.model.matchedFileCount))
                            : ""
                        wrapMode: Text.Wrap
                        horizontalAlignment: Text.AlignHCenter
                        font.pixelSize: 12
                        opacity: 0.7
                    }
                    Button {
                        objectName: "duplicateProgressCancel"
                        Layout.alignment: Qt.AlignHCenter
                        text: qsTr("Cancel")
                        highlighted: true
                        Material.accent: Material.Red
                        implicitWidth: 120
                        onClicked: if (root._duplicates) root._duplicates.cancel()
                    }
                }
            }
        }
    }
    function _formatCount(value) {
        return Number(value).toLocaleString(Qt.locale(), "f", 0)
    }
    function _formatDuration(seconds) {
        var s = Math.max(0, Math.round(seconds))
        var h = Math.floor(s / 3600)
        var m = Math.floor((s % 3600) / 60)
        var rest = s % 60
        var mm = h > 0 && m < 10 ? "0" + m : "" + m
        return (h > 0 ? h + ":" : "") + mm + ":" + (rest < 10 ? "0" : "") + rest
    }
    function _duplicateStageText(stage) {
        switch (stage) {
        case "prepare": return qsTr("Preparing scan…")
        case "reload": return qsTr("Loading previous results…")
        case "sizes": return qsTr("Checking file sizes…")
        case "visual_prepare": return qsTr("Loading AI image vectors…")
        case "visual_training": return qsTr("Training the visual index…")
        case "exact": return qsTr("Finding identical files…")
        case "likely": return qsTr("Comparing similar images…")
        case "visual": return qsTr("Comparing images with local AI…")
        case "visual_audit": return qsTr("Checking similar images…")
        case "": return qsTr("Working…")
        default: return stage
        }
    }

    // ── Tab bar background (full-width row behind the buttons) ───────────
    Rectangle {
        anchors { top: parent.top; left: parent.left; right: parent.right }
        height: 40
        color: Material.background
        visible: !_isLocked
        z: 9
    }

    // ── Tab bar ───────────────────────────────────────────────────────────
    TabBar {
        id: mainTabBar
        objectName: "mainTabBar"
        anchors { top: parent.top; left: parent.left }
        width: Math.min(1100, parent.width - (taggingWorkbenchButton.visible ? 100 : 0))
        implicitHeight: 40
        visible: !_isLocked
        z: 10
        background: Item {}  // transparent; background rect above covers the row

        Repeater {
            model: [ qsTr("Search"), qsTr("Browse"), qsTr("Sets"), qsTr("Duplicates"), qsTr("Recycle Bin"), qsTr("Indexed Folders"), qsTr("Derivative Export"), qsTr("Settings") ]
            TabButton {
                id: tabButton
                required property int index
                required property string modelData
                objectName: "mainTab-" + index
                text: modelData
                implicitWidth: Math.max(100, implicitContentWidth + leftPadding + rightPadding)
                width: implicitWidth
                implicitHeight: 40
                enabled: true

                background: Rectangle {
                    color: tabButton.TabBar.tabBar && tabButton.TabBar.tabBar.currentIndex === tabButton.index
                           ? Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.14)
                           : "transparent"
                    radius: 0
                }

                contentItem: Label {
                    text: tabButton.text
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: 13
                    font.weight: tabButton.TabBar.tabBar && tabButton.TabBar.tabBar.currentIndex === tabButton.index
                                 ? Font.DemiBold : Font.Normal
                    color: TabBar.tabBar && TabBar.tabBar.currentIndex === index
                           ? root._accentColor : Material.foreground
                    opacity: tabButton.TabBar.tabBar && tabButton.TabBar.tabBar.currentIndex === tabButton.index ? 1.0 : 0.6
                }
            }
        }

        function ensureCurrentTabVisible() {
            const view = contentItem as ListView
            if (view && currentIndex >= 0)
                view.positionViewAtIndex(currentIndex, ListView.Contain)
        }
        onWidthChanged: Qt.callLater(ensureCurrentTabVisible)

        onCurrentIndexChanged: {
            Qt.callLater(ensureCurrentTabVisible)
            controller.setActionImageSet(currentIndex === root.setsTab ? setsPage.selectedSetId : 0)
            if (taggingDrawer.visible)
                taggingDrawer.close()
            if (copyTaggingDrawer.visible)
                copyTaggingDrawer.close()
            if (currentIndex === root.browseTab) {
                // Entering Browse: snapshot Search filters (incl. searchField
                // text) and clear them so Browse shows un-filtered folder
                // contents. enterBrowseTab is a no-op if a snapshot is held.
                root._savedSearchScrollY = resultsList.contentY
                controller.enterBrowseTab(searchToolbar.queryText)
                searchToolbar.queryText = ""
            } else if (currentIndex === root.searchTab && controller.hasSearchStateSnapshot) {
                // Returning to Search from Browse (directly or via another
                // tab): restore the snapshot, repopulate searchField, and
                // request a one-shot scroll restore once results have loaded.
                // Other tabs leave Search untouched, so nothing is armed.
                root._pendingBrowseTargetId = -1
                root._pendingBrowseScrollRow = -1
                root._restoreSearchPosition = true
                root._searchRestoreAttempts = 0
                var savedQuery = controller.leaveBrowseTab()
                searchToolbar.queryText = savedQuery
            }
        }
    }

    ToolButton {
        id: copyTaggingWorkbenchButton
        objectName: "copyTaggingWorkbenchButton"
        anchors { top: parent.top; right: parent.right; rightMargin: 8 }
        width: 40; height: 40
        z: 11
        visible: taggingWorkbenchButton.visible
        enabled: !_isLocked
        icon.source: "../../assets/multiple_tags_icon.svg"
        icon.width: 22
        icon.height: 22
        onClicked: copyTaggingDrawer.opened ? copyTaggingDrawer.close() : copyTaggingDrawer.openTaggingPanel()
        Accessible.name: qsTr("Copy tags and descriptions")
        ToolTip.text: qsTr("Copy tags and descriptions")
        ToolTip.visible: hovered
        ToolTip.delay: 400
    }

    readonly property real taggingPanelInset: Math.max(
        taggingDrawer.width * taggingDrawer.position,
        copyTaggingDrawer.width * copyTaggingDrawer.position
    )

    ToolButton {
        id: taggingWorkbenchButton
        objectName: "taggingWorkbenchButton"
        anchors { top: parent.top; right: copyTaggingWorkbenchButton.left; rightMargin: 4 }
        width: 40; height: 40
        z: 11
        visible: !_isLocked && (root._searchOrBrowseActive || mainTabBar.currentIndex === root.setsTab)
        enabled: !_isLocked
        icon.source: "../../assets/tag_icon.svg"
        icon.width: 20
        icon.height: 20
        onClicked: taggingDrawer.opened ? taggingDrawer.close() : taggingDrawer.openTaggingPanel()
        ToolTip.text: qsTr("Open tagging (Ctrl+T)")
        ToolTip.visible: hovered
        ToolTip.delay: 400
    }

    TaggingDrawer {
        id: taggingDrawer
        appController: controller
        appSettings: settingsModel
        selectedFilename: controller ? controller.taggingFilename : ""
        browseMode: mainTabBar.currentIndex === root.browseTab
        setMode: mainTabBar.currentIndex === root.setsTab
        setName: setsPage.selectedSet ? setsPage.selectedSet.name : ""
        currentSetId: setsPage.selectedSetId
        onAboutToShow: copyTaggingDrawer.close()
    }

    TaggingDrawer {
        id: copyTaggingDrawer
        objectName: "copyTaggingDrawer"
        copyMode: true
        appController: controller
        appSettings: settingsModel
        selectedFilename: controller ? controller.taggingFilename : ""
        browseMode: mainTabBar.currentIndex === root.browseTab
        setMode: mainTabBar.currentIndex === root.setsTab
        setName: setsPage.selectedSet ? setsPage.selectedSet.name : ""
        currentSetId: setsPage.selectedSetId
        onAboutToShow: taggingDrawer.close()
    }

    // ── Search tab ───────────────────────────────────────────────────────
    SplitView {
        id: mainSplit
        objectName: "searchContentViewport"
        anchors { top: mainTabBar.bottom; left: parent.left; right: parent.right; rightMargin: root.taggingPanelInset; bottom: parent.bottom }
        visible: !_isLocked && mainTabBar.currentIndex === root.searchTab
        orientation: Qt.Vertical
        handle: Rectangle {
            implicitHeight: 5
            color: SplitHandle.pressed ? root._accentColor : Material.dividerColor
        }

        // Top: results list + image preview
        SplitView {
            id: topSplit
            orientation: Qt.Horizontal
            SplitView.fillHeight: true
            SplitView.minimumHeight: 180
            handle: Rectangle {
                implicitWidth: 5
                color: SplitHandle.pressed ? root._accentColor : Material.dividerColor
            }

            // ── Results ───────────────────────────────────────────────────
            Rectangle {
                SplitView.preferredWidth: topSplit.width / 2
                SplitView.minimumWidth: 300
                color: Material.background
                clip: true

                ColumnLayout {
                    anchors.fill: parent
                    spacing: 0

                    SearchToolbar {
                        id: searchToolbar
                        aiEnabled: root._aiEnabled
                        aiSearchMode: root._aiSearchMode
                        hybridSearchMode: root._hybridSearchMode
                        aiSearchPrecision: root._aiSearchPrecision
                        imageSearchController: root._featureController
                        accentColor: root._accentColor
                        monoFontFamily: root.monoFont
                        onSearchRequested: (query) => root._hybridSearchMode
                            ? controller.hybridSearch(query, root._aiSearchPrecision)
                            : root._aiSearchMode
                                ? controller.aiSearch(query, root._aiSearchPrecision)
                                : controller.search(query)
                        onAiSearchModeRequested: (enabled) => {
                            if (root._aiSearchMode === enabled && !root._hybridSearchMode)
                                return
                            root._saveSearchModeDraft()
                            var wasHybrid = root._hybridSearchMode
                            controller.setHybridSearchMode(false)
                            root._aiSearchMode = enabled
                            controller.setAiSearchMode(enabled)
                            root._restoreSearchModeDraft()
                            if (wasHybrid) {
                                if (enabled) controller.aiSearch(searchToolbar.queryText, root._aiSearchPrecision)
                                else controller.search(searchToolbar.queryText)
                            }
                        }
                        onHybridSearchModeRequested: {
                            if (!root._hybridSearchMode)
                                root._saveSearchModeDraft()
                            root._aiSearchMode = false
                            controller.setAiSearchMode(false)
                            controller.setHybridSearchMode(true)
                            root._restoreSearchModeDraft()
                            controller.hybridSearch(searchToolbar.queryText, root._aiSearchPrecision)
                        }
                        onAiSearchPrecisionRequested: (precision) => {
                            root._aiSearchPrecision = precision
                            if (root._hybridSearchMode)
                                controller.hybridSearch(searchToolbar.queryText, precision)
                            else if (root._aiSearchMode)
                                root._featureController.setImageSearchPrecision(precision)
                        }
                        onPreviewImageSearchRequested: root._findSimilar(0)
                    }

                    RowLayout {
                        id: imageSearchStatus
                        readonly property var app: root._featureController
                        readonly property bool pending: app?.imageSearchPending ?? false
                        readonly property string message: app?.imageSearchMessage ?? ""
                        readonly property string action: app?.imageSearchAction ?? ""
                        Layout.fillWidth: true
                        Layout.leftMargin: 10
                        Layout.rightMargin: 10
                        visible: searchToolbar.imageSearchAvailable
                                 && (imageSearchStatus.pending || imageSearchStatus.message !== "")
                        Label {
                            Layout.fillWidth: true
                            wrapMode: Text.WordWrap
                            text: imageSearchStatus.pending ? qsTr("Searching by image…") : imageSearchStatus.message
                        }
                        Button {
                            visible: imageSearchStatus.pending
                            text: qsTr("Cancel")
                            onClicked: imageSearchStatus.app.cancelImageSearch()
                        }
                        Button {
                            visible: !imageSearchStatus.pending && imageSearchStatus.action !== ""
                            text: imageSearchStatus.action === "folders" ? qsTr("Indexed Folders") : qsTr("Settings")
                            onClicked: mainTabBar.currentIndex = imageSearchStatus.action === "folders"
                                       ? root.indexedFoldersTab : root.settingsTab
                        }
                    }

                    // Panel header
                    Rectangle {
                        Layout.fillWidth: true
                        height: 36
                        color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.09)

                        RowLayout {
                            anchors { fill: parent; leftMargin: 10; rightMargin: 6 }
                            spacing: 6

                            FloatingBadge { text: qsTr("RESULTS") }

                            Label {
                                text: root._hybridSearchMode && controller.hybridTotalMatched > _totalResults
                                      ? qsTr("%1 of %2 (AI results limited)").arg(_totalResults).arg(controller.hybridTotalMatched)
                                      : _totalResults > 0 ? _totalResults.toString() : ""
                                font.pixelSize: 11
                                opacity: 0.55
                                visible: _totalResults > 0
                            }

                            Item { Layout.fillWidth: true }

                            Label {
                                text: qsTr("Folder(s)")
                                font.pixelSize: 11
                                opacity: 0.6
                                visible: root._indexedFolderCount > 1
                            }

                            // Checked-only filter chip
                            Rectangle {
                                id: checkedFilterChip
                                visible: controller && (controller.checkedCount > 0 || controller.checkedOnlyFilter)
                                implicitHeight: 22
                                implicitWidth: _chipLabel.implicitWidth + 14
                                radius: 11
                                color: controller && controller.checkedOnlyFilter
                                       ? root._accentColor
                                       : Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.15)

                                Label {
                                    id: _chipLabel
                                    anchors.centerIn: parent
                                    text: {
                                        if (!controller) return "\u2611 0"
                                        var total = controller.checkedCount
                                        var here = controller.checkedInResultsCount
                                        if (controller.checkedOnlyFilter)
                                            return "\u2611 " + here
                                        return here === total
                                            ? "\u2611 " + total
                                            : "\u2611 " + here + "/" + total
                                    }
                                    font.pixelSize: 11
                                    font.weight: controller && controller.checkedOnlyFilter ? Font.DemiBold : Font.Normal
                                    color: controller && controller.checkedOnlyFilter ? "white" : Material.foreground
                                }

                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    hoverEnabled: true
                                    onClicked: controller.setCheckedOnlyFilter(!controller.checkedOnlyFilter)
                                    ToolTip.text: controller && controller.checkedOnlyFilter
                                                  ? qsTr("Show all results")
                                                  : qsTr("Show only selected images")
                                    ToolTip.visible: containsMouse
                                    ToolTip.delay: 600
                                }
                            }

                            // Multi-select folder filter — checkbox popup inside a ComboBox shell
                            ComboBox {
                                id: folderMultiCombo
                                objectName: "folderMultiCombo"
                                visible: root._indexedFolderCount > 1
                                implicitHeight: 28
                                implicitWidth: 170
                                font.pixelSize: 11
                                model: []   // no model items; displayText is computed

                                displayText: {
                                    var active = root._searchFolderFiltersArray
                                    if (active.length === 0) return qsTr("All folders")
                                    if (active.length === 1) {
                                        var folders = root._searchFolderList
                                        for (var i = 0; i < folders.length; i++) {
                                            if (folders[i].path === active[0]) return folders[i].name
                                        }
                                    }
                                    return qsTr("%1 folders").arg(active.length)
                                }

                                popup: Popup {
                                    y: folderMultiCombo.height + 2
                                    width: folderMultiCombo.width
                                    padding: 6
                                    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

                                    Column {
                                        width: parent.width
                                        spacing: 0

                                        CheckBox {
                                            width: parent.width
                                            text: qsTr("All folders")
                                            font.pixelSize: 11
                                            checked: root._searchFolderFiltersArray.length === 0
                                            onClicked: controller.clearSearchFolderFilters()
                                        }

                                        Repeater {
                                            model: root._searchFolderList
                                            delegate: CheckBox {
                                                required property var modelData
                                                width: parent.width
                                                text: modelData.name
                                                font.pixelSize: 11
                                                checked: root._searchFolderFiltersArray.indexOf(modelData.path) >= 0
                                                onClicked: controller.toggleSearchFolderFilter(modelData.path)
                                                ToolTip.text: modelData.path
                                                ToolTip.visible: hovered
                                                ToolTip.delay: 600
                                            }
                                        }
                                    }
                                }

                                onActivated: {}  // prevent default single-select behavior
                            }

                            Label {
                                text: qsTr("Set")
                                font.pixelSize: 11
                                opacity: 0.6
                            }

                            ComboBox {
                                id: searchSetCombo
                                objectName: "searchSetCombo"
                                Layout.preferredWidth: 150
                                Layout.maximumWidth: 190
                                implicitHeight: 28
                                font.pixelSize: 11
                                textRole: "name"
                                valueRole: "id"
                                model: searchSetOptionsModel
                                currentIndex: {
                                    var selectedId = controller ? controller.searchImageSetId : -2
                                    for (var i = 0; i < searchSetOptionsModel.count; i++) {
                                        if (searchSetOptionsModel.get(i).id === selectedId)
                                            return i
                                    }
                                    return 0
                                }
                                onActivated: controller.setSearchImageSetFilter(currentValue)
                                ToolTip.text: qsTr("Show images from one set")
                                ToolTip.visible: hovered
                                ToolTip.delay: 500
                            }

                            Label {
                                text: qsTr("Sort")
                                font.pixelSize: 11
                                opacity: 0.6
                                visible: !root._aiSearchMode
                            }

                            ComboBox {
                                id: sortCombo
                                objectName: "sortCombo"
                                visible: !root._aiSearchMode
                                implicitHeight: 28
                                font.pixelSize: 11

                                // Grow to the widest translated label so no popup entry is
                                // ever clipped.  FontMetrics.advanceWidth() is an invokable
                                // method — not a property read — so it does not register
                                // as a reactive dependency and avoids a re-entrant loop.
                                // Reading `_sortFM.font` creates the font-change dependency.
                                implicitWidth: {
                                    var _f = _sortFM.font
                                    var w = 0
                                    for (var i = 0; i < _opts.length; i++)
                                        w = Math.max(w, _sortFM.advanceWidth(_opts[i].text))
                                    return w + leftPadding + rightPadding
                                         + (indicator ? indicator.width : 0)
                                }

                                FontMetrics { id: _sortFM; font: sortCombo.font }

                                readonly property var _normalOpts: [
                                    { text: qsTr("Date taken ↓"),  value: "captured_desc" },
                                    { text: qsTr("Date taken ↑"),  value: "captured_asc"  },
                                    { text: qsTr("Name A→Z"),      value: "filename_asc"  },
                                    { text: qsTr("Name Z→A"),      value: "filename_desc" },
                                    { text: qsTr("Path A→Z"),      value: "path_asc"      },
                                    { text: qsTr("Path Z→A"),      value: "path_desc"     },
                                    { text: qsTr("Largest"),       value: "size_desc"     },
                                    { text: qsTr("Smallest"),      value: "size_asc"      },
                                ]
                                readonly property var _opts: root._hybridSearchMode
                                    ? [{ text: qsTr("Relevance"), value: "" }].concat(_normalOpts)
                                    : _normalOpts

                                model: _opts
                                textRole: "text"
                                valueRole: "value"
                                currentIndex: {
                                    var sv = root._hybridSearchMode ? controller.hybridSortBy : root._sortBy
                                    for (var i = 0; i < _opts.length; i++) {
                                        if (_opts[i].value === sv) return i
                                    }
                                    return 0  // fallback: Date taken ↓
                                }
                                onActivated: controller.setSortBy(sortCombo._opts[currentIndex].value)
                            }
                        }
                    }

                    // Format facet chips — hidden when only one format and
                    // no active filter. We keep the row visible whenever an
                    // ext filter is active so the user can always switch back
                    // to "All" or to another available format.
                    Rectangle {
                        Layout.fillWidth: true
                        readonly property bool _showChips: root._formats.length > 1 || root._extFilter !== ""
                        implicitHeight: _showChips ? chipFlow.implicitHeight + 8 : 0
                        visible: _showChips
                        color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.04)

                        Flow {
                            id: chipFlow
                            anchors { left: parent.left; right: parent.right; top: parent.top
                                      leftMargin: 8; rightMargin: 8; topMargin: 4 }
                            spacing: 6

                            // "All" chip
                            Rectangle {
                                height: 22
                                width: allChipLabel.implicitWidth + 16
                                radius: 11
                                color: root._extFilter === ""
                                       ? root._accentColor
                                       : Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.15)

                                Label {
                                    id: allChipLabel
                                    anchors.centerIn: parent
                                    text: qsTr("All")
                                    font.pixelSize: 11
                                    font.weight: root._extFilter === "" ? Font.DemiBold : Font.Normal
                                    color: root._extFilter === "" ? "white" : Material.foreground
                                }

                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: controller.setExtFilter("")
                                }
                            }

                            Repeater {
                                model: root._formats
                                delegate: Rectangle {
                                    height: 22
                                    width: fmtLabel.implicitWidth + 16
                                    radius: 11
                                    color: root._extFilter === modelData.ext
                                           ? root._accentColor
                                           : Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.15)

                                    Label {
                                        id: fmtLabel
                                        anchors.centerIn: parent
                                        text: modelData.ext.toUpperCase() + " \u00b7 " + modelData.count
                                        font.pixelSize: 11
                                        font.weight: root._extFilter === modelData.ext ? Font.DemiBold : Font.Normal
                                        color: root._extFilter === modelData.ext ? "white" : Material.foreground
                                    }

                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: controller.setExtFilter(modelData.ext)
                                    }
                                }
                            }
                        }
                    }

                    DateFilterRow {
                        years: root._years
                        loading: root._isLoadingYearCounts
                        dateFrom: root._dateFrom
                        dateTo: root._dateTo
                        accentColor: root._accentColor
                        onDateFilterRequested: (from, to) => controller.setDateFilter(from, to)
                        onDateFilterCleared: controller.clearDateFilter()
                    }

                    // Search error banner — replaces results when a query
                    // fails (e.g. malformed FTS expression).
                    Item {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        visible: root._searchError !== ""

                        ColumnLayout {
                            anchors.centerIn: parent
                            width: Math.min(parent.width - 32, 480)
                            spacing: 8

                            Label {
                                Layout.alignment: Qt.AlignHCenter
                                text: qsTr("Search failed")
                                font.pixelSize: 14
                                font.weight: Font.DemiBold
                                color: Material.color(Material.Red)
                            }
                            Label {
                                Layout.fillWidth: true
                                horizontalAlignment: Text.AlignHCenter
                                wrapMode: Text.Wrap
                                text: root._searchError
                                font.pixelSize: 12
                                opacity: 0.75
                            }
                        }
                    }

                    ListView {
                        id: resultsList
                        objectName: "resultsList"
                        Keys.onPressed: function(event) {
                            root.navigateResultList(resultsList, event, false)
                        }
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        visible: root._searchError === ""
                        model: filteredSearchModel
                        currentIndex: controller ? controller.currentProxyResultRow : -1
                        highlightMoveDuration: 0
                        ScrollBar.vertical: ScrollBar {}

                        delegate: Rectangle {
                            id: cardDelegate
                            width: resultsList.width
                            height: 210
                            color: "transparent"

                            readonly property bool _isSelected: ListView.isCurrentItem

                            readonly property string _sizeText: {
                                var bytes = model.fileSize || 0
                                if (bytes <= 0)  return ""
                                if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(1) + " GB"
                                if (bytes >= 1048576)    return (bytes / 1048576).toFixed(1) + " MB"
                                return Math.round(bytes / 1024) + " KB"
                            }
                            readonly property string _camera: model.camera ?? ""
                            readonly property string _date:   model.date   ?? ""
                            readonly property string _dims:   model.dims   ?? ""
                            readonly property string _lens:   model.lens   ?? ""
                            readonly property string _sha256: model.sha256 ?? ""

                            // Card background with border
                            Rectangle {
                                anchors { fill: parent; leftMargin: 6; rightMargin: 6; topMargin: 3; bottomMargin: 3 }
                                radius: 7
                                color: _isSelected
                                       ? Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.12)
                                       : Material.background
                                border.color: _isSelected
                                              ? Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.45)
                                              : Material.dividerColor
                                border.width: 1
                            }

                            // Left selection accent bar
                            Rectangle {
                                x: 6; y: 12
                                width: 3
                                height: parent.height - 24
                                radius: 2
                                color: _isSelected ? root._accentColor : "transparent"
                            }

                            RowLayout {
                                anchors { fill: parent; leftMargin: 16; rightMargin: 14; topMargin: 10; bottomMargin: 10 }
                                spacing: 14

                                // Thumbnail
                                Image {
                                    Layout.preferredWidth: 182
                                    Layout.preferredHeight: 182
                                    source: model.thumbnailSource
                                    fillMode: Image.PreserveAspectFit
                                    smooth: true
                                    asynchronous: true
                                }

                                // Info column
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Layout.fillHeight: true
                                    spacing: 0

                                    // Filename
                                    Label {
                                        Layout.fillWidth: true
                                        text: model.filename
                                        font.pixelSize: 13
                                        font.weight: Font.DemiBold
                                        elide: Text.ElideRight
                                    }

                                    Item { height: 2 }

                                    // Full path — elide middle so both root and filename are hinted
                                    Label {
                                        Layout.fillWidth: true
                                        text: root._demoMode ? qsTr("Sample library") : model.path
                                        font.pixelSize: 10
                                        font.family: root.monoFont
                                        opacity: 0.45
                                        elide: Text.ElideMiddle
                                    }

                                    Item { height: 8 }

                                    // Divider
                                    Rectangle {
                                        Layout.fillWidth: true
                                        height: 1
                                        color: Material.dividerColor
                                    }

                                    Item { height: 6 }

                                    // EXIF key-value rows
                                    Repeater {
                                        model: [
                                            { label: qsTr("Camera"),     value: _camera   },
                                            { label: qsTr("Date"),       value: _date     },
                                            { label: qsTr("Dimensions"), value: _dims     },
                                            { label: qsTr("Exposure"),   value: _lens     },
                                            { label: qsTr("File size"),  value: _sizeText },
                                            { label: qsTr("SHA-256"),    value: _sha256   },
                                        ]
                                        delegate: RowLayout {
                                            visible: modelData.value !== ""
                                            Layout.fillWidth: true
                                            spacing: 8

                                            Label {
                                                text: modelData.label
                                                font.pixelSize: 10
                                                opacity: 0.45
                                                Layout.preferredWidth: 68
                                            }
                                            Label {
                                                text: modelData.value
                                                font.pixelSize: 11
                                                Layout.fillWidth: true
                                                elide: Text.ElideRight
                                            }
                                        }
                                    }

                                    Item { Layout.fillHeight: true }
                                }
                            }

                            MouseArea {
                                anchors.fill: parent
                                acceptedButtons: Qt.LeftButton
                                onClicked: {
                                    controller.selectResult(index)
                                    resultsList.forceActiveFocus()
                                }
                                onDoubleClicked: (mouse) => {
                                    if (mouse.x > 200) controller.openFolder(model.path)
                                    else               controller.openImage(model.path)
                                }
                            }

                            // Selection checkbox — bottom-right corner, above MouseArea
                            CheckBox {
                                id: _cardCheckBox
                                anchors {
                                    right: parent.right
                                    bottom: parent.bottom
                                    rightMargin: 14
                                    bottomMargin: 4
                                }
                                z: 2
                                checked: model.checked
                                padding: 4
                                onToggled: controller.toggleChecked(index)
                                ToolTip.text: checked ? qsTr("Deselect image") : qsTr("Select image")
                                ToolTip.visible: hovered
                                ToolTip.delay: 600
                            }

                            // "Browse →" shortcut — right side, left of the checkbox
                            Rectangle {
                                anchors {
                                    right: _cardCheckBox.left
                                    verticalCenter: _cardCheckBox.verticalCenter
                                    rightMargin: 4
                                }
                                z: 2
                                width:  _browseNavLabel.implicitWidth + 16
                                height: 20
                                radius: 10
                                color: Qt.rgba(root._accentColor.r, root._accentColor.g,
                                               root._accentColor.b,
                                               _browseNavArea.containsMouse ? 0.28 : 0.12)
                                border.color: Qt.rgba(root._accentColor.r, root._accentColor.g,
                                                      root._accentColor.b,
                                                      _browseNavArea.containsMouse ? 0.6 : 0.35)
                                border.width: 1
                                Behavior on color { ColorAnimation { duration: 100 } }
                                ToolTip.text:    qsTr("Jump to this image in the Browse tab")
                                ToolTip.visible: _browseNavArea.containsMouse
                                ToolTip.delay:   600

                                Label {
                                    id: _browseNavLabel
                                    anchors.centerIn: parent
                                    text:           qsTr("Browse \u2192")
                                    font.pixelSize: 10
                                    color:          root._accentColor
                                }

                                MouseArea {
                                    id: _browseNavArea
                                    objectName: "browseNavArea"
                                    anchors.fill:  parent
                                    hoverEnabled:  true
                                    cursorShape:   Qt.PointingHandCursor
                                    function navigateToBrowse() {
                                        root._browseToResult(index, model.imageId,
                                                             model.path.replace(/[/\\][^/\\]*$/, ""))
                                    }
                                    onClicked: navigateToBrowse()
                                }
                            }
                        }

                        onAtYEndChanged: {
                            if (atYEnd && count > 0) controller.loadMore()
                        }
                    }
                }
            }

            // ── Preview ───────────────────────────────────────────────────
            Rectangle {
                SplitView.fillWidth: true
                SplitView.minimumWidth: 200
                color: Material.background
                clip: true

                ColumnLayout {
                    anchors.fill: parent
                    spacing: 0

                    Rectangle {
                        Layout.fillWidth: true
                        height: 30
                        color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.09)

                        FloatingBadge {
                            anchors { left: parent.left; leftMargin: 10; verticalCenter: parent.verticalCenter }
                            text: qsTr("PREVIEW")
                        }

                        // Copy to clipboard button
                        Rectangle {
                            id: copyToClipboardBtn
                            anchors {
                                right: findSimilarButton.visible ? findSimilarButton.left : savePreviewBtn.left
                                rightMargin: 6
                                verticalCenter: parent.verticalCenter
                            }
                            width: copyToClipboardLabel.implicitWidth + 28
                            height: 22
                            radius: 11
                            color: Qt.rgba(0, 0, 0, copyBtnArea.containsMouse ? 0.75 : 0.45)
                            border.color: Qt.rgba(1, 1, 1, 0.25)
                            border.width: 1
                            visible: _selectedImageSource !== ""
                            opacity: copyBtnArea.containsMouse ? 1.0 : 0.5
                            Behavior on color { ColorAnimation { duration: 120 } }
                            Behavior on opacity { NumberAnimation { duration: 120 } }

                            Label {
                                id: copyToClipboardLabel
                                anchors.centerIn: parent
                                text: qsTr("Copy")
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                                color: "#ffffff"
                            }

                            MouseArea {
                                id: copyBtnArea
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: { if (controller) controller.copyPreviewToClipboard() }
                            }

                            ToolTip.text: qsTr("Copy preview image to clipboard")
                            ToolTip.visible: copyBtnArea.containsMouse
                            ToolTip.delay: 400
                        }

                        FindSimilarButton {
                            id: findSimilarButton
                            objectName: "findSimilarButton"
                            anchors { right: savePreviewBtn.left; rightMargin: 4; verticalCenter: parent.verticalCenter }
                            visible: root._aiEnabled && root._selectedImageSource !== ""
                                     && root._featureController.canSearchByPreview
                            compact: parent.width < 370
                            onClicked: root._findSimilar(0)
                        }

                        // ── Save preview button ───────────────────────────
                        Rectangle {
                            id: savePreviewBtn
                            anchors {
                                right: saveOriginalBtn.left
                                rightMargin: 4
                                verticalCenter: parent.verticalCenter
                            }
                            width: 26; height: 22; radius: 11
                            color: Qt.rgba(0, 0, 0, savePreviewBtnArea.containsMouse ? 0.75 : 0.45)
                            border.color: Qt.rgba(1, 1, 1, 0.25)
                            border.width: 1
                            visible: _selectedImageSource !== ""
                            opacity: savePreviewBtnArea.containsMouse ? 1.0 : 0.5
                            Behavior on color { ColorAnimation { duration: 120 } }
                            Behavior on opacity { NumberAnimation { duration: 120 } }
                            Label {
                                anchors.centerIn: parent
                                text: "\u2913"
                                font.pixelSize: 13
                                color: "#ffffff"
                            }
                            MouseArea {
                                id: savePreviewBtnArea
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: { savePreviewDialog.currentFile = _suggestedPreviewUrl(); savePreviewDialog.open() }
                            }
                            ToolTip.text: qsTr("Save preview image as\u2026")
                            ToolTip.visible: savePreviewBtnArea.containsMouse
                            ToolTip.delay: 400
                        }

                        // ── Save original button ──────────────────────────
                        Rectangle {
                            id: saveOriginalBtn
                            anchors {
                                right: previewSourceToggle.visible ? previewSourceToggle.left : parent.right
                                rightMargin: previewSourceToggle.visible ? 4 : 8
                                verticalCenter: parent.verticalCenter
                            }
                            width: 26; height: 22; radius: 11
                            color: Qt.rgba(0, 0, 0, saveOriginalBtnArea.containsMouse ? 0.75 : 0.45)
                            border.color: Qt.rgba(1, 1, 1, 0.25)
                            border.width: 1
                            visible: _selectedImageSource !== ""
                            opacity: saveOriginalBtnArea.containsMouse ? 1.0 : 0.5
                            Behavior on color { ColorAnimation { duration: 120 } }
                            Behavior on opacity { NumberAnimation { duration: 120 } }
                            Label {
                                anchors.centerIn: parent
                                text: "\u2913"
                                font.pixelSize: 13
                                color: "#ff9800"
                            }
                            MouseArea {
                                id: saveOriginalBtnArea
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: { saveOriginalDialog.currentFile = _suggestedOriginalUrl(); saveOriginalDialog.open() }
                            }
                            ToolTip.text: qsTr("Save original file as\u2026")
                            ToolTip.visible: saveOriginalBtnArea.containsMouse
                            ToolTip.delay: 400
                        }

                        // Preview / Raw source toggle — lets the user override                        // the cached preview to load the full-resolution raw
                        // file when zooming in for detail.
                        Rectangle {
                            id: previewSourceToggle
                            anchors { right: parent.right; rightMargin: 8; verticalCenter: parent.verticalCenter }
                            width: previewSourceLabel.implicitWidth + 28
                            height: 22
                            radius: 11
                            color: Qt.rgba(0, 0, 0, sourceToggleArea.containsMouse ? 0.75 : 0.45)
                            border.color: Qt.rgba(1, 1, 1, 0.25)
                            border.width: 1
                            visible: _selectedImageSource !== "" && controller && controller.selectedHasPreview
                            opacity: sourceToggleArea.containsMouse ? 1.0 : 0.5
                            Behavior on color { ColorAnimation { duration: 120 } }
                            Behavior on opacity { NumberAnimation { duration: 120 } }

                            Row {
                                anchors.centerIn: parent
                                spacing: 6
                                Rectangle {
                                    width: 8; height: 8; radius: 4
                                    anchors.verticalCenter: parent.verticalCenter
                                    color: (controller && controller.useRawPreview) ? "#ff9800" : "#4caf50"
                                }
                                Label {
                                    id: previewSourceLabel
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: (controller && controller.useRawPreview) ? qsTr("Show Preview") : qsTr("Show Original")
                                    font.pixelSize: 11
                                    font.weight: Font.DemiBold
                                    color: "#ffffff"
                                }
                            }

                            MouseArea {
                                id: sourceToggleArea
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: {
                                    if (controller)
                                        controller.setUseRawPreview(!controller.useRawPreview)
                                }
                            }

                            ToolTip.text: (controller && controller.useRawPreview)
                                          ? qsTr("Showing full-resolution source. Click to use cached preview.")
                                          : qsTr("Showing cached preview. Click to load the full-resolution source.")
                            ToolTip.visible: sourceToggleArea.containsMouse
                            ToolTip.delay: 400
                        }
                    }

                    // Preview: show cached thumbnail instantly as placeholder,
                    // then fade in the full image once it has loaded.
                    // Wheel/pinch to zoom · drag/swipe to pan · double-click/tap to reset.
                    Item {
                        id: previewHost
                        objectName: "previewHost"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true

                        property real _zoom: 1.0
                        readonly property real _maxZoom: 16.0

                        Flickable {
                            id: previewFlick
                            objectName: "previewFlick"
                            anchors.fill: parent
                            contentWidth:  Math.max(width,  previewHost.width  * previewHost._zoom)
                            contentHeight: Math.max(height, previewHost.height * previewHost._zoom)
                            boundsBehavior: Flickable.StopAtBounds
                            clip: true

                            // Low-res thumbnail placeholder — visible from
                            // cache immediately and stays put underneath while
                            // the full preview / raw image fades in on top.
                            Image {
                                id: thumbPreview
                                width:  previewFlick.contentWidth
                                height: previewFlick.contentHeight
                                source: _selectedThumbSource
                                fillMode: Image.PreserveAspectFit
                                smooth: true
                                visible: _selectedThumbSource !== ""
                            }

                            // Full-resolution image — fades in when loaded
                            Image {
                                id: fullPreview
                                objectName: "fullPreview"
                                property int loadStatus: status
                                width:  previewFlick.contentWidth
                                height: previewFlick.contentHeight
                                source: _selectedImageSource
                                fillMode: Image.PreserveAspectFit
                                smooth: true
                                asynchronous: true
                                cache: false
                                opacity: (!root._previewNavigating && status === Image.Ready) ? 1.0 : 0.0
                                Behavior on opacity { enabled: !root._previewNavigating; NumberAnimation { duration: 200 } }
                                onSourceChanged: {
                                    previewHost._zoom = 1.0
                                    previewFlick.contentX = 0
                                    previewFlick.contentY = 0
                                }
                                onStatusChanged: {
                                    if (status === Image.Ready || status === Image.Error) {
                                        root._previewNavigating = false
                                        if (controller) controller.onPreviewStatusChanged()
                                    }
                                }
                            }

                            // Mouse-wheel zoom (physical scroll wheel, or Ctrl + trackpad scroll).
                            //
                            // acceptedDevices limits this handler to real wheel events so that
                            // plain two-finger trackpad scroll is left to the Flickable for panning.
                            // On macOS, Ctrl + two-finger scroll also reaches here (system zoom-
                            // scroll shortcut), which is a reasonable fallback for mouse users.
                            //
                            // Qt 6 delivers event.x/y in CONTENT coordinates (contentX + viewportX)
                            // when the WheelHandler is inside a Flickable.
                            // Correct cursor-anchor formula:
                            //   new_contentX = event.x * (factor − 1) + oldContentX
                            WheelHandler {
                                acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
                                acceptedModifiers: Qt.ControlModifier
                                onWheel: (event) => {
                                    if (event.phase === Qt.ScrollMomentum) { event.accepted = true; return }
                                    if (event.angleDelta.y === 0) return
                                    var step    = Math.pow(1.2, event.angleDelta.y / 120.0)
                                    var oldZoom = previewHost._zoom
                                    var newZoom = Math.max(1.0, Math.min(previewHost._maxZoom, oldZoom * step))
                                    if (newZoom === oldZoom) { event.accepted = true; return }
                                    var actualFactor = newZoom / oldZoom
                                    var oldContentX = previewFlick.contentX
                                    var oldContentY = previewFlick.contentY
                                    var newW = Math.max(previewFlick.width,  previewHost.width  * newZoom)
                                    var newH = Math.max(previewFlick.height, previewHost.height * newZoom)
                                    previewHost._zoom = newZoom
                                    previewFlick.contentX = Math.max(0,
                                        Math.min(event.x * (actualFactor - 1) + oldContentX, newW - previewFlick.width))
                                    previewFlick.contentY = Math.max(0,
                                        Math.min(event.y * (actualFactor - 1) + oldContentY, newH - previewFlick.height))
                                    event.accepted = true
                                }
                            }

                            // Double-click / double-tap resets zoom and pan to 1×.
                            // Must live inside the Flickable so it receives the press
                            // events that the Flickable otherwise consumes.
                            TapHandler {
                                onDoubleTapped: {
                                    previewHost._zoom = 1.0
                                    previewFlick.contentX = 0
                                    previewFlick.contentY = 0
                                }
                            }

                            // Right-click context menu
                            TapHandler {
                                acceptedButtons: Qt.RightButton
                                onTapped: (eventPoint) => {
                                    if (controller) controller.clearStatus()
                                    previewContextMenu.popup()
                                }
                            }
                        }

                        // Touchpad pinch-to-zoom — anchored at the pinch centroid.
                        // centroid.position is in previewHost (viewport) coordinates.
                        //
                        // grabPermissions: CanTakeOverFromHandlersOfDifferentType lets the
                        // PinchHandler steal the touch points from the Flickable as soon as a
                        // pinch is recognised, eliminating the startup delay.
                        //
                        // scaleAxis.minimum/maximum remove Qt's built-in scale dead-zone so
                        // zoom responds from the very first movement.
                        PinchHandler {
                            target: null
                            grabPermissions: PointerHandler.CanTakeOverFromHandlersOfDifferentType
                                           | PointerHandler.ApprovesTakeOverByHandlersOfSameType
                            scaleAxis.minimum:  0.001   // allow any pinch distance; zoom is clamped in code
                            scaleAxis.maximum: 99.0

                            // _prevScale tracks the PinchHandler.scale from the previous
                            // onScaleChanged tick so we can compute an incremental factor:
                            //   factor = scale / _prevScale
                            // Applying the *delta* each tick (rather than startZoom * scale)
                            // means there is no stale "start-scale" that can diverge between
                            // two separate gestures and cause a jump on the second pinch.
                            property real _prevScale: 1.0

                            onActiveChanged: {
                                if (active) {
                                    _prevScale = scale   // scale resets to 1.0 at gesture start
                                }
                            }
                            onScaleChanged: {
                                var factor      = scale / _prevScale
                                _prevScale      = scale
                                var oldZoom     = previewHost._zoom
                                var newZoom     = Math.max(1.0, Math.min(previewHost._maxZoom, oldZoom * factor))
                                if (newZoom === oldZoom) return
                                var actualFactor = newZoom / oldZoom
                                // centroid.position is in previewHost (viewport) coordinates.
                                var cx = centroid.position.x
                                var cy = centroid.position.y
                                var oldContentX = previewFlick.contentX
                                var oldContentY = previewFlick.contentY
                                var newW = Math.max(previewFlick.width,  previewHost.width  * newZoom)
                                var newH = Math.max(previewFlick.height, previewHost.height * newZoom)
                                previewHost._zoom = newZoom
                                previewFlick.contentX = Math.max(0,
                                    Math.min((oldContentX + cx) * actualFactor - cx, newW - previewFlick.width))
                                previewFlick.contentY = Math.max(0,
                                    Math.min((oldContentY + cy) * actualFactor - cy, newH - previewFlick.height))
                            }
                        }

                        // Zoom level badge
                        Rectangle {
                            anchors { bottom: parent.bottom; right: parent.right; margins: 8 }
                            width: previewZoomLabel.implicitWidth + 16
                            height: 22
                            radius: 4
                            color: Qt.rgba(0, 0, 0, 0.55)
                            visible: previewHost._zoom > 1.05
                            Label {
                                id: previewZoomLabel
                                anchors.centerIn: parent
                                text: Math.round(previewHost._zoom * 100) + "%"
                                font.pixelSize: 11
                                color: "#ffffff"
                            }
                        }

                        // Loading overlay — shown while the full preview / original
                        // image is decoding (full-resolution originals can take a
                        // few seconds, especially for raws and large JPEGs).
                        Rectangle {
                            id: previewLoadingOverlay
                            anchors.centerIn: parent
                            width: previewLoadingRow.implicitWidth + 24
                            height: previewLoadingRow.implicitHeight + 14
                            radius: 6
                            color: Qt.rgba(0, 0, 0, 0.55)
                            visible: opacity > 0.0
                            // Only show the overlay when loading the full original
                            // image — cached previews load quickly enough that an
                            // overlay would just flicker on screen.
                            opacity: (fullPreview.status === Image.Loading
                                      && controller && controller.useRawPreview) ? 1.0 : 0.0
                            Behavior on opacity { NumberAnimation { duration: 150 } }

                            Row {
                                id: previewLoadingRow
                                anchors.centerIn: parent
                                spacing: 8
                                BusyIndicator {
                                    width: 18; height: 18
                                    anchors.verticalCenter: parent.verticalCenter
                                    running: previewLoadingOverlay.visible
                                }
                                Label {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: qsTr("Loading original\u2026")
                                    font.pixelSize: 12
                                    color: "#ffffff"
                                }
                            }
                        }

                    }
                }
            }
        }

        // Bottom: details text + EXIF table
        SplitView {
            id: bottomSplit
            orientation: Qt.Horizontal
            SplitView.preferredHeight: 280
            SplitView.minimumHeight: 90
            handle: Rectangle {
                implicitWidth: 5
                color: SplitHandle.pressed ? root._accentColor : Material.dividerColor
            }

            // ── Details ───────────────────────────────────────────────────
            Rectangle {
                SplitView.preferredWidth: bottomSplit.width / 2
                SplitView.minimumWidth: 200
                color: Material.background
                clip: true

                ColumnLayout {
                    anchors.fill: parent
                    spacing: 0

                    // Panel header
                    Rectangle {
                        Layout.fillWidth: true
                        height: 30
                        color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.09)

                        RowLayout {
                            anchors { fill: parent; leftMargin: 10; rightMargin: 6 }
                            spacing: 4

                            FloatingBadge { text: qsTr("METADATA") }

                            Item { Layout.fillWidth: true }

                            Button {
                                flat: true
                                icon.name: "edit-find"
                                text: qsTr("Find")
                                font.pixelSize: 11
                                implicitHeight: 26
                                topInset: 0; bottomInset: 0
                                topPadding: 5; bottomPadding: 5
                                leftPadding: 8; rightPadding: 8
                                checkable: true
                                checked: root.findBarVisible
                                onClicked: {
                                    root.findBarVisible = !root.findBarVisible
                                    if (root.findBarVisible) { findField.forceActiveFocus(); findField.selectAll() }
                                }
                                ToolTip.text: qsTr("Find in metadata (Ctrl+F)")
                                ToolTip.visible: hovered
                            }
                        }
                    }

                    // Find bar row — below the header, not clipped by it
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: root.findBarVisible ? 42 : 0
                        visible: root.findBarVisible
                        color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.05)

                        RowLayout {
                            anchors { fill: parent; leftMargin: 8; rightMargin: 8 }
                            spacing: 4

                            TextField {
                                id: findField
                                Layout.fillWidth: true
                                implicitHeight: 32
                                placeholderText: qsTr("Find in metadata\u2026")
                                font.pixelSize: 12
                                Keys.onReturnPressed: controller.findNext(text)
                                Keys.onEscapePressed: root.findBarVisible = false
                            }

                            Button {
                                flat: true; text: "\u25b2"
                                implicitHeight: 32; implicitWidth: 32; font.pixelSize: 11
                                onClicked: controller.findPrev(findField.text)
                                ToolTip.text: qsTr("Previous match"); ToolTip.visible: hovered
                            }
                            Button {
                                flat: true; text: "\u25bc"
                                implicitHeight: 32; implicitWidth: 32; font.pixelSize: 11
                                onClicked: controller.findNext(findField.text)
                                ToolTip.text: qsTr("Next match"); ToolTip.visible: hovered
                            }
                        }
                    }

                    // OpenStreetMap link bar — visible when GPS coordinates are present
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: _geoLocationUrl !== "" ? 30 : 0
                        visible: _geoLocationUrl !== ""
                        color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.07)

                        RowLayout {
                            anchors { fill: parent; leftMargin: 10; rightMargin: 8 }
                            spacing: 6

                            Label {
                                text: "\ud83d\uddfa"
                                font.pixelSize: 13
                            }
                            Label {
                                text: qsTr("GPS location —")
                                font.pixelSize: 11
                                opacity: 0.65
                            }
                            Label {
                                text: qsTr("OpenStreetMap")
                                font.pixelSize: 11
                                color: Material.accent
                                font.underline: true
                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: controller.openUrl(_geoLocationUrl)
                                }
                                ToolTip.text: _geoLocationUrl
                                ToolTip.visible: osmLinkHover.hovered
                                HoverHandler { id: osmLinkHover }
                            }
                            Label {
                                text: "|"
                                font.pixelSize: 11
                                opacity: 0.35
                            }
                            Label {
                                text: qsTr("Google Maps")
                                font.pixelSize: 11
                                color: Material.accent
                                font.underline: true
                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: controller.openUrl(_geoGoogleMapsUrl)
                                }
                                ToolTip.text: _geoGoogleMapsUrl
                                ToolTip.visible: gmapsLinkHover.hovered
                                HoverHandler { id: gmapsLinkHover }
                            }
                            Label {
                                text: "|"
                                font.pixelSize: 11
                                opacity: 0.35
                            }
                            Label {
                                text: qsTr("GeoHack")
                                font.pixelSize: 11
                                color: Material.accent
                                font.underline: true
                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: controller.openUrl(_geoWikipediaUrl)
                                }
                                ToolTip.text: _geoWikipediaUrl
                                ToolTip.visible: wikiLinkHover.hovered
                                HoverHandler { id: wikiLinkHover }
                            }
                            Item { Layout.fillWidth: true }
                        }
                    }

                    Flickable {
                        id: detailsScrollView
                        objectName: "detailsScrollView"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        contentWidth: width
                        contentHeight: detailsEditLoader.item
                            ? detailsEditLoader.item.implicitHeight + detailsEditLoader.item.padding * 2
                            : 0
                        boundsBehavior: Flickable.StopAtBounds

                        ScrollBar.vertical: ScrollBar {
                            id: detailsVBar
                            policy: ScrollBar.AsNeeded
                        }

                        // The TextEdit is recreated on every detailsHtml change
                        // to defeat a Qt 6.10 RHI bug where TextEdit.RichText
                        // leaves stale (black) tiles after replacing a long
                        // document from a scrolled position. A fresh component
                        // instance has a clean layout cache.
                        property string detailsHtmlSnapshot: controller ? controller.detailsHtml : ""
                        onDetailsHtmlSnapshotChanged: {
                            detailsEditLoader.active = false
                            detailsEditLoader.active = true
                            contentY = 0
                        }

                        Loader {
                            id: detailsEditLoader
                            width: detailsScrollView.width
                            active: true
                            sourceComponent: detailsEditComponent
                        }

                        Component {
                            id: detailsEditComponent
                            TextEdit {
                                objectName: "detailsArea"
                                readOnly: true
                                selectByMouse: true
                                selectByKeyboard: true
                                persistentSelection: false
                                textFormat: TextEdit.RichText
                                text: detailsScrollView.detailsHtmlSnapshot
                                wrapMode: TextEdit.Wrap
                                font.family: root.monoFont
                                font.pixelSize: 12
                                color: Material.foreground
                                selectionColor: Material.accent
                                selectedTextColor: Material.background
                                width: detailsScrollView.width - padding * 2
                                x: padding
                                y: padding
                                property real padding: 8
                            }
                        }

                        Label {
                            anchors.centerIn: parent
                            visible: detailsScrollView.detailsHtmlSnapshot.length === 0
                            text: qsTr("Select an image to see metadata")
                            opacity: 0.4
                        }
                    }
                }

                Connections {
                    target: controller
                    function onFindScrollFractionChanged() {
                        Qt.callLater(function() {
                            detailsScrollView.contentY = controller.findScrollFraction
                                * Math.max(0, detailsScrollView.contentHeight - detailsScrollView.height)
                        })
                    }
                    function onGeoLocationUrlChanged() {
                        // Defer until after the ColumnLayout has finished its resize pass.
                        Qt.callLater(function() {
                            detailsScrollView.contentY = 0
                        })
                    }
                    function onDetailsHtmlChanged() {
                        detailsScrollView.contentY = 0
                    }
                }
            }

            // ── EXIF tags ─────────────────────────────────────────────────
            Rectangle {
                SplitView.fillWidth: true
                SplitView.minimumWidth: 180
                color: Material.background
                clip: true

                ColumnLayout {
                    anchors.fill: parent
                    spacing: 0

                    Rectangle {
                        Layout.fillWidth: true
                        height: 30
                        color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.09)

                        RowLayout {
                            anchors { fill: parent; leftMargin: 10; rightMargin: 10 }

                            FloatingBadge { text: qsTr("EXIF TAGS") }

                            Item { Layout.fillWidth: true }
                        }
                    }

                    ListView {
                        id: exifList
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        model: exifModel
                        ScrollBar.vertical: ScrollBar {}

                        delegate: Rectangle {
                            width: exifList.width
                            height: 32
                            color: index % 2 === 0 ? Material.background : Qt.darker(Material.background, 1.03)

                            RowLayout {
                                anchors { fill: parent; leftMargin: 8; rightMargin: 8 }
                                spacing: 8

                                Label {
                                    id: tagLabel
                                    text: model.tag
                                    Layout.preferredWidth: exifList.width * 0.42 - 16
                                    font.pixelSize: 11
                                    font.family: root.monoFont
                                    elide: Text.ElideRight
                                    ToolTip.text: model.tag
                                    ToolTip.visible: (tagHover ? tagHover.hovered : false) && truncated
                                    HoverHandler { id: tagHover }
                                }

                                Label {
                                    id: valueLabel
                                    readonly property string displayValue:
                                        root._demoMode &&
                                        (model.tag === "SourceFile" || model.tag === "System:Directory")
                                        ? qsTr("Sample library") : model.value
                                    text: displayValue
                                    Layout.fillWidth: true
                                    font.pixelSize: 11
                                    elide: Text.ElideRight
                                    opacity: 0.75
                                    ToolTip.text: displayValue
                                    ToolTip.visible: (valueHover ? valueHover.hovered : false) && truncated
                                    HoverHandler { id: valueHover }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // ── Browse tab ───────────────────────────────────────────────────────
    SplitView {
        id: browseSplit
        objectName: "browseContentViewport"
        anchors { top: mainTabBar.bottom; left: parent.left; right: parent.right; rightMargin: root.taggingPanelInset; bottom: parent.bottom }
        visible: !_isLocked && mainTabBar.currentIndex === root.browseTab
        orientation: Qt.Horizontal

        onVisibleChanged: { if (visible) controller.loadFolderTree() }
        handle: Rectangle {
            implicitWidth: 5
            color: SplitHandle.pressed ? root._accentColor : Material.dividerColor
        }

        // ── Folder tree ──────────────────────────────────────────────────
        Rectangle {
            SplitView.preferredWidth: 260
            SplitView.minimumWidth: 160
            SplitView.maximumWidth: 480
            color: Material.background
            clip: true

            ColumnLayout {
                anchors.fill: parent
                spacing: 0

                Rectangle {
                    Layout.fillWidth: true
                    height: 36
                    color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.09)

                    FloatingBadge {
                        anchors { left: parent.left; leftMargin: 10; verticalCenter: parent.verticalCenter }
                        text: qsTr("FOLDERS")
                    }

                    ToolButton {
                        anchors { right: parent.right; rightMargin: 2; verticalCenter: parent.verticalCenter }
                        text: "↻"
                        font.pixelSize: 16
                        implicitWidth: 30; implicitHeight: 30
                        opacity: 0.6
                        onClicked: controller.reloadFolderTree()
                        ToolTip.text: qsTr("Reload folder list")
                        ToolTip.visible: hovered
                        ToolTip.delay: 500
                    }
                }

                Item {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    visible: root._folderTree.length === 0

                    Label {
                        anchors.centerIn: parent
                        text: qsTr("No folders indexed yet")
                        opacity: 0.35; font.pixelSize: 12
                    }
                }

                ListView {
                    id: browseTreeList
                    objectName: "browseTreeList"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    visible: root._folderTree.length > 0
                    model: root._folderTree
                    ScrollBar.vertical: ScrollBar {}

                    delegate: Rectangle {
                        width: browseTreeList.width
                        height: 30
                        color: root._folderFilter === modelData.path
                               ? Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.12)
                               : "transparent"

                        Rectangle {
                            visible: root._folderFilter === modelData.path
                            x: 0; y: 4; width: 3; height: parent.height - 8; radius: 2
                            color: root._accentColor
                        }

                        RowLayout {
                            anchors { fill: parent; leftMargin: modelData.depth * 14 + 10; rightMargin: 8 }
                            spacing: 5

                            Label {
                                text: root._folderFilter === modelData.path ? "\ud83d\udcc2" : "\ud83d\udcc1"
                                font.pixelSize: 13
                            }

                            Label {
                                Layout.fillWidth: true
                                text: modelData.name
                                font.pixelSize: 12
                                font.weight: root._folderFilter === modelData.path ? Font.DemiBold : Font.Normal
                                color: root._folderFilter === modelData.path ? root._accentColor : Material.foreground
                                elide: Text.ElideRight
                            }

                            Rectangle {
                                visible: modelData.count > 0
                                height: 18; width: bcnt.implicitWidth + 10; radius: 9
                                color: root._folderFilter === modelData.path
                                       ? root._accentColor
                                       : Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.18)

                                Label {
                                    id: bcnt
                                    anchors.centerIn: parent
                                    text: modelData.count; font.pixelSize: 9
                                    color: root._folderFilter === modelData.path ? "white" : Material.foreground
                                }
                            }
                        }

                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: controller.browseFolder(modelData.path)
                        }
                    }
                }
            }
        }

        // ── Image list + preview + metadata ──────────────────────────────
        SplitView {
            id: browseContentSplit
            objectName: "browseContentSplit"
            SplitView.fillWidth: true
            orientation: Qt.Vertical
            opacity: root._browseJumpLoading ? 0.0 : 1.0
            enabled: !root._browseJumpLoading
            handle: Rectangle {
                implicitHeight: 5
                color: SplitHandle.pressed ? root._accentColor : Material.dividerColor
            }

            // Top: image list + preview
            SplitView {
                id: browseTopSplit
                SplitView.fillHeight: true
                orientation: Qt.Horizontal
                handle: Rectangle {
                    implicitWidth: 5
                    color: SplitHandle.pressed ? root._accentColor : Material.dividerColor
                }

            // Image list
            Rectangle {
                SplitView.preferredWidth: browseTopSplit.width / 2
                SplitView.minimumWidth: 260
                color: Material.background
                clip: true

                ColumnLayout {
                    anchors.fill: parent
                    spacing: 0

                    Rectangle {
                        Layout.fillWidth: true
                        height: 36
                        color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.09)

                        RowLayout {
                            anchors { fill: parent; leftMargin: 10; rightMargin: 10 }
                            FloatingBadge { text: qsTr("IMAGES") }
                            Item { Layout.fillWidth: true }

                            // "← Search" back button — returns to Search tab and restores position
                            Rectangle {
                                height: 22
                                width:  _backToSearchLabel.implicitWidth + 16
                                radius: 11
                                color: Qt.rgba(root._accentColor.r, root._accentColor.g,
                                               root._accentColor.b,
                                               _backToSearchArea.containsMouse ? 0.28 : 0.12)
                                border.color: Qt.rgba(root._accentColor.r, root._accentColor.g,
                                                      root._accentColor.b,
                                                      _backToSearchArea.containsMouse ? 0.6 : 0.35)
                                border.width: 1
                                Behavior on color { ColorAnimation { duration: 100 } }
                                ToolTip.text:    qsTr("Return to Search tab")
                                ToolTip.visible: _backToSearchArea.containsMouse
                                ToolTip.delay:   400

                                Label {
                                    id: _backToSearchLabel
                                    anchors.centerIn: parent
                                    text:           qsTr("\u2190 Search")
                                    font.pixelSize: 10
                                    color:          root._accentColor
                                }

                                MouseArea {
                                    id: _backToSearchArea
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape:  Qt.PointingHandCursor
                                    onClicked:    mainTabBar.currentIndex = root.searchTab
                                }
                            }

                            Label {
                                text: root._folderFilter !== ""
                                      ? root._totalResults + qsTr(" images")
                                      : qsTr("Select a folder")
                                font.pixelSize: 11; opacity: 0.6
                            }
                        }
                    }

                    // Empty-state hint
                    Item {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        visible: root._folderFilter === ""

                        Label {
                            anchors.centerIn: parent
                            text: qsTr("\u2190 Select a folder to browse images")
                            opacity: 0.35; font.pixelSize: 13
                        }
                    }

                    // Image list
                    ListView {
                        id: browseImageList
                        objectName: "browseImageList"
                        Keys.onPressed: function(event) {
                            root.navigateResultList(browseImageList, event, true)
                        }
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        // Keep a modest off-screen delegate cache for smooth
                        // scrolling. Page prefetching is driven by
                        // _maybeLoadNextBrowsePage on contentY.
                        cacheBuffer: root._browseRowHeight * 4
                        visible: root._folderFilter !== ""
                        focus: visible
                        activeFocusOnTab: true
                        model: root._folderFilter !== "" ? filteredSearchModel : null
                        currentIndex: controller ? controller.currentProxyResultRow : -1
                        highlightMoveDuration: 0
                        // Never let Qt auto-scroll to follow currentIndex.  All
                        // intentional scrolls go through _flushPendingBrowseScroll
                        // / positionViewAtIndex.
                        highlightFollowsCurrentItem: false
                        ScrollBar.vertical: ScrollBar {
                            policy: ScrollBar.AlwaysOn
                            width: 12
                            active: true
                        }

                        onVisibleChanged: { if (visible) forceActiveFocus() }
                        onContentYChanged: {
                            var previousContentY = root._lastBrowseContentY
                            root._lastBrowseContentY = contentY
                            if (root._suspendBrowsePrefetch) {
                                root._suspendBrowsePrefetch = false
                                return
                            }
                            if (!visible || count <= 0 || root._folderFilter === "")
                                return
                            if (contentY > previousContentY)
                                root._maybeLoadNextBrowsePage()
                        }
                        onCurrentIndexChanged: root._flushPendingBrowseScroll()
                        onCountChanged: {
                            root._flushPendingBrowseScroll()
                        }
                        onContentHeightChanged: root._flushPendingBrowseScroll()
                        onHeightChanged: root._flushPendingBrowseScroll()

                        delegate: Rectangle {
                            id: browseCardDelegate
                            width: browseImageList.width
                            height: root._browseRowHeight
                            color: "transparent"

                            readonly property bool _isSelected: ListView.isCurrentItem

                            readonly property string _sizeText: {
                                var bytes = model.fileSize || 0
                                if (bytes <= 0)  return ""
                                if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(1) + " GB"
                                if (bytes >= 1048576)    return (bytes / 1048576).toFixed(1) + " MB"
                                return Math.round(bytes / 1024) + " KB"
                            }
                            readonly property string _camera: model.camera ?? ""
                            readonly property string _date:   model.date   ?? ""
                            readonly property string _dims:   model.dims   ?? ""
                            readonly property string _lens:   model.lens   ?? ""
                            readonly property string _sha256: model.sha256 ?? ""

                            Rectangle {
                                anchors { fill: parent; leftMargin: 6; rightMargin: 6; topMargin: 3; bottomMargin: 3 }
                                radius: 7
                                color: _isSelected
                                       ? Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.12)
                                       : Material.background
                                border.color: _isSelected
                                              ? Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.45)
                                              : Material.dividerColor
                                border.width: 1
                            }

                            Rectangle {
                                x: 6; y: 12; width: 3; height: parent.height - 24; radius: 2
                                color: _isSelected ? root._accentColor : "transparent"
                            }

                            RowLayout {
                                anchors { fill: parent; leftMargin: 16; rightMargin: 14; topMargin: 10; bottomMargin: 10 }
                                spacing: 14

                                Image {
                                    Layout.preferredWidth: 182
                                    Layout.preferredHeight: 182
                                    source: model.thumbnailSource
                                    fillMode: Image.PreserveAspectFit
                                    smooth: true; asynchronous: true
                                }

                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Layout.fillHeight: true
                                    spacing: 0

                                    Label {
                                        Layout.fillWidth: true
                                        text: model.filename
                                        font.pixelSize: 13; font.weight: Font.DemiBold
                                        elide: Text.ElideRight
                                    }

                                    Item { height: 2 }

                                    Label {
                                        Layout.fillWidth: true
                                        text: root._demoMode ? qsTr("Sample library") : model.path
                                        font.pixelSize: 10; font.family: root.monoFont
                                        opacity: 0.45; elide: Text.ElideMiddle
                                    }

                                    Item { height: 8 }

                                    Rectangle {
                                        Layout.fillWidth: true; height: 1
                                        color: Material.dividerColor
                                    }

                                    Item { height: 6 }

                                    Repeater {
                                        model: [
                                            { label: qsTr("Camera"),     value: _camera   },
                                            { label: qsTr("Date"),       value: _date     },
                                            { label: qsTr("Dimensions"), value: _dims     },
                                            { label: qsTr("Exposure"),   value: _lens     },
                                            { label: qsTr("File size"),  value: _sizeText },
                                            { label: qsTr("SHA-256"),    value: _sha256   },
                                        ]
                                        delegate: RowLayout {
                                            visible: modelData.value !== ""
                                            Layout.fillWidth: true
                                            spacing: 8
                                            Label {
                                                text: modelData.label
                                                font.pixelSize: 10; opacity: 0.45
                                                Layout.preferredWidth: 68
                                            }
                                            Label {
                                                text: modelData.value
                                                font.pixelSize: 11
                                                Layout.fillWidth: true
                                                elide: Text.ElideRight
                                            }
                                        }
                                    }

                                    Item { Layout.fillHeight: true }
                                }
                            }

                            MouseArea {
                                anchors.fill: parent
                                acceptedButtons: Qt.LeftButton
                                onClicked: {
                                    controller.selectResult(index)
                                }
                                onDoubleClicked: (mouse) => {
                                    if (mouse.x > 200) controller.openFolder(model.path)
                                    else               controller.openImage(model.path)
                                }
                            }

                            // Selection checkbox — bottom-right corner, above MouseArea
                            CheckBox {
                                anchors {
                                    right: parent.right
                                    bottom: parent.bottom
                                    rightMargin: 14
                                    bottomMargin: 4
                                }
                                z: 2
                                checked: model.checked
                                padding: 4
                                onToggled: controller.toggleChecked(index)
                                ToolTip.text: checked ? qsTr("Deselect image") : qsTr("Select image")
                                ToolTip.visible: hovered
                                ToolTip.delay: 600
                            }
                        }

                        onAtYEndChanged: {
                            if (atYEnd && count > 0) controller.loadMore()
                        }
                    }
                }
            }

            // Preview
            Rectangle {
                SplitView.fillWidth: true
                SplitView.minimumWidth: 200
                color: Material.background
                clip: true

                ColumnLayout {
                    anchors.fill: parent
                    spacing: 0

                    Rectangle {
                        Layout.fillWidth: true
                        height: 30
                        color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.09)

                        FloatingBadge {
                            anchors { left: parent.left; leftMargin: 10; verticalCenter: parent.verticalCenter }
                            text: qsTr("PREVIEW")
                        }

                        // Copy to clipboard button
                        Rectangle {
                            id: copyToClipboardBtn2
                            anchors {
                                right: browseFindSimilarButton.visible ? browseFindSimilarButton.left : savePreviewBtn2.left
                                rightMargin: 6
                                verticalCenter: parent.verticalCenter
                            }
                            width: copyToClipboardLabel2.implicitWidth + 28
                            height: 22
                            radius: 11
                            color: Qt.rgba(0, 0, 0, copyBtnArea2.containsMouse ? 0.75 : 0.45)
                            border.color: Qt.rgba(1, 1, 1, 0.25)
                            border.width: 1
                            visible: _selectedImageSource !== ""
                            opacity: copyBtnArea2.containsMouse ? 1.0 : 0.5
                            Behavior on color { ColorAnimation { duration: 120 } }
                            Behavior on opacity { NumberAnimation { duration: 120 } }

                            Label {
                                id: copyToClipboardLabel2
                                anchors.centerIn: parent
                                text: qsTr("Copy")
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                                color: "#ffffff"
                            }

                            MouseArea {
                                id: copyBtnArea2
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: { if (controller) controller.copyPreviewToClipboard() }
                            }

                            ToolTip.text: qsTr("Copy preview image to clipboard")
                            ToolTip.visible: copyBtnArea2.containsMouse
                            ToolTip.delay: 400
                        }

                        FindSimilarButton {
                            id: browseFindSimilarButton
                            objectName: "browseFindSimilarButton"
                            anchors { right: savePreviewBtn2.left; rightMargin: 4; verticalCenter: parent.verticalCenter }
                            visible: root._aiEnabled && root._selectedImageSource !== ""
                                     && root._featureController.canSearchByPreview
                            compact: parent.width < 370
                            onClicked: {
                                const imageId = root._featureController.previewImageSearchId()
                                if (imageId <= 0)
                                    return
                                mainTabBar.currentIndex = root.searchTab
                                root._findSimilar(imageId)
                            }
                        }

                        // ── Save preview button ───────────────────────────
                        Rectangle {
                            id: savePreviewBtn2
                            anchors {
                                right: saveOriginalBtn2.left
                                rightMargin: 4
                                verticalCenter: parent.verticalCenter
                            }
                            width: 26; height: 22; radius: 11
                            color: Qt.rgba(0, 0, 0, savePreviewBtnArea2.containsMouse ? 0.75 : 0.45)
                            border.color: Qt.rgba(1, 1, 1, 0.25)
                            border.width: 1
                            visible: _selectedImageSource !== ""
                            opacity: savePreviewBtnArea2.containsMouse ? 1.0 : 0.5
                            Behavior on color { ColorAnimation { duration: 120 } }
                            Behavior on opacity { NumberAnimation { duration: 120 } }
                            Label {
                                anchors.centerIn: parent
                                text: "\u2913"
                                font.pixelSize: 13
                                color: "#ffffff"
                            }
                            MouseArea {
                                id: savePreviewBtnArea2
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: { savePreviewDialog.currentFile = _suggestedPreviewUrl(); savePreviewDialog.open() }
                            }
                            ToolTip.text: qsTr("Save preview image as\u2026")
                            ToolTip.visible: savePreviewBtnArea2.containsMouse
                            ToolTip.delay: 400
                        }

                        // ── Save original button ──────────────────────────
                        Rectangle {
                            id: saveOriginalBtn2
                            anchors {
                                right: previewSourceToggle2.visible ? previewSourceToggle2.left : parent.right
                                rightMargin: previewSourceToggle2.visible ? 4 : 8
                                verticalCenter: parent.verticalCenter
                            }
                            width: 26; height: 22; radius: 11
                            color: Qt.rgba(0, 0, 0, saveOriginalBtnArea2.containsMouse ? 0.75 : 0.45)
                            border.color: Qt.rgba(1, 1, 1, 0.25)
                            border.width: 1
                            visible: _selectedImageSource !== ""
                            opacity: saveOriginalBtnArea2.containsMouse ? 1.0 : 0.5
                            Behavior on color { ColorAnimation { duration: 120 } }
                            Behavior on opacity { NumberAnimation { duration: 120 } }
                            Label {
                                anchors.centerIn: parent
                                text: "\u2913"
                                font.pixelSize: 13
                                color: "#ff9800"
                            }
                            MouseArea {
                                id: saveOriginalBtnArea2
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: { saveOriginalDialog.currentFile = _suggestedOriginalUrl(); saveOriginalDialog.open() }
                            }
                            ToolTip.text: qsTr("Save original file as\u2026")
                            ToolTip.visible: saveOriginalBtnArea2.containsMouse
                            ToolTip.delay: 400
                        }

                        // Preview / Raw source toggle
                        Rectangle {
                            id: previewSourceToggle2
                            anchors { right: parent.right; rightMargin: 8; verticalCenter: parent.verticalCenter }
                            width: previewSourceLabel2.implicitWidth + 28
                            height: 22
                            radius: 11
                            color: Qt.rgba(0, 0, 0, sourceToggleArea2.containsMouse ? 0.75 : 0.45)
                            border.color: Qt.rgba(1, 1, 1, 0.25)
                            border.width: 1
                            visible: _selectedImageSource !== "" && controller && controller.selectedHasPreview
                            opacity: sourceToggleArea2.containsMouse ? 1.0 : 0.5
                            Behavior on color { ColorAnimation { duration: 120 } }
                            Behavior on opacity { NumberAnimation { duration: 120 } }

                            Row {
                                anchors.centerIn: parent
                                spacing: 6
                                Rectangle {
                                    width: 8; height: 8; radius: 4
                                    anchors.verticalCenter: parent.verticalCenter
                                    color: (controller && controller.useRawPreview) ? "#ff9800" : "#4caf50"
                                }
                                Label {
                                    id: previewSourceLabel2
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: (controller && controller.useRawPreview) ? qsTr("Show Preview") : qsTr("Show Original")
                                    font.pixelSize: 11
                                    font.weight: Font.DemiBold
                                    color: "#ffffff"
                                }
                            }

                            MouseArea {
                                id: sourceToggleArea2
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: {
                                    if (controller)
                                        controller.setUseRawPreview(!controller.useRawPreview)
                                }
                            }

                            ToolTip.text: (controller && controller.useRawPreview)
                                          ? qsTr("Showing full-resolution source. Click to use cached preview.")
                                          : qsTr("Showing cached preview. Click to load the full-resolution source.")
                            ToolTip.visible: sourceToggleArea2.containsMouse
                            ToolTip.delay: 400
                        }
                    }

                    // Preview: show cached thumbnail instantly as placeholder,
                    // then fade in the full image once it has loaded.
                    // Wheel/pinch to zoom · drag/swipe to pan · double-click/tap to reset.
                    Item {
                        id: previewHost2
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true

                        property real _zoom: 1.0
                        readonly property real _maxZoom: 16.0

                        Flickable {
                            id: previewFlick2
                            anchors.fill: parent
                            contentWidth:  Math.max(width,  previewHost2.width  * previewHost2._zoom)
                            contentHeight: Math.max(height, previewHost2.height * previewHost2._zoom)
                            boundsBehavior: Flickable.StopAtBounds
                            clip: true

                            Image {
                                width:  previewFlick2.contentWidth
                                height: previewFlick2.contentHeight
                                source: _selectedThumbSource
                                fillMode: Image.PreserveAspectFit
                                smooth: true
                                visible: _selectedThumbSource !== "" && fullPreview2.status !== Image.Ready
                            }

                            Image {
                                id: fullPreview2
                                objectName: "fullPreview2"
                                property int loadStatus: status
                                width:  previewFlick2.contentWidth
                                height: previewFlick2.contentHeight
                                source: _selectedImageSource
                                fillMode: Image.PreserveAspectFit
                                smooth: true; asynchronous: true; cache: false
                                opacity: status === Image.Ready ? 1.0 : 0.0
                                Behavior on opacity { NumberAnimation { duration: 150 } }
                                onSourceChanged: {
                                    previewHost2._zoom = 1.0
                                    previewFlick2.contentX = 0
                                    previewFlick2.contentY = 0
                                }
                                onStatusChanged: {
                                    if (status === Image.Ready || status === Image.Error)
                                        if (controller) controller.onPreviewStatusChanged()
                                }
                            }

                            WheelHandler {
                                acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
                                acceptedModifiers: Qt.ControlModifier
                                onWheel: (event) => {
                                    if (event.phase === Qt.ScrollMomentum) { event.accepted = true; return }
                                    if (event.angleDelta.y === 0) return
                                    var step    = Math.pow(1.2, event.angleDelta.y / 120.0)
                                    var oldZoom = previewHost2._zoom
                                    var newZoom = Math.max(1.0, Math.min(previewHost2._maxZoom, oldZoom * step))
                                    if (newZoom === oldZoom) { event.accepted = true; return }
                                    var actualFactor = newZoom / oldZoom
                                    var oldContentX = previewFlick2.contentX
                                    var oldContentY = previewFlick2.contentY
                                    var newW = Math.max(previewFlick2.width,  previewHost2.width  * newZoom)
                                    var newH = Math.max(previewFlick2.height, previewHost2.height * newZoom)
                                    previewHost2._zoom = newZoom
                                    previewFlick2.contentX = Math.max(0,
                                        Math.min(event.x * (actualFactor - 1) + oldContentX, newW - previewFlick2.width))
                                    previewFlick2.contentY = Math.max(0,
                                        Math.min(event.y * (actualFactor - 1) + oldContentY, newH - previewFlick2.height))
                                    event.accepted = true
                                }
                            }

                            // Double-click / double-tap resets zoom and pan to 1×.
                            // Must live inside the Flickable so it receives the press
                            // events that the Flickable otherwise consumes.
                            TapHandler {
                                onDoubleTapped: {
                                    previewHost2._zoom = 1.0
                                    previewFlick2.contentX = 0
                                    previewFlick2.contentY = 0
                                }
                            }

                            // Right-click context menu
                            TapHandler {
                                acceptedButtons: Qt.RightButton
                                onTapped: (eventPoint) => {
                                    if (controller) controller.clearStatus()
                                    previewContextMenu.popup()
                                }
                            }
                        }

                        PinchHandler {
                            target: null
                            grabPermissions: PointerHandler.CanTakeOverFromHandlersOfDifferentType
                                           | PointerHandler.ApprovesTakeOverByHandlersOfSameType
                            scaleAxis.minimum:  0.001
                            scaleAxis.maximum: 99.0

                            property real _prevScale: 1.0

                            onActiveChanged: {
                                if (active) {
                                    _prevScale = scale
                                }
                            }
                            onScaleChanged: {
                                var factor      = scale / _prevScale
                                _prevScale      = scale
                                var oldZoom     = previewHost2._zoom
                                var newZoom     = Math.max(1.0, Math.min(previewHost2._maxZoom, oldZoom * factor))
                                if (newZoom === oldZoom) return
                                var actualFactor = newZoom / oldZoom
                                var cx = centroid.position.x
                                var cy = centroid.position.y
                                var oldContentX = previewFlick2.contentX
                                var oldContentY = previewFlick2.contentY
                                var newW = Math.max(previewFlick2.width,  previewHost2.width  * newZoom)
                                var newH = Math.max(previewFlick2.height, previewHost2.height * newZoom)
                                previewHost2._zoom = newZoom
                                previewFlick2.contentX = Math.max(0,
                                    Math.min((oldContentX + cx) * actualFactor - cx, newW - previewFlick2.width))
                                previewFlick2.contentY = Math.max(0,
                                    Math.min((oldContentY + cy) * actualFactor - cy, newH - previewFlick2.height))
                            }
                        }

                        Rectangle {
                            anchors { bottom: parent.bottom; right: parent.right; margins: 8 }
                            width: previewZoomLabel2.implicitWidth + 16
                            height: 22
                            radius: 4
                            color: Qt.rgba(0, 0, 0, 0.55)
                            visible: previewHost2._zoom > 1.05
                            Label {
                                id: previewZoomLabel2
                                anchors.centerIn: parent
                                text: Math.round(previewHost2._zoom * 100) + "%"
                                font.pixelSize: 11
                                color: "#ffffff"
                            }
                        }

                        // Loading overlay — shown while the full preview /
                        // original image is decoding.
                        Rectangle {
                            id: previewLoadingOverlay2
                            anchors.centerIn: parent
                            width: previewLoadingRow2.implicitWidth + 24
                            height: previewLoadingRow2.implicitHeight + 14
                            radius: 6
                            color: Qt.rgba(0, 0, 0, 0.55)
                            visible: opacity > 0.0
                            opacity: (fullPreview2.status === Image.Loading
                                      && controller && controller.useRawPreview) ? 1.0 : 0.0
                            Behavior on opacity { NumberAnimation { duration: 150 } }

                            Row {
                                id: previewLoadingRow2
                                anchors.centerIn: parent
                                spacing: 8
                                BusyIndicator {
                                    width: 18; height: 18
                                    anchors.verticalCenter: parent.verticalCenter
                                    running: previewLoadingOverlay2.visible
                                }
                                Label {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: qsTr("Loading original\u2026")
                                    font.pixelSize: 12
                                    color: "#ffffff"
                                }
                            }
                        }
                    }
                }
            }
            } // browseTopSplit

            // ── Bottom: metadata + EXIF tags ─────────────────────────────
            SplitView {
                id: browseBottomSplit
                orientation: Qt.Horizontal
                SplitView.preferredHeight: 280
                SplitView.minimumHeight: 90
                handle: Rectangle {
                    implicitWidth: 5
                    color: SplitHandle.pressed ? root._accentColor : Material.dividerColor
                }

                // ── Metadata ─────────────────────────────────────────────
                Rectangle {
                    SplitView.preferredWidth: browseBottomSplit.width / 2
                    SplitView.minimumWidth: 200
                    color: Material.background
                    clip: true

                    ColumnLayout {
                        anchors.fill: parent
                        spacing: 0

                        Rectangle {
                            Layout.fillWidth: true
                            height: 30
                            color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.09)

                            RowLayout {
                                anchors { fill: parent; leftMargin: 10; rightMargin: 6 }
                                spacing: 4

                                FloatingBadge { text: qsTr("METADATA") }

                                Item { Layout.fillWidth: true }

                                Button {
                                    flat: true
                                    icon.name: "edit-find"
                                    text: qsTr("Find")
                                    font.pixelSize: 11
                                    implicitHeight: 26
                                    topInset: 0; bottomInset: 0
                                    topPadding: 5; bottomPadding: 5
                                    leftPadding: 8; rightPadding: 8
                                    checkable: true
                                    checked: root.browseFindBarVisible
                                    onClicked: {
                                        root.browseFindBarVisible = !root.browseFindBarVisible
                                        if (root.browseFindBarVisible) { browseFindField.forceActiveFocus(); browseFindField.selectAll() }
                                    }
                                    ToolTip.text: qsTr("Find in metadata (Ctrl+F)")
                                    ToolTip.visible: hovered
                                }
                            }
                        }

                        // Find bar
                        Rectangle {
                            Layout.fillWidth: true
                            implicitHeight: root.browseFindBarVisible ? 42 : 0
                            visible: root.browseFindBarVisible
                            color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.05)

                            RowLayout {
                                anchors { fill: parent; leftMargin: 8; rightMargin: 8 }
                                spacing: 4

                                TextField {
                                    id: browseFindField
                                    Layout.fillWidth: true
                                    implicitHeight: 32
                                    placeholderText: qsTr("Find in metadata\u2026")
                                    font.pixelSize: 12
                                    Keys.onReturnPressed: controller.findNext(text)
                                    Keys.onEscapePressed: root.browseFindBarVisible = false
                                }

                                Button {
                                    flat: true; text: "\u25b2"
                                    implicitHeight: 32; implicitWidth: 32; font.pixelSize: 11
                                    onClicked: controller.findPrev(browseFindField.text)
                                    ToolTip.text: qsTr("Previous match"); ToolTip.visible: hovered
                                }
                                Button {
                                    flat: true; text: "\u25bc"
                                    implicitHeight: 32; implicitWidth: 32; font.pixelSize: 11
                                    onClicked: controller.findNext(browseFindField.text)
                                    ToolTip.text: qsTr("Next match"); ToolTip.visible: hovered
                                }
                            }
                        }

                        // GPS location bar
                        Rectangle {
                            Layout.fillWidth: true
                            implicitHeight: _geoLocationUrl !== "" ? 30 : 0
                            visible: _geoLocationUrl !== ""
                            color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.07)

                            RowLayout {
                                anchors { fill: parent; leftMargin: 10; rightMargin: 8 }
                                spacing: 6

                                Label { text: "\ud83d\uddfa"; font.pixelSize: 13 }
                                Label {
                                    text: qsTr("GPS location —")
                                    font.pixelSize: 11; opacity: 0.65
                                }
                                Label {
                                    text: qsTr("OpenStreetMap")
                                    font.pixelSize: 11
                                    color: Material.accent
                                    font.underline: true
                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: controller.openUrl(_geoLocationUrl)
                                    }
                                    ToolTip.text: _geoLocationUrl
                                    ToolTip.visible: browseOsmLinkHover.hovered
                                    HoverHandler { id: browseOsmLinkHover }
                                }
                                Label { text: "|"; font.pixelSize: 11; opacity: 0.35 }
                                Label {
                                    text: qsTr("Google Maps")
                                    font.pixelSize: 11
                                    color: Material.accent
                                    font.underline: true
                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: controller.openUrl(_geoGoogleMapsUrl)
                                    }
                                    ToolTip.text: _geoGoogleMapsUrl
                                    ToolTip.visible: browseGmapsLinkHover.hovered
                                    HoverHandler { id: browseGmapsLinkHover }
                                }
                                Label { text: "|"; font.pixelSize: 11; opacity: 0.35 }
                                Label {
                                    text: qsTr("GeoHack")
                                    font.pixelSize: 11
                                    color: Material.accent
                                    font.underline: true
                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: controller.openUrl(_geoWikipediaUrl)
                                    }
                                    ToolTip.text: _geoWikipediaUrl
                                    ToolTip.visible: browseWikiLinkHover.hovered
                                    HoverHandler { id: browseWikiLinkHover }
                                }
                                Item { Layout.fillWidth: true }
                            }
                        }

                        Flickable {
                            id: browseDetailsScrollView
                            objectName: "browseDetailsScrollView"
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            clip: true
                            contentWidth: width
                            contentHeight: browseDetailsEditLoader.item
                                ? browseDetailsEditLoader.item.implicitHeight + browseDetailsEditLoader.item.padding * 2
                                : 0
                            boundsBehavior: Flickable.StopAtBounds

                            ScrollBar.vertical: ScrollBar {
                                id: browseDetailsVBar
                                policy: ScrollBar.AsNeeded
                            }

                            property string detailsHtmlSnapshot: controller ? controller.detailsHtml : ""
                            onDetailsHtmlSnapshotChanged: {
                                browseDetailsEditLoader.active = false
                                browseDetailsEditLoader.active = true
                                contentY = 0
                            }

                            Loader {
                                id: browseDetailsEditLoader
                                width: browseDetailsScrollView.width
                                active: true
                                sourceComponent: browseDetailsEditComponent
                            }

                            Component {
                                id: browseDetailsEditComponent
                                TextEdit {
                                    objectName: "browseDetailsArea"
                                    readOnly: true
                                    selectByMouse: true
                                    selectByKeyboard: true
                                    persistentSelection: false
                                    textFormat: TextEdit.RichText
                                    text: browseDetailsScrollView.detailsHtmlSnapshot
                                    wrapMode: TextEdit.Wrap
                                    font.family: root.monoFont
                                    font.pixelSize: 12
                                    color: Material.foreground
                                    selectionColor: Material.accent
                                    selectedTextColor: Material.background
                                    width: browseDetailsScrollView.width - padding * 2
                                    x: padding
                                    y: padding
                                    property real padding: 8
                                }
                            }

                            Label {
                                anchors.centerIn: parent
                                visible: browseDetailsScrollView.detailsHtmlSnapshot.length === 0
                                text: qsTr("Select an image to see metadata")
                                opacity: 0.4
                            }
                        }
                    }

                    Connections {
                        target: controller
                        function onFindScrollFractionChanged() {
                            Qt.callLater(function() {
                                browseDetailsScrollView.contentY = controller.findScrollFraction
                                    * Math.max(0, browseDetailsScrollView.contentHeight - browseDetailsScrollView.height)
                            })
                        }
                        function onGeoLocationUrlChanged() {
                            Qt.callLater(function() {
                                browseDetailsScrollView.contentY = 0
                            })
                        }
                        function onDetailsHtmlChanged() {
                            browseDetailsScrollView.contentY = 0
                        }
                    }
                }

                // ── EXIF tags ─────────────────────────────────────────────
                Rectangle {
                    SplitView.fillWidth: true
                    SplitView.minimumWidth: 180
                    color: Material.background
                    clip: true

                    ColumnLayout {
                        anchors.fill: parent
                        spacing: 0

                        Rectangle {
                            Layout.fillWidth: true
                            height: 30
                            color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.09)

                            RowLayout {
                                anchors { fill: parent; leftMargin: 10; rightMargin: 10 }

                                FloatingBadge { text: qsTr("EXIF TAGS") }

                                Item { Layout.fillWidth: true }
                            }
                        }

                        ListView {
                            id: browseExifList
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            clip: true
                            model: exifModel
                            ScrollBar.vertical: ScrollBar {}

                            delegate: Rectangle {
                                width: browseExifList.width
                                height: 32
                                color: index % 2 === 0 ? Material.background : Qt.darker(Material.background, 1.03)

                                RowLayout {
                                    anchors { fill: parent; leftMargin: 8; rightMargin: 8 }
                                    spacing: 8

                                    Label {
                                        id: browseTagLabel
                                        text: model.tag
                                        Layout.preferredWidth: browseExifList.width * 0.42 - 16
                                        font.pixelSize: 11
                                        font.family: root.monoFont
                                        elide: Text.ElideRight
                                        ToolTip.text: model.tag
                                        ToolTip.visible: (browseTagHover ? browseTagHover.hovered : false) && truncated
                                        HoverHandler { id: browseTagHover }
                                    }

                                    Label {
                                        id: browseValueLabel
                                        readonly property string displayValue:
                                            root._demoMode &&
                                            (model.tag === "SourceFile" || model.tag === "System:Directory")
                                            ? qsTr("Sample library") : model.value
                                        text: displayValue
                                        Layout.fillWidth: true
                                        font.pixelSize: 11
                                        elide: Text.ElideRight
                                        opacity: 0.75
                                        ToolTip.text: displayValue
                                        ToolTip.visible: (browseValueHover ? browseValueHover.hovered : false) && truncated
                                        HoverHandler { id: browseValueHover }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // ── Folders tab ──────────────────────────────────────────────────────
    FoldersPanel {
        id: indexedFoldersPage
        anchors { top: mainTabBar.bottom; left: parent.left; right: parent.right; bottom: parent.bottom }
        visible: !_isLocked && mainTabBar.currentIndex === root.indexedFoldersTab
        demoMode: root._demoMode
    }

    // ── Sets tab ─────────────────────────────────────────────────────────
    SetsPage {
        id: setsPage
        anchors { top: mainTabBar.bottom; left: parent.left; right: parent.right; rightMargin: root.taggingPanelInset; bottom: parent.bottom }
        visible: !_isLocked && mainTabBar.currentIndex === root.setsTab
        appController: controller
        accentColor: root._accentColor
        onTaggingRequested: taggingDrawer.opened ? taggingDrawer.close() : taggingDrawer.openTaggingPanel()
        onRestoreHybridSearch: (setId) => {
            mainTabBar.currentIndex = root.searchTab
            Qt.callLater(function() {
                if (controller.restoreHybridSearchFromImageSet(setId)) {
                    root._aiSearchMode = false
                    root._aiSearchPrecision = controller.hybridPrecision
                    searchToolbar.queryText = controller.hybridQuery
                }
            })
        }
        onOpenImageInSearch: (setId, imageId) => {
            mainTabBar.currentIndex = root.searchTab
            Qt.callLater(function() {
                searchToolbar.queryText = ""
                root._aiSearchMode = false
                root._restoreSearchPosition = true
                root._searchRestoreAttempts = 0
                controller.openImageSetMemberInSearch(setId, imageId)
            })
        }
    }

    DuplicatesPage {
        id: duplicatesPage
        anchors { top: mainTabBar.bottom; left: parent.left; right: parent.right; bottom: parent.bottom }
        visible: !root._isLocked && mainTabBar.currentIndex === root.duplicatesTab
        duplicateController: root._duplicates
        appController: root._featureController
        appSettings: root._featureSettings
        onOpenRecycleBinRequested: mainTabBar.currentIndex = root.recycleBinTab
    }

    RecycleBinPage {
        id: recycleBinPage
        anchors { top: mainTabBar.bottom; left: parent.left; right: parent.right; bottom: parent.bottom }
        visible: !root._isLocked && mainTabBar.currentIndex === root.recycleBinTab
        binController: root._featureController?.recycleBin ?? null
    }

    DerivativeExportPage {
        anchors { top: mainTabBar.bottom; left: parent.left; right: parent.right; bottom: parent.bottom }
        visible: !root._isLocked && mainTabBar.currentIndex === root.derivativeExportTab
        appSettings: settingsModel
    }

    // ── Settings tab ─────────────────────────────────────────────────────
    Item {
        anchors { top: mainTabBar.bottom; left: parent.left; right: parent.right; bottom: parent.bottom }
        visible: !_isLocked && mainTabBar.currentIndex === root.settingsTab

        ScrollView {
            id: settingsScroll
            objectName: "settingsScrollView"
            anchors.fill: parent
            contentWidth: parent.width
            clip: true

            ColumnLayout {
                width: parent.width
                anchors.leftMargin: 0
                spacing: 0

                // ── Page heading ─────────────────────────────────────────
                Rectangle {
                    Layout.fillWidth: true
                    height: 48
                    color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.07)

                    FloatingBadge {
                        anchors { left: parent.left; leftMargin: 40; verticalCenter: parent.verticalCenter }
                        text: qsTr("SETTINGS")
                    }
                }

                // ── Content area ─────────────────────────────────────────
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.leftMargin: 40
                    Layout.rightMargin: 40
                    Layout.topMargin: 28
                    spacing: 0

                    Label {
                        text: qsTr("Duplicates")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Flow {
                        objectName: "duplicateScopeSettings"
                        Layout.fillWidth: true
                        spacing: 6
                        Label {
                            readonly property bool bySets: root.duplicateSettings.scopeMode === "sets"
                            readonly property var paths: root.duplicateSettings.scopePaths
                            readonly property var sets: root.duplicateSettings.scopeSets || []
                            text: bySets
                                  ? (sets.length === 0 ? qsTr("Default scope: all sets")
                                     : qsTr("Default scope: %1 sets").arg(sets.length))
                                  : (paths.length === 0 ? qsTr("Default scope: all folders")
                                     : qsTr("Default scope: %1 folders").arg(paths.length))
                        }
                        Button {
                            text: qsTr("Configure default scope…")
                            onClicked: mainTabBar.currentIndex = root.duplicatesTab
                        }
                    }
                    Flow {
                        objectName: "duplicateDetectionSettings"
                        Layout.fillWidth: true
                        spacing: 6
                        CheckBox {
                            objectName: "duplicateExactSetting"
                            text: qsTr("Exact copies")
                            checked: root.duplicateSettings.exact
                            onClicked: {
                                root._setDuplicateSetting("exact", checked)
                                checked = Qt.binding(function() { return root.duplicateSettings.exact })
                            }
                        }
                        CheckBox {
                            text: qsTr("Likely versions")
                            checked: root.duplicateSettings.likely
                            onClicked: {
                                root._setDuplicateSetting("likely", checked)
                                checked = Qt.binding(function() { return root.duplicateSettings.likely })
                            }
                        }
                        ComboBox {
                            objectName: "settingsDuplicateLikelyPrecision"
                            implicitContentWidthPolicy: ComboBox.WidestTextWhenCompleted
                            model: root.likelyPrecisionLabels
                            currentIndex: Math.max(0, root.likelyPrecisionKeys.indexOf(root.duplicateSettings.likelyPrecision))
                            enabled: root.duplicateSettings.likely && !root._duplicatesBusy
                            onActivated: root._setDuplicateSetting("likelyPrecision", root.likelyPrecisionKeys[currentIndex])
                        }
                        CheckBox {
                            text: qsTr("Visual matches (local AI)")
                            checked: root.duplicateSettings.visual
                            onClicked: {
                                root._setDuplicateSetting("visual", checked)
                                checked = Qt.binding(function() { return root.duplicateSettings.visual })
                            }
                        }
                        ComboBox {
                            objectName: "settingsDuplicateVisualPrecision"
                            implicitContentWidthPolicy: ComboBox.WidestTextWhenCompleted
                            model: root.visualPrecisionLabels
                            currentIndex: Math.max(0, root.visualPrecisionKeys.indexOf(root.duplicateSettings.visualPrecision))
                            onActivated: root._setDuplicateSetting("visualPrecision", root.visualPrecisionKeys[currentIndex])
                        }
                    }
                    Flow {
                        objectName: "duplicateNeighborSettings"
                        Layout.fillWidth: true
                        Layout.bottomMargin: 12
                        spacing: 6
                        Label { text: qsTr("Nearest-neighbor candidates") }
                        SpinBox {
                            id: duplicateNeighborSpinBox
                            objectName: "settingsDuplicateNearestNeighbors"
                            from: 1
                            to: 1000
                            value: root.duplicateSettings.nearestNeighbors
                            enabled: root.duplicateSettings.visual
                                && !root._duplicatesBusy
                            onValueModified: {
                                root._setDuplicateSetting("nearestNeighbors", value)
                                value = Qt.binding(function() { return root.duplicateSettings.nearestNeighbors })
                            }
                        }
                        Label {
                            Layout.fillWidth: true
                            visible: root.duplicateSettings.visual
                            wrapMode: Text.Wrap
                            text: qsTr("Distinct candidate images per query image considered before applying the similarity threshold.")
                        }
                    }
                    Flow {
                        objectName: "duplicateKeeperSettings"
                        Layout.fillWidth: true
                        Layout.bottomMargin: 12
                        spacing: 6
                        Label { text: qsTr("Preferred exact keeper folder:") }
                        ComboBox {
                            model: [qsTr("None")].concat(root._searchFolderList.map(function(folder) { return folder.name }))
                            currentIndex: {
                                var path = root.duplicateSettings.preferredFolder
                                for (var i = 0; i < root._searchFolderList.length; ++i)
                                    if (root._searchFolderList[i].path === path) return i + 1
                                return 0
                            }
                            onActivated: root._setDuplicateSetting(
                                "preferredFolder", currentIndex ? root._searchFolderList[currentIndex - 1].path : "")
                        }
                    }
                    Label {
                        visible: root.duplicateSettingsError.length > 0
                        text: root.duplicateSettingsError
                        color: Material.color(Material.Red)
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                    }
                    Label {
                        text: qsTr("Recycle Bin")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Flow {
                        objectName: "recycleBinSettings"
                        Layout.fillWidth: true
                        Layout.bottomMargin: 18
                        spacing: 6
                        Label { text: qsTr("Retention for future removals:") }
                        ComboBox {
                            id: retentionCombo
                            objectName: "settingsRecycleBinRetention"
                            model: [qsTr("7 days"), qsTr("30 days"), qsTr("90 days"), qsTr("Until emptied manually")]
                            readonly property var retentionDays: [7, 30, 90, 0]
                            readonly property int savedIndex: Math.max(0, retentionDays.indexOf(root._featureSettings?.recycleBinRetentionDays ?? 30))
                            currentIndex: savedIndex
                            onActivated: {
                                root._featureSettings.setRecycleBinRetentionDays(retentionDays[currentIndex])
                                currentIndex = Qt.binding(() => retentionCombo.savedIndex)
                            }
                        }
                        Label {
                            text: qsTr("%1 item(s)").arg(root._featureController?.recycleBin.model.totalCount ?? 0)
                        }
                        Button {
                            text: qsTr("Open Recycle Bin")
                            onClicked: mainTabBar.currentIndex = root.recycleBinTab
                        }
                        Button {
                            text: qsTr("Check stored size")
                            onClicked: {
                                var size = root._featureController.recycleBin.heldBytes()
                                if (size !== "") storedSizeLabel.text = qsTr("%1 bytes held (logical size)").arg(size)
                            }
                        }
                        Label { id: storedSizeLabel }
                    }
                    Label {
                        Layout.fillWidth: true
                        Layout.bottomMargin: 12
                        wrapMode: Text.Wrap
                        objectName: "recycleBinRetentionDescription"
                        text: qsTr("Applies to future removals in this database, including duplicates and marked images. Existing bin entries keep their expiry dates.")
                    }
                    Label {
                        Layout.fillWidth: true
                        visible: text.length > 0
                        text: root._featureSettings?.recycleBinRetentionError ?? ""
                        color: Material.color(Material.Red)
                        wrapMode: Text.Wrap
                    }

                    // ── Worker threads ───────────────────────────────────
                    Label {
                        text: qsTr("Worker Threads")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Label {
                        text: qsTr("Number of parallel threads used for indexing and thumbnail generation. Higher values speed up processing but use more CPU and memory.")
                        font.pixelSize: 12
                        opacity: 0.6
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 12
                    }

                    RowLayout {
                        spacing: 12
                        Layout.bottomMargin: 4

                        SpinBox {
                            id: workerSpinBox
                            from: _minWorkers
                            to: _maxWorkers
                            value: _workerCount
                            implicitWidth: 160
                            editable: false
                            enabled: true
                            onValueModified: settingsModel.setWorkerCount(value)
                        }

                        Label {
                            text: workerSpinBox.value === 1 ? qsTr("thread") : qsTr("threads")
                            font.pixelSize: 12
                            opacity: 0.7
                            verticalAlignment: Text.AlignVCenter
                        }
                    }

                    Label {
                        text: qsTr("Factory default: %1 (%2 CPU threads detected)").arg(_defaultWorkers).arg(_cpuCount)
                        font.pixelSize: 11
                        opacity: 0.45
                        Layout.bottomMargin: 28
                    }

                    Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor; Layout.bottomMargin: 28 }

                    // ── Preview cache size ────────────────────────────────
                    Label {
                        text: qsTr("Preview Cache Size")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Label {
                        text: qsTr("Long-edge resolution used by the preview-cache builder. Larger values give sharper detail when zooming but take more disk space and longer to render.")
                        font.pixelSize: 12
                        opacity: 0.6
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 12
                    }
                    RowLayout {
                        spacing: 12
                        Layout.bottomMargin: 28

                        ComboBox {
                            id: previewSizeCombo
                            implicitWidth: 160
                            model: settingsModel ? settingsModel.previewSizeChoices : [2048]
                            currentIndex: {
                                var v = settingsModel ? settingsModel.previewMaxSize : 2048
                                var choices = settingsModel ? settingsModel.previewSizeChoices : [2048]
                                var idx = choices.indexOf(v)
                                return idx >= 0 ? idx : 0
                            }
                            onActivated: {
                                if (settingsModel)
                                    settingsModel.setPreviewMaxSize(model[currentIndex])
                            }
                        }
                        Label {
                            text: qsTr("pixels (long edge)")
                            font.pixelSize: 12
                            opacity: 0.7
                            verticalAlignment: Text.AlignVCenter
                        }
                    }

                    Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor; Layout.bottomMargin: 28 }

                    // ── libvips allowed extensions ──────────────────────
                    Label {
                        text: qsTr("libvips Allowed Extensions")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Label {
                        text: qsTr("Only files with these extensions may use libvips for large or unusual images. Keep this list limited to formats you trust and need. Untrusted libvips operations remain blocked for every format.")
                        font.pixelSize: 12
                        opacity: 0.6
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 14
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        height: libvipsExtensionView.contentHeight + 2
                        color: Material.background
                        border.color: Material.dividerColor
                        border.width: 1
                        radius: 4
                        clip: true
                        Layout.bottomMargin: 10

                        ListView {
                            id: libvipsExtensionView
                            anchors.fill: parent
                            interactive: false
                            model: settingsModel ? settingsModel.libvipsExtensions : []

                            delegate: Rectangle {
                                width: libvipsExtensionView.width
                                height: 34
                                color: index % 2 === 0 ? Material.background : Qt.darker(Material.background, 1.03)

                                RowLayout {
                                    anchors { fill: parent; leftMargin: 12; rightMargin: 6 }
                                    spacing: 8

                                    Label {
                                        Layout.fillWidth: true
                                        text: modelData
                                        font.pixelSize: 12
                                        font.family: root.monoFont
                                        elide: Text.ElideRight
                                    }

                                    ToolButton {
                                        icon.name: "window-close"
                                        text: "✕"
                                        implicitWidth: 28; implicitHeight: 28
                                        font.pixelSize: 11
                                        opacity: 0.6
                                        onClicked: settingsModel.removeLibvipsExtension(index)
                                        ToolTip.text: qsTr("Remove")
                                        ToolTip.visible: hovered
                                    }
                                }
                            }
                        }
                    }

                    RowLayout {
                        spacing: 8
                        Layout.fillWidth: true
                        Layout.bottomMargin: 8

                        TextField {
                            id: newLibvipsExtensionField
                            Layout.fillWidth: true
                            placeholderText: qsTr("New extension, e.g. .bmp")
                            font.pixelSize: 12
                            font.family: root.monoFont
                            validator: RegularExpressionValidator {
                                regularExpression: /^\.?[A-Za-z0-9][A-Za-z0-9+-]*$/
                            }
                            onAccepted: {
                                if (acceptableInput) {
                                    settingsModel.addLibvipsExtension(text)
                                    text = ""
                                }
                            }
                        }

                        Button {
                            text: qsTr("Add")
                            enabled: newLibvipsExtensionField.acceptableInput
                            onClicked: {
                                settingsModel.addLibvipsExtension(newLibvipsExtensionField.text)
                                newLibvipsExtensionField.text = ""
                            }
                        }
                    }

                    Label {
                        text: qsTr("Removing an extension only disables the libvips fallback; normal Pillow decoding remains available. Changes apply immediately.")
                        font.pixelSize: 11
                        opacity: 0.45
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 28
                    }

                    Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor; Layout.bottomMargin: 28 }

                    // ── JSON export formatting ────────────────────────────
                    Label {
                        text: qsTr("JSON Export Formatting")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Label {
                        text: qsTr("Controls how the “Export Metadata as JSON” action writes its output. Compact keeps the current one-record-per-line layout; pretty-printed indents each record for readability.")
                        font.pixelSize: 12
                        opacity: 0.6
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 12
                    }
                    Switch {
                        id: jsonPrettySwitch
                        text: qsTr("Pretty-print (indented) JSON")
                        checked: settingsModel ? settingsModel.jsonExportPretty : false
                        onToggled: {
                            if (settingsModel)
                                settingsModel.setJsonExportPretty(checked)
                        }
                        Layout.bottomMargin: 12
                    }
                    RowLayout {
                        spacing: 12
                        enabled: jsonPrettySwitch.checked
                        opacity: enabled ? 1.0 : 0.5
                        Layout.bottomMargin: 12

                        Label {
                            text: qsTr("Indent style")
                            font.pixelSize: 12
                            opacity: 0.7
                            verticalAlignment: Text.AlignVCenter
                        }
                        ComboBox {
                            id: jsonIndentStyleCombo
                            implicitWidth: 140
                            readonly property var _opts: [
                                { value: "space", label: qsTr("Spaces") },
                                { value: "tab",   label: qsTr("Tabs") },
                            ]
                            model: _opts.map(function (o) { return o.label })
                            currentIndex: {
                                var v = settingsModel ? settingsModel.jsonExportIndentStyle : "space"
                                for (var i = 0; i < _opts.length; ++i)
                                    if (_opts[i].value === v) return i
                                return 0
                            }
                            onActivated: {
                                if (settingsModel)
                                    settingsModel.setJsonExportIndentStyle(_opts[currentIndex].value)
                            }
                        }
                    }
                    RowLayout {
                        spacing: 12
                        enabled: jsonPrettySwitch.checked
                                 && (settingsModel ? settingsModel.jsonExportIndentStyle === "space" : true)
                        opacity: enabled ? 1.0 : 0.5
                        Layout.bottomMargin: 28

                        Label {
                            text: qsTr("Indent size")
                            font.pixelSize: 12
                            opacity: 0.7
                            verticalAlignment: Text.AlignVCenter
                        }
                        ComboBox {
                            id: jsonIndentSizeCombo
                            implicitWidth: 100
                            model: settingsModel ? settingsModel.jsonExportIndentSizeChoices : [2]
                            currentIndex: {
                                var v = settingsModel ? settingsModel.jsonExportIndentSize : 2
                                var choices = settingsModel ? settingsModel.jsonExportIndentSizeChoices : [2]
                                var idx = choices.indexOf(v)
                                return idx >= 0 ? idx : 0
                            }
                            onActivated: {
                                if (settingsModel)
                                    settingsModel.setJsonExportIndentSize(model[currentIndex])
                            }
                        }
                        Label {
                            text: qsTr("spaces")
                            font.pixelSize: 12
                            opacity: 0.7
                            verticalAlignment: Text.AlignVCenter
                        }
                    }

                    Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor; Layout.bottomMargin: 28 }

                    // ── Indexing blacklist ────────────────────────────────
                    Label {
                        text: qsTr("Indexing Blacklist")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Label {
                        text: qsTr("File and folder name patterns to skip during indexing. Supports wildcards (e.g. *, ?).\nChanges take effect on the next rescan.")
                        font.pixelSize: 12
                        opacity: 0.6
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 14
                    }

                    // Pattern list
                    Rectangle {
                        Layout.fillWidth: true
                        height: blacklistView.contentHeight + 2
                        color: Material.background
                        border.color: Material.dividerColor
                        border.width: 1
                        radius: 4
                        clip: true
                        Layout.bottomMargin: 10

                        ListView {
                            id: blacklistView
                            anchors { top: parent.top; left: parent.left; right: parent.right }
                            height: contentHeight
                            interactive: false
                            model: settingsModel ? settingsModel.blacklist : []

                            delegate: Rectangle {
                                width: blacklistView.width
                                height: 34
                                color: index % 2 === 0 ? Material.background : Qt.darker(Material.background, 1.03)

                                RowLayout {
                                    anchors { fill: parent; leftMargin: 12; rightMargin: 6 }
                                    spacing: 8

                                    Label {
                                        text: "\uD83D\uDEAB"
                                        font.pixelSize: 12
                                        opacity: 0.5
                                    }

                                    Label {
                                        Layout.fillWidth: true
                                        text: modelData
                                        font.pixelSize: 12
                                        font.family: root.monoFont
                                        elide: Text.ElideRight
                                    }

                                    ToolButton {
                                        icon.name: "window-close"
                                        text: "✕"
                                        implicitWidth: 28; implicitHeight: 28
                                        font.pixelSize: 11
                                        opacity: 0.6
                                        onClicked: settingsModel.removeBlacklistEntry(index)
                                        ToolTip.text: qsTr("Remove")
                                        ToolTip.visible: hovered
                                    }
                                }
                            }
                        }
                    }

                    // Add new pattern row
                    RowLayout {
                        spacing: 8
                        Layout.fillWidth: true
                        Layout.bottomMargin: 8

                        TextField {
                            id: newPatternField
                            Layout.fillWidth: true
                            placeholderText: qsTr("New pattern, e.g.  @eaDir  or  *.tmp")
                            font.pixelSize: 12
                            font.family: root.monoFont
                            onAccepted: {
                                if (text.trim() !== "") {
                                    settingsModel.addBlacklistEntry(text.trim())
                                    text = ""
                                }
                            }
                        }

                        Button {
                            text: qsTr("Add")
                            enabled: newPatternField.text.trim() !== ""
                            onClicked: {
                                settingsModel.addBlacklistEntry(newPatternField.text.trim())
                                newPatternField.text = ""
                            }
                        }
                    }

                    Label {
                        text: qsTr("Patterns are matched against individual file or folder names (not full paths). Wildcards: * matches any characters, ? matches one character.")
                        font.pixelSize: 11
                        opacity: 0.45
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 40
                    }

                    Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor; Layout.bottomMargin: 28 }

                    // ── Theme ─────────────────────────────────────────────
                    Label {
                        text: qsTr("Theme")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 12
                    }

                    RowLayout {
                        spacing: 12
                        Layout.bottomMargin: 40

                        ComboBox {
                            id: themeCombo
                            objectName: "themeCombo"
                            Layout.preferredHeight: 38
                            Layout.preferredWidth: 200
                            model: ["system", "light", "dark"]
                            property bool ready: false
                            Component.onCompleted: {
                                if (!settingsModel) return
                                var idx = model.indexOf(settingsModel.theme)
                                currentIndex = idx >= 0 ? idx : 0
                                ready = true
                            }
                            onCurrentTextChanged: {
                                if (ready && settingsModel) settingsModel.theme = currentText
                            }
                        }
                    }

                    Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor; Layout.bottomMargin: 28 }

                    // ── Language ──────────────────────────────────────────
                    Label {
                        text: qsTr("Language")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 12
                    }

                    RowLayout {
                        spacing: 12
                        Layout.bottomMargin: 4

                        ComboBox {
                            id: langCombo
                            Layout.preferredHeight: 38
                            Layout.preferredWidth: 200
                            model: settingsModel ? settingsModel.languageNames : []
                            property bool ready: false
                            Component.onCompleted: {
                                if (!settingsModel) return
                                var codes = settingsModel.languageCodes
                                var idx = codes.indexOf(settingsModel.language)
                                if (idx >= 0) currentIndex = idx
                                ready = true
                            }
                            onCurrentIndexChanged: {
                                if (!ready || !settingsModel) return
                                var codes = settingsModel.languageCodes
                                if (currentIndex >= 0 && currentIndex < codes.length)
                                    settingsModel.language = codes[currentIndex]
                            }
                        }
                    }

                    Label {
                        text: qsTr("Restart the application for language changes to take full effect.")
                        font.pixelSize: 11
                        font.italic: true
                        opacity: 0.55
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 40
                    }

                    Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor; Layout.bottomMargin: 28 }

                    // ── ExifTool ──────────────────────────────────────────
                    Label {
                        text: qsTr("ExifTool")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Label {
                        text: qsTr("ExifTool is required for indexing. It must be installed and available on your PATH.")
                        font.pixelSize: 12
                        opacity: 0.6
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 12
                    }

                    RowLayout {
                        spacing: 12
                        Layout.bottomMargin: 6

                        Button {
                            id: checkExiftoolButton
                            text: qsTr("Check")
                            onClicked: controller.checkExiftool()
                        }

                        // Status badge — shown after first check (or after unlock auto-check)
                        RowLayout {
                            id: exiftoolStatusRow
                            spacing: 6
                            visible: controller ? (controller.exiftoolVersion !== "" || controller.exiftoolMissing) : false

                            Rectangle {
                                width: 10; height: 10; radius: 5
                                color: (controller && controller.exiftoolMissing) ? "#ef5350" : "#66bb6a"
                            }

                            Label {
                                text: (controller && controller.exiftoolMissing)
                                    ? qsTr("Not found")
                                    : qsTr("Found — ExifTool %1").arg(controller ? controller.exiftoolVersion : "")
                                font.pixelSize: 13
                                color: (controller && controller.exiftoolMissing)
                                    ? (Material.theme === Material.Dark ? "#ef9a9a" : "#c62828")
                                    : (Material.theme === Material.Dark ? "#a5d6a7" : "#2e7d32")
                            }
                        }
                    }

                    // Download link — shown when exiftool is missing
                    Label {
                        visible: controller ? controller.exiftoolMissing : false
                        text: "<a href='https://exiftool.org/' style='color: " + Material.accent + ";'>https://exiftool.org/</a>"
                        font.pixelSize: 12
                        textFormat: Text.RichText
                        onLinkActivated: (link) => controller.openUrl(link)
                        Layout.bottomMargin: 2
                        HoverHandler { cursorShape: Qt.PointingHandCursor }
                    }

                    Label {
                        text: qsTr("After installing ExifTool, restart exif-turbo.")
                        visible: controller ? controller.exiftoolMissing : false
                        font.pixelSize: 11
                        opacity: 0.55
                        Layout.bottomMargin: 0
                    }

                    Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 1; color: Material.dividerColor; Layout.topMargin: 28; Layout.bottomMargin: 28 }

                    Label {
                        text: qsTr("Media Tools")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Label {
                        text: qsTr("ImageMagick and FFmpeg are used to convert derivative images and video frames.")
                        font.pixelSize: 12
                        opacity: 0.6
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 12
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 12
                        Button {
                            objectName: "checkMediaToolsButton"
                            text: qsTr("Check")
                            onClicked: controller.checkMediaTools()
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            Repeater {
                                model: controller ? JSON.parse(controller.mediaToolsJson) : []
                                delegate: RowLayout {
                                    required property var modelData
                                    spacing: 8
                                    Rectangle {
                                        width: 10; height: 10; radius: 5
                                        color: modelData.available ? "#66bb6a" : "#ef5350"
                                    }
                                    Label {
                                        text: modelData.available
                                              ? qsTr("%1 — %2").arg(modelData.name).arg(modelData.version)
                                              : qsTr("%1 — Not found").arg(modelData.name)
                                        font.pixelSize: 13
                                        color: modelData.available
                                               ? (Material.theme === Material.Dark ? "#a5d6a7" : "#2e7d32")
                                               : (Material.theme === Material.Dark ? "#ef9a9a" : "#c62828")
                                    }
                                }
                            }
                        }
                    }

                    // spacer below the section
                    Item { height: 28; Layout.fillWidth: true }

                    Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor; Layout.bottomMargin: 28 }

                    CustomTaggingSettings {
                        id: taggingSettingsSection
                        appController: controller
                        appSettings: settingsModel
                        Layout.bottomMargin: 28
                    }

                    Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor; Layout.bottomMargin: 28 }

                    McpSettings {
                        id: mcpSettingsSection
                        appController: controller
                        appSettings: settingsModel
                        Layout.bottomMargin: 28
                    }

                    Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor; Layout.bottomMargin: 28 }

                    // ── AI Features ───────────────────────────────────────
                    Label {
                        text: qsTr("AI Features")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Label {
                        text: qsTr("Enable CLIP-based semantic image search and AI-Scan for indexed folders. Requires the open-clip-torch package and downloads a ~350 MB model on first use.")
                        font.pixelSize: 12
                        opacity: 0.6
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: _aiFeatureAvailable ? 12 : 6
                    }
                    Label {
                        visible: !_aiFeatureAvailable
                        text: qsTr("Unavailable on macOS Intel targets (PyTorch is not supported for Python 3.13+).")
                        font.pixelSize: 12
                        opacity: 0.8
                        color: Material.theme === Material.Dark ? "#ef9a9a" : "#b71c1c"
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 12
                    }
                    RowLayout {
                        spacing: 12
                        Layout.bottomMargin: 28
                        enabled: _aiFeatureAvailable
                        opacity: _aiFeatureAvailable ? 1.0 : 0.55

                        Switch {
                            id: aiEnabledSwitch
                            checked: controller ? controller.aiEnabled : true
                            onToggled: {
                                controller.setAiEnabled(checked)
                                if (!checked) root._aiSearchMode = false
                            }
                        }

                        Label {
                            text: aiEnabledSwitch.checked ? qsTr("Enabled") : qsTr("Disabled")
                            font.pixelSize: 13
                            opacity: 0.8
                            verticalAlignment: Text.AlignVCenter
                        }
                    }

                    Label {
                        visible: root._aiFeatureAvailable && aiEnabledSwitch.checked
                        text: qsTr("After upgrading, run AI Full Scan for every indexed folder to rebuild the AI index from your original images.")
                        font.pixelSize: 12
                        opacity: 0.6
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 28
                    }

                    // ── GPU Acceleration (experimental) ────────────────────
                    Label {
                        visible: _aiFeatureAvailable
                        text: qsTr("GPU Acceleration (experimental)")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Label {
                        visible: _aiFeatureAvailable
                        text: settingsModel && settingsModel.gpuRuntimeIssue
                            ? settingsModel.gpuRuntimeIssue
                            : (settingsModel && settingsModel.gpuBackendAvailable
                            ? qsTr("Use %1 to speed up AI-Scan and AI search on this machine.").arg(settingsModel.gpuBackendName)
                            : (settingsModel && settingsModel.gpuRestartRequired
                                ? qsTr("GPU support is installed. Restart exif-turbo to enable it.")
                            : (settingsModel && settingsModel.gpuRuntimeInstalled
                                ? qsTr("The GPU runtime is installed, but no compatible GPU or driver was detected. AI features will run on CPU.")
                            : (settingsModel && settingsModel.gpuInstallableBackend
                                ? qsTr("No GPU backend installed yet — an optional download can add %1 support.")
                                    .arg(settingsModel.gpuBackendMetadata(settingsModel.gpuInstallableBackend).displayName || "")
                                : qsTr("No supported GPU backend detected on this machine — AI-Scan runs on CPU.")))))
                        font.pixelSize: 12
                        opacity: 0.6
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 12
                    }
                    RowLayout {
                        spacing: 12
                        Layout.bottomMargin: 28
                        visible: _aiFeatureAvailable && settingsModel && settingsModel.gpuBackendAvailable
                        enabled: aiEnabledSwitch.checked

                        Switch {
                            id: gpuAccelerationSwitch
                            checked: settingsModel ? settingsModel.gpuAccelerationEnabled : false
                            onToggled: settingsModel.setGpuAccelerationEnabled(checked)
                        }

                        Label {
                            text: gpuAccelerationSwitch.checked
                                ? qsTr("Enabled (%1)").arg(settingsModel.gpuBackendName)
                                : qsTr("Disabled")
                            font.pixelSize: 13
                            opacity: 0.8
                            verticalAlignment: Text.AlignVCenter
                        }
                    }
                    RowLayout {
                        spacing: 12
                        Layout.bottomMargin: 28
                        visible: _aiFeatureAvailable && settingsModel && !settingsModel.gpuBackendAvailable
                            && settingsModel.gpuInstallableBackend !== ""
                        enabled: aiEnabledSwitch.checked

                        Button {
                            text: qsTr("Install %1...").arg(
                                settingsModel ? (settingsModel.gpuBackendMetadata(settingsModel.gpuInstallableBackend).displayName || "") : "")
                            onClicked: {
                                gpuBackendConsentDialog.openFor(settingsModel.gpuInstallableBackend)
                            }
                        }
                    }
                    RowLayout {
                        spacing: 12
                        Layout.bottomMargin: 28
                        visible: _aiFeatureAvailable && settingsModel && !settingsModel.gpuBackendAvailable
                            && settingsModel.gpuRestartRequired

                        Label {
                            text: qsTr("Installed — restart required")
                            font.pixelSize: 13
                            opacity: 0.8
                            verticalAlignment: Text.AlignVCenter
                        }
                    }
                    RowLayout {
                        spacing: 12
                        Layout.bottomMargin: 28
                        visible: _aiFeatureAvailable && settingsModel && !settingsModel.gpuBackendAvailable
                            && settingsModel.gpuRuntimeInstalled && !settingsModel.gpuRestartRequired

                        Label {
                            text: qsTr("Installed — unavailable")
                            font.pixelSize: 13
                            opacity: 0.8
                            verticalAlignment: Text.AlignVCenter
                        }

                        Button {
                            text: qsTr("Remove GPU runtime")
                            onClicked: settingsModel.removeGpuRuntime(settingsModel.gpuRuntimeBackend)
                        }
                    }

                    Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor; Layout.bottomMargin: 28 }

                    // ── Change password ───────────────────────────────────
                    Label {
                        text: qsTr("Change Password")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Label {
                        text: qsTr("Re-encrypts the database under a new password. Existing thumbnails are preserved.")
                        font.pixelSize: 12
                        opacity: 0.6
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 14
                    }
                    Button {
                        id: changePasswordButton
                        text: qsTr("Change Password")
                        enabled: !_isIndexing && !_isLocked
                        Layout.bottomMargin: 40
                        onClicked: {
                            changePasswordDialog.resetFields()
                            changePasswordDialog.open()
                        }
                    }

                    Rectangle { Layout.fillWidth: true; height: 1; color: Material.dividerColor; Layout.bottomMargin: 28 }

                    // ── Reset database ────────────────────────────────────
                    Label {
                        text: qsTr("Reset Database")
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        Layout.bottomMargin: 6
                    }
                    Label {
                        text: qsTr("Permanently deletes all indexed images and folder records. This cannot be undone.")
                        font.pixelSize: 12
                        opacity: 0.6
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                        Layout.bottomMargin: 14
                    }

                    RowLayout {
                        spacing: 10
                        Layout.bottomMargin: 40

                        Label {
                            text: "\u26A0\uFE0F"
                            font.pixelSize: 18
                            verticalAlignment: Text.AlignVCenter
                        }

                        Button {
                            id: resetDbButton
                            text: qsTr("Reset Database")
                            Material.background: Material.Red
                            Material.foreground: "white"
                            enabled: !_isIndexing && !_isLocked
                            onClicked: resetDbDialog.open()
                        }
                    }
                }
            }
        }
    }

    // ── Reset database confirmation dialog ────────────────────────────────
    Dialog {
        id: resetDbDialog
        title: qsTr("Reset Database")
        modal: true
        anchors.centerIn: Overlay.overlay
        width: 420
        standardButtons: Dialog.Ok | Dialog.Cancel

        Label {
            width: 360
            wrapMode: Text.WordWrap
            text: qsTr("This will permanently delete all indexed images and indexed folder records.\n\nAre you sure you want to continue?")
        }

        onAccepted: controller.resetDatabase()
    }

    // ── Change password dialog ────────────────────────────────────────────
    Dialog {
        id: changePasswordDialog
        title: qsTr("Change Password")
        modal: true
        anchors.centerIn: Overlay.overlay
        width: 460
        closePolicy: changePasswordDialog.busy ? Popup.NoAutoClose : Popup.CloseOnEscape

        property bool busy: false

        function resetFields() {
            oldPwField.text = ""
            newPwField.text = ""
            confirmPwField.text = ""
            errorLabel.text = ""
            changePasswordDialog.busy = false
            confirmButton.enabled = true
            oldPwField.focus = true
        }

        Connections {
            target: controller
            function onPasswordChangeFinished(success, message) {
                changePasswordDialog.busy = false
                confirmButton.enabled = true
                if (success) {
                    changePasswordDialog.close()
                    passwordChangedDialog.message = message
                    passwordChangedDialog.open()
                } else {
                    errorLabel.color = Material.color(Material.Red)
                    errorLabel.text = message
                }
            }
        }

        ColumnLayout {
            width: parent.width
            spacing: 12

            Label {
                text: qsTr("Enter your current password and choose a new one.")
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }

            Label { text: qsTr("Current password"); font.pixelSize: 12; opacity: 0.7 }
            TextField {
                id: oldPwField
                Layout.fillWidth: true
                echoMode: TextInput.Password
                enabled: !changePasswordDialog.busy
                onTextChanged: errorLabel.text = ""
            }

            Label { text: qsTr("New password"); font.pixelSize: 12; opacity: 0.7 }
            TextField {
                id: newPwField
                Layout.fillWidth: true
                echoMode: TextInput.Password
                enabled: !changePasswordDialog.busy
                onTextChanged: errorLabel.text = ""
            }

            Label { text: qsTr("Confirm new password"); font.pixelSize: 12; opacity: 0.7 }
            TextField {
                id: confirmPwField
                Layout.fillWidth: true
                echoMode: TextInput.Password
                enabled: !changePasswordDialog.busy
                onTextChanged: errorLabel.text = ""
                onAccepted: confirmButton.clicked()
            }

            RowLayout {
                Layout.fillWidth: true
                visible: changePasswordDialog.busy
                spacing: 10
                BusyIndicator {
                    running: changePasswordDialog.busy
                    Layout.preferredWidth: 22
                    Layout.preferredHeight: 22
                }
                Label {
                    text: qsTr("Changing password\u2026 This may take a moment.")
                    font.pixelSize: 12
                    Layout.fillWidth: true
                }
            }

            Label {
                id: errorLabel
                text: ""
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
                visible: text !== ""
                font.pixelSize: 12
            }
        }

        footer: DialogButtonBox {
            Button {
                text: qsTr("Cancel")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
                enabled: !changePasswordDialog.busy
                onClicked: changePasswordDialog.close()
            }
            Button {
                id: confirmButton
                text: qsTr("Change Password")
                // ApplyRole does NOT auto-close the dialog — we close it
                // ourselves only after the controller reports success.
                DialogButtonBox.buttonRole: DialogButtonBox.ApplyRole
                highlighted: true
                enabled: !changePasswordDialog.busy
                onClicked: {
                    if (newPwField.text === "") {
                        errorLabel.color = Material.color(Material.Red)
                        errorLabel.text = qsTr("New password must not be empty.")
                        return
                    }
                    if (Array.from(newPwField.text).length < 12) {
                        errorLabel.color = Material.color(Material.Red)
                        errorLabel.text = qsTr("Password must be at least 12 characters.")
                        return
                    }
                    if (newPwField.text !== confirmPwField.text) {
                        errorLabel.color = Material.color(Material.Red)
                        errorLabel.text = qsTr("New password and confirmation do not match.")
                        return
                    }
                    errorLabel.text = ""
                    changePasswordDialog.busy = true
                    controller.changePassword(oldPwField.text, newPwField.text)
                }
            }
        }

        onClosed: {
            busy = false
            confirmButton.enabled = true
        }
    }

    // ── Password changed confirmation dialog ──────────────────────────────
    Dialog {
        id: passwordChangedDialog
        property string message: ""
        title: qsTr("Password Changed")
        modal: true
        anchors.centerIn: Overlay.overlay
        width: 380
        standardButtons: Dialog.Ok

        Label {
            width: 320
            wrapMode: Text.WordWrap
            text: passwordChangedDialog.message
        }
    }

    // ── GPU backend install consent dialog ────────────────────────────────
    GpuBackendConsentDialog {
        id: gpuBackendConsentDialog
        appSettings: settingsModel
    }

    // ── Status bar ────────────────────────────────────────────────────────
    footer: Rectangle {
        implicitHeight: _isLocked ? 0 : 26
        visible: !_isLocked
        color: Qt.rgba(root._accentColor.r, root._accentColor.g, root._accentColor.b, 0.06)

        Label {
            id: statusFolderLabel
            anchors { left: parent.left; leftMargin: 10; verticalCenter: parent.verticalCenter }
            text: _statusFolderName
            visible: text.length > 0
            font.pixelSize: 11
            font.weight: Font.DemiBold
            color: _folderOperationActive
                   ? root._accentColor
                   : ((controller && controller.statusIsError)
                      ? Material.color(Material.Red) : Material.foreground)
            opacity: _folderOperationActive ? 1.0 : 0.7

            SequentialAnimation on opacity {
                running: statusFolderLabel.visible && _folderOperationActive
                loops: Animation.Infinite
                NumberAnimation { to: 0.35; duration: 800; easing.type: Easing.InOutSine }
                NumberAnimation { to: 1.0;  duration: 800; easing.type: Easing.InOutSine }
            }
        }

        Label {
            id: statusLabel
            anchors {
                left: statusFolderLabel.visible ? statusFolderLabel.right : parent.left
                leftMargin: statusFolderLabel.visible ? 0 : 12
                right: recycleProgress.visible ? recycleProgress.left : (recycleBatchActions.visible ? recycleBatchActions.left : (clearStatusButton.visible ? clearStatusButton.left : parent.right))
                rightMargin: clearStatusButton.visible ? 6 : 12
                verticalCenter: parent.verticalCenter
            }
            text: statusFolderLabel.visible
                ? _statusText.substring(_statusFolderName.length)
                : _statusText
            elide: Text.ElideRight
            font.pixelSize: 11
            color: (controller && controller.statusIsError)
                   ? Material.color(Material.Red) : Material.foreground
            opacity: (controller && controller.statusIsError) ? 1.0 : 0.7
        }

        Row {
            id: recycleProgress
            anchors { right: recycleBatchActions.visible ? recycleBatchActions.left : (clearStatusButton.visible ? clearStatusButton.left : parent.right); verticalCenter: parent.verticalCenter }
            readonly property var binController: root._featureController?.recycleBin ?? null
            visible: binController?.busy ?? false
            spacing: 4
            ProgressBar {
                width: 100
                height: 26
                indeterminate: (recycleProgress.binController?.progressTotal ?? 0) === 0
                to: Math.max(1, recycleProgress.binController?.progressTotal ?? 0)
                value: recycleProgress.binController?.progress ?? 0
            }
            ToolButton {
                text: qsTr("Cancel")
                height: 26
                onClicked: recycleProgress.binController.cancel()
            }
        }

        Row {
            id: recycleBatchActions
            anchors { right: clearStatusButton.visible ? clearStatusButton.left : parent.right; verticalCenter: parent.verticalCenter }
            visible: root._featureController?.hasRecycleBatch ?? false
            ToolButton {
                text: qsTr("Undo")
                height: 26
                enabled: recycleBatchActions.visible && !recycleProgress.binController.busy
                onClicked: root._featureController.undoRecycleBatch()
            }
            ToolButton {
                text: qsTr("View in Recycle Bin")
                height: 26
                enabled: recycleBatchActions.visible && !recycleProgress.binController.busy
                onClicked: {
                    recycleBinPage.clearFilter()
                    if (root._featureController.selectRecycleBatch()) mainTabBar.currentIndex = root.recycleBinTab
                }
            }
        }

        Rectangle {
            id: clearStatusButton
            anchors {
                right: parent.right
                rightMargin: 8
                verticalCenter: parent.verticalCenter
            }
            width: 18
            height: 18
            radius: 9
            visible: _statusText !== ""
            color: Qt.rgba(0, 0, 0, clearStatusMouse.containsMouse ? 0.35 : 0.2)
            border.color: Qt.rgba(1, 1, 1, 0.3)
            border.width: 1

            Item {
                anchors.centerIn: parent
                width: 10
                height: 10

                Rectangle {
                    anchors.centerIn: parent
                    width: parent.width
                    height: 1.4
                    radius: 0.7
                    rotation: 45
                    color: Material.foreground
                }

                Rectangle {
                    anchors.centerIn: parent
                    width: parent.width
                    height: 1.4
                    radius: 0.7
                    rotation: -45
                    color: Material.foreground
                }
            }

            MouseArea {
                id: clearStatusMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: { if (controller) controller.clearStatus() }
            }

            ToolTip.text: qsTr("Clear notification")
            ToolTip.visible: clearStatusMouse.containsMouse
            ToolTip.delay: 300
        }
    }
}
