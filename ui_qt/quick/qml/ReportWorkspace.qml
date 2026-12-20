pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls.Basic as Basic
import QtQuick.Layouts
import "DialogState.js" as DialogState

Rectangle {
    id: page
    objectName: "quick_report_workspace"
    required property var bridge
    required property var colors
    readonly property var reportState: bridge.snapshot
    readonly property bool available: !!reportState.ready && !reportState.busy
    readonly property bool compactActions: width < 700 || height < 400
    property int activeTab: 0
    property string loadedReportId: ""
    property bool settingsPending: false
    color: colors.inset
    Accessible.role: Accessible.Pane
    Accessible.name: "Experiment report"

    function act(action, payload) {
        bridge.act(action, payload || {})
    }

    function loadSettings() {
        rootField.text = reportState.root || ""
        outputField.text = reportState.output || ""
        deviceField.text = reportState.device || ""
        titleField.text = reportState.title || ""
        descriptionField.text = reportState.description || ""
        autoField.checked = reportState.auto !== false
    }

    function loadReport() {
        loadedReportId = reportState.reportId || ""
        settingsPending = false
        loadSettings()
        pointEditor.load(null)
        figureEditor.load(null)
        figureList.currentIndex = -1
    }

    function localPath(url) {
        const decoded = decodeURIComponent(url.toString())
        if (/^file:\/\/\/[A-Za-z]:/.test(decoded))
            return decoded.slice(8)
        if (decoded.startsWith("file:///"))
            return decoded.slice(7)
        return decoded.startsWith("file://") ? "//" + decoded.slice(7) : decoded
    }

    function folderUrl(path, fallback) {
        const name = path.trim().replace(/\\/g, "/")
        if (name.startsWith("file:"))
            return name
        const encoded = encodeURI(name).replace(/#/g, "%23").replace(/\?/g, "%3F")
        if (name.startsWith("//"))
            return "file:" + encoded
        if (/^[A-Za-z]:\//.test(name))
            return "file:///" + encoded
        if (name.startsWith("/"))
            return "file://" + encoded
        return fallback || ""
    }

    function linkReport(folder) {
        outputField.text = localPath(folder)
        settingsPending = true
        act("link", {
            root: rootField.text.trim(),
            output: folder.toString(),
            device: deviceField.text.trim()
        })
    }

    onReportStateChanged: {
        if (nasStatus && reportState.nasLinked)
            nasStatus.text = bridge.nasStatus()
        if (loadedReportId !== (reportState.reportId || ""))
            loadReport()
        else if (!reportState.busy) {
            if (settingsPending) {
                settingsPending = false
                if (!reportState.error)
                    loadSettings()
            }
            if (pointEditor)
                pointEditor.finishPending()
        }
        if (!reportState.ready)
            activeTab = 0
    }
    Component.onCompleted: loadReport()

    component Heading: Text {
        Layout.fillWidth: true
        color: page.colors.text
        font.pixelSize: 15
        font.weight: Font.DemiBold
        wrapMode: Text.Wrap
        Accessible.role: Accessible.Heading
    }

    component Caption: Text {
        Layout.fillWidth: true
        color: page.colors.muted
        font.pixelSize: 12
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
    }

    component Button: AppButton {
        colors: page.colors
    }

    component ReportField: Basic.TextField {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        implicitHeight: 32
        padding: 7
        selectByMouse: true
        color: page.colors.text
        placeholderTextColor: page.colors.muted
        background: Rectangle {
            radius: 4
            color: page.colors.control
            border.color: parent.activeFocus ? page.colors.focus : page.colors.border
        }
    }

    component ReportText: Basic.TextArea {
        Layout.fillWidth: true
        Layout.minimumHeight: 64
        padding: 7
        selectByMouse: true
        wrapMode: TextEdit.Wrap
        textFormat: TextEdit.PlainText
        color: page.colors.text
        placeholderTextColor: page.colors.muted
        background: Rectangle {
            radius: 4
            color: page.colors.control
            border.color: parent.activeFocus ? page.colors.focus : page.colors.border
        }
    }

    AppFolderDialog {
        id: experimentDialog
        objectName: "report_experiment_dialog"
        colors: page.colors
        parentWindow: page.Window.window
        title: "Choose experiment folder"
        onAccepted: rootField.text = page.localPath(selectedFolder)
    }

    AppFolderDialog {
        id: reportLinkDialog
        objectName: "report_link_dialog"
        colors: page.colors
        parentWindow: page.Window.window
        title: "Link report folder"
        onAccepted: page.linkReport(selectedFolder)
    }

    AppFolderDialog {
        id: reportOutputDialog
        objectName: "report_output_dialog"
        colors: page.colors
        parentWindow: page.Window.window
        title: "Choose output folder"
        onAccepted: outputField.text = page.localPath(selectedFolder)
    }

    AppFileDialog {
        id: mapDialog
        objectName: "report_map_dialog"
        colors: page.colors
        parentWindow: page.Window.window
        title: "Choose device structure image"
        nameFilters: ["Images (*.png *.jpg *.jpeg *.webp)"]
        onAccepted: page.act("map", {url: selectedFile.toString()})
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: toolbar.implicitHeight + 20
            color: page.colors.surface

            ColumnLayout {
                id: toolbar
                anchors.fill: parent
                anchors.margins: 10
                spacing: 7

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    Heading { text: "Experiment report"; font.pixelSize: 17 }
                    AppComboBox {
                        id: reportSelect
                        objectName: "report_select"
                        Accessible.name: "Saved report"
                        colors: page.colors
                        Layout.preferredWidth: Math.min(230, page.width * 0.33)
                        Layout.preferredHeight: 30
                        visible: count > 0
                        enabled: !page.reportState.busy
                        model: page.reportState.reports || []
                        textRole: "label"
                        valueRole: "id"
                        currentIndex: (page.reportState.reports || []).findIndex(function(report) {
                            return report.id === page.reportState.reportId
                        })
                        onActivated: page.act("select", {id: currentValue})
                    }
                    Button {
                        objectName: "report_new"
                        text: "New report"
                        visible: page.reportState.ready || reportSelect.count > 0
                        enabled: !page.reportState.busy
                        onClicked: {
                            page.act("new")
                            page.loadReport()
                            page.activeTab = 0
                        }
                    }
                }

                Flow {
                    Layout.fillWidth: true
                    spacing: 5
                    Button { objectName: "report_setup_tab"; text: "Settings"; checkable: true; autoExclusive: true; checked: page.activeTab === 0; onClicked: page.activeTab = 0 }
                    Button { objectName: "report_map_tab"; text: "Device map"; checkable: true; autoExclusive: true; checked: page.activeTab === 1; enabled: !!page.reportState.ready; onClicked: page.activeTab = 1 }
                    Button { objectName: "report_figures_tab"; text: "Figures"; checkable: true; autoExclusive: true; checked: page.activeTab === 2; enabled: !!page.reportState.ready; onClicked: page.activeTab = 2 }
                }

                Flow {
                    Layout.fillWidth: true
                    visible: !!page.reportState.ready
                    spacing: 5
                    Button { objectName: "report_open"; text: "Open HTML"; primary: true; enabled: page.available; onClicked: page.act("open") }
                    Button { objectName: "report_import"; text: "Import results"; enabled: page.available; onClicked: page.act("import") }
                    Button { objectName: "report_standalone"; text: "Export single HTML"; description: "Export an optional shareable HTML snapshot"; visible: !page.compactActions; enabled: page.available; onClicked: page.act("standalone") }
                    Button { objectName: "report_folder"; text: "Report folder"; visible: !page.compactActions; enabled: page.available; onClicked: page.act("folder") }
                    Button { objectName: "report_refresh"; text: "Refresh layout"; visible: !page.compactActions; enabled: page.available; onClicked: page.act("refresh") }
                    Button {
                        objectName: "report_more"
                        text: "More…"
                        description: "More report actions"
                        visible: page.compactActions
                        enabled: page.available
                        onClicked: reportActions.popup(0, height)
                        Basic.Menu {
                            id: reportActions
                            palette.window: page.colors.surface
                            palette.buttonText: page.colors.text
                            palette.highlight: page.colors.selected
                            palette.highlightedText: page.colors.text
                            Basic.MenuItem { text: "Export shareable HTML snapshot"; onTriggered: page.act("standalone") }
                            Basic.MenuItem { text: "Open report folder"; onTriggered: page.act("folder") }
                            Basic.MenuItem { text: "Refresh layout"; onTriggered: page.act("refresh") }
                        }
                    }
                }
            }
        }

        Rectangle { Layout.fillWidth: true; Layout.preferredHeight: 1; color: page.colors.border }

        StackLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            currentIndex: page.activeTab

            Basic.ScrollView {
                id: setupScroll
                padding: 12
                contentWidth: availableWidth
                clip: true

                ColumnLayout {
                    width: Math.min(setupScroll.availableWidth, 750)
                    spacing: 8
                    enabled: !page.reportState.busy
                    Heading { text: page.reportState.ready ? "Report settings" : "Set up a report" }
                    Caption {
                        visible: !!page.reportState.ready
                        text: "Automatic updates use this experiment folder and the linked report folder."
                    }
                    RowLayout {
                        visible: !!page.reportState.ready && !!page.reportState.nasLinked
                        Layout.fillWidth: true
                        Button {
                            objectName: "report_open_nas"
                            text: "Open NAS report"
                            enabled: page.available
                            onClicked: page.act("open-nas")
                        }
                        Caption {
                            id: nasStatus
                            objectName: "report_nas_status"
                            Layout.fillWidth: true
                            Timer {
                                running: nasStatus.visible && page.activeTab === 0
                                interval: 10000
                                repeat: true
                                triggeredOnStart: true
                                onTriggered: nasStatus.text = page.bridge.nasStatus()
                            }
                        }
                    }
                    Basic.CheckBox {
                        objectName: "report_nas_html"
                        visible: !!page.reportState.ready && !!page.reportState.nasLinked
                        text: "Also publish index.html to NAS"
                        checked: !!page.reportState.nasHtml
                        onToggled: page.act("nas-html", {enabled: checked})
                        palette.windowText: page.colors.text
                        palette.text: page.colors.text
                        palette.dark: page.colors.border
                    }
                    Rectangle {
                        id: linkPanel
                        objectName: "report_link_drop_panel"
                        Layout.fillWidth: true
                        visible: !page.reportState.ready
                        implicitHeight: linkContent.implicitHeight + 20
                        color: linkDrop.containsDrag ? page.colors.selected : page.colors.surface
                        border.color: linkDrop.containsDrag ? page.colors.accent : page.colors.border
                        radius: 5

                        DropArea {
                            id: linkDrop
                            objectName: "report_link_drop"
                            anchors.fill: parent
                            enabled: linkButton.enabled
                            onEntered: function(drag) {
                                drag.accepted = drag.hasUrls && drag.urls.length === 1
                                    && drag.urls[0].toString().startsWith("file:")
                            }
                            onDropped: function(drop) {
                                drop.acceptProposedAction()
                                page.linkReport(drop.urls[0])
                            }
                        }

                        ColumnLayout {
                            id: linkContent
                            anchors.fill: parent
                            anchors.margins: 10
                            spacing: 5
                            Caption {
                                text: rootField.text.trim() ? "Experiment folder  " + rootField.text.trim() : "Choose the experiment folder below."
                                maximumLineCount: 2
                                elide: Text.ElideRight
                            }
                            Caption {
                                text: deviceField.text.trim() ? "Device  " + deviceField.text.trim() : "The device ID will be detected from the experiment."
                            }
                            Flow {
                                Layout.fillWidth: true
                                spacing: 7
                                Button {
                                    id: linkButton
                                    objectName: "report_link_folder"
                                    text: "Link report folder…"
                                    primary: true
                                    enabled: !!rootField.text.trim()
                                    onClicked: {
                                        const folder = page.folderUrl(outputField.text,
                                            page.folderUrl(rootField.text, page.reportState.rootUrl))
                                        DialogState.prepareFolder(reportLinkDialog, folder)
                                        reportLinkDialog.open()
                                    }
                                }
                                Caption {
                                    width: Math.min(parent.width, implicitWidth)
                                    height: 30
                                    verticalAlignment: Text.AlignVCenter
                                    text: "Or drop the Dropbox sample folder here."
                                }
                            }
                        }
                    }
                    Heading {
                        visible: !page.reportState.ready
                        text: "Manual settings"
                    }
                    Caption { text: "Experiment folder" }
                    RowLayout {
                        Layout.fillWidth: true
                        ReportField {
                            id: rootField
                            objectName: "report_root"
                            Accessible.name: "Experiment folder"
                            placeholderText: "Folder containing the experiment data"
                        }
                        Button {
                            objectName: "report_browse_root"
                            text: "Browse…"
                            description: "Choose experiment folder"
                            onClicked: {
                                DialogState.prepareFolder(experimentDialog, page.folderUrl(rootField.text, page.reportState.rootUrl))
                                experimentDialog.open()
                            }
                        }
                    }
                    Caption { text: "Output folder (optional)" }
                    RowLayout {
                        Layout.fillWidth: true
                        ReportField {
                            id: outputField
                            objectName: "report_output"
                            Accessible.name: "Output folder"
                            placeholderText: "Default: experiment/Reports/device ID"
                        }
                        Button {
                            objectName: "report_browse_output"
                            text: "Browse…"
                            description: "Choose output folder"
                            onClicked: {
                                DialogState.prepareFolder(reportOutputDialog, page.folderUrl(outputField.text,
                                    page.folderUrl(rootField.text, page.reportState.outputUrl || page.reportState.rootUrl)))
                                reportOutputDialog.open()
                            }
                        }
                    }
                    GridLayout {
                        Layout.fillWidth: true
                        columns: 2
                        columnSpacing: 8
                        rowSpacing: 6
                        Caption { text: "Device ID"; Layout.preferredWidth: 160 }
                        Caption { text: "Report title"; Layout.preferredWidth: 300 }
                        ReportField { id: deviceField; objectName: "report_device"; Accessible.name: "Device ID"; Layout.preferredWidth: 160 }
                        ReportField { id: titleField; objectName: "report_title"; Accessible.name: "Report title"; Layout.preferredWidth: 300 }
                    }
                    Caption { text: "Introduction" }
                    ReportText {
                        id: descriptionField
                        objectName: "report_description"
                        Accessible.name: "Introduction"
                        placeholderText: "Describe the device and measurements"
                    }
                    Basic.CheckBox {
                        id: autoField
                        objectName: "report_auto"
                        text: "Update report automatically after plot export"
                        palette.windowText: page.colors.text
                        palette.text: page.colors.text
                        palette.dark: page.colors.border
                    }
                    Button {
                        objectName: "report_save"
                        text: page.reportState.ready ? "Save settings" : "Create report"
                        primary: true
                        enabled: !!rootField.text.trim() && !!deviceField.text.trim()
                        onClicked: {
                            page.settingsPending = true
                            page.act("save", {
                                root: rootField.text.trim(),
                                output: outputField.text.trim(),
                                device: deviceField.text.trim(),
                                title: titleField.text.trim(),
                                description: descriptionField.text,
                                auto: autoField.checked
                            })
                        }
                    }
                    Caption {
                        visible: !!page.reportState.ready
                        text: "To arrange figures with AI, open the report folder and use its REPORT.md and layout.json in an experiment analysis chat. Refresh the layout after saving changes."
                    }
                }
            }

            Basic.ScrollView {
                id: mapScroll
                padding: 12
                contentWidth: availableWidth
                clip: true

                ColumnLayout {
                    width: mapScroll.availableWidth
                    spacing: 9
                    RowLayout {
                        Layout.fillWidth: true
                        Heading { text: "Device structure" }
                        Button {
                            objectName: "report_choose_map"
                            text: page.reportState.mapUrl ? "Replace image…" : "Choose image…"
                            enabled: page.available
                            onClicked: {
                                DialogState.prepareFile(mapDialog, page.reportState.rootUrl, "")
                                mapDialog.open()
                            }
                        }
                    }
                    GridLayout {
                        Layout.fillWidth: true
                        columns: width >= 720 ? 2 : 1
                        columnSpacing: 12
                        rowSpacing: 10

                        Rectangle {
                            id: mapFrame
                            Layout.fillWidth: true
                            Layout.preferredWidth: 580
                            Layout.preferredHeight: Math.min(400, Math.max(190, width * 0.63))
                            Layout.alignment: Qt.AlignTop
                            color: page.colors.surface
                            border.color: page.colors.border
                            radius: 5

                            Image {
                                id: mapImage
                                objectName: "report_map_image"
                                anchors.fill: parent
                                anchors.margins: 8
                                source: page.reportState.mapUrl || ""
                                asynchronous: true
                                fillMode: Image.PreserveAspectFit
                                Accessible.name: "Device structure image"

                                Item {
                                    anchors.centerIn: parent
                                    width: mapImage.paintedWidth
                                    height: mapImage.paintedHeight
                                    visible: mapImage.status === Image.Ready

                                    MouseArea {
                                        id: positionTarget
                                        objectName: "report_map_click_area"
                                        anchors.fill: parent
                                        enabled: page.available
                                        cursorShape: Qt.CrossCursor
                                        onClicked: function(mouse) {
                                            if (!pointEditor.moving)
                                                pointEditor.load(null)
                                            pointEditor.moving = false
                                            pointEditor.mapX = mouse.x / width
                                            pointEditor.mapY = mouse.y / height
                                            pointName.forceActiveFocus()
                                        }
                                    }

                                    Repeater {
                                        model: page.reportState.points || []
                                        delegate: Button {
                                            required property var modelData
                                            compact: true
                                            width: Math.min(110, implicitWidth)
                                            height: 24
                                            x: Math.max(0, Math.min(positionTarget.width - width, modelData.x * positionTarget.width - width / 2))
                                            y: Math.max(0, Math.min(positionTarget.height - height, modelData.y * positionTarget.height - height / 2))
                                            text: modelData.name
                                            description: "Edit point " + modelData.name
                                            visible: pointEditor.pointKey !== modelData.name || !pointEditor.moving && !pointEditor.positionChanged
                                            primary: pointEditor.pointKey === modelData.name
                                            onClicked: pointEditor.load(modelData)
                                        }
                                    }

                                    Rectangle {
                                        width: 12
                                        height: 12
                                        radius: 6
                                        x: pointEditor.mapX * positionTarget.width - width / 2
                                        y: pointEditor.mapY * positionTarget.height - height / 2
                                        visible: pointEditor.hasPosition && pointEditor.positionChanged
                                        color: page.colors.accent
                                        border.color: page.colors.selectedText
                                    }
                                }
                            }

                            Caption {
                                anchors.centerIn: parent
                                width: parent.width - 20
                                horizontalAlignment: Text.AlignHCenter
                                visible: mapImage.status !== Image.Ready
                                text: mapImage.status === Image.Error ? "Image could not be loaded"
                                    : mapImage.status === Image.Loading ? "Loading image…" : "Choose a device structure image to mark measurement points."
                            }
                        }

                        ColumnLayout {
                            id: pointEditor
                            Layout.fillWidth: true
                            Layout.preferredWidth: 320
                            Layout.alignment: Qt.AlignTop
                            spacing: 6
                            property string pointKey: ""
                            property real mapX: -1
                            property real mapY: -1
                            property real originalX: -1
                            property real originalY: -1
                            property bool moving: false
                            property string pendingSave: ""
                            property string pendingRemoval: ""
                            readonly property bool hasPosition: mapX >= 0 && mapY >= 0
                            readonly property bool positionChanged: mapX !== originalX || mapY !== originalY

                            function load(point) {
                                pointKey = point ? point.name : ""
                                mapX = point ? point.x : -1
                                mapY = point ? point.y : -1
                                originalX = mapX
                                originalY = mapY
                                moving = false
                                pendingSave = ""
                                pendingRemoval = ""
                                pointName.text = pointKey
                                pointAliases.text = point ? (point.aliases || []).join(", ") : ""
                                pointLayers.text = point ? (point.layers || []).join(", ") : ""
                            }

                            function finishPending() {
                                const savedName = pendingSave
                                const removedName = pendingRemoval
                                pendingSave = ""
                                pendingRemoval = ""
                                if ((!savedName && !removedName) || page.reportState.error)
                                    return
                                const points = page.reportState.points || []
                                const saved = savedName ? points.find(function(point) { return point.name === savedName }) : null
                                if (saved)
                                    load(saved)
                                else if (removedName && !points.some(function(point) { return point.name === removedName }))
                                    load(null)
                            }

                            Heading { text: pointEditor.pointKey ? "Edit point" : "Mark a point" }
                            AppComboBox {
                                objectName: "report_select_point"
                                Accessible.name: "Saved point"
                                colors: page.colors
                                Layout.fillWidth: true
                                Layout.preferredHeight: 30
                                visible: count > 0
                                enabled: page.available
                                model: page.reportState.points || []
                                textRole: "name"
                                displayText: currentIndex < 0 ? "Select a saved point…" : currentText
                                currentIndex: (page.reportState.points || []).findIndex(function(point) {
                                    return point.name === pointEditor.pointKey
                                })
                                onActivated: pointEditor.load((page.reportState.points || [])[currentIndex])
                            }
                            Caption {
                                text: pointEditor.moving ? "Click the new position on the map." : pointEditor.hasPosition
                                    ? "Position  " + Math.round(100 * pointEditor.mapX) + "% across, " + Math.round(100 * pointEditor.mapY) + "% down"
                                    : "Click the map to mark a new point, or select a saved point to edit it."
                            }
                            Caption { text: "Name" }
                            ReportField {
                                id: pointName; objectName: "report_point_name"; Accessible.name: "Point name"
                                enabled: pointEditor.hasPosition && page.available
                            }
                            Caption { text: "Aliases" }
                            ReportField {
                                id: pointAliases; objectName: "report_point_aliases"; Accessible.name: "Point aliases"
                                placeholderText: "Separate aliases with commas"
                                enabled: pointEditor.hasPosition && page.available
                            }
                            Caption { text: "Layers" }
                            ReportField {
                                id: pointLayers; objectName: "report_point_layers"; Accessible.name: "Point layers"
                                placeholderText: "Separate layers with commas"
                                enabled: pointEditor.hasPosition && page.available
                            }
                            Flow {
                                Layout.fillWidth: true
                                spacing: 5
                                Button {
                                    objectName: "report_save_point"
                                    text: "Save point"
                                    primary: true
                                    enabled: pointEditor.hasPosition && !!pointName.text.trim() && page.available
                                    onClicked: {
                                        const name = pointName.text.trim()
                                        pointEditor.pendingSave = name
                                        page.act("point", {
                                            name: name, originalName: pointEditor.pointKey, x: pointEditor.mapX, y: pointEditor.mapY,
                                            aliases: pointAliases.text, layers: pointLayers.text
                                        })
                                    }
                                }
                                Button {
                                    objectName: "report_move_point"
                                    text: pointEditor.moving ? "Cancel move" : "Move on map"
                                    visible: !!pointEditor.pointKey && mapImage.status === Image.Ready
                                    enabled: page.available
                                    onClicked: pointEditor.moving = !pointEditor.moving
                                }
                                Button {
                                    objectName: "report_remove_point"
                                    text: "Remove point"
                                    visible: !!pointEditor.pointKey
                                    enabled: page.available
                                    onClicked: {
                                        pointEditor.pendingRemoval = pointEditor.pointKey
                                        page.act("removePoint", {name: pointEditor.pointKey})
                                    }
                                }
                            }
                        }
                    }
                }
            }

            Basic.ScrollView {
                id: figureScroll
                padding: 12
                contentWidth: availableWidth
                clip: true

                ColumnLayout {
                    width: figureScroll.availableWidth
                    spacing: 9
                    Heading { text: "Report figures" }
                    Caption {
                        text: figureList.count ? figureList.count + (figureList.count === 1 ? " figure" : " figures")
                            : "No figures in this report. Import existing results or export a plot from its workflow."
                    }

                    GridLayout {
                        Layout.fillWidth: true
                        visible: figureList.count > 0
                        columns: width >= 720 ? 2 : 1
                        columnSpacing: 12
                        rowSpacing: 10

                        Rectangle {
                            Layout.fillWidth: true
                            Layout.preferredWidth: 380
                            Layout.preferredHeight: Math.min(390, Math.max(145, figureList.count * 43 + 2))
                            Layout.alignment: Qt.AlignTop
                            color: page.colors.surface
                            border.color: page.colors.border
                            radius: 5

                            ListView {
                                id: figureList
                                objectName: "report_figure_list"
                                anchors.fill: parent
                                anchors.margins: 1
                                clip: true
                                boundsBehavior: Flickable.StopAtBounds
                                model: page.reportState.figures || []
                                currentIndex: -1
                                Accessible.name: "Report figures"
                                Basic.ScrollBar.vertical: Basic.ScrollBar {}
                                Keys.onReturnPressed: if (currentIndex >= 0) figureEditor.load((page.reportState.figures || [])[currentIndex])

                                delegate: Basic.ItemDelegate {
                                    id: figureRow
                                    required property var modelData
                                    required property int index
                                    width: ListView.view.width
                                    height: 43
                                    highlighted: figureEditor.figureKey === modelData.id
                                    Accessible.name: figureLabel.text
                                    onClicked: {
                                        figureList.currentIndex = index
                                        figureEditor.load(modelData)
                                    }
                                    contentItem: ColumnLayout {
                                        spacing: 1
                                        Text {
                                            id: figureLabel
                                            Layout.fillWidth: true
                                            text: figureRow.modelData.title || figureRow.modelData.source || "Untitled figure"
                                            textFormat: Text.PlainText
                                            elide: Text.ElideRight
                                            color: page.colors.text
                                            font.pixelSize: 12
                                        }
                                        Caption {
                                            text: [figureRow.modelData.product, figureRow.modelData.date, figureRow.modelData.point || figureRow.modelData.position,
                                                figureRow.modelData.hidden ? "Hidden" : ""].filter(Boolean).join(" · ")
                                            wrapMode: Text.NoWrap
                                            elide: Text.ElideRight
                                            font.pixelSize: 10
                                        }
                                    }
                                    background: Rectangle {
                                        color: figureRow.highlighted ? page.colors.selected : figureRow.hovered ? page.colors.hover : page.colors.surface
                                        border.color: figureRow.visualFocus ? page.colors.focus : page.colors.border
                                    }
                                }
                            }
                        }

                        ColumnLayout {
                            id: figureEditor
                            Layout.fillWidth: true
                            Layout.preferredWidth: 520
                            Layout.alignment: Qt.AlignTop
                            spacing: 6
                            property string figureKey: ""
                            readonly property var figure: figureKey ? (page.reportState.figures || []).find(function(item) { return item.id === figureKey }) : null
                            property var savedFigure: null

                            function matches(item) {
                                return item && figureTitle.text === (item.title || "") && figureSection.text === (item.section || "")
                                    && figureNote.text === (item.note || "") && figureHidden.checked === !!item.hidden
                            }

                            onFigureChanged: {
                                if (figure && savedFigure && (matches(savedFigure) || matches(figure)))
                                    populate(figure)
                            }

                            function load(item) {
                                if (item && item.id === figureKey)
                                    return
                                populate(item)
                            }

                            function populate(item) {
                                figureKey = item ? item.id : ""
                                savedFigure = item
                                figureTitle.text = item ? item.title || "" : ""
                                figureSection.text = item ? item.section || "" : ""
                                figureNote.text = item ? item.note || "" : ""
                                figureHidden.checked = !!(item && item.hidden)
                            }

                            Caption { visible: !figureEditor.figure; text: "Select a figure to see its preview and report settings." }
                            ColumnLayout {
                                Layout.fillWidth: true
                                visible: !!figureEditor.figure
                                enabled: page.available
                                spacing: 6
                                Image {
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: 184
                                    visible: status === Image.Loading || status === Image.Ready
                                    source: figureEditor.figure ? figureEditor.figure.thumbnailUrl || "" : ""
                                    sourceSize: Qt.size(900, 450)
                                    cache: false
                                    asynchronous: true
                                    fillMode: Image.PreserveAspectFit
                                    Accessible.name: "Selected plot preview"
                                }
                                Caption {
                                    visible: !!text
                                    text: {
                                        const figure = figureEditor.figure
                                        return figure ? [figure.product, figure.date, figure.point || figure.position,
                                            figure.temperature, figure.field, figure.angle, figure.scan].filter(function(value) {
                                                return value !== undefined && value !== null && value !== ""
                                            }).join(" · ") : ""
                                    }
                                }
                                Caption { text: "Figure title" }
                                ReportField { id: figureTitle; objectName: "report_figure_title"; Accessible.name: "Figure title" }
                                Caption { text: "Section" }
                                ReportField { id: figureSection; objectName: "report_figure_section"; Accessible.name: "Figure section" }
                                Caption { text: "Note" }
                                ReportText { id: figureNote; objectName: "report_figure_note"; Accessible.name: "Figure note" }
                                Basic.CheckBox {
                                    id: figureHidden
                                    objectName: "report_figure_hidden"
                                    text: "Hide in HTML report"
                                    palette.windowText: page.colors.text
                                    palette.text: page.colors.text
                                    palette.dark: page.colors.border
                                }
                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 5
                                    Button {
                                        objectName: "report_save_figure"
                                        text: "Save figure settings"
                                        primary: true
                                        onClicked: page.act("figure", {
                                            id: figureEditor.figureKey, title: figureTitle.text.trim(),
                                            section: figureSection.text.trim(), note: figureNote.text, hidden: figureHidden.checked
                                        })
                                    }
                                    Button {
                                        objectName: "report_edit_figure"
                                        text: "Edit plot…"
                                        enabled: !!figureEditor.figure && figureEditor.figure.editable === true
                                        onClicked: page.act("edit", {id: figureEditor.figureKey})
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: Math.max(32, footer.implicitHeight + 12)
            color: page.colors.surface
            visible: !!page.reportState.status || !!page.reportState.busy
            RowLayout {
                id: footer
                anchors.fill: parent
                anchors.leftMargin: 10
                anchors.rightMargin: 10
                spacing: 6
                Basic.BusyIndicator {
                    Layout.preferredWidth: 22
                    Layout.preferredHeight: 22
                    running: !!page.reportState.busy
                    visible: running
                }
                Caption {
                    objectName: "report_status"
                    text: page.reportState.status || ""
                    color: page.reportState.error ? page.colors.error : page.colors.muted
                    maximumLineCount: 3
                    elide: Text.ElideRight
                    Accessible.name: text
                }
            }
        }
    }
}
