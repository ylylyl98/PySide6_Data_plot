"""Map, cut and export show the same two axes, chosen above the map. All data is made up."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from tests.test_megasweep_slice_export import table, write_scan

BG, TG = (-2., -1., 0., 1., 2.), (-2., -1., 0., 1., 2.)


class CoordinateTests(unittest.TestCase):
    def test_page(self):
        with TemporaryDirectory() as folder:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", MPLCONFIGDIR=folder, LOCALAPPDATA=folder, HOME=folder, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_megasweep_coordinates", folder],
                                    cwd=Path(__file__).resolve().parents[1], env=environment, capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def main(temp):
    import time
    from PySide6.QtCore import Q_ARG, QSettings
    from PySide6.QtGui import QGuiApplication
    from core.megasweep_store import save_session
    from ui_qt.quick.megasweep_bridge import MegasweepBridge
    from ui_qt.quick.megasweep_state import new_state
    app = QGuiApplication([])
    settings = QSettings(str(temp / "s.ini"), QSettings.Format.IniFormat)

    def settle(bridge, check=True):
        until = time.monotonic() + 40
        while time.monotonic() < until:
            app.processEvents()
            if not bridge.snapshot["busy"] and not bridge._timer.isActive():
                assert not check or not bridge.snapshot["error"], bridge.snapshot["error"]
                return
            time.sleep(.003)
        raise AssertionError(bridge.snapshot["status"])

    def opened(name, path, background, **saved):
        if saved:
            save_session(temp / name, str(path), "Reflection", {**new_state("Reflection")["values"], **saved}, [], str(path.parent), "", background_groups={})
        bridge = MegasweepBridge(settings=settings, session_directory=temp / name)
        bridge.setParameter("mode", "Reflection")
        bridge.setExperimentFolder(str(path.parent))
        bridge.selectFiles([str(path)])
        settle(bridge, False)
        bridge.openFiles("background", [str(background)])
        settle(bridge)
        bridge.invoke("return-to-map")
        settle(bridge)
        return bridge

    def change(bridge, **values):
        for key, value in values.items():
            bridge.setParameter(key, value)
        settle(bridge)

    def buttons(bridge):
        return [option["label"] for option in bridge.snapshot["parameterGroups"][0]["fields"][0]["options"]]

    def cut(bridge):
        values = bridge.snapshot["values"]
        return values["cut_type"], round(values["cut_value"], 6)

    def export(bridge):
        saved = []
        bridge.exportCompleted.connect(lambda folder, paths: saved.append(paths))
        bridge.invoke("export-batch")
        settle(bridge)
        return [Path(path) for path in saved[-1]]

    gates = temp / "gates"
    path, background = write_scan(gates, first=BG, second=TG)
    bridge = opened("one", path, background)
    change(bridge, view="slice", cut_type="x", cut_value=1.)
    assert bridge.snapshot["coordinateButtons"] and buttons(bridge) == ["BG", "TG"]
    plan = bridge.snapshot["sliceExport"]
    assert plan["sameScale"] and plan["canChoose"] and plan["plan"].startswith("5 BG + 5 TG · about "), plan

    # Nobody knows the ratio yet: ask for it, and change over as soon as it is typed.
    asked = []
    bridge.ratioNeeded.connect(lambda: asked.append(1))
    bridge.setCoordinates(True)
    assert asked and not bridge.snapshot["values"]["transformed"] and cut(bridge) == ("x", 1.)
    assert "ratio" in [f["key"] for g in bridge.snapshot["parameterGroups"] for f in g["fields"]]
    from PySide6.QtCore import QUrl
    from PySide6.QtQuick import QQuickView
    colors = dict.fromkeys(("control", "error", "accent", "focus", "border", "text", "disabled", "selectedText", "surface", "divider",
                            "muted", "pressed", "hover"), "#444")
    view = QQuickView()
    view.setInitialProperties(dict(groups=bridge.snapshot["parameterGroups"], bridge=bridge, colors=colors))
    view.setSource(QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "ui_qt/quick/qml/AppParameterPane.qml")))
    view.resize(320, 200)
    view.show(); view.requestActivate()
    for _ in range(10): app.processEvents(); time.sleep(.01)
    view.rootObject().metaObject().invokeMethod(view.rootObject(), "focusField", Q_ARG("QVariant", "ratio"))
    for _ in range(10): app.processEvents(); time.sleep(.01)
    focused, names = view.activeFocusItem(), []
    while focused: names.append(focused.objectName()); focused = focused.parentItem()
    assert "app_parameter_ratio" in names, names
    view.close()
    change(bridge, ratio=.5)
    assert bridge.snapshot["values"]["transformed"] and buttons(bridge) == ["Doping", "E-field"], buttons(bridge)
    # The cut goes on through its middle point, which is BG = 1, TG = 0.
    assert cut(bridge) == ("doping", .5) and bridge._result["data"]["cut_type"] == "doping", cut(bridge)
    bridge.setCoordinates(False); settle(bridge)
    assert cut(bridge)[0] == "x" and cut(bridge)[1] in BG
    change(bridge, cut_type="y", cut_value=1.)
    bridge.setCoordinates(True); settle(bridge)
    assert cut(bridge)[0] == "efield"
    title = bridge._result["title"]
    assert "E = " in title and "r = 0.5" in title and "YZ900" in title, title

    # One click changes what is exported.
    names = {path.parent.name for path in export(bridge)}
    assert names == {"fixed_doping_DRR_bg", "fixed_Efield_DRR_bg"}, names
    bridge.setCoordinates(False); settle(bridge)
    # The page stays usable while a series is made: it counts the slices, leaves the settings alone and can stop.
    shown, longest, until_all = [], 0., time.monotonic() + 40
    bridge.snapshotChanged.connect(count := lambda: shown.append((bridge.snapshot["exportProgress"], bridge.snapshot["status"])))
    bridge.invoke("export-batch")
    assert bridge.snapshot["busy"] and not bridge.snapshot["canExport"], "The export did not go to the background"
    last = time.monotonic()
    while bridge.snapshot["busy"]:
        app.processEvents()
        longest, last = max(longest, time.monotonic() - last), time.monotonic()
        if any("video frame" in text for _, text in shown) and not bridge._cancel.is_set():
            bridge.setParameter("cut_value", -2.)
            assert bridge.snapshot["values"]["cut_value"] != -2.
            bridge.invoke("cancel")
        time.sleep(.002)
        assert last < until_all, bridge.snapshot["status"]
    bridge.snapshotChanged.disconnect(count)
    assert longest < .5, longest
    assert any(0 < share < 1 for share, _ in shown) and any(" of 5 slices" in text for _, text in shown), shown
    assert "is incomplete. Export again" in bridge.snapshot["status"] and not bridge.snapshot["error"], bridge.snapshot["status"]
    folder, = [p.parent for p in temp.rglob("settings.json") if json.loads(p.read_text(encoding="utf-8")).get("status") == "incomplete"]
    names = {path.parent.name for path in export(bridge)}
    assert folder.name in names and json.loads((folder / "settings.json").read_text(encoding="utf-8"))["status"] == "complete"
    bridge.setSameScale(False)
    names = {path.parent.name for path in export(bridge)}
    assert len(names) == 2 and all(name.endswith("_own") and ("BG" in name or "TG" in name) for name in names), names
    change(bridge, color_auto=False)
    plan = bridge.snapshot["sliceExport"]
    assert plan["sameScale"] and not plan["canChoose"], plan
    bridge.close()
    bridge = MegasweepBridge(settings=settings, session_directory=temp / "other")
    assert not bridge._same_scale
    bridge.setSameScale(True)
    bridge.close()

    # An earlier session with a cut across the other axes: the map decides, and nothing fails.
    for transformed, before, after in ((False, "doping", "x"), (True, "y", "efield")):
        bridge = opened(f"earlier-{before}", path, background, view="slice", transformed=transformed, cut_type=before, cut_value=0.,
                        ratio=.5, auto_ratio=False, ratio_typed=True, batch_axes="both")
        change(bridge, view="slice")
        assert cut(bridge)[0] == after and bridge.snapshot["values"]["transformed"] == transformed, (cut(bridge), before)
        bridge.close()

    # Other scans show the two axes they have, in either order, also with gate readbacks beside them.
    for number, (names, fast, readbacks) in enumerate(((("Doping_set", "Vbias_set"), False, ()), (("Vbias_set", "Doping_set"), True, ()),
                                                       (("Doping_set", "Vbias_set"), False, ("BG_meas", "TG_meas")))):
        plain, reference = write_scan(temp / f"plain{number}", names, second_fast=fast, readbacks=readbacks)
        bridge = opened(f"plain{number}", plain, reference)
        assert not bridge.snapshot["coordinateButtons"] and not any(g["key"] == "coordinates" for g in bridge.snapshot["parameterGroups"])
        axis = bridge._canvas.figure.axes[0]
        assert {axis.get_xlabel(), axis.get_ylabel()} == {"Doping (V)", "Vbias (V)"} or {axis.get_xlabel(), axis.get_ylabel()} == {"Doping", "Vbias"}, (axis.get_xlabel(), axis.get_ylabel())
        change(bridge, view="slice")
        assert set(buttons(bridge)) == {"Doping", "Vbias"} and "r = " not in bridge._result["title"], buttons(bridge)
        if number == 0:
            paths = export(bridge)
            assert {p.parent.name.split("_DRR")[0] for p in paths} == {"fixed_doping", "fixed_Vbias"}, paths
            index = next(p for p in paths if p.name == "index.csv" and "Vbias" in p.parent.name)
            assert table(index)[0]["csv"].startswith("fixed_Vbias_") and table(index)[0]["fixed_axis"] == "Vbias"
        bridge.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
