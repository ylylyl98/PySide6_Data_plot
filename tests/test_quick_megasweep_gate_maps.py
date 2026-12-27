"""A two-detector gate map, written like the acquisition writes it, from the page to report.json."""
import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

COLUMNS = ("run_id,point_id,backend,started_at,finished_at,center_nm,exposure_ms,frames,Vtg_axis_a_set,"
           "Vbg_axis_b_set,Vtg_set,Vbg_set,Vbias_set,Doping_set,Efield_set,Vbg_meas,Vtg_meas,Vbias_meas,"
           "Ibg_A,Itg_A,Ibias_A").split(",")
DETECTORS = (("lightfield", "760nm_0.1sx20", "PIXIS", np.linspace(625.0, 900.0, 40)),
             ("andor_ingaas", "1100nm_0.2sx5", "Andor_InGaAs", np.linspace(1180.0, 1020.0, 30)))
RATIO = 1.3
TG = np.round(np.linspace(-8, 7, 6), 3)
BG = np.array([-8., -5., -2., 1., 4., 6.5, 7.])  # The last step is shorter than the others.


def write_scan(root, *, ratio=RATIO):
    """Both tables, their experiment record and a matching N reference. Every name and value is made up."""
    folder, references = root / "megasweep", root / "Initial Data" / "REF"
    folder.mkdir(parents=True)
    references.mkdir(parents=True)
    points = [(tg, bg) for i, tg in enumerate(TG) for bg in (BG if i % 2 == 0 else BG[::-1])]
    start = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
    tables = {}
    for backend, condition, suffix, waves in DETECTORS:
        header = [*COLUMNS, *(f"{w:.4f}" for w in waves)]
        path = folder / f"{root.name}~tg-8to+7x6_bg-8to+7x7~VbNC~{condition}~pa_{suffix}.csv"
        with path.open("w", newline="", encoding="utf-8") as stream:
            rows = csv.writer(stream)
            rows.writerow(header)
            for i, (tg, bg) in enumerate(points):
                begun = start + i * timedelta(seconds=4)
                rows.writerow(["run", i + 1, backend, begun.isoformat(), begun.isoformat(), 0, 0, 0, tg, bg, tg, bg, 0.0,
                               "nan", "nan", bg, tg, "nan", 0, 0, "nan", *(100 + 5 * tg + bg + .5 * np.arange(len(waves)))])
        with (references / f"{root.name}_pa_{condition}_Nback_{suffix}.csv").open("w", newline="", encoding="utf-8") as stream:
            csv.writer(stream).writerows([header[21:], [100.] * len(waves)])
        tables[suffix] = path
    record = folder / "made-up.experiment.metadata.json"
    record.write_text(json.dumps(dict(experiment_type="gate_map_2d", status="completed",
        settings=dict(requested=dict(ratio=ratio)), files=[dict(path=p.name) for p in tables.values()])), encoding="utf-8")
    return tables


