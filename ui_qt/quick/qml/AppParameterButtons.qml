pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Layouts

// A choice with all its options side by side.
RowLayout {
    id: buttons
    required property var descriptor
    required property var bridge
    required property var colors
    spacing: 3
    Repeater {
        model: buttons.descriptor.options || []
        delegate: AppButton {
            required property var modelData
            objectName: "app_parameter_" + buttons.descriptor.key + "_" + modelData.value
            colors: buttons.colors
            compact: true
            text: modelData.label
            checked: modelData.value === buttons.descriptor.value
            enabled: buttons.descriptor.enabled !== false
            Layout.fillWidth: true
            Layout.minimumWidth: 40
            onClicked: if (!checked) buttons.bridge.setParameter(buttons.descriptor.key, modelData.value)
        }
    }
}
