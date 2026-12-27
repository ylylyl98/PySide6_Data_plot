pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic as Basic
import QtQuick.Layouts
import QtQuick.Window
import Dptk 1.0
import "NumericFormat.js" as NumericFormat

Rectangle {
    id: page
    objectName: "quick_megasweep_workspace"
    required property var bridge
    required property var colors
    readonly property var state: bridge ? bridge.snapshot : ({})
    color: colors.inset
    Accessible.role: Accessible.Pane
    Accessible.name: "Megasweep plot and background references"
    onColorsChanged: if (bridge) bridge.setPalette(colors)
    Component.onCompleted: if (bridge) bridge.setPalette(colors)

    component ToolbarButton: AppButton {
        colors: page.colors
        compact: true
        implicitHeight: 26
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        Flow {
            Layout.fillWidth: true
            Layout.margins: 4
            spacing: 3
            ToolbarButton { text: "Leave figure edit"; visible: page.state.savedFigureActive === true; onClicked: page.bridge.invoke("close-slide-figure") }
            ToolbarButton { objectName: "megasweep_return_to_map"; text: "Analysis map"; visible: page.state.mode !== "Transport"; checked: !page.state.reflectionPreviewVisible && page.state.values?.view !== "slice"; enabled: !page.state.busy && !!page.state.sourceFile; onClicked: if (!checked) page.bridge.invoke("return-to-map") }
            ToolbarButton { objectName: "megasweep_reflection_preview"; text: page.state.mode === "PL" ? "Spectra" : "Reference spectra"; visible: page.state.mode !== "Transport"; checked: page.state.reflectionPreviewVisible === true; enabled: !page.state.busy && !!page.state.sourceFile; onClicked: if (!page.state.reflectionPreviewVisible) page.bridge.invoke("reflection-preview") }
            ToolbarButton { objectName: "megasweep_spectral_cut"; text: "Spectral cut"; visible: page.state.mode !== "Transport"; checked: !page.state.reflectionPreviewVisible && page.state.values?.view === "slice"; enabled: !page.state.busy && !!page.state.sourceFile; onClicked: if (!checked) page.bridge.invoke("show-spectral-cut") }
            RowLayout {
                id: series
                readonly property var plan: page.state.sliceExport || ({})
                visible: page.state.mode !== "Transport" || page.state.values?.view === "slice"
                spacing: 6
                ToolbarButton { objectName: "megasweep_export_batch"; text: "Export all slices"; primary: true; enabled: !page.state.busy && (page.state.mode === "Transport" ? page.state.canExport : page.state.canExportSlices) === true; onClicked: page.bridge.invoke("export-batch") }
                Basic.CheckBox {
                    id: sameScale
                    objectName: "megasweep_same_scale"
                    visible: page.state.mode !== "Transport"
                    text: "Same color scale"
                    checked: series.plan.sameScale === true
                    enabled: !page.state.busy && series.plan.canChoose === true
                    spacing: 4
                    padding: 0
                    implicitHeight: 26
                    contentItem: Text { leftPadding: sameScale.indicator.width + sameScale.spacing; text: sameScale.text; color: sameScale.enabled ? page.colors.text : page.colors.muted; verticalAlignment: Text.AlignVCenter }
                    onToggled: page.bridge.setSameScale(checked)
                }
                Basic.Label { objectName: "megasweep_series_plan"; visible: text.length > 0; text: series.plan.plan || ""; color: page.colors.muted; font.pixelSize: 11 }
            }
            ToolbarButton { objectName: "megasweep_slice_previous"; text: "‹ Previous"; description: "Previous value"; visible: page.state.values && page.state.values.view === "slice" && !page.state.reflectionPreviewVisible; autoRepeat: true; enabled: page.state.canStepSlice ?? (!page.state.busy && !!page.state.sourceFile); onClicked: page.bridge.invoke("slice-previous") }
            ToolbarButton { objectName: "megasweep_slice_next"; text: "Next ›"; description: "Next value"; visible: page.state.values && page.state.values.view === "slice" && !page.state.reflectionPreviewVisible; autoRepeat: true; enabled: page.state.canStepSlice ?? (!page.state.busy && !!page.state.sourceFile); onClicked: page.bridge.invoke("slice-next") }
            RowLayout {
                spacing: 3
                visible: page.state.mode !== "Transport"
                Basic.Label { text: "Map quantity"; color: page.colors.text }
                AppComboBox {
                    id: quantity
                    objectName: "megasweep_map_quantity"
                    Layout.preferredWidth: 206
                    implicitHeight: 26
                    colors: page.colors
                    readonly property var options: (page.state.parameterGroups || []).find(g => g.key === "data")?.fields.find(f => f.key === "view")?.options.filter(o => o.value !== "slice") || []
                    model: options.map(o => o.label)
                    readonly property string metric: page.state.values?.view === "slice" ? (page.state.values.last_map_view || "") : (page.state.values?.view || "")
                    currentIndex: options.findIndex(o => o.value === metric)
                    enabled: !page.state.busy
                    Accessible.name: "Map quantity"
                    // The map beside a cut changes in its place.
                    onActivated: index => page.bridge.setParameter(page.state.values?.view === "slice" && (page.state.mode === "PL" || !page.state.reflectionPreviewVisible) ? "last_map_view" : "view", options[index].value)
                }
            }
            ToolbarButton { objectName: "megasweep_peak_marks"; text: "Peak marks"; visible: page.state.reflectionPreviewVisible === true || page.state.pointBeside === true; checked: page.state.peakMarks === true; onClicked: page.bridge.setPeakMarks(!checked) }
            ToolbarButton { objectName: "megasweep_point_spectrum"; text: "Spectrum"; description: "Spectrum under the cut"; visible: page.state.pointBeside === true; checked: page.state.spectrumShown === true; onClicked: page.bridge.setSpectrumShown(!checked) }
            // Last, and with its room reserved: a second line of buttons would move the plot.
            ToolbarButton { objectName: "megasweep_cancel"; text: "Cancel"; enabled: page.state.busy === true; opacity: enabled ? 1 : 0; onClicked: page.bridge.invoke("cancel") }
        }
        Item {
            id: limitsRow
            // Plain widths: in a layout, a line that wraps and its own width change each other without end.
            // Without the colors, the chosen point has its place beside the limits. The plot is higher by a line.
            readonly property bool together: plotLimits.inCorner && plotLimits.visible && width - plotLimits.axesWidth > 300
            Layout.fillWidth: true
            readonly property real limitsHeight: plotLimits.visible ? plotLimits.implicitHeight : 0
            implicitHeight: together ? Math.max(limitsHeight, referencePicker.visible ? referencePicker.implicitHeight : 0)
                                     : limitsHeight + (referencePicker.visible ? 4 + referencePicker.implicitHeight : 0)
            MegasweepMapLimits {
                id: plotLimits
                x: 8
                width: limitsRow.together ? axesWidth : limitsRow.width - 16
                height: implicitHeight
                bridge: page.bridge
                colors: page.colors
                corner: colorCorner.visible ? colorCorner : null
                pageSize: page.width + "x" + page.height
                active: !!page.state.inspectionVisible && !page.state.reflectionPreviewVisible && !page.state.error
                enabled: !page.state.busy
            }
            Flow {
                id: referencePicker
                readonly property var point: page.state.referencePoint || ({})
                readonly property bool picks: page.state.reflectionPreviewVisible === true || page.state.pointBeside === true
                readonly property bool turns: page.state.coordinateButtons === true && !page.state.reflectionPreviewVisible
                visible: picks || turns
                x: limitsRow.together ? plotLimits.x + plotLimits.width + 8 : 8
                y: limitsRow.together ? Math.max(0, (limitsRow.height - height) / 2) : limitsRow.limitsHeight + 4
                width: limitsRow.width - x - (limitsRow.together ? 8 : 0)
                spacing: 6
                RowLayout {
                    objectName: "megasweep_coordinates"
                    visible: referencePicker.turns
                    spacing: 3
                    ToolbarButton { objectName: "megasweep_coordinates_gates"; text: "BG–TG"; checked: page.state.values?.transformed !== true; enabled: !page.state.busy; onClicked: if (!checked) page.bridge.setCoordinates(false) }
                    ToolbarButton { objectName: "megasweep_coordinates_doping"; text: "Doping–E-field"; checked: page.state.values?.transformed === true; enabled: !page.state.busy; onClicked: if (!checked) page.bridge.setCoordinates(true) }
                }
                Repeater {
                    model: ["x", "y"]
                    delegate: RowLayout {
                        id: coordinate
                        visible: referencePicker.picks
                        required property string modelData
                        readonly property string axis: modelData
                        Basic.Label { text: coordinate.axis.toUpperCase() + " · " + (referencePicker.point[coordinate.axis + "Name"] || ""); color: page.colors.text }
                        Basic.TextField {
                            objectName: "megasweep_reference_" + coordinate.axis
                            Layout.preferredWidth: 95
                            implicitHeight: 26
                            topPadding: 0
                            bottomPadding: 0
                            selectByMouse: true
                            inputMethodHints: Qt.ImhFormattedNumbersOnly
                            Accessible.name: "Sample " + coordinate.axis.toUpperCase() + " " + (referencePicker.point[coordinate.axis + "Name"] || "")
                            Accessible.description: "Enter a coordinate to preview the nearest measured value."
                            readonly property string measured: referencePicker.point[coordinate.axis + "Text"] ?? NumericFormat.exact(referencePicker.point[coordinate.axis])
                            property bool edited: false
                            onMeasuredChanged: if (!edited) text = measured
                            Component.onCompleted: text = measured
                            onTextEdited: edited = true
                            onEditingFinished: {
                                if (!edited) return
                                let value = NumericFormat.parse(text)
                                edited = false
                                if (value !== undefined && referencePicker.picks)
                                    page.bridge.setReferenceCoordinate(coordinate.axis, value)
                                text = measured
                            }
                            Keys.onEscapePressed: { edited = false; text = measured }
                        }
                    }
                }
                RowLayout {
                    visible: referencePicker.picks && (referencePicker.point.repeats || 0) > 1
                    Basic.Label { text: "Repeat"; color: page.colors.text }
                    Basic.SpinBox {
                        from: 1
                        to: Math.max(1, referencePicker.point.repeats || 0)
                        value: referencePicker.point.repeat || 1
                        onValueModified: page.bridge.setReferencePoint(referencePicker.point.x, referencePicker.point.y, value)
                    }
                }
            }
        }
        Basic.SplitView {
            Layout.fillWidth: true
            Layout.fillHeight: true
            orientation: Qt.Vertical
            handle: Rectangle { implicitHeight: 5; color: Basic.SplitHandle.pressed ? page.colors.accent : page.colors.border }
            Item {
                Basic.SplitView.fillHeight: true
                Basic.SplitView.minimumHeight: 160
                PlotSurface { objectName: "megasweep_plot_surface"; anchors.fill: parent; backend: page.bridge ? page.bridge.plotBackend : null }
                Item {
                    id: colorCorner
                    objectName: "megasweep_color_corner"
                    readonly property var place: page.bridge?.colorCorner ?? ({})
                    visible: place.width > 0
                    x: Math.round(parent.width * (place.x || 0))
                    y: Math.round(parent.height * (place.y || 0))
                    width: Math.floor(parent.width * (place.width || 0))
                    height: Math.floor(parent.height * (place.height || 0))
                }
                Text {
                    objectName: "megasweep_workspace_message"
                    anchors.centerIn: parent
                    width: Math.max(80, Math.min(520, parent.width - 40))
                    visible: !page.state.sourceFile || (!!page.state.error && !page.state.canExport)
                    text: page.state.error || (page.state.busy ? "Loading Megasweep data…" : "Open a file to begin.")
                    color: page.state.error ? page.colors.error : page.colors.muted
                    wrapMode: Text.Wrap
                    horizontalAlignment: Text.AlignHCenter
                }
            }

        }
        ColumnLayout {
            Layout.fillWidth: true
            Layout.margins: 8
            spacing: 3
            Text { objectName: "megasweep_source"; Layout.fillWidth: true; text: page.state.sourceFile || page.state.sourcePath || ""; color: page.colors.text; elide: Text.ElideMiddle; font.pixelSize: 12 }
            Text { objectName: "megasweep_summary"; Layout.fillWidth: true; text: page.state.summary || ""; visible: text.length > 0; color: page.colors.text; wrapMode: Text.Wrap; font.pixelSize: 12
                // The next value of a cut can need one line less. The plot stays where it is.
                readonly property string file: page.state.sourceFile || ""
                property real room: 0
                Layout.preferredHeight: room
                onImplicitHeightChanged: room = Math.max(room, implicitHeight)
                function fit() { room = implicitHeight }
                onWidthChanged: Qt.callLater(fit)
                onFileChanged: Qt.callLater(fit)
            }
            Text { objectName: "megasweep_preview_notice"; Layout.fillWidth: true; visible: page.state.reflectionPreviewVisible === true; text: (page.state.mode === "PL" ? "Spectra" : "Reference spectra") + " preview. Select Analysis map to save the map."; color: page.colors.muted; wrapMode: Text.Wrap; font.pixelSize: 11 }
            Text { objectName: "megasweep_status"; Layout.fillWidth: true; text: page.state.error || page.state.status || ""; color: page.state.error ? page.colors.error : page.colors.muted; wrapMode: Text.Wrap; font.pixelSize: 11; Accessible.name: text }
            // Its room stays reserved: a plot that changes its height is drawn again.
            Basic.ProgressBar { objectName: "megasweep_progress"; Layout.fillWidth: true; opacity: page.state.busy === true ? 1 : 0; indeterminate: page.state.busy === true && !(page.state.exportProgress >= 0); value: Math.max(0, page.state.exportProgress ?? 0) }
        }
    }
}
