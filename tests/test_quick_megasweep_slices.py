"""The slice of a gate map, from the number field to the saved figure. Every name and value is made up."""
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


class SlicePageTests(unittest.TestCase):
    def test_slice_field_conditions_and_files(self):
        with TemporaryDirectory() as folder:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", MPLCONFIGDIR=matplotlib.get_configdir(),
                               LOCALAPPDATA=folder, HOME=folder, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_megasweep_slices", folder],
                                    cwd=Path(__file__).resolve().parents[1], env=environment, capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def main(temp):
    import time
    from PySide6.QtCore import QObject, QPoint, QPointF, QSettings, Qt, QUrl
    from PySide6.QtGui import QGuiApplication, QWheelEvent
    from PySide6.QtQuick import QQuickView
    from PySide6.QtTest import QTest
    from core.megasweep import workflow
    from ui_qt.quick.megasweep_bridge import MegasweepBridge
    app = QGuiApplication([])
    root = temp / "data" / "YZ900"
    tables = write_scan(root)
    bridge = MegasweepBridge(settings=QSettings(str(temp / "s.ini"), QSettings.Format.IniFormat),
                             session_directory=temp / "sessions")

    def settle():
        until = time.monotonic() + 30
        while time.monotonic() < until:
            app.processEvents()
            if not bridge.snapshot["busy"] and not bridge._timer.isActive():
                return
            time.sleep(.005)
        raise AssertionError(bridge.snapshot["status"])

    def change(key, value):
        bridge.setParameter(key, value)
        settle()
        assert not bridge.snapshot["error"], bridge.snapshot["error"]

    def field():
        return next(f for g in bridge.snapshot["parameterGroups"] for f in g["fields"] if f["key"] == "cut_value")

    bridge.setParameter("mode", "PL")
    bridge.setExperimentFolder(str(root))
    bridge.selectFiles([str(tables["PIXIS"])])
    settle()
    # The slice opens on a value with measured points, the nearest one to 0.
    change("view", "slice")
    change("cut_type", "x")
    assert field()["value"] == 1. and sorted(field()["choices"]) == list(BG), field()
    change("cut_type", "y")
    assert sorted(field()["choices"]) == list(TG) and field()["value"] == min(TG, key=abs)

    view = QQuickView()
    colors = dict.fromkeys(("control", "error", "accent", "focus", "border", "text", "disabled", "selectedText",
                            "muted", "pressed", "hover"), "#444")
    view.setInitialProperties(dict(descriptor=field(), bridge=bridge, colors=colors))
    view.setSource(QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "ui_qt/quick/qml/AppNumberField.qml")))
    editor = view.rootObject()
    bridge.snapshotChanged.connect(lambda: editor.setProperty("descriptor", field()))
    view.show()
    app.processEvents()
    box = editor.findChild(QObject, "app_parameter_cut_value")

    def enter(text):
        box.forceActiveFocus()
        box.setProperty("text", "")
        for letter in text:
            QTest.keyClick(view, letter)
        QTest.keyClick(view, Qt.Key.Key_Return)
        app.processEvents()

    # Any number goes to the nearest measured value, and the box shows that value.
    for text, expected in (("0", 1.), ("5.1", 4.), ("99", 7.), ("-99", -8.)):
        enter(text)
        assert field()["value"] == expected == float(box.property("text")), (text, field()["value"], box.property("text"))
        settle()
        assert bridge._current() and bridge._result["parameters"]["cut_value"] == expected
    # Up and down go to the neighbours, over uneven steps, and stop at both ends.
    change("cut_type", "x")
    enter("4")
    box.forceActiveFocus()
    seen = []
    for key in [Qt.Key.Key_Up] * 4 + [Qt.Key.Key_Down] * 8:
        QTest.keyClick(view, key)
        seen.append(field()["value"])
    assert seen == [6.5, 7., 7., 7., 6.5, 4., 1., -2., -5., -8., -8., -8.], seen
    settle()
    middle = QPointF(editor.width() / 3, editor.height() / 2)
    def wheel(turn):
        QGuiApplication.sendEvent(view, QWheelEvent(middle, QPointF(view.mapToGlobal(middle.toPoint())), QPoint(), QPoint(0, turn),
                                  Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
        app.processEvents()
    wheel(120)
    assert field()["value"] == -5.
    wheel(-120)
    assert field()["value"] == -8.
    settle()
    # Quick steps draw only the last value.
    drawn, analyze = [], workflow.analyze
    wait = bridge._timer.start
    bridge._timer.start = lambda milliseconds: wait(2000 if milliseconds else 0)  # A slow computer needs long for a key.
    workflow.analyze = lambda data, values, *a, **k: drawn.append(values["cut_value"]) or analyze(data, values, *a, **k)
    for _ in range(5):
        QTest.keyClick(view, Qt.Key.Key_Up)
    settle()
    workflow.analyze, bridge._timer.start = analyze, wait
    assert drawn == [6.5], drawn
    # Doping and E-field offer only values that several points share, within the tolerance of a cut.
    change("transformed", True)
    change("cut_type", "doping")
    assert bridge.snapshot["values"]["ratio"] == RATIO and bridge._current()
    change("ratio", 1.)
    for axis, sign in (("efield", -1), ("doping", 1)):
        change("cut_type", axis)
        measured = np.array([t + sign * b for t in TG for b in BG])
        choices = np.array(field()["choices"])
        near = [np.sum(abs(measured - v) <= bridge.snapshot["values"]["epsilon"]) for v in choices]
        assert len(choices) > 4 and min(near) > 1, (choices, near)
        assert field()["value"] == min(choices, key=abs) and bridge._current()
        assert len(bridge._result["data"]["axis_values"]) == near[list(choices).index(field()["value"])]
    # Another detector starts with a value of its own that can be drawn.
    bridge.selectFiles([str(tables["Andor_InGaAs"])])
    settle()
    assert bridge.snapshot["values"]["ratio"] == RATIO
    # The figure states its conditions in one line, and its file is named by them.
    bridge.selectFiles([str(tables["PIXIS"])])
    settle()
    change("transformed", False); change("view", "slice"); change("cut_type", "y"); change("cut_value", -2)
    title = bridge._result["title"]
    assert "\n" not in title and title.startswith("YZ900 · pa · ") and "PIXIS 760 nm" in title, title
    assert "TG = -2 V" in title.replace("−", "-") and "None" not in title and " K" not in title, title
    names = set()
    for value in (-2, 1):
        change("cut_value", value)
        saved = []
        bridge.exportCompleted.connect(receive := lambda _, paths: saved.extend(map(Path, paths)))
        bridge.invoke("export")
        settle()
        bridge.exportCompleted.disconnect(receive)
        png = next(p for p in saved if p.suffix == ".png")
        assert json.loads(png.with_suffix(".json").read_text(encoding="utf-8"))["title"] == bridge._result["title"]
        names.add(png.name)
    assert names == {"fixed_TG_-2.000V_PL.png", "fixed_TG_+1.000V_PL.png"}, names
    change("transformed", True)
    change("cut_type", "efield")
    title = bridge._result["title"]
    assert "E = " in title and "r = 1 " in title, title
    print(title)
    view.close()
    bridge.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