class GateMapPageTests(unittest.TestCase):
    def test_both_detectors_from_the_page_to_the_public_report(self):
        self.run_page()

    def test_earlier_sessions_unknown_ratio_and_failed_saves(self):
        self.run_page("more")

    def run_page(self, *part):
        with TemporaryDirectory() as folder:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", MPLCONFIGDIR=folder, LOCALAPPDATA=folder,
                               HOME=folder, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_megasweep_gate_maps", folder, *part],
                                    cwd=Path(__file__).resolve().parents[1], env=environment, capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=150)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_ratio_comes_only_from_the_record_of_this_table(self):
        from core.megasweep.acquisition import recorded_ratio
        with TemporaryDirectory() as folder:
            table = write_scan(Path(folder) / "YZ900")["PIXIS"]
            self.assertEqual(recorded_ratio(table), RATIO)
            record, = table.parent.glob("*.experiment.metadata.json")
            good = json.loads(record.read_text(encoding="utf-8"))
            for change in (dict(files=[dict(path="another.csv")]), dict(settings={}), dict(files=None),
                           dict(settings=dict(requested=dict(ratio=-1))), dict(settings=dict(requested=dict(ratio="x")))):
                with self.subTest(change=change):
                    record.write_text(json.dumps({**good, **change}), encoding="utf-8")
                    self.assertIsNone(recorded_ratio(table))
            # Copied files share one time, and the record can be the last of many.
            record.write_text(json.dumps(good), encoding="utf-8")
            for i in range(12):
                (table.parent / f"a{i:02d}.experiment.metadata.json").write_text(json.dumps(dict(good, files=[])), encoding="utf-8")
            for path in table.parent.iterdir():
                os.utime(path, (1_700_000_000,) * 2)
            self.assertEqual(recorded_ratio(table), RATIO)
            record.write_text("{", encoding="utf-8")
            self.assertIsNone(recorded_ratio(table))

    def test_saved_settings_name_only_what_they_state(self):
        from core.report.gate_maps import fields
        with TemporaryDirectory() as folder:
            png = Path(folder) / "map.png"
            payload = dict(kind="map", mode="PL", parameters=dict(view="intensity", energy_min=1.5, energy_max=1.4))
            self.assertEqual(fields(png, payload), dict(map_quantity="intensity", energy_range_ev=[1.4, 1.5]))
            for header, coordinates in (("BackGate,TopGate", "BG-TG"), ("Vtg,Vbg", "BG-TG"), ("Doping,Electric field", "D-E")):
                png.with_suffix(".csv").write_text(header + ",RC\n", encoding="utf-8")
                self.assertEqual(fields(png, payload)["map_coordinates"], coordinates)
            png.with_suffix(".csv").write_text("x_set,y_set,RC\n", encoding="utf-8")
            self.assertEqual(fields(png, dict(payload, parameters=dict(view="ibias"))), dict(map_quantity="ibias"))
            self.assertEqual(fields(png, dict(payload, kind="slice")), dict(slice_quantity="PL"))
            for other in ({}, dict(payload, parameters=None), dict(payload, parameters=dict(view=[]))):
                self.assertEqual(fields(png, other), {})


