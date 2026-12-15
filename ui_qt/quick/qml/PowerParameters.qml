pragma ComponentBehavior: Bound

import QtQuick

AppParameterPane {
    id: pane
    objectName: "quick_power_parameters"
    readonly property var state: bridge.viewState
    groups: state.parameterGroups || []
    message: state.error || ""
    Accessible.name: "Power workflow parameters"
}
