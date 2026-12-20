pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls.Basic as Basic
import QtQuick.Layouts

Basic.Popup {
    id: dialog
    required property var colors
    property var checker: null
    readonly property var state: checker ? checker.snapshot : ({})
    readonly property bool updateAvailable: state.status === "update_available"
    objectName: "report_template_update_dialog"
    modal: false
    closePolicy: Basic.Popup.CloseOnEscape
    visible: state.open === true
    width: Math.min(540, parent.width - 40)
    height: Math.min(updateAvailable ? 360 : implicitHeight, parent.height - 40)
    anchors.centerIn: parent
    padding: 16
    onClosed: if (checker) checker.dismiss()

    background: Rectangle { color: dialog.colors.surface; border.color: dialog.colors.border; radius: 8 }

    contentItem: ColumnLayout {
        spacing: 10
        Basic.Label {
            Layout.fillWidth: true
            text: qsTr("NAS Report Template")
            color: dialog.colors.text
            font.pixelSize: 19
            font.weight: Font.DemiBold
        }
        Basic.Label {
            Layout.fillWidth: true
            text: {
                switch (dialog.state.status) {
                case "checking": return qsTr("Checking for a NAS report template update…")
                case "up_to_date": return qsTr("The verified local template is current.")
                case "installed": return qsTr("The verified template will be used when a report is rendered.")
                case "not_enrolled": return qsTr("Automatic updates require a locally pinned publisher key.")
                case "paused": return qsTr("Automatic template updates are paused.")
                case "rejected":
                case "rollback_rejected": return qsTr("The handoff was rejected. The last usable template remains available.")
                case "update_available": return qsTr("Package v%1 is available (this build supports v%2, website v%3).")
                        .arg(dialog.state.packageVersion).arg(dialog.state.localVersion).arg(dialog.state.websiteVersion)
                default: return qsTr("The template handoff could not be checked. Offline viewing remains available.")
                }
            }
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            color: dialog.colors.text
        }
        Basic.Label {
            Layout.fillWidth: true
            visible: !!dialog.state.packageVersion && dialog.state.status !== "update_available"
            text: dialog.state.uiVersion
                  ? qsTr("Interface %1 (offline package #%2)").arg(dialog.state.uiVersion).arg(dialog.state.packageVersion)
                  : qsTr("Offline package #%1 (website release %2)").arg(dialog.state.packageVersion).arg(dialog.state.websiteVersion)
            textFormat: Text.PlainText
            color: dialog.colors.text
        }
        Basic.ScrollView {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: dialog.updateAvailable
            contentWidth: availableWidth
            Basic.TextArea {
                objectName: "report_template_update_changes"
                text: (dialog.state.changes || []).join("\n")
                textFormat: TextEdit.PlainText
                color: dialog.colors.text
                readOnly: true
                selectByMouse: true
                wrapMode: TextEdit.Wrap
            }
        }
        AppButton {
            Layout.alignment: Qt.AlignRight
            colors: dialog.colors
            text: qsTr("Close")
            onClicked: dialog.checker.dismiss()
        }
    }
}
