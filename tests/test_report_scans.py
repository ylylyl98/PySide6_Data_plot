"""Round-trip report-linked scientific exports in the native Quick workspaces."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from ui_qt.quick.report_scans import prepare


class ReportScanTests(unittest.TestCase):
    def test_megasweep_rejects_sources_and_backgrounds_outside_experiment(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            root = parent / "Experiment"
            root.mkdir()
            source = root / "source.csv"
            outside = parent / "external.csv"
            png, metadata = root / "scan.png", root / "scan.json"
            for path in (source, outside, png):
                path.touch()
            payload = dict(mode="Reflection", kind="map", source_path=str(source),
                           parameters={"background_groups": {"n": [str(outside)]}})
            metadata.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "inside the experiment"):
                prepare(root, png, metadata, "megasweep")
            payload.update(source_path="../external.csv", parameters={})
            metadata.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "match this experiment"):
                prepare(root, png, metadata, "megasweep")

    def test_shg_rejects_missing_or_stale_sources_and_other_sidecars(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            png = root / "shg_polar.png"
            png.touch()
            source = root / "source.csv"
            source.touch()
            metadata = root / "analysis_settings.json"
            payload = dict(workflow="SHG", outputs=[png.name], inputs=[dict(role="measurement",
                source_relative_path=source.name, sha256="not the original contents")])
            metadata.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "changed since export"):
                prepare(root, png, metadata, "shg")
            with self.assertRaisesRegex(ValueError, "same local export folder"):
                prepare(root, png, source, "shg")
            source.unlink()
            with self.assertRaisesRegex(ValueError, "inside the experiment"):
                prepare(root, png, metadata, "shg")

    def test_reopened_real_exports_can_be_edited_and_saved(self):
        with TemporaryDirectory() as temporary:
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                       MPLBACKEND="agg", MPLCONFIGDIR=temporary, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, "-c", _RUNNER], env=env,
                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=75)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


_RUNNER = r'''
from pathlib import Path
from tempfile import TemporaryDirectory
import time

import numpy as np
from PySide6.QtCore import QSettings
from PySide6.QtGui import QGuiApplication

from ui_qt.quick.megasweep_bridge import MegasweepBridge
from ui_qt.quick.report_scans import prepare
from ui_qt.quick.shg_bridge import ShgBridge

app = QGuiApplication([])

def wait(bridge, predicate):
    expires = time.monotonic() + 15
    while time.monotonic() < expires:
        app.processEvents()
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError(bridge.snapshot)

with TemporaryDirectory() as temporary:
    root = Path(temporary).resolve()
    settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
    source = root / "grid.csv"
    source.write_text("x_set,y_set,700,710\n0,0,10,9\n0,1,11,10\n1,0,12,11\n1,1,13,12\n", encoding='utf-8')
    mega = MegasweepBridge(settings=settings, session_directory=root / "sessions")
    shg = ShgBridge(settings=settings)
    try:
        mega.setExperimentFolder(str(root))
        mega.selectFiles([str(source)])
        mega.setParameter("auto_baseline", False)
        mega.setParameter("baseline", 3.)
        mega.setParameter("energy_min", 1.7)
        mega.setParameter("energy_max", 1.8)
        wait(mega, lambda: mega.snapshot["canExport"])
        mega.invoke("export")
        wait(mega, lambda: bool(mega.snapshot["resultPaths"]))
        png = next(Path(name) for name in mega.snapshot["resultPaths"] if name.endswith(".png"))
        initial = png.read_bytes()
        saved = png.with_suffix(".json").read_bytes()
        mega.setParameter("baseline", 0.)
        wait(mega, lambda: mega.snapshot["canExport"])
        prepare(root, png, png.with_suffix(".json"), "megasweep")(mega)
        wait(mega, lambda: mega.snapshot["canExport"])
        assert not mega.snapshot["savedFigureActive"]
        assert mega.snapshot["values"]["baseline"] == 3.
        assert mega.snapshot["sourceFile"] == str(source)
        receipts = []
        mega.exportCompleted.connect(lambda *result: receipts.append(result))
        mega.setParameter("baseline", 1.)
        wait(mega, lambda: mega.snapshot["canExport"])
        mega.invoke("export")
        wait(mega, lambda: len(receipts) == 1)
        assert png.read_bytes() == initial and png.with_suffix(".json").read_bytes() == saved
        assert receipts[0][0] == str(root)
        assert str(png) not in receipts[0][1]

        measurement = root / "motion_sweep" / "measurement.csv"
        measurement.parent.mkdir()
        wave = np.linspace(507., 523., 81)
        angles = np.linspace(0., 180., 13)
        area = 120. + 900. * np.cos(3. * np.deg2rad(angles - 17.5)) ** 2
        spectra = 800. + area[:, None] * np.exp(-.5 * ((wave - 515.) / .35) ** 2)[None, :]
        table = np.column_stack((angles, angles, np.zeros_like(angles), np.ones_like(angles),
                                 np.ones_like(angles), spectra))
        header = "target_value,measured_value,position_error,move_ok,acquisition_ok," + ",".join(map(str, wave))
        np.savetxt(measurement, table, delimiter=",", header=header, comments="")
        shg.setExperimentFolder(str(root))
        shg.openFiles("single", [str(measurement)])
        shg.setParameter("angleOffset", 12.5)
        shg.setParameter("fitEnabled", False)
        wait(shg, lambda: shg.snapshot["canExport"])
        shg.invoke("export")
        wait(shg, lambda: bool(shg.snapshot["resultPaths"]))
        polar = next(Path(name) for name in shg.snapshot["resultPaths"] if name.endswith("shg_polar.png"))
        metadata = polar.with_name("analysis_settings.json")
        saved = metadata.read_bytes()
        shg.setParameter("angleOffset", 3.)
        wait(shg, lambda: shg.snapshot["canExport"])
        prepare(root, polar, metadata, "shg")(shg)
        wait(shg, lambda: shg.snapshot["canExport"])
        assert shg.snapshot["angleView"] == "polar"
        assert shg._products.request.settings.angle_offset_deg == 12.5
        assert not shg._products.request.fit_settings.enabled
        shg.setParameter("angleOffset", 16.)
        wait(shg, lambda: shg.snapshot["canExport"])
        shg.invoke("export")
        wait(shg, lambda: bool(shg.snapshot["resultPaths"]))
        assert metadata.read_bytes() == saved
        assert all(Path(name).parent != polar.parent for name in shg.snapshot["resultPaths"])
    finally:
        shg.close()
        mega.close()
'''
