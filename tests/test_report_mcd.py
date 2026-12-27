"""Exercise both real native MCD export formats in an isolated Qt process."""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest


class ReportMcdTest(unittest.TestCase):
    def test_native_mcd_report_roundtrip(self):
        with TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_report_mcd", directory],
                cwd=Path(__file__).resolve().parents[1], env=dict(os.environ, QT_QPA_PLATFORM="offscreen",
                    MPLBACKEND="agg", MPLCONFIGDIR=directory), capture_output=True, text=True, timeout=150)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def exercise(root):
    import numpy as np
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QGuiApplication
    from ui_qt.quick.mcd_bridge import McdBridge
    from ui_qt.quick.mcd_peak_bridge import McdPeakBridge
    from ui_qt.quick.report_mcd import prepare

    app = QGuiApplication([])
    source = root / "mcd" / "sample.csv"
    source.parent.mkdir()
    energy = np.linspace(1.6, 1.8, 151)
    with source.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["B_T", "angle_deg", *list(1239.841984 / energy)])
        for field in np.r_[np.linspace(-1, 1, 9), np.linspace(.75, -1, 8)]:
            for angle, sign in ((90, -1), (0, 1)):
                values = 10000 + 1800*np.exp(-((energy-1.68-sign*.001*field)/.008)**2)
                writer.writerow([field, angle, *(values + 350*np.exp(-((energy-1.75)/.012)**2))])

    def wait(child):
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            app.processEvents()
            if child._error:
                raise AssertionError(child._error)
            if (not child._busy and not child._analysis_busy and not child._catalog_busy
                    and not child._load_timer.isActive() and not child._window_timer.isActive()
                    and (isinstance(child, McdPeakBridge) or child._window is not None)):
                return
            time.sleep(.005)
        raise AssertionError(child._status)

    settings = QSettings(str(root / "local.ini"), QSettings.IniFormat)
    case = unittest.TestCase()
    for workflow, cls in (("mcd", McdBridge), ("mcd_peak_shift", McdPeakBridge)):
        child = cls(settings=settings)
        child._queue_plot = lambda: None
        try:
            peak = workflow == "mcd_peak_shift"
            child.setExperimentFolder(str(root))
            child.openFiles("sources", [str(source)])
            wait(child)
            if peak:
                child.setParameter("resultMode", "Single peak shift")
                child.setParameter("peakDisplay", "Absolute E")
                selected = child._peak_selected
                child._export_peak()
            else:
                child.setParameter("center", 1.68)
                child.setParameter("width", 14.)
                child.setParameter("cmap", "plasma")
                wait(child)
                child._export(retained=False)
            wait(child)
            paths = list(map(Path, child._result_paths))
            if peak:
                target, metadata = paths[:2]
                case.assertEqual(paths[2], target.with_suffix(".png"))
                case.assertTrue(paths[2].is_file())
            else:
                target = next(p for p in paths if p.name.startswith("MCD_vs_B"))
                metadata = next(p for p in paths if p.name.startswith("result_MCD_settings_"))
            original = metadata.read_bytes()
            load = prepare(root, target, metadata, workflow)
            child._values.update(center=1.77, width=3., cmap="RdBu", correction_mode="global")
            load(child)
            wait(child)
            case.assertTrue(child.snapshot["canExport"])
            case.assertEqual(child._source, str(source))
            case.assertEqual(child._values["correction_mode"], "pair_spectral")
            case.assertEqual(metadata.read_bytes(), original)
            if peak:
                case.assertEqual(child._peak_selected, selected)
                case.assertEqual(child._values["peakPanel"], "result")
                case.assertEqual(child._values["peakDisplay"], "Absolute E")
                old = json.loads(original)
                old["processing"].pop("input_signatures")
                old.pop("png")
                old.pop("csv_sha256")
                metadata.write_text(json.dumps(old), encoding="utf-8")
                prepare(root, target, metadata, workflow)(child)
                wait(child)
                case.assertEqual(child._values["peakPanel"], "result")
                old["analysis_identity"]["feature"]["locations"][0]["energy_ev"] += .05
                metadata.write_text(json.dumps(old), encoding="utf-8")
                with case.assertRaisesRegex(ValueError, "locations"):
                    prepare(root, target, metadata, workflow)
                metadata.write_bytes(original)
                child.setParameter("peakDisplay", "Delta E")
                child._export_peak()
            else:
                case.assertEqual(child._values["panel"], "trace")
                case.assertEqual(child._values["cmap"], "plasma")
                case.assertEqual((child._values["center"], child._values["width"]), (1.68, 14.))
                child.setParameter("center", 1.69)
                wait(child)
                child._export(retained=False)
            wait(child)
            case.assertNotIn(str(target), child._result_paths)
            case.assertEqual(metadata.read_bytes(), original)
            payload = json.loads(original)
            payload["source_descriptor"]["path"] = "../sample.csv"
            metadata.write_text(json.dumps(payload), encoding="utf-8")
            with case.assertRaises(ValueError):
                prepare(root, target, metadata, workflow)
            payload = json.loads(original)
            processing = payload["processing"] if peak else payload["settings"]["processing"]
            processing["dark_neg_file"] = "../other.csv"
            metadata.write_text(json.dumps(payload), encoding="utf-8")
            with case.assertRaises(ValueError):
                prepare(root, target, metadata, workflow)
            metadata.write_bytes(original)
            data = source.read_bytes()
            source.write_bytes(data + b"\n")
            with case.assertRaisesRegex(ValueError, "changed"):
                prepare(root, target, metadata, workflow)
            source.write_bytes(data)
        finally:
            child.close()


if __name__ == "__main__":
    exercise(Path(sys.argv[1]).resolve())
