pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls.Basic as Basic
import QtQuick.Layouts

ColumnLayout {
    id: group
    required property var schema
    required property var descriptor
    required property var descriptors
    required property var bridge
    required property var colors
    property bool expanded: true
    readonly property bool collapsible: descriptor.advanced === true || descriptor.collapsible === true
    // Create collapsed editors on first use, then retain their drafts.
    property bool editorsCreated: false
    readonly property bool showEditors: !collapsible || expanded
    onShowEditorsChanged: if (showEditors) editorsCreated = true
    Component.onCompleted: if (showEditors) editorsCreated = true
    // Rarely changed settings at the end of a group.
    property bool unfolded: false
    signal toggleRequested()
    signal foldToggled()
    spacing: 7

    Basic.ToolButton {
        id: heading
        visible: group.descriptor.hideHeading !== true
        objectName: "app_parameter_group_" + group.schema.key
        Layout.fillWidth: true
        implicitHeight: Math.max(28, (contentItem ? contentItem.implicitHeight : 0) + 8)
        padding: group.collapsible ? 6 : 0
        hoverEnabled: group.collapsible
        focusPolicy: group.collapsible ? Qt.StrongFocus : Qt.NoFocus
        Accessible.role: group.collapsible ? Accessible.Button : Accessible.Heading
        Accessible.name: group.descriptor.title || group.schema.key
        Accessible.description: group.collapsible ? (group.expanded ? "Collapse advanced settings" : "Expand advanced settings")
                                                 : group.descriptor.description || ""
        onClicked: if (group.collapsible) group.toggleRequested()
        contentItem: RowLayout {
            spacing: 6
            Basic.Label {
                Layout.fillWidth: true
                text: group.descriptor.title || group.schema.key
                font.weight: Font.DemiBold
                color: group.colors.text
                wrapMode: Text.WordWrap
            }
            Item {
                visible: group.collapsible
                implicitWidth: 12
                implicitHeight: 12
                Rectangle { anchors.centerIn: parent; width: 10; height: 1.5; color: group.colors.muted }
                Rectangle { anchors.centerIn: parent; width: 1.5; height: 10; color: group.colors.muted; visible: !group.expanded }
            }
        }
        background: Rectangle {
            radius: 4
            color: !group.collapsible ? "transparent"
                 : heading.down ? group.colors.pressed
                 : heading.hovered ? group.colors.hover : group.colors.control
            border.width: heading.visualFocus ? 2 : group.collapsible ? 1 : 0
            border.color: heading.visualFocus ? group.colors.focus : group.colors.border
        }
    }
    ColumnLayout {
        objectName: "app_parameter_group_body_" + group.schema.key
        Layout.fillWidth: true
        visible: group.showEditors
        spacing: 9
        Basic.Label {
            Layout.fillWidth: true
            visible: text.length > 0
            text: group.descriptor.description || ""
            color: group.colors.muted
            wrapMode: Text.WordWrap
        }
        Repeater {
            model: group.editorsCreated ? group.schema.rows : []
            delegate: Loader {
                id: row
                required property var modelData
                readonly property var descriptor: group.descriptors[modelData.key] || ({})
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                visible: modelData.fold && !group.unfolded ? false : modelData.type === "pair"
                    ? ((group.descriptors[modelData.first] || {}).visible !== false || (group.descriptors[modelData.second] || {}).visible !== false)
                    : modelData.type === "actions" || descriptor.visible !== false
                sourceComponent: modelData.type === "pair" ? pairEditor : modelData.type === "actions" ? actionsEditor
                               : modelData.type === "equals" ? equalsEditor : modelData.type === "fold" ? foldEditor : singleEditor
                Component {
                    id: equalsEditor
                    RowLayout {
                        id: equation
                        readonly property var choice: group.descriptors[row.modelData.first] || ({})
                        readonly property var number: group.descriptors[row.modelData.second] || ({})
                        spacing: 6
                        AppParameterField {
                            visible: equation.choice.buttons !== true
                            Layout.fillWidth: true
                            Layout.minimumWidth: 76
                            descriptor: equation.choice.buttons === true ? ({}) : equation.choice
                            bridge: group.bridge
                            colors: group.colors
                            showLabel: false
                        }
                        RowLayout {
                            objectName: equation.choice.buttons === true ? "app_parameter_" + equation.choice.key : ""
                            visible: equation.choice.buttons === true
                            Layout.fillWidth: true
                            spacing: 3
                            Repeater {
                                model: equation.choice.buttons === true ? equation.choice.options : []
                                delegate: AppButton {
                                    id: option
                                    required property var modelData
                                    objectName: "app_parameter_" + equation.choice.key + "_" + modelData.value
                                    colors: group.colors
                                    compact: true
                                    text: modelData.label
                                    checked: modelData.value === equation.choice.value
                                    enabled: equation.choice.enabled !== false
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 40
                                    onClicked: if (!checked) group.bridge.setParameter(equation.choice.key, modelData.value)
                                }
                            }
                        }
                        Basic.Label { text: "="; color: group.colors.text }
                        AppParameterField {
                            Layout.preferredWidth: 104
                            Layout.maximumWidth: 104
                            descriptor: equation.number
                            bridge: group.bridge
                            colors: group.colors
                            showLabel: false
                        }
                        Basic.Label {
                            objectName: "app_parameter_unit_" + row.modelData.second
                            visible: text.length > 0
                            text: equation.number.unit || ""
                            color: group.colors.text
                        }
                    }
                }
                Component {
                    id: foldEditor
                    Basic.ToolButton {
                        id: fold
                        readonly property string changed: group.descriptor.foldChanged || ""
                        objectName: "app_parameter_fold_" + group.schema.key
                        padding: 0
                        implicitHeight: Math.max(24, (contentItem ? contentItem.implicitHeight : 0) + 6)
                        hoverEnabled: true
                        Accessible.name: group.descriptor.foldTitle || ""
                        Accessible.description: changed
                        onClicked: group.foldToggled()
                        contentItem: RowLayout {
                            spacing: 6
                            Basic.Label {
                                text: group.unfolded ? "▾" : "▸"
                                color: group.colors.muted
                            }
                            Basic.Label {
                                objectName: "app_parameter_fold_text_" + group.schema.key
                                Layout.fillWidth: true
                                text: (group.descriptor.foldTitle || "") + (fold.changed && !group.unfolded ? " · " + fold.changed : "")
                                color: fold.changed && !group.unfolded ? group.colors.text : group.colors.muted
                                wrapMode: Text.WordWrap
                            }
                        }
                        background: Rectangle {
                            radius: 4
                            color: fold.down ? group.colors.pressed : fold.hovered ? group.colors.hover : "transparent"
                            border.width: fold.visualFocus ? 2 : 0
                            border.color: group.colors.focus
                        }
                    }
                }
                Component {
                    id: pairEditor
                    AppRangeField {
                        firstDescriptor: group.descriptors[row.modelData.first] || ({})
                        secondDescriptor: group.descriptors[row.modelData.second] || ({})
                        bridge: group.bridge
                        colors: group.colors
                    }
                }
                Component {
                    id: singleEditor
                    AppParameterField { descriptor: row.descriptor; bridge: group.bridge; colors: group.colors }
                }
                Component {
                    id: actionsEditor
                    Flow {
                        id: flow
                        spacing: 5
                        Repeater {
                            model: row.modelData.keys
                            delegate: AppButton {
                                id: action
                                required property string modelData
                                readonly property var descriptor: group.descriptors[modelData] || ({})
                                objectName: "app_parameter_" + (descriptor.id || descriptor.key)
                                colors: group.colors
                                text: descriptor.label || descriptor.key
                                description: descriptor.description || text
                                width: Math.min(implicitWidth, flow.width)
                                implicitHeight: Math.max(30, (contentItem ? contentItem.implicitHeight : 0) + 10)
                                enabled: descriptor.enabled !== false
                                visible: descriptor.visible !== false
                                primary: descriptor.primary === true
                                onClicked: group.bridge.invoke(descriptor.id || descriptor.key)
                                contentItem: Text {
                                    text: action.text
                                    font: action.font
                                    color: action.enabled ? (action.primary ? group.colors.selectedText : group.colors.text) : group.colors.disabled
                                    wrapMode: Text.WordWrap
                                    horizontalAlignment: Text.AlignHCenter
                                    verticalAlignment: Text.AlignVCenter
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: group.colors.divider }
}
