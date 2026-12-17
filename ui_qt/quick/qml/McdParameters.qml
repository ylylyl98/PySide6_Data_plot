pragma ComponentBehavior: Bound
import QtQuick

AppParameterPane {
    id: pane
    objectName: "quick_mcd_parameters"
    readonly property var state: bridge ? bridge.workspaceState : ({})
    groups: state.parameterGroups || []
    message: state.error || ""
    colorRangeController: bridge ? bridge.colorRangeController : null
    Accessible.name: "MCD processing, backgrounds, feature analysis and retained results"
}
