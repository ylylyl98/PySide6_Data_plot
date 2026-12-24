pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls.Basic as Basic
import QtQuick.Layouts

// Whether DR/R results are saved unattended, for which sample, and what was skipped.
Basic.ToolButton {
    id: control
    required property var bridge
    required property var colors
    required property var auto
    property bool narrow: false
    readonly property bool active: !!auto.enabled || !!auto.running
    readonly property int skipped: auto.skipped || 0
    property var details: []
    readonly property string detailKey: skipped + "|" + (auto.first || "") + "|" + (auto.path || "") + "|" + (auto.text || "")
    function reload() { details = bridge.autoSaveDetails ? bridge.autoSaveDetails() : [] }

    visible: auto.enabled !== undefined
    text: !active ? "Auto Save off"
        : "Auto Save" + (auto.folder && !narrow ? " · " + auto.folder : "") + (skipped ? " · " + skipped + " skipped" : "")
    implicitHeight: 30
    implicitWidth: Math.min(narrow ? 170 : 290, label.implicitWidth + 30)
    padding: 7
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    Accessible.name: text
    Accessible.description: (auto.text || "") + (auto.first ? " " + auto.first : "")
    Basic.ToolTip.visible: hovered && !panel.visible
    Basic.ToolTip.delay: 650
    Basic.ToolTip.text: [auto.path, auto.text, auto.first ? "First skipped: " + auto.first : ""].filter(x => !!x).join("\n")
    onClicked: panel.visible ? panel.close() : panel.open()
    onDetailKeyChanged: if (panel.visible) reload()

    contentItem: RowLayout {
        spacing: 6
        Rectangle {
            implicitWidth: 7
            implicitHeight: 7
            radius: 3.5
            color: control.active && !control.skipped && control.auto.tone !== "warning"
                   ? (control.colors.sourceProcessedText || control.colors.accent)
                   : (control.colors.sourceNewText || control.colors.accentText)
        }
        Text {
            id: label
            Layout.fillWidth: true
            text: control.text
            font.pointSize: control.font.pointSize
            color: control.active ? control.colors.text : (control.colors.sourceNewText || control.colors.text)
            elide: Text.ElideMiddle
            verticalAlignment: Text.AlignVCenter
        }
    }
    background: Rectangle {
        radius: 4
        color: !control.active ? (control.colors.sourceNewSurface || control.colors.control)
             : control.down ? control.colors.pressed : control.hovered ? control.colors.hover : control.colors.control
        border.width: control.visualFocus ? 2 : 1
        border.color: control.visualFocus ? control.colors.focus
                    : !control.active ? (control.colors.sourceNewBorder || control.colors.border) : control.colors.border
    }

    Basic.Popup {
        id: panel
        objectName: "app_auto_save_panel"
        readonly property real room: control.Window.window ? control.Window.window.width : 480
        y: -height - 8
        width: Math.min(460, room - 24)
        padding: 12
        focus: true
        closePolicy: Basic.Popup.CloseOnEscape | Basic.Popup.CloseOnPressOutsideParent
        background: Rectangle { color: control.colors.surface; border.color: control.colors.border; radius: 6 }
        margins: 8
        onAboutToShow: control.reload()
        contentItem: ColumnLayout {
            spacing: 6
            RowLayout {
                Layout.fillWidth: true
                Text {
                    text: "DR/R Auto Save"
                    color: control.colors.text
                    font.weight: Font.DemiBold
                    Layout.fillWidth: true
                }
                AppButton {
                    objectName: "app_auto_save_toggle"
                    colors: control.colors
                    compact: true
                    checked: !!control.auto.enabled
                    primary: !checked
                    text: checked ? "Turn off" : "Turn on"
                    description: checked ? "Stop saving completed DR/R groups" : "Save every completed DR/R group with its available backgrounds"
                    onClicked: control.bridge.setParameter("autoSave", !checked)
                }
            }
            Text {
                objectName: "app_auto_save_folder"
                Layout.fillWidth: true
                visible: text.length > 0
                text: control.auto.path || ""
                color: control.colors.muted
                elide: Text.ElideMiddle
                font.pointSize: 8
            }
            Text {
                objectName: "app_auto_save_text"
                Layout.fillWidth: true
                text: control.auto.text || ""
                color: control.colors.text
                wrapMode: Text.Wrap
                maximumLineCount: 5
                elide: Text.ElideRight
            }
            Text {
                Layout.fillWidth: true
                visible: control.details.length > 0
                text: control.skipped ? control.skipped + (control.skipped === 1 ? " file" : " files") + " skipped"
                                      : "Not processed yet"
                color: control.colors.text
                font.weight: Font.DemiBold
            }
            ListView {
                id: list
                objectName: "app_auto_save_skipped"
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(240, contentHeight)
                visible: control.details.length > 0
                clip: true
                spacing: 6
                model: control.details
                boundsBehavior: Flickable.StopAtBounds
                Basic.ScrollBar.vertical: Basic.ScrollBar {}
                delegate: Column {
                    id: row
                    required property var modelData
                    width: list.width - 12
                    Text {
                        width: parent.width
                        text: row.modelData.file
                        color: control.colors.text
                        elide: Text.ElideMiddle
                        font.pointSize: 8
                    }
                    Text {
                        width: parent.width
                        text: row.modelData.reason
                        color: control.colors.muted
                        wrapMode: Text.Wrap
                        font.pointSize: 8
                    }
                }
            }
        }
    }
}