def main(temp):
    import time
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QGuiApplication
    from core.report.catalog import collect
    from core.report.project import Report
    from core.report.public import public_report
    from ui_qt.quick.megasweep_bridge import MegasweepBridge
    app = QGuiApplication([])
    root = temp / "data" / "YZ900"
    tables = write_scan(root)
    settings = QSettings(str(temp / "settings.ini"), QSettings.Format.IniFormat)

    def session():
        bridge = MegasweepBridge(settings=settings, session_directory=temp / "sessions")
        bridge.setParameter("mode", "Reflection")
        bridge.setExperimentFolder(str(root))
        return bridge

    def wait(bridge, check):
        until = time.monotonic() + 30
        while time.monotonic() < until:
            app.processEvents()
            if not bridge.snapshot["busy"] and not bridge._timer.isActive() and check():
                return
            time.sleep(.005)
        raise AssertionError((bridge.snapshot["status"], bridge.snapshot["error"]))

    def ready(bridge):
        wait(bridge, lambda: bridge.snapshot["canExport"])

    def fields(bridge):
        return {f["key"]: f["value"] for g in bridge.snapshot["parameterGroups"] if g["key"] == "coordinates" for f in g["fields"]}

    def save(bridge):
        saved = []
        bridge.exportCompleted.connect(receive := lambda folder, paths: saved.append((folder, paths)))
        bridge.invoke("export")
        wait(bridge, lambda: saved)
        bridge.exportCompleted.disconnect(receive)
        assert saved[0][0] == str(root)
        return [Path(p) for p in saved[0][1]]

    def files():
        return {p: p.read_bytes() for p in sorted((root / "Processed Data").rglob("*")) if p.is_file()}

    def read(path):
        with path.open(encoding="utf-8") as stream:
            rows = list(csv.reader(stream))
        return rows[0], np.array(rows[1:], float)

    bridge = session()
    for (backend, condition, suffix, waves), energy in zip(DETECTORS, (1.65, 1.13)):
        bridge.selectFiles([str(tables[suffix])])
        wait(bridge, lambda: bridge.snapshot["error"])
        bridge.setParameter("background_role", "n")
        bridge.openFiles("background", [str(next((root / "Initial Data/REF").glob(f"*Nback_{suffix}.csv")))])
        wait(bridge, lambda: bridge.snapshot["reflectionPreviewVisible"])
        bridge.invoke("return-to-map")
        ready(bridge)
        bridge.setParameter("view", "rc_energy")
        bridge.setParameter("energy_target", energy)
        ready(bridge)
        assert bridge.snapshot["coordinateButtons"] and fields(bridge) == dict(save_both_maps=True, convention="TG+rBG", ratio=RATIO), fields(bridge)
        # One map alone is saved as before: its name, and settings without the choices of the page.
        bridge.setParameter("save_both_maps", False)
        assert bridge._current() and set(fields(bridge)) == {"save_both_maps"}
        single = save(bridge)
        assert [p.name for p in single] == [f"rc_at_{energy}eV" + x for x in (".csv", ".png", ".json")], single
        recipe = json.loads(single[2].read_text(encoding="utf-8"))["parameters"]
        assert not {"save_both_maps", "auto_ratio"} & set(recipe) and recipe["transformed"] is False
        before = files()
        # Saving both keeps that map and adds the other one.
        bridge.setParameter("save_both_maps", True)
        bridge.setParameter("cmap", "RdBu")
        bridge.setParameter("cmap", "RdBu_r")
        both = save(bridge)
        assert [p.stem.split("_00")[0] for p in both[1::3]] == [f"rc_at_{energy}eV", f"rc_at_{energy}eV_D-E"], both
        assert both[1].read_bytes() == single[1].read_bytes()
        assert {k: files()[k] for k in before} == before, "An earlier file changed"
        kept = files()
        assert save(bridge) == both and files() == kept, "Saving again added files"
        # Coordinates and colors against an independent calculation.
        k = np.argsort(1240 / waves)
        value = lambda tg, bg: np.interp(energy, (1240 / waves)[k], (5 * tg + bg + .5 * np.arange(len(waves)))[k] / 100)
        names, gates = read(both[0])
        assert names[:2] == ["Vbg_axis_b_set", "Vtg_axis_a_set"] and len(gates) == len(TG) * len(BG)
        assert np.array_equal(np.unique(gates[:, 0]), BG) and np.array_equal(np.unique(gates[:, 1]), TG)
        assert np.allclose(gates[:, 2], [value(tg, bg) for bg, tg, _ in gates], atol=5e-5), gates[:3]
        names, moved = read(both[3])
        assert names[:2] == ["Doping", "Electric field"]
        expected = np.column_stack([gates[:, 1] + RATIO * gates[:, 0], gates[:, 1] - RATIO * gates[:, 0], gates[:, 2]])
        assert np.allclose(moved, expected, rtol=0, atol=1e-9)
        # The other map on the page gives the same two pictures.
        bridge.setParameter("transformed", True)
        ready(bridge)
        again = save(bridge)
        assert [p.read_bytes() for p in again[1::3]] == [p.read_bytes() for p in both[1::3]]
        bridge.setParameter("transformed", False)
        ready(bridge)
    # A measured doping and a measured TG as spectral cuts.
    for cut, fixed in (("doping", float(TG[0] + RATIO * BG[0])), ("y", float(TG[1]))):
        bridge.setParameter("transformed", cut == "doping")
        bridge.setParameter("cut_type", cut)
        bridge.setParameter("cut_value", fixed)
        bridge.setParameter("view", "slice")
        wait(bridge, lambda: bridge._current() or bridge.snapshot["error"])
        assert "save_both_maps" not in fields(bridge)
        if cut == "y":
            assert np.array_equal(np.sort(bridge._result["data"]["axis_values"]), BG)
        bridge.setParameter("transformed", False)
        bridge.setParameter("view", "rc_energy")
        ready(bridge)
    # A typed ratio stays, also after a restart. An untouched one follows the record again.
    bridge.setParameter("ratio", 1.0)
    ready(bridge)
    assert bridge.snapshot["values"]["ratio"] == 1.0
    bridge.close()
    bridge = session()
    bridge.selectFiles([str(tables["Andor_InGaAs"])])
    ready(bridge)
    assert bridge.snapshot["values"]["ratio"] == 1.0 and not bridge.snapshot["values"]["auto_ratio"]
    # A figure reopened from the report replaces itself and is therefore saved alone.
    from ui_qt.quick.report_scans import prepare
    second = next(p for p in files() if p.name == "rc_at_1.13eV_D-E.png")
    prepare(root, second, second.with_suffix(".json"), "megasweep")(bridge)
    ready(bridge)
    assert bridge.snapshot["values"]["transformed"] and bridge.snapshot["values"]["ratio"] == RATIO
    assert len(save(bridge)) == 3
    bridge.close()
    bridge = session()
    bridge.selectFiles([str(tables["Andor_InGaAs"])])
    wait(bridge, lambda: True)
    assert bridge.snapshot["values"]["save_both_maps"], "A reopened figure changed the choice for its scan"
    bridge.close()

    for automatic in (True, False):
        report = Report(temp / f"report-{automatic}", "YZ900")
        if automatic:
            report.data["automatic"] = True
        report.ingest(root, collect(root, workflow="megasweep"))
        shown = public_report(report)["figures"]
        assert len(shown) == 4, [f["title"] for f in shown]
        assert len({f.get("card") or f["id"] for f in shown}) == 4 and not any("earlier_for" in f for f in shown)
        assert {f["point"] for f in shown} == {"pa"}
        # A report made by hand states the same.
        assert {(f["detector"], f["map_coordinates"], f["energy_ev"], f["map_background"], f.get("lever_arm_ratio"))
                for f in shown} == {(d, *c) for d, e in (("PIXIS", 1.65), ("Andor InGaAs", 1.13))
                                    for c in (("BG-TG", e, "N", None), ("D-E", e, "N", RATIO))}, shown
        assert {(f["center_wavelength_nm"], f["integration_seconds"], f["accumulations"]) for f in shown} == {
            (760, .1, 20), (1100, .2, 5)}


