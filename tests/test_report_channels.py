"""Reopen native Compare and Power packages in an isolated Quick application."""
from pathlib import Path
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class ReportChannelTests(unittest.TestCase):
    def test_native_channel_roundtrip(self):
        with TemporaryDirectory() as folder:
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", MPLBACKEND="agg",
                       MPLCONFIGDIR=folder, LOCALAPPDATA=folder)
            result = subprocess.run([sys.executable, "-m", "tests.test_report_channels", "--isolated"],
                                    env=env, capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def _exercise():
    import time
    import numpy as np
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QGuiApplication
    from core.data_io import CompareSelection, load_compare_cubes, load_power_series_cube
    from core.export import export_compare_panels
    from core.plotting import HeatmapParams
    from ui_qt.quick.compare_bridge import CompareBridge
    from ui_qt.quick.power_bridge import PowerBridge
    from ui_qt.quick import power_workflow
    from ui_qt.quick.report_channels import prepare

    app = QGuiApplication([])

    def wait(child):
        end = time.monotonic()+25
        while child._pending or child._plot_timer.isActive():
            if time.monotonic() > end:
                raise AssertionError(child.snapshot["status"])
            app.processEvents()
            time.sleep(.01)
        app.processEvents()
        assert child.snapshot["canExport"], child.snapshot["status"]

    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        settings = QSettings(str(root / "session.ini"), QSettings.Format.IniFormat)
        compare, power = CompareBridge(settings=settings), PowerBridge(settings=settings)
        try:
            x = np.linspace(1.5, 1.7, 61)
            gate = np.arange(1, 7)
            files = {}
            results = {}
            params = HeatmapParams("Sample", "Energy", "Gate", "Counts", 5, 65, (1.51, 1.69), (1., 6.))
            for index, key in enumerate(("KK", "KKp")):
                z = 10 + 10*gate[:, None] / (1+((x-1.6)/.005)**2) + index
                path = root / f"sample_PL_{key}.csv"
                np.savetxt(path, np.column_stack((gate, gate*.3, gate*0, z)), delimiter=",", comments="",
                           header="Vbg,Vtg,Vbias," + ",".join(map(str,1240/x)), encoding="utf-8")
                files[key] = str(path)
                sweep = root / f"power_{key}.csv"
                np.savetxt(sweep, np.column_stack((gate, gate, z)), delimiter=",", comments="",
                           header="Power_uW,stage_pos," + ",".join(map(str,x)), encoding="utf-8")
                results[key] = load_power_series_cube(str(root), [sweep.name])
            cubes = load_compare_cubes(str(root), CompareSelection.from_mapping(files))
            outputs = export_compare_panels(str(root), cubes=cubes, source_files=files, params=params,
                                             scale_tag="linear", correction_background=3, clip_outliers=False,
                                             processed_name="Processed Data/Compare")
            for png in (outputs[0], outputs[-2]):
                prepare(root, png, png.with_suffix(".metadata.json"), "cmp")(compare)
                wait(compare)
                assert compare._background == 3 and compare._assignments == files
            assert compare.snapshot["view"] == "vp"
            compare.setParameter("yAxis", "advanced")
            compare.setParameter("yA", 1.5)
            wait(compare)
            compare.invoke("export")
            wait(compare)
            assert compare.snapshot["resultPaths"] and all(p.is_file() for p in outputs)
            saved = Path(compare.snapshot["resultPaths"][-2])
            prepare(root, saved, None, "cmp")(compare)
            wait(compare)
            assert compare._values["yAxis"] == "advanced" and compare._values["yA"] == 1.5
            Path(files["KKp"]).write_text("changed", encoding="utf-8")
            with unittest.TestCase().assertRaises(ValueError):
                prepare(root, outputs[0], None, "cmp")

            for mode in ("single", "intensity", "vp"):
                selected = {"Power": results["KK"]} if mode=="single" else results
                selection = dict(mode=mode, pairing="stage", **{
                    ("single" if k=="Power" else k):v.group_key for k,v in selected.items()})
                products = power_workflow.products(selected, mode, background=2, auto_background=False, pairing="stage")
                peaks = None
                if mode=="single":
                    rows = [dict(center=1.6, width=10.)]
                    fits = power_workflow.fit_peaks(products["cubes"], rows, "Lorentzian")
                    ranges = [dict(channel="Power", peak=1, lower=1., upper=6., suggested=False)]
                    peaks = dict(results=fits, records=products["records"], log_power=False, metric="Integrated area",
                                 power_law_ranges=ranges,
                                 power_limits=(1.,6.), background=2, settings=power_workflow.peak_settings(rows,"Lorentzian"))
                paths = power_workflow.export_package(str(root), selection, selected, products, params, params,
                                                      signatures=(), peak_payload=peaks)
                for png in (Path(p) for p in paths if p.endswith(".png")):
                    trend = png.stem.startswith("Power_peak_analysis")
                    metadata = png.with_suffix(".json" if trend else ".metadata.json")
                    prepare(root, png, metadata, "power")(power)
                    wait(power)
                    assert power._analysis_ready() == trend
                    assert power._products["background"] == 2
                    if trend:
                        assert len(power._analysis_law_fits) == 1
                        power.invoke("export")
                        wait(power)
                        assert power.snapshot["resultPaths"]
                    elif json.loads(metadata.read_text(encoding="utf-8"))["operation"] == "Power Dependent VP":
                        assert power.snapshot["mode"] == "vp"
            row = json.loads(metadata.read_text(encoding="utf-8"))
            row["sources"][0]["name"] = "../escape.csv"
            metadata.write_text(json.dumps(row), encoding="utf-8")
            with unittest.TestCase().assertRaises(ValueError):
                prepare(root, png, metadata, "power")
        finally:
            compare.close()
            power.close()


if __name__ == "__main__":
    if "--isolated" in sys.argv:
        _exercise()
    else:
        unittest.main()
