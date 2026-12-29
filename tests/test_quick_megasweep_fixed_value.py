"""The value held fixed in a Megasweep cut: its group, its line on the map, and earlier settings. All data is made up."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import matplotlib
import numpy as np

from tests.test_quick_megasweep_gate_maps import BG, RATIO, TG, write_scan

# Earlier choices of the former Axes menu, and the axis each one held fixed.
EARLIER = [(dict(cut_coordinates=coordinates, cut_axis=axis, transformed=transformed),
            dict(first="doping", second="efield")[axis] if coordinates == "transformed" or coordinates == "follow_map" and transformed
            else dict(first="x", second="y")[axis])
           for coordinates in ("follow_map", "original", "transformed") for axis in ("first", "second") for transformed in (False, True)]


class FixedValueTests(unittest.TestCase):
    def test_earlier_settings_keep_their_cut(self):
        from core.megasweep.workflow import analyze, cut_weights, load_dataset, name_fixed_axis
        from ui_qt.quick.megasweep_state import new_state
        with TemporaryDirectory() as folder:
            data = load_dataset(write_scan(Path(folder) / "YZ900")["PIXIS"], "PL")
            for earlier, axis in EARLIER:
                with self.subTest(**earlier):
                    values = dict(new_state("PL")["values"], view="slice", ratio=RATIO, **earlier)
                    values["cut_value"] = float(np.dot(cut_weights(data, values), (data["x_data"][17], data["y_data"][17])))
                    before = analyze(data, dict(values))
                    now = name_fixed_axis(dict(values), "PL")
                    self.assertEqual((now["cut_coordinates"], now["cut_type"]), ("explicit", axis))
                    after = analyze(data, now)
                    self.assertEqual((before["title"], before["export_label"]), (after["title"], after["export_label"]))
                    for key in "xyz":
                        np.testing.assert_array_equal(before[key], after[key])

    def test_the_line_marks_the_points_of_the_cut(self):
        from core.megasweep.workflow import analyze, cut_weights, load_dataset
        from ui_qt.quick.megasweep_state import new_state
        with TemporaryDirectory() as folder:
            data = load_dataset(write_scan(Path(folder) / "YZ900")["PIXIS"], "PL")
            for convention, ratio in (("TG+rBG", RATIO), ("rTG+BG", 1 / RATIO)):
                for axis in ("x", "y", "doping", "efield"):
                    values = dict(new_state("PL")["values"], view="slice", ratio=ratio, convention=convention, cut_type=axis)
                    first = cut_weights(data, values)
                    fixed = first[0] * data["x_data"] + first[1] * data["y_data"]
                    value = float(fixed[17])
                    cut = analyze(data, dict(values, cut_value=value))["data"]
                    self.assertEqual(np.sum(np.abs(fixed - value) < .03), len(cut["axis_values"]), (convention, axis))
                    # The same points lie on the line of the transformed map.
                    from core.megasweep.megasweep_analysis import compute_transformed_coords
                    d, e = compute_transformed_coords(data["x_data"], data["y_data"], ratio, True, convention)
                    a, b = cut_weights(data, values, True)
                    np.testing.assert_allclose(a * d + b * e, fixed, atol=1e-9)

    def test_page(self):
        with TemporaryDirectory() as folder:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", MPLCONFIGDIR=matplotlib.get_configdir(),
                               LOCALAPPDATA=folder, HOME=folder, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_megasweep_fixed_value", folder],
                                    cwd=Path(__file__).resolve().parents[1], env=environment, capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def main(temp):
    import time
    from matplotlib.backend_bases import MouseEvent
    from matplotlib.colors import to_rgba
    from PySide6.QtCore import QObject, QSettings, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    from core.megasweep_store import save_session
    from ui_qt.quick.megasweep_bridge import MegasweepBridge
    from ui_qt.quick.megasweep_plot import CUT_COLOR
    from ui_qt.quick.megasweep_state import new_state
    app = QGuiApplication([])
    root = temp / "data" / "YZ900"
    table = write_scan(root)["PIXIS"]
    settings = QSettings(str(temp / "s.ini"), QSettings.Format.IniFormat)
    pages = []   # As in the program, a page stays until the end. A dropped one may be deleted by a worker, which crashes Qt.

    def opened(name, path, mode="PL", **saved):
        if saved:
            save_session(temp / name, str(path), mode, {**new_state(mode)["values"], **saved}, [], str(root), "", background_groups={})
        bridge = MegasweepBridge(settings=settings, session_directory=temp / name)
        pages.append(bridge)
        bridge.setParameter("mode", mode)
        bridge.setExperimentFolder(str(root))
        bridge.selectFiles([str(path)])
        settle(bridge)
        return bridge

    def settle(bridge):
        until = time.monotonic() + 30
        while time.monotonic() < until:
            app.processEvents()
            if not bridge.snapshot["busy"] and not bridge._timer.isActive():
                assert not bridge.snapshot["error"], bridge.snapshot["error"]
                return
            time.sleep(.005)
        raise AssertionError(bridge.snapshot["status"])

    def change(bridge, key, value):
        bridge.setParameter(key, value)
        settle(bridge)

    def group(bridge):
        return bridge.snapshot["parameterGroups"][0]

    def options(bridge):
        return {option["label"]: option["value"] for option in group(bridge)["fields"][0]["options"]}

    # A session of each earlier setting opens on the same axis and value.
    for number, (earlier, axis) in enumerate(EARLIER[::3]):
        value = float(dict(x=BG, y=TG).get(axis, [TG[2] + RATIO * BG[3]] if axis == "doping" else [TG[2] - RATIO * BG[3]])[-1])
        bridge = opened(f"earlier{number}", table, view="slice", cut_value=value, ratio=RATIO, ratio_typed=True, auto_ratio=False, **earlier)
        values = bridge.snapshot["values"]
        assert (values["cut_coordinates"], values["cut_type"]) == ("explicit", axis), (earlier, values["cut_type"])
        assert abs(values["cut_value"] - value) < 1e-6 and bridge._result["kind"] == "slice", (earlier, value, values["cut_value"])
        bridge.close()

    # The spectra of PL: the heights follow the energies that are shown, also at another point. Home shows everything.
    bridge = opened("page", table)
    bridge.invoke("reflection-preview")
    settle(bridge)
    view = lambda: (*bridge._canvas.figure.axes[0].get_xlim(), *bridge._canvas.figure.axes[0].get_ylim())
    whole, energy = view(), bridge._reflection_preview["energy"]
    middle, reach = float(np.median(energy)), float(np.ptp(energy)) / 6

    def fits():
        inside = abs(energy - middle) <= reach
        curves = np.concatenate([bridge._reflection_preview[name][inside] for name in ("raw", "highest")])
        assert view()[2] < curves.min() and view()[3] > curves.max() and np.ptp(curves) > .85 * (view()[3] - view()[2]), view()
    bridge._canvas.figure.axes[0].set_xlim(middle - reach, middle + reach)
    fits()
    bridge.setReferenceFrame(3)
    assert np.allclose(view()[:2], (middle - reach, middle + reach))
    fits()
    bridge.plotAction("home")
    assert np.allclose(view()[:2], whole[:2]) and view()[3] > bridge._reflection_preview["highest"].max(), (view(), whole)
    bridge.invoke("return-to-map")
    settle(bridge)
    change(bridge, "view", "slice")
    keys = [g["key"] for g in bridge.snapshot["parameterGroups"]]
    assert keys[0] == "slice" and "slice_points" not in keys, keys
    names = [f["key"] for g in bridge.snapshot["parameterGroups"] for f in g["fields"]]
    assert "cut_coordinates" not in names and "cut_axis" not in names, names
    assert options(bridge) == {"BG": "x", "TG": "y"} and group(bridge)["fields"][0]["buttons"], options(bridge)
    change(bridge, "cut_type", options(bridge)["BG"])
    fields = {f["key"]: f for f in group(bridge)["fields"]}
    assert fields["cut_value"]["unit"] == "V" and "exact_coordinates" not in fields, fields
    assert group(bridge)["foldChanged"] == ""
    change(bridge, "epsilon", .1)
    assert group(bridge)["foldChanged"] == "Tolerance 0.1 V", group(bridge)["foldChanged"]
    change(bridge, "epsilon", .03)

    # The line and the frame of the cut have one color. The cut stays the first plot.
    figure = lambda: bridge._canvas.figure
    line = lambda: bridge._cut_map._lines[0]
    assert to_rgba(line().get_color()) == to_rgba(CUT_COLOR) == figure().axes[0].spines["left"].get_edgecolor()
    assert figure().axes[0].get_xlabel() == "Energy (eV)" and bridge._cut_map.axes[0] in figure().axes[1:]

    def mouse(name, x, y, **more):
        px, py = bridge._cut_map.axes[0].transData.transform((x, y))
        MouseEvent(name, bridge._canvas, px, py, **more)._process()

    bridge._canvas.draw()
    loads = []
    load, bridge._load = bridge._load, lambda: (loads.append(1), load())
    bridge._timer.timeout.disconnect()
    bridge._timer.timeout.connect(lambda: bridge._load())
    # A click chooses the nearest measured value. Dragging goes on from there, and only the last value is loaded.
    mouse("button_press_event", 3.6, 0, button=1)
    assert bridge.snapshot["values"]["cut_value"] == 4. and list(line().get_xdata()) == [4., 4.]
    for x in (2., 0., -4.8):
        mouse("motion_notify_event", x, 0, buttons={1})
    assert bridge.snapshot["values"]["cut_value"] == -5. and list(line().get_xdata()) == [-5., -5.]
    mouse("button_release_event", -4.8, 0, button=1)
    mouse("motion_notify_event", 6.9, 0, buttons=set())
    settle(bridge)
    assert bridge.snapshot["values"]["cut_value"] == -5. == bridge._result["data"]["c_value_used"] and len(loads) == 1, loads
    assert list(line().get_xdata()) == [-5., -5.]
    # A press beside the map, or with another button, chooses nothing.
    mouse("button_press_event", 3.6, 99, button=1)
    mouse("button_press_event", 3.6, 0, button=3)
    assert bridge.snapshot["values"]["cut_value"] == -5.
    bridge.invoke("slice-next")
    assert list(line().get_xdata()) == [-2., -2.]
    settle(bridge)

    # Saving is as before: the map beside the cut is no part of it, and an earlier file of the same cut is used again.
    from core.megasweep.workflow import analyze, export_result
    source = next(iter(bridge._dataset_cache.values()))
    used = bridge._export_values()
    saved = []
    bridge.exportCompleted.connect(lambda folder, paths: saved.append(paths))
    bridge.invoke("export")
    settle(bridge)
    folder = Path(saved[0][0]).parent
    earlier = dict(used, cut_coordinates="original", cut_axis="first")
    elsewhere = export_result(analyze(source, earlier), temp / "other", parameters=earlier)
    for ours, theirs in zip(saved[0], elsewhere):
        if not ours.endswith(".json"):
            assert Path(ours).read_bytes() == Path(theirs).read_bytes(), ours
    recipe = json.loads(Path(saved[0][2]).read_text(encoding="utf-8"))
    assert recipe["parameters"]["cut_type"] == "x"
    recipe["parameters"].update(cut_coordinates="original", cut_axis="first")
    Path(saved[0][2]).write_text(json.dumps(recipe), encoding="utf-8")
    count = len(list(folder.iterdir()))
    bridge.invoke("export")
    settle(bridge)
    assert saved[1] == saved[0] and len(list(folder.iterdir())) == count

    # The controls: one row "axis = value unit", and a fold that names what differs from the start.
    view = QQuickView()
    colors = dict.fromkeys(("control", "error", "accent", "focus", "border", "text", "disabled", "selectedText", "surface", "divider",
                            "muted", "pressed", "hover"), "#444")
    view.setInitialProperties(dict(groups=bridge.snapshot["parameterGroups"], bridge=bridge, colors=colors))
    view.setSource(QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "ui_qt/quick/qml/AppParameterPane.qml")))
    pane = view.rootObject()
    bridge.snapshotChanged.connect(lambda: pane.setProperty("groups", bridge.snapshot["parameterGroups"]))
    view.resize(320, 900)
    view.show()

    def item(name):
        def walk(parent):
            for child in parent.childItems():
                found = child if child.objectName() == name else walk(child)
                if found: return found
        return walk(pane)

    def frames():
        for _ in range(5):
            app.processEvents(); time.sleep(.01)
    frames()
    choice, value = item("app_parameter_cut_type"), item("app_parameter_cut_value")
    top = lambda i: i.mapToItem(pane, 0, i.height() / 2).y()
    assert abs(top(choice) - top(value)) < 2 and item("app_parameter_unit_cut_value").property("text") == "V"
    assert not item("app_parameter_epsilon") or not item("app_parameter_epsilon").isVisible()
    fold = item("app_parameter_fold_slice")
    fold.metaObject().invokeMethod(fold, "click")
    frames()
    assert item("app_parameter_epsilon").isVisible()
    change(bridge, "min_points", 3)
    frames()
    assert item("app_parameter_epsilon").isVisible(), "A changed setting closed the fold."
    fold = item("app_parameter_fold_slice")
    fold.metaObject().invokeMethod(fold, "click")
    frames()
    assert item("app_parameter_fold_text_slice").property("text") == "Matching points · Minimum points 3"
    bridge.close()

    # Without gates only the two axes of the scan can be fixed. Unknown names can be gates that the user assigns.
    waves = np.linspace(870., 990., 20)
    for first, second, known in (("Vbias_set", "temperature_K", True), ("knob_1", "knob_2", False)):
        plain = root / "megasweep" / f"{first}.csv"
        plain.write_text("\n".join([",".join([first, second, *map(str, waves)]),
                                    *(",".join(map(str, [x, y, *(10 + x + y + np.arange(20))])) for x in range(4) for y in range(5))]), encoding="utf-8")
        bridge = opened(first, plain)
        change(bridge, "x_column", first); change(bridge, "y_column", second); change(bridge, "view", "slice")
        assert set(options(bridge).values()) == {"x", "y"} and not bridge.snapshot["coordinateButtons"], options(bridge)
        bridge.close()

    transport = root / "megasweep" / "transport.csv"
    transport.write_text("\n".join(["Vbg,Vtg,current_a,other", *(f"{x},{y},{x + 2 * y},1" for x in range(4) for y in range(5))]), encoding="utf-8")
    bridge = opened("transport", transport, "Transport")
    for key, column in (("x_column", "Vbg"), ("y_column", "Vtg"), ("channel", "current_a"), ("view", "slice")):
        change(bridge, key, column)
    assert options(bridge) == {"BG": "Vbg", "TG": "Vtg"} and "foldTitle" not in group(bridge), options(bridge)
    change(bridge, "cut_type", "Vtg"); change(bridge, "cut_value", 2.2)
    assert bridge.snapshot["values"]["cut_value"] == 2.
    curve, = bridge._canvas.figure.axes[0].lines
    assert to_rgba(curve.get_color()) == to_rgba(line().get_color())
    assert list(line().get_ydata()) == [2., 2.] and list(curve.get_ydata()) == [4., 5., 6., 7.]
    bridge.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