def type_number(app, bridge, descriptor, text):
    """Type into the number field of the page, which was empty until now."""
    from PySide6.QtCore import QObject, Qt, QUrl
    from PySide6.QtQuick import QQuickView
    from PySide6.QtTest import QTest
    view = QQuickView()
    colors = dict.fromkeys(("control", "error", "accent", "focus", "border", "text", "disabled", "selectedText",
                            "muted", "pressed", "hover"), "#444")
    view.setInitialProperties(dict(descriptor=descriptor, bridge=bridge, colors=colors))
    view.setSource(QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / "ui_qt/quick/qml/AppNumberField.qml")))
    view.show()
    app.processEvents()
    field = view.rootObject().findChild(QObject, "app_parameter_" + descriptor["key"])
    assert field.property("text") == ""
    field.forceActiveFocus()
    for letter in text:
        QTest.keyClick(view, letter)
    QTest.keyClick(view, Qt.Key.Key_Return)
    app.processEvents()
    view.close()


def more(temp):
    """Earlier sessions, an unknown ratio, a failed second map and a changed ratio."""
    import time
    from unittest import mock
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QGuiApplication
    from core.megasweep import workflow
    from core.megasweep_store import load_session, save_session
    from ui_qt.quick.megasweep_bridge import MegasweepBridge, _export_maps
    from ui_qt.quick.megasweep_state import PAGE_KEYS, new_state
    app = QGuiApplication([])

    def wait(bridge):
        until = time.monotonic() + 30
        while time.monotonic() < until:
            app.processEvents()
            if not bridge.snapshot["busy"] and not bridge._timer.isActive():
                return
            time.sleep(.005)
        raise AssertionError(bridge.snapshot["status"])

    def change(bridge, key, value):
        bridge.setParameter(key, value)
        wait(bridge)

    def save(bridge):
        saved = []
        bridge.exportCompleted.connect(receive := lambda _, paths: saved.extend(Path(p).name for p in paths))
        bridge.invoke("export")
        wait(bridge)
        bridge.exportCompleted.disconnect(receive)
        return [name for name in saved if name.endswith(".png")]

    def opened(name, mode, before=lambda table: None):
        root = temp / name / "YZ900"
        table = write_scan(root)["PIXIS"]
        before(table)
        bridge = MegasweepBridge(settings=QSettings(str(temp / name / "s.ini"), QSettings.Format.IniFormat),
                                 session_directory=temp / name / "sessions")
        bridge.setParameter("mode", mode)
        bridge.setExperimentFolder(str(root))
        bridge.selectFiles([str(table)])
        wait(bridge)
        if mode == "Reflection":
            bridge.setParameter("background_role", "n")
            bridge.openFiles("background", [str(next((root / "Initial Data/REF").glob("*Nback_PIXIS.csv")))])
            wait(bridge)
            bridge.invoke("return-to-map")
            wait(bridge)
        return bridge

    def earlier(name, mode, **values):
        def before(table):
            old = {k: v for k, v in new_state(mode)["values"].items() if k not in PAGE_KEYS}
            save_session(temp / name / "sessions", str(table), mode, dict(old, **values), [])
        return before

    # Earlier sessions stored the default ratio 1. The record of the scan takes its place, and the cut stays measured.
    cut = float(TG[0] + BG[2])
    bridge = opened("cut", "PL", earlier("cut", "PL", view="slice", cut_type="doping", cut_value=cut, cut_coordinates="transformed"))
    assert bridge._current() and bridge.snapshot["values"]["ratio"] == RATIO, bridge.snapshot["error"]
    assert len(bridge._result["data"]["axis_values"]) > 1
    change(bridge, "view", "intensity")
    assert bridge.snapshot["values"]["ratio"] == RATIO
    # After a reopened figure the choices for the next scan are kept again.
    bridge._state["reopened"] = True
    bridge.selectFiles([str(next(Path(bridge._state["source"]).parent.glob("*InGaAs.csv")))])
    wait(bridge)
    change(bridge, "ratio", 1.0)
    assert load_session(temp / "cut" / "sessions", bridge._state["source"], "PL")["values"]["auto_ratio"] is False
    bridge.close()
    bridge = opened("map", "PL", earlier("map", "PL"))
    assert bridge.snapshot["values"]["view"] == "slice" and bridge.snapshot["values"]["cmap"] == "turbo", "Earlier sessions open with map, cut and spectrum"
    change(bridge, "view", "intensity")
    assert bridge.snapshot["values"]["ratio"] == RATIO and len(save(bridge)) == 1
    # The other definition scales the top gate, so the same device has the inverse ratio.
    change(bridge, "convention", "rTG+BG")
    assert bridge.snapshot["values"]["ratio"] == 1 / RATIO
    bridge.close()

    # Without a record only the map that needs no ratio is saved, until someone gives one.
    bridge = opened("unknown", "Reflection", lambda table: [p.unlink() for p in table.parent.glob("*.metadata.json")])
    change(bridge, "view", "rc_energy")
    change(bridge, "energy_target", 1.65)
    assert save(bridge) == ["rc_at_1.65eV.png"] and "ratio" in bridge.snapshot["status"], bridge.snapshot["status"]
    assert bridge.snapshot["ratioMissing"] and "ratio" not in [f["key"] for g in bridge.snapshot["parameterGroups"] for f in g["fields"]]
    type_number(app, bridge, dict(key="ratio", type="number", value=1, unset=True), "1")   # As under the coordinates.
    wait(bridge)
    pair = ["rc_at_1.65eV.png", "rc_at_1.65eV_D-E.png"]
    assert save(bridge) == pair
    change(bridge, "transformed", True)
    change(bridge, "transformed", False)
    assert save(bridge) == pair, "Looking at the other map repeated its files"
    # Another ratio changes the D–E map only, and limits chosen for the first one no longer crop it.
    change(bridge, "transformed", True)
    bridge.applyMapLimits([dict(key="x_auto", automatic=False, low=-5, high=5, reversed=False)])
    change(bridge, "transformed", False)
    change(bridge, "ratio", 1.2)
    assert save(bridge) == [pair[0], "rc_at_1.65eV_D-E_002.png"]
    table = Path(bridge._result_paths[-1])
    assert json.loads(table.read_text(encoding="utf-8"))["parameters"]["xmin"] < TG[0] + 1.2 * BG[0]
    # A map that was saved stays known when the other one fails.
    write, calls = workflow.export_result, []
    def failing(*args, **options):
        calls.append(1)
        if len(calls) == 2:
            raise PermissionError("made-up lock")
        return write(*args, **options)
    change(bridge, "energy_target", 1.6)
    with mock.patch.object(workflow, "export_result", failing):
        assert save(bridge) == ["rc_at_1.6eV.png"]
    assert "made-up lock" in bridge.snapshot["error"]
    # A cancelled save writes nothing more.
    folder = temp / "cancelled"
    values, data = bridge._export_values(), bridge._cached_dataset(bridge._state["source"], "Reflection")
    with unittest.TestCase().assertRaises(InterruptedError):
        _export_maps(data, (bridge._result, values), bridge._other_coordinates(values), {}, (), folder, lambda: True)
    assert not folder.exists()
    bridge.invoke("update")
    wait(bridge)
    assert save(bridge) == ["rc_at_1.6eV.png", "rc_at_1.6eV_D-E.png"]
    bridge.close()


if __name__ == "__main__":
    (more if sys.argv[2:] else main)(Path(sys.argv[1]).resolve())
