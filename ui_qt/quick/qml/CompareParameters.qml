pragma ComponentBehavior: Bound

import QtQuick

AppParameterPane {
    id: pane
    objectName: "quick_compare_parameters"
    readonly property var state: bridge.viewState
    groups: state.parameterGroups || []
    message: state.error || ""
    colorRangeController: bridge.colorRangeController
    colorRangeAfterGroup: "view"
    Accessible.name: "Compare parameters"
}
