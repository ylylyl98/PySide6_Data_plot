pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls.Basic as Basic
import QtQuick.Layouts

Rectangle {
    id: root
    required property var bridge
    required property var colors
    property var shellState: null
    readonly property var state: shellState || (bridge ? bridge.snapshot : ({}))
    readonly property var review: root.state.drrReview || ({})
    implicitWidth: 320
    color: colors.surface
    objectName: "drr_native_parameters"

    component ParameterTab: Basic.TabButton {
        id: tab
        implicitHeight: 30
        font.pointSize: 9
        hoverEnabled: true
        focusPolicy: Qt.StrongFocus
        contentItem: Text {
            text: tab.text
            font.pointSize: tab.font.pointSize
            font.weight: tab.checked ? Font.DemiBold : Font.Normal
            color: !tab.enabled ? root.colors.disabled
                                : tab.checked ? root.colors.accentText : root.colors.muted
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
        background: Rectangle {
            radius: 5
            color: tab.down ? root.colors.pressed : tab.checked ? root.colors.control
                            : tab.hovered ? root.colors.hover : "transparent"
            border.width: tab.visualFocus ? 2 : tab.checked ? 1 : 0
            border.color: tab.visualFocus ? root.colors.focus : root.colors.border
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        ColumnLayout {
            Layout.fillWidth: true
            Layout.margins: 12
            Layout.topMargin: 8
            Layout.bottomMargin: 8
            spacing: 5
            RowLayout {
                Layout.fillWidth: true
                Text { text: "Data"; color: root.colors.text; font.weight: Font.DemiBold; Layout.fillWidth: true }
                AppButton {
                    objectName: "drr_auto_preview"
                    visible: root.review.auto !== undefined
                    enabled: !root.state.busy
                    colors: root.colors
                    compact: true
                    checked: !!root.review.auto
                    text: checked ? "✓ Auto Preview" : "Auto Preview"
                    description: "Follow completed groups locally and preview a suggested background. Nothing is saved automatically."
                    onClicked: root.bridge.setParameter("autoPreview", !checked)
                }
                AppButton {
                    objectName: "drr_auto_save"
                    visible: root.review.autoSave !== undefined
                    colors: root.colors
                    compact: true
                    checked: !!root.review.autoSave
                    text: checked ? "✓ Auto Save" : "Auto Save"
                    description: "Save new groups and any missed earlier groups in the same run with available BN, P and N backgrounds. Average batches whose D2E maps agree."
                    onClicked: root.bridge.setParameter("autoSave", !checked)
                }
            }
            RowLayout {
                Layout.fillWidth: true
                visible: root.review.auto !== undefined && !!root.state.sourcePath
                enabled: !!root.review.available
                spacing: 4
                AppButton {
                    objectName: "drr_previous"
                    Layout.fillWidth: true
                    colors: root.colors
                    compact: true
                    text: "‹ Prev"
                    description: "Previous complete measurement group"
                    onClicked: root.bridge.invoke("drr-previous")
                }
                AppButton {
                    objectName: "drr_latest"
                    Layout.fillWidth: true
                    colors: root.colors
                    compact: true
                    checked: !!root.review.following
                    text: checked ? "Live" : "Latest"
                    description: checked ? "Pause live navigation" : "Open the latest complete group. With Auto Preview on, resume following new groups."
                    onClicked: root.bridge.invoke(checked ? "drr-pause" : "drr-latest")
                }
                AppButton {
                    objectName: "drr_next"
                    Layout.fillWidth: true
                    colors: root.colors
                    compact: true
                    text: "Next ›"
                    description: "Next complete measurement group"
                    onClicked: root.bridge.invoke("drr-next")
                }
            }
            // Always one thin line, so a changing text does not move the controls below.
            RowLayout {
                id: autoRow
                readonly property bool offer: !!root.review.autoRunning || (!!root.review.autoSave && root.review.autoBacklog > 0)
                Layout.fillWidth: true
                Layout.preferredHeight: offer ? 30 : 14
                Layout.maximumHeight: offer ? 30 : 14
                visible: root.review.autoSave !== undefined
                spacing: 6
                Text {
                    objectName: "drr_auto_message"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    text: root.review.autoMessage || ""
                    color: root.review.autoWarning ? root.colors.accentText : root.colors.muted
                    wrapMode: Text.Wrap
                    maximumLineCount: autoRow.offer ? 2 : 1
                    elide: Text.ElideRight
                    verticalAlignment: Text.AlignVCenter
                    font.pointSize: 8
                    Basic.ToolTip.visible: autoHover.hovered && truncated
                    Basic.ToolTip.text: text
                    HoverHandler { id: autoHover }
                }
                AppButton {
                    objectName: "drr_process_unsaved"
                    visible: autoRow.offer
                    colors: root.colors
                    compact: true
                    text: root.review.autoRunning ? "Stop · " + root.review.autoBacklog + " left"
                                                  : "Process unsaved (" + root.review.autoBacklog + ")"
                    description: root.review.autoRunning
                        ? "Stop saving older groups until the next app start. Finished groups are kept."
                        : "Calculate and save all backgrounds for older groups without a saved result"
                    onClicked: root.bridge.invoke("drr-process-unsaved")
                }
            }
            Text {
                objectName: "drr_measurement_summary"
                Layout.fillWidth: true
                text: root.state.sourceSummary || "No measurements selected"
                color: root.colors.muted
                maximumLineCount: 2
                elide: Text.ElideMiddle
                Basic.ToolTip.visible: sourceHover.hovered
                Basic.ToolTip.text: text
                HoverHandler { id: sourceHover }
                font.pointSize: 8
            }
            Text {
                objectName: "drr_condition_warning"
                Layout.fillWidth: true
                visible: text.length > 0
                text: root.state.conditionWarning || ""
                color: root.colors.error
                wrapMode: Text.Wrap
                font.pointSize: 8
            }
            GridLayout {
                Layout.fillWidth: true
                columns: root.width < 280 ? 2 : 3
                columnSpacing: 6
                rowSpacing: 4
                AppButton {
                    objectName: "drr_select_measurements"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 80
                    colors: root.colors
                    compact: true
                    text: "Select…"
                    description: "Select measurement files"
                    enabled: !root.state.busy
                    onClicked: root.bridge.invoke("select-files")
                }
                AppButton {
                    objectName: "drr_clear_measurements"
                    colors: root.colors
                    compact: true
                    text: "Clear"
                    enabled: !root.state.busy
                    onClicked: root.bridge.invoke("clear-files")
                }
                AppButton {
                    objectName: "drr_saved_results"
                    Layout.columnSpan: root.width < 280 ? 2 : 1
                    Layout.fillWidth: true
                    colors: root.colors
                    compact: true
                    text: "Saved results…"
                    enabled: !root.state.busy
                    onClicked: root.bridge.invoke("saved-results")
                }
            }
            Text {
                objectName: "drr_background_summary"
                Layout.fillWidth: true
                text: root.state.backgroundSummary || "Background: awaiting selection"
                maximumLineCount: 2
                elide: Text.ElideMiddle
                color: root.colors.muted
                wrapMode: Text.Wrap
                font.pointSize: 8
            }
            Text {
                objectName: "drr_background_mismatch"
                Layout.fillWidth: true
                visible: text.length > 0
                text: root.state.backgroundMismatch || ""
                color: root.colors.error
                wrapMode: Text.Wrap
                font.pointSize: 8
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 4
                AppButton {
                    objectName: "drr_raw_preview"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    colors: root.colors
                    compact: true
                    text: root.width < 280 ? "Raw…" : "Original…"
                    description: "View original measured intensity without ΔR/R or background processing"
                    enabled: !!root.state.canConfigureBackground
                    onClicked: root.bridge.invoke("raw-preview")
                }
                AppButton {
                    objectName: "drr_background_settings"
                    Layout.fillWidth: true
                    colors: root.colors
                    compact: true
                    text: "Background…"
                    description: "Select a reference, set up matching or calibrate BN"
                    enabled: !!root.state.canConfigureBackground
                    onClicked: root.bridge.invoke("background-settings")
                }
                AppButton {
                    objectName: "drr_suggest"
                    visible: !!root.review.canSuggest && !root.review.choices?.length
                    enabled: !!root.review.available
                    colors: root.colors
                    compact: true
                    text: "Suggest"
                    description: "Find compatible backgrounds for this selection"
                    onClicked: root.bridge.invoke("drr-suggest")
                }
            }
            RowLayout {
                Layout.fillWidth: true
                visible: !!root.review.choices?.length
                enabled: !!root.review.available
                spacing: 4
                AppComboBox {
                    id: reference
                    objectName: "drr_review_reference"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredHeight: 30
                    colors: root.colors
                    model: root.review.choices || []
                    textRole: "text"
                    currentIndex: Math.max(0, root.review.selected ?? 0)
                    Accessible.name: "Preview reference, ranked by run, stability and timing"
                    Basic.ToolTip.visible: hovered && !popup.visible && count > 0
                    Basic.ToolTip.text: model[currentIndex]?.detail || ""
                    onActivated: index => {
                        root.bridge.setParameter("reviewReference", model[index].source)
                        currentIndex = Qt.binding(function() { return Math.max(0, root.review.selected ?? 0) })
                    }
                }
                AppButton {
                    objectName: "drr_use_best"
                    visible: root.review.selected !== 0
                    colors: root.colors
                    compact: true
                    text: root.review.selected > 0 ? "Use #1" : "Preview"
                    description: "Preview the first candidate and pin it for this group"
                    onClicked: root.bridge.invoke("drr-use-best")
                }
            }
            AppButton {
                objectName: "drr_use_newer"
                Layout.fillWidth: true
                visible: !!root.review.newer
                enabled: !!root.review.available
                colors: root.colors
                compact: true
                text: "Newer background · Use"
                description: "Save this group again with " + (root.review.newer || "") + ". The present results stay in the folder."
                onClicked: root.bridge.invoke("drr-use-newer")
            }
            Text {
                objectName: "drr_review_message"
                Layout.fillWidth: true
                visible: text.length > 0
                text: root.review.message || ""
                color: root.review.warning ? root.colors.accentText : root.colors.muted
                wrapMode: Text.Wrap
                maximumLineCount: 3
                elide: Text.ElideRight
                font.pointSize: 8
                Basic.ToolTip.visible: reviewHover.hovered
                Basic.ToolTip.text: root.review.details || ""
                HoverHandler { id: reviewHover }
            }
            RowLayout {
                Layout.fillWidth: true
                visible: !!root.review.canSplit && (!!root.review.autoSave || !root.review.auto)
                spacing: 4
                AppButton {
                    objectName: "drr_auto_regions"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    visible: !root.review.auto
                    enabled: !!root.review.available
                    colors: root.colors
                    compact: true
                    text: root.review.autoSave ? "Auto regions" : "Auto regions · D2E"
                    description: "Split a single D2E region at clear gaps between strong and weak features. Keeps fixed or remembered ranges."
                    onClicked: root.bridge.invoke("drr-auto-regions")
                }
                AppButton {
                    objectName: "drr_confirm_regions"
                    visible: !!root.review.autoSave
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    enabled: !!root.review.available
                    colors: root.colors
                    compact: true
                    text: "Use regions in Auto Save"
                    description: "Confirm the current boundaries for new automatic maps of this series. Color limits are still calculated for each map."
                                 + (root.review.autoRegions ? "\nConfirmed: " + root.review.autoRegions : "")
                    onClicked: root.bridge.invoke("drr-confirm-regions")
                }
                AppButton {
                    objectName: "drr_clear_regions"
                    visible: !!root.review.autoSave && !!root.review.autoRegions
                    enabled: !!root.review.available
                    colors: root.colors
                    compact: true
                    text: "Clear"
                    description: "Save new automatic maps of this series with one region again"
                    onClicked: root.bridge.invoke("drr-clear-regions")
                }
            }
            Text {
                Layout.fillWidth: true
                visible: root.state.bnReferenceChoice?.visible === true
                text: "Current BN"
                color: root.colors.muted
                font.pointSize: 9
            }
            AppComboBox {
                id: bnReferenceChoice
                objectName: "drr_bn_reference_choice"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                colors: root.colors
                visible: root.state.bnReferenceChoice?.visible === true
                enabled: root.state.bnReferenceChoice?.enabled === true && !root.state.busy
                model: (root.state.bnReferenceChoice?.items || []).map(item => ({ text: String(item) }))
                textRole: "text"
                currentIndex: root.state.bnReferenceChoice?.current ?? -1
                Accessible.name: "Current BN background"
                Accessible.description: "Switch between the original and generated BN backgrounds."
                onActivated: index => {
                    root.bridge.setParameter("bnReference", index)
                    currentIndex = Qt.binding(function() { return root.state.bnReferenceChoice?.current ?? -1 })
                }
            }
            AppButton {
                objectName: "drr_cancel_bn"
                Layout.fillWidth: true
                colors: root.colors
                compact: true
                visible: !!root.state.bnBusy
                text: "Cancel BN check"
                description: "Stop automatic BN checking and retain the previous result"
                onClicked: root.bridge.invoke("cancel-bn")
            }
        }
        Basic.TabBar {
            id: tabs
            objectName: "drr_native_parameter_tabs"
            Layout.fillWidth: true
            implicitHeight: 32
            padding: 1
            spacing: 2
            background: Rectangle { radius: 6; color: root.colors.inset; border.color: root.colors.divider }
            ParameterTab { objectName: "drr_native_display_tab"; text: "Display" }
            ParameterTab { objectName: "drr_native_processing_tab"; text: "Processing" }
            onCurrentIndexChanged: if (root.bridge && root.bridge.drrDisplayBridge)
                                       root.bridge.drrDisplayBridge.setActive(currentIndex === 0 && root.visible)
        }
        StackLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            currentIndex: tabs.currentIndex
            Display {
                bridge: root.bridge.drrDisplayBridge
                colors: root.colors
                colorRangesInFooter: true
                colorRangeController: root.bridge.colorRangeController
            }
            AppParameterPane {
                objectName: "drr_native_processing"
                property bool opened: false
                onVisibleChanged: if (visible) opened = true
                bridge: root.bridge
                colors: root.colors
                groups: opened || tabs.currentIndex === 1 ? root.state.processingGroups || [] : []
                message: root.state.processingMessage || ""
            }
        }
    }
    onVisibleChanged: if (bridge && bridge.drrDisplayBridge)
                         bridge.drrDisplayBridge.setActive(visible && tabs.currentIndex === 0)
    Component.onDestruction: if (bridge && bridge.drrDisplayBridge)
                                 bridge.drrDisplayBridge.setActive(false)
}
