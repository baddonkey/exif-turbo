pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Dialogs
import QtQuick.Layouts

Rectangle {
    id: searchToolbar
    objectName: "searchToolbar"

    property bool aiEnabled: false
    property bool aiSearchMode: false
    property bool hybridSearchMode: false
    property string aiSearchPrecision: "normal"
    property color accentColor: Material.accentColor
    property string monoFontFamily: "monospace"
    property alias queryText: searchField.text
    property var imageSearchController: null
    readonly property bool imageSearchAvailable: aiEnabled && aiSearchMode && imageSearchController !== null
    readonly property string imageLabel: imageSearchAvailable ? imageSearchController.imageSearchLabel : ""
    readonly property bool imageControlsFocused: cameraButton.activeFocus || removeImageButton.activeFocus
                                                 || imageChip.activeFocus || imagePopup.opened
    readonly property bool stacked: aiEnabled && width < 395
    readonly property bool compact: width < 520

    signal searchRequested(string query)
    signal aiSearchModeRequested(bool enabled)
    signal hybridSearchModeRequested()
    signal aiSearchPrecisionRequested(string precision)
    signal previewImageSearchRequested()

    function focusQuery(): void {
        if (imageLabel === "")
            searchField.forceActiveFocus()
        else
            imageChip.forceActiveFocus()
    }

    onImageSearchAvailableChanged: if (!imageSearchAvailable) imagePopup.close()

    Layout.fillWidth: true
    implicitHeight: stacked ? 88 : 52
    color: Qt.rgba(accentColor.r, accentColor.g, accentColor.b, 0.07)

    GridLayout {
        anchors { fill: parent; leftMargin: 10; rightMargin: 10; topMargin: 8; bottomMargin: 8 }
        columns: searchToolbar.stacked ? 2 : 4
        columnSpacing: 6
        rowSpacing: 6

        Rectangle {
            Layout.row: 0
            Layout.column: 0
            visible: searchToolbar.aiEnabled
            implicitWidth: searchToolbar.compact ? 116 : 138
            implicitHeight: 30
            radius: 4
            color: Qt.rgba(Material.foreground.r, Material.foreground.g, Material.foreground.b, 0.08)
            border.color: Qt.rgba(Material.foreground.r, Material.foreground.g, Material.foreground.b, 0.18)
            border.width: 1

            RowLayout {
                anchors.fill: parent
                spacing: 0

                Button {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    flat: true
                    text: qsTr("EXIF")
                    font.pixelSize: 11
                    font.bold: !searchToolbar.aiSearchMode && !searchToolbar.hybridSearchMode
                    highlighted: !searchToolbar.aiSearchMode && !searchToolbar.hybridSearchMode
                    onClicked: searchToolbar.aiSearchModeRequested(false)
                    topPadding: 0; bottomPadding: 0
                    leftPadding: 4; rightPadding: 4
                }

                Rectangle {
                    Layout.preferredWidth: 1
                    Layout.fillHeight: true
                    color: Qt.rgba(Material.foreground.r, Material.foreground.g, Material.foreground.b, 0.18)
                }

                Button {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    flat: true
                    text: qsTr("AI")
                    font.pixelSize: 11
                    font.bold: searchToolbar.aiSearchMode
                    highlighted: searchToolbar.aiSearchMode
                    onClicked: searchToolbar.aiSearchModeRequested(true)
                    topPadding: 0; bottomPadding: 0
                    leftPadding: 4; rightPadding: 4
                }

                Rectangle {
                    Layout.preferredWidth: 1
                    Layout.fillHeight: true
                    color: Qt.rgba(Material.foreground.r, Material.foreground.g, Material.foreground.b, 0.18)
                }

                Button {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    flat: true
                    text: qsTr("Hybrid")
                    objectName: "hybridSearchModeButton"
                    font.pixelSize: 11
                    font.bold: searchToolbar.hybridSearchMode
                    highlighted: searchToolbar.hybridSearchMode
                    onClicked: searchToolbar.hybridSearchModeRequested()
                    topPadding: 0; bottomPadding: 0
                    leftPadding: 4; rightPadding: 4
                }
            }
        }

        Rectangle {
            Layout.row: 0
            Layout.column: 1
            visible: searchToolbar.aiSearchMode || searchToolbar.hybridSearchMode
            implicitWidth: searchToolbar.compact ? 124 : 148
            implicitHeight: 30
            radius: 4
            color: Qt.rgba(Material.foreground.r, Material.foreground.g, Material.foreground.b, 0.08)
            border.color: Qt.rgba(Material.foreground.r, Material.foreground.g, Material.foreground.b, 0.18)
            border.width: 1

            RowLayout {
                anchors.fill: parent
                spacing: 0

                Repeater {
                    model: [
                        { key: "fine", label: qsTr("Fine") },
                        { key: "normal", label: qsTr("Normal") },
                        { key: "broad", label: qsTr("Broad") },
                    ]

                    delegate: RowLayout {
                        required property int index
                        required property var modelData
                        spacing: 0
                        Layout.fillWidth: true
                        Layout.fillHeight: true

                        Rectangle {
                            visible: parent.index > 0
                            Layout.preferredWidth: 1
                            Layout.fillHeight: true
                            color: Qt.rgba(Material.foreground.r, Material.foreground.g, Material.foreground.b, 0.18)
                        }

                        Button {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            flat: true
                            text: parent.modelData.label
                            font.pixelSize: 11
                            font.bold: searchToolbar.aiSearchPrecision === parent.modelData.key
                            highlighted: searchToolbar.aiSearchPrecision === parent.modelData.key
                            onClicked: searchToolbar.aiSearchPrecisionRequested(parent.modelData.key)
                            topPadding: 0; bottomPadding: 0
                            leftPadding: 4; rightPadding: 4
                            ToolTip.text: searchToolbar.imageLabel !== "" ?
                                          (parent.modelData.key === "fine" ? qsTr("Closest matches") :
                                           parent.modelData.key === "normal" ? qsTr("Balanced visual matches") :
                                           qsTr("More visual variation")) :
                                          parent.modelData.key === "fine" ? qsTr("Precise — score ≥ 0.22 (strictest)") :
                                          parent.modelData.key === "normal" ? qsTr("Balanced — score ≥ 0.20") :
                                          qsTr("Broad — score ≥ 0.18 (most results)")
                            ToolTip.visible: hovered
                            ToolTip.delay: 600
                        }
                    }
                }
            }
        }

        Rectangle {
            Layout.row: searchToolbar.stacked ? 1 : 0
            Layout.column: searchToolbar.stacked ? 0 : 2
            Layout.fillWidth: true
            Layout.minimumWidth: 70
            implicitHeight: 36
            radius: 4
            color: Qt.rgba(Material.foreground.r, Material.foreground.g, Material.foreground.b, 0.07)
            border.color: searchField.activeFocus || fieldDrop.containsDrag ? searchToolbar.accentColor : Qt.rgba(Material.foreground.r, Material.foreground.g, Material.foreground.b, 0.2)
            border.width: 1

            DropArea {
                id: fieldDrop
                anchors.fill: parent
                enabled: searchToolbar.imageSearchAvailable
                onEntered: (drag) => { drag.accepted = drag.hasUrls }
                onDropped: (drop) => {
                    if (searchToolbar.imageSearchController.searchByImageUrls(drop.urls))
                        drop.acceptProposedAction()
                }
            }

            Label {
                anchors { left: parent.left; right: cameraButton.visible ? cameraButton.left : searchHelpButton.left; leftMargin: 10; verticalCenter: parent.verticalCenter }
                visible: searchToolbar.imageLabel === "" && searchField.text.length === 0
                elide: Text.ElideRight
                text: searchToolbar.hybridSearchMode ? qsTr("Search metadata and images…") :
                      searchToolbar.aiSearchMode ? qsTr("Describe what you’re looking for…") : qsTr("Search EXIF metadata…")
                font.pixelSize: 13
                opacity: 0.4
            }

            TextInput {
                id: searchField
                objectName: "searchField"
                anchors { left: parent.left; right: cameraButton.visible ? cameraButton.left : clearSearchButton.visible ? clearSearchButton.left : searchHelpButton.left; leftMargin: 10; rightMargin: 2; verticalCenter: parent.verticalCenter }
                visible: searchToolbar.imageLabel === ""
                font.pixelSize: 13
                color: Material.foreground
                selectedTextColor: "white"
                selectionColor: searchToolbar.accentColor
                clip: true
                Keys.onReturnPressed: searchToolbar.searchRequested(text)
                Keys.onEnterPressed: searchToolbar.searchRequested(text)
                Keys.onPressed: (event) => {
                    if (searchToolbar.imageSearchAvailable && event.matches(StandardKey.Paste))
                        event.accepted = searchToolbar.imageSearchController.pasteSearchImage()
                }
                TapHandler {
                    acceptedButtons: Qt.RightButton
                    onTapped: searchFieldMenu.openFor(searchField)
                }
            }

            Menu {
                id: searchFieldMenu
                objectName: "searchFieldMenu"
                property bool imagePasteAvailable: false
                readonly property bool textMode: searchField.visible

                function openFor(item) {
                    imagePasteAvailable = searchToolbar.imageSearchAvailable
                        && searchToolbar.imageSearchController.canPasteSearchImage()
                    item.forceActiveFocus()
                    popup()
                }

                MenuItem {
                    text: qsTr("Cut")
                    visible: searchFieldMenu.textMode
                    height: visible ? implicitHeight : 0
                    enabled: searchField.selectedText.length > 0
                    onTriggered: searchField.cut()
                }
                MenuItem {
                    text: qsTr("Copy")
                    visible: searchFieldMenu.textMode
                    height: visible ? implicitHeight : 0
                    enabled: searchField.selectedText.length > 0
                    onTriggered: searchField.copy()
                }
                MenuItem {
                    objectName: "searchFieldPasteItem"
                    text: searchFieldMenu.imagePasteAvailable ? qsTr("Paste image") : qsTr("Paste")
                    enabled: searchFieldMenu.imagePasteAvailable || (searchFieldMenu.textMode && searchField.canPaste)
                    onTriggered: {
                        if (!searchFieldMenu.imagePasteAvailable
                                || !searchToolbar.imageSearchController.pasteSearchImage())
                            searchField.paste()
                    }
                }
                MenuItem {
                    text: qsTr("Select All")
                    visible: searchFieldMenu.textMode
                    height: visible ? implicitHeight : 0
                    enabled: searchField.text.length > 0
                    onTriggered: searchField.selectAll()
                }
                MenuItem {
                    text: qsTr("Remove image reference")
                    visible: !searchFieldMenu.textMode
                    height: visible ? implicitHeight : 0
                    onTriggered: {
                        searchToolbar.imageSearchController.removeImageSearch()
                        searchToolbar.focusQuery()
                    }
                }
            }

            RowLayout {
                id: imageChip
                anchors { left: parent.left; right: cameraButton.left; leftMargin: 6; verticalCenter: parent.verticalCenter }
                visible: searchToolbar.imageLabel !== ""
                activeFocusOnTab: visible
                Accessible.name: searchToolbar.imageLabel
                Keys.onReturnPressed: searchToolbar.searchRequested("")
                Keys.onEnterPressed: searchToolbar.searchRequested("")
                Keys.onPressed: (event) => {
                    if (event.matches(StandardKey.Paste))
                        event.accepted = searchToolbar.imageSearchController.pasteSearchImage()
                }
                TapHandler {
                    acceptedButtons: Qt.RightButton
                    onTapped: searchFieldMenu.openFor(imageChip)
                }
                spacing: 5
                Image {
                    Layout.preferredWidth: 30
                    Layout.preferredHeight: 28
                    source: parent.visible ? searchToolbar.imageSearchController.imageSearchThumbnail : ""
                    fillMode: Image.PreserveAspectFit
                    cache: false
                }
                Label {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: searchToolbar.imageLabel
                    elide: Text.ElideRight
                    font.pixelSize: 13
                }
                ToolButton {
                    objectName: "partialMatchesButton"
                    Layout.preferredHeight: 26
                    checkable: true
                    checked: parent.visible && searchToolbar.imageSearchController.imageSearchPartialMatches
                    text: qsTr("Partial")
                    font.pixelSize: 11
                    font.bold: checked
                    highlighted: checked
                    topPadding: 0; bottomPadding: 0
                    leftPadding: 6; rightPadding: 6
                    Accessible.name: qsTr("Include partial matches")
                    ToolTip.text: qsTr("Also find photos that match part of this image, e.g. a close-up of someone in a group shot")
                    ToolTip.visible: hovered
                    ToolTip.delay: 600
                    onToggled: searchToolbar.imageSearchController.setImageSearchPartialMatches(checked)
                }
            }

            ToolButton {
                id: cameraButton
                objectName: "searchByImageButton"
                anchors { right: removeImageButton.visible ? removeImageButton.left : clearSearchButton.visible ? clearSearchButton.left : parent.right; rightMargin: 2; verticalCenter: parent.verticalCenter }
                visible: searchToolbar.imageSearchAvailable
                width: 28; height: 30
                padding: 3
                icon.source: "../../assets/camera_icon.svg"
                icon.width: 18; icon.height: 18
                Accessible.name: qsTr("Search by image")
                ToolTip.text: Accessible.name
                ToolTip.visible: hovered
                ToolTip.delay: 400
                onClicked: imagePopup.open()
                Keys.onReturnPressed: imagePopup.open()
                Keys.onEnterPressed: imagePopup.open()
            }

            ToolButton {
                id: removeImageButton
                objectName: "removeImageSearchButton"
                anchors { right: parent.right; rightMargin: 2; verticalCenter: parent.verticalCenter }
                width: 24; height: 30
                padding: 0
                visible: searchToolbar.imageLabel !== ""
                text: "×"
                Accessible.name: qsTr("Remove image reference")
                ToolTip.text: Accessible.name
                ToolTip.visible: hovered
                onClicked: {
                    searchToolbar.imageSearchController.removeImageSearch()
                    searchToolbar.focusQuery()
                }
                Keys.onReturnPressed: clicked()
                Keys.onEnterPressed: clicked()
            }

            Item {
                id: clearSearchButton
                objectName: "clearSearchButton"
                anchors { right: searchToolbar.aiSearchMode ? parent.right : searchHelpButton.left; rightMargin: 2; verticalCenter: parent.verticalCenter }
                width: 20; height: 20
                visible: searchField.visible && searchField.text.length > 0

                Text {
                    anchors.centerIn: parent
                    text: "×"
                    font.pixelSize: 16
                    color: Material.foreground
                    opacity: clearSearchMouse.containsMouse ? 1.0 : 0.45
                    Behavior on opacity { NumberAnimation { duration: 80 } }
                }

                MouseArea {
                    id: clearSearchMouse
                    objectName: "clearSearchMouse"
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: {
                        if (searchToolbar.imageSearchAvailable)
                            searchToolbar.imageSearchController.removeImageSearch()
                        searchField.text = ""
                        searchField.forceActiveFocus()
                        searchToolbar.searchRequested("")
                    }
                }
            }

            Item {
                id: searchHelpButton
                anchors { right: parent.right; rightMargin: 6; verticalCenter: parent.verticalCenter }
                width: 20; height: 20
                visible: !searchToolbar.aiSearchMode

                Text {
                    anchors.centerIn: parent
                    text: "?"
                    font.pixelSize: 13
                    font.bold: true
                    color: Material.foreground
                    opacity: searchHelpHover.hovered ? 1.0 : 0.45
                    Behavior on opacity { NumberAnimation { duration: 80 } }
                }

                HoverHandler { id: searchHelpHover }

                ToolTip {
                    id: searchHelpTip
                    visible: searchHelpHover.hovered
                    delay: 300
                    timeout: 20000
                    x: -contentItem.implicitWidth + searchHelpButton.width
                    y: searchHelpButton.height + 6
                    padding: 12

                    contentItem: ColumnLayout {
                        spacing: 8

                        Label {
                            text: qsTr("Search syntax")
                            font.pixelSize: 13
                            font.bold: true
                            color: searchToolbar.accentColor
                        }

                        GridLayout {
                            columns: 2
                            columnSpacing: 16
                            rowSpacing: 4

                            Label { text: qsTr("Example"); font.pixelSize: 11; font.bold: true; opacity: 0.65 }
                            Label { text: qsTr("Meaning"); font.pixelSize: 11; font.bold: true; opacity: 0.65 }

                            Label { text: "Canon EOS R5"; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("all terms in indexed text"); font.pixelSize: 12 }

                            Label { text: "Switzerland 2024"; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("both tokens (implicit AND)"); font.pixelSize: 12 }

                            Label { text: "canon OR nikon"; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("either token"); font.pixelSize: 12 }

                            Label { text: "\"red deer\" NOT captive"; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("phrase, excluding the second term"); font.pixelSize: 12 }

                            Label { text: "\"golden eagle\""; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("exact phrase"); font.pixelSize: 12 }

                            Label { text: "Fuji*"; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("prefix wildcard"); font.pixelSize: 12 }

                            Label { text: "tags:=\"red deer, landscape\""; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("all exact tag values; exclusions apply"); font.pixelSize: 12 }

                            Label { text: "description:=\"sunset\""; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("substring in embedded or custom description"); font.pixelSize: 12 }

                            Label { text: "embedded-tags:=\"landscape\""; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("non-excluded embedded keywords"); font.pixelSize: 12 }

                            Label { text: "custom-tags:=\"summer holiday\""; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("custom sidecar tags only"); font.pixelSize: 12 }

                            Label { text: "text:=\"golden eagle\""; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("phrase in non-tag text"); font.pixelSize: 12 }

                            Label { text: "text-not:=\"captive\""; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("exclude phrase from non-tag text"); font.pixelSize: 12 }

                            Label { text: "(Canon OR Nikon) tags:=\"wildlife\""; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("FTS OR plus an exact tag"); font.pixelSize: 12 }

                            Label { text: "tags:=\"red deer\" AND description:=\"golden\""; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("exact tag AND description"); font.pixelSize: 12 }

                            Label { text: "tags:=\"cat, playing\" OR text:=\"green\""; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { text: qsTr("exact tags OR non-tag text"); font.pixelSize: 12 }

                            Label { visible: searchToolbar.hybridSearchMode; text: "Canon ai:=\"deer\""; font.family: searchToolbar.monoFontFamily; font.pixelSize: 12 }
                            Label { visible: searchToolbar.hybridSearchMode; text: qsTr("metadata AND visual match"); font.pixelSize: 12 }
                        }

                        Rectangle {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 1
                            color: Qt.rgba(Material.foreground.r, Material.foreground.g, Material.foreground.b, 0.15)
                        }

                        Label {
                            text: qsTr("Tips")
                            font.pixelSize: 13
                            font.bold: true
                            color: searchToolbar.accentColor
                        }

                        Label {
                            text: qsTr("• Operators AND, OR, NOT must be UPPERCASE\n• Quote multi-word phrases\n• In ExifTool keys (e.g. GPS:GPSLatitude) the colon acts as a separator")
                            font.pixelSize: 12
                            lineHeight: 1.25
                            wrapMode: Text.WordWrap
                        }
                    }
                }
            }
        }

        Button {
            Layout.row: searchToolbar.stacked ? 1 : 0
            Layout.column: searchToolbar.stacked ? 1 : 3
            text: qsTr("Search")
            highlighted: true
            implicitHeight: 36
            Layout.preferredWidth: searchToolbar.compact ? 64 : implicitWidth
            font.pixelSize: 13
            onClicked: searchToolbar.searchRequested(searchField.text)
        }
    }

    FileDialog {
        id: imageFileDialog
        title: qsTr("Choose an image")
        fileMode: FileDialog.OpenFile
        nameFilters: searchToolbar.imageSearchAvailable
                     ? [searchToolbar.imageSearchController.imageSearchFileFilter()] : []
        onAccepted: {
            if (searchToolbar.imageSearchAvailable)
                searchToolbar.imageSearchController.searchByImageUrls([selectedFile])
            cameraButton.forceActiveFocus()
        }
        onRejected: cameraButton.forceActiveFocus()
    }

    Popup {
        id: imagePopup
        objectName: "searchByImagePopup"
        parent: Overlay.overlay
        readonly property point anchorPoint: cameraButton.parent.mapToItem(parent, cameraButton.x + cameraButton.width, cameraButton.y + cameraButton.height)
        width: Math.min(290, parent ? parent.width - 12 : 290)
        x: Math.max(6, anchorPoint.x - width)
        y: anchorPoint.y + 4
        modal: false
        focus: true
        closePolicy: Popup.CloseOnPressOutside
        onOpened: contentItem.forceActiveFocus()
        background: Rectangle {
            color: Material.dialogColor
            border.color: searchToolbar.accentColor
            radius: 6

            DropArea {
                id: popupDrop
                anchors.fill: parent
                onEntered: (drag) => { drag.accepted = drag.hasUrls }
                onDropped: (drop) => {
                    if (searchToolbar.imageSearchController.searchByImageUrls(drop.urls)) {
                        drop.acceptProposedAction()
                        imagePopup.close()
                        cameraButton.forceActiveFocus()
                    }
                }
            }
        }

        contentItem: ColumnLayout {
            spacing: 8
            Keys.onEscapePressed: {
                imagePopup.close()
                cameraButton.forceActiveFocus()
            }
            Keys.onPressed: (event) => {
                if (searchToolbar.imageSearchAvailable && event.matches(StandardKey.Paste)) {
                    event.accepted = searchToolbar.imageSearchController.pasteSearchImage()
                    if (event.accepted)
                        imagePopup.close()
                }
            }
            RowLayout {
                Layout.fillWidth: true
                Label { Layout.fillWidth: true; text: qsTr("Search by image"); font.bold: true }
                ToolButton {
                    text: "×"
                    Accessible.name: qsTr("Close")
                    onClicked: {
                        imagePopup.close()
                        cameraButton.forceActiveFocus()
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 72
                radius: 4
                color: popupDrop.containsDrag ? searchToolbar.color : "transparent"
                border.color: popupDrop.containsDrag ? searchToolbar.accentColor : Material.dividerColor
                Label {
                    anchors.fill: parent
                    text: qsTr("Drop or paste one image here")
                    wrapMode: Text.WordWrap
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                }
            }
            RowLayout {
                Button {
                    Layout.fillWidth: true
                    text: qsTr("Choose file…")
                    highlighted: true
                    onClicked: {
                        imagePopup.close()
                        imageFileDialog.open()
                    }
                }
                Button {
                    Layout.fillWidth: true
                    text: qsTr("Use preview")
                    enabled: searchToolbar.imageSearchAvailable && searchToolbar.imageSearchController.canSearchByPreview
                    onClicked: {
                        searchToolbar.previewImageSearchRequested()
                        imagePopup.close()
                        cameraButton.forceActiveFocus()
                    }
                }
            }
            Label {
                Layout.fillWidth: true
                text: qsTr("Search indexed photos on this device")
                font.pixelSize: 11
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
            }
        }
    }
}
