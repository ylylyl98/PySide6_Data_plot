"""Slices and the full-spectrum map of completed PL scans that are saved unattended. Every name and value is made up."""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import json
from multiprocessing import get_context
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time
import unittest
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

import numpy as np
from PySide6.QtCore import QSettings, QUrl
from PySide6.QtWidgets import QApplication

from core import measurement_kind as kinds
from core import optical_auto as auto
from core.drr_run_records import IN_PROGRESS
from core.megasweep import auto_export

BG, TG = (-3., -1., .5, 2.), (-2., 0., 1.)
ENERGY = np.linspace(1.55, 1.75, 60)
NAME = "YZ900~tg-2to+1x3_bg-3to+2x4~{}~633nm_1uW~pa_PIXIS"


def write_scan(root, name=NAME.format("a"), *, points=None, status="completed", hours_ago=1., mode="PL", laser=633., ratio=None, record=True,
               waves=None, counted=None, empty=()):
    """One table with its experiment record, as the acquisition leaves them."""
    folder = root / "megasweep"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.csv"
    grid = [(b, t) for b in BG for t in TG][:points]
    with path.open("w", newline="", encoding="utf-8") as stream:
        rows = csv.writer(stream)
        rows.writerow(["Vbg_set", "Vtg_set", *(waves or [f"{w:.5f}" for w in 1240 / ENERGY])])
        for number, (b, t) in enumerate(grid):
            line = 500 + (80 + 10 * number) * np.exp(-((ENERGY - 1.65 - .003 * b) / .01) ** 2)
            rows.writerow([b, t, *(["nan"] * len(ENERGY) if number in empty else np.round(line, 2))])
    ended = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    paths = [path]
    if record:
        run = str(uuid5(NAMESPACE_URL, name))
        paths.append(folder / f"{run}.experiment.metadata.json")
        files = [] if status == "running" else [dict(path=path.name)]
        paths[-1].write_text(json.dumps(dict(
            run_id=run, experiment_id=run, experiment_type="gate_map_2d", status=status, files=files,
            started_utc=(ended - timedelta(hours=1)).isoformat(), completed_utc=None if status == "running" else ended.isoformat(),
            summary=dict(completed_points=len(grid) if counted is None else counted),
            settings=dict(requested=dict(sample=root.name, measurement_mode=mode, laser_nm=laser, ratio=ratio)))), encoding="utf-8")
    for item in paths:
        os.utime(item, (ended.timestamp(),) * 2)
    return path


def export_until_killed(root):
    """Export as PL Auto Save does, in a process that ends without any cleaning after some pictures."""
    from core.megasweep.workflow import load_dataset
    from ui_qt.quick.megasweep_auto import export_values
    item = auto_export.survey(Path(root), since=0.)[0].item
    data = load_dataset(item.path, "PL")

    def look():
        if len(list(Path(root).glob("Processed Data/.megasweep/*/fixed_*/*.png"))) > 2: os._exit(9)
        return False
    auto_export.export(item, data, export_values(data, item.path, {}), cancelled=look)


class Case(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "YZ900"
        self.root.mkdir()

    def results(self, path):
        return self.root / "Processed Data" / "Megasweep" / path.stem


class TriggerTests(Case):
    def survey(self, since=0., **options):
        found, _ = auto_export.survey(self.root, since=since, **options)
        return found.item and found.item.path, [why for _, why, _ in found.skipped]

    def one(self, **options):
        for path in (self.root / "megasweep").glob("*"): path.unlink()
        path = write_scan(self.root, **options)
        item, reasons = self.survey()
        self.assertIn(item, (None, path))
        self.assertLessEqual(len(reasons), 1)
        return item is not None or (reasons[0] if reasons else None)

    def test_only_complete_scans_that_are_surely_pl(self):
        plain = "YZ900~big~pa_PIXIS"
        self.assertIs(self.one(), True)
        self.assertIs(self.one(name=plain), True)                        # The record alone holds the laser wavelength,
        self.assertIs(self.one(name=plain, laser="633"), True)           # some records as text.
        self.assertIs(self.one(mode=None), True)
        self.assertIs(self.one(record=False), True)                      # A full grid that has rested is judged by its contents.
        self.assertEqual(self.one(status="running"), IN_PROGRESS)
        self.assertEqual(self.one(record=False, hours_ago=.05), IN_PROGRESS)
        self.assertIn("did not reach its end after 7 points. Its record says cancelled", self.one(status="cancelled", points=7))
        self.assertIn("says failed", self.one(status="failed"))
        self.assertIn("No laser wavelength", self.one(name=plain, laser=None))
        self.assertIn("The record says PL, but the filename says REF", self.one(name="YZ900~3.6KREF~pa_PIXIS"))
        self.assertIn("pixel numbers", self.one(waves=[str(i) for i in range(len(ENERGY))]))
        self.assertIn("wavelengths are not valid", self.one(waves=[f"{5000 + i}.5" for i in range(len(ENERGY))]))
        self.assertIsNone(self.one(mode="Ref"))                          # Reflection is never taken and needs no reason.
        self.assertIsNone(self.one(name="YZ900~3.6KREF~pa_PIXIS", mode=None))
        self.assertIsNone(self.one(name="YZ900~ref~pa_PIXIS"))           # This is the name of a reference.
        with patch("core.megasweep.acquisition.reflection_hint", return_value="May be reflection"):
            self.assertIn(kinds.LOOKS_REFLECTED, self.one(name=plain, laser=None))
            self.assertIsNone(self.one(name=plain, laser=None, mode=None))

    def test_oldest_first_and_nothing_from_before_the_switch(self):
        new, old = write_scan(self.root), write_scan(self.root, NAME.format("b"), hours_ago=5.)
        self.assertEqual(self.survey(), (old, []))
        self.assertEqual(self.survey(time() - 3 * 3600), (new, []))
        os.utime(old)   # A copy renews only the time of the file.
        self.assertEqual(self.survey(time() - 3 * 3600)[0], new)
        self.assertEqual(self.survey(time() - 60), (None, []))

    def test_the_same_name_measured_again_waits_for_its_own_end(self):
        path = write_scan(self.root)
        write_scan(self.root, NAME.format("b"), status="running", hours_ago=-.5)
        (self.root / "megasweep" / (NAME.format("b") + ".csv")).unlink()
        os.utime(path)
        self.assertEqual(self.survey(), (None, [IN_PROGRESS]))

    def test_gaps(self):
        data = lambda path: __import__("core.megasweep.workflow", fromlist=["x"]).load_dataset(path, "PL", retain_tables=False)
        auto_export.check_complete(data(write_scan(self.root)), 12)
        auto_export.check_complete(data(write_scan(self.root)), 99)      # The count can include other scans of the run.
        auto_export.check_complete(data(write_scan(self.root, points=10)), 10)   # Points beyond a limit were left out.
        for options, points, text in ((dict(points=10), None, "2 of 12 points are missing"), (dict(points=10), 12, "2 of 12 points are missing"),
                                      (dict(empty=(3,)), 12, "1 of 12 points have no spectrum")):
            with self.assertRaisesRegex(auto_export.Unfit, text):
                auto_export.check_complete(data(write_scan(self.root, **options)), points)

    def test_results_of_a_person_count(self):
        path = write_scan(self.root)
        folder = self.results(path)
        for axis in ("BG", "TG"):
            (folder / f"fixed_{axis}_PL").mkdir(parents=True)
            (folder / f"fixed_{axis}_PL" / "settings.json").write_text(json.dumps(dict(
                format="dptk-megasweep-slices", mode="PL", status="complete", fixed=dict(name=axis))), encoding="utf-8")
        item = auto_export.survey(self.root, since=0.)[0].item
        self.assertEqual(auto_export.missing(item), {auto_export.MAP})
        (folder / "pl_intensity_full_spectrum.png").write_bytes(b"")
        self.assertEqual(self.survey(), (None, []))
        os.utime(folder / "pl_intensity_full_spectrum.png", (1., 1.))    # Of an earlier measurement of this name.
        self.assertEqual(self.survey()[0], path)

    def test_a_folder_of_samples_is_left_alone(self):
        write_scan(self.root)
        found, _ = auto_export.survey(self.root.parent, since=0.)
        self.assertIsNone(found.item)
        self.assertIn("parent folder of several samples", found.skipped[0][1])


class SavingTests(Case):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def bridge(self, **values):
        from ui_qt.quick.application_bridge import QuickApplicationBridge
        settings = QSettings(str(self.root.parent / "settings.ini"), QSettings.IniFormat)
        for key, value in {"drr/auto_save": False, "pl/auto_save": True, "pl/auto_save_since": 0., "pl/auto_save_scans_since": 0.,
                           "shg/auto_save": False, **values}.items():
            settings.setValue(key, value)
        bridge = QuickApplicationBridge(settings=settings)
        bridge._optical_timer.stop()
        self.addCleanup(lambda: (bridge.close(), self.app.processEvents()))
        bridge._folder = str(self.root)
        return bridge

    def wait(self, check, timeout=120):
        end = monotonic() + timeout
        while monotonic() < end:
            self.app.processEvents()
            if check(): return
            sleep(.01)
        self.fail("It did not finish")

    def settle(self, bridge):
        for key, state in list(bridge._optical_states.items()):
            if isinstance(key, tuple): bridge._optical_states.pop(key)   # Do not wait for the next look.
        bridge._optical_tick()
        self.wait(lambda: bridge._optical_job is None)

    def files(self, folder):
        return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    def export_by_hand(self, path):
        from ui_qt.quick.megasweep_bridge import MegasweepBridge
        page = MegasweepBridge(settings=QSettings(str(self.root.parent / "page.ini"), QSettings.IniFormat), session_directory=self.root.parent / "sessions")
        self.addCleanup(page.close)
        page.setExperimentFolder(str(self.root))
        page.setParameter("mode", "PL")
        page.selectFiles([QUrl.fromLocalFile(str(path))])
        self.wait(lambda: page.snapshot["canExportSlices"])
        page.invoke("export-batch")
        self.wait(lambda: not page.snapshot["busy"])
        self.assertFalse(page.snapshot["error"])
        return page

    def test_the_files_equal_a_manual_export(self):
        path = write_scan(self.root, ratio=.8)
        raw = path.read_bytes()
        bridge = self.bridge()
        self.settle(bridge)
        folder = self.results(path)
        automatic = self.files(folder)
        self.assertEqual(bridge.plAutoSave["text"], f"Saved all slices and the full-spectrum map: {path.name}")
        self.assertEqual({name.split("/")[0] for name in automatic},
                         {"fixed_BG_PL", "fixed_TG_PL", *(p.name for p in folder.glob("pl_background_*.csv")), *(f"pl_intensity_full_spectrum.{x}" for x in ("png", "csv", "json"))})
        self.assertEqual(path.read_bytes(), raw)
        self.assertFalse((self.root / "Processed Data" / ".megasweep").exists())
        times = {p: p.stat().st_mtime_ns for p in folder.rglob("*")}
        # The button finds the same series and adds nothing. The unattended save does not repeat it either.
        page = self.export_by_hand(path)
        self.settle(bridge)
        self.assertEqual({p: p.stat().st_mtime_ns for p in folder.rglob("*")}, times)
        shutil.rmtree(folder)
        self.settle(bridge)
        self.assertFalse(folder.exists(), "Deleted results stay deleted")
        page.invoke("export-batch")
        self.wait(lambda: not page.snapshot["busy"])
        manual = self.files(folder)
        self.assertEqual(set(manual), {name for name in automatic if not name.startswith("pl_intensity")})
        for name, content in manual.items():
            if name.endswith("settings.json"):
                a, b = json.loads(automatic[name]), json.loads(content)
                for payload in (a, b): payload.pop("created_utc")
                self.assertEqual(a, b)
            else:
                self.assertEqual(automatic[name], content, name)

    def test_the_map_states_its_background_and_the_report_has_one_entry_each(self):
        from core.report.catalog import collect
        path = write_scan(self.root)
        self.settle(self.bridge())
        record = json.loads((self.results(path) / "pl_intensity_full_spectrum.json").read_text(encoding="utf-8"))
        found = record["diagnostics"]
        self.assertTrue(499 < found["background"]["floor_counts"] < 520 and found["full_spectrum"])
        self.assertEqual((found["background"]["method"], found["background"]["confidence"]), ("dark_spectrum", "low"))   # Of 12 spectra only.
        background, = self.results(path).glob("pl_background_*.csv")
        self.assertEqual(found["background"]["file"], background.name)
        self.assertIn("full spectrum", record["title"])
        self.assertFalse(record["parameters"]["transformed"])
        entries = collect(self.root)
        self.assertEqual(sorted(e["product"] for e in entries), ["Map", "Slices", "Slices"])
        fields, = (e["_gate_map"] for e in entries if e["product"] == "Map")
        self.assertEqual((fields["map_quantity"], fields["map_coordinates"], fields["full_spectrum"], fields["background_method"]),
                         ("intensity", "BG-TG", True, "dark_spectrum"))
        self.assertEqual({e["_gate_map"]["background_floor"] for e in entries}, {found["background"]["floor_counts"]})
        self.assertEqual(len({e["_gate_map"]["acquisition_id"] for e in entries}), 1)
        self.assertEqual({e["_gate_map"]["cmap"] for e in entries}, {"turbo"})

    def test_a_stop_leaves_nothing_and_the_next_start_makes_everything(self):
        path = write_scan(self.root)
        bridge = self.bridge()
        hidden = self.root / "Processed Data" / ".megasweep"
        bridge._optical_tick()
        self.wait(lambda: len(list(hidden.glob("*/fixed_*/*.png"))) > 1)
        bridge.close()
        self.wait(lambda: not auto.read(self.root) and auto.Lease().hold(self.root, create=True))
        self.assertFalse(self.results(path).exists() or hidden.exists())
        self.settle(self.bridge())
        self.assertEqual(len(list(self.results(path).glob("fixed_*/*.png"))), len(BG) + len(TG))
        self.assertFalse(hidden.exists())

    def test_a_killed_export_is_made_again_from_the_start(self):
        path = write_scan(self.root)
        hidden = self.root / "Processed Data" / ".megasweep"
        for by_hand in (False, True):
            with self.subTest(by_hand=by_hand):
                shutil.rmtree(self.root / "Processed Data", ignore_errors=True)
                process = get_context("spawn").Process(target=export_until_killed, args=(str(self.root),))
                process.start()
                process.join(120)
                self.assertEqual(process.exitcode, 9)
                left = list(hidden.glob("*/fixed_*/*.png"))
                self.assertGreater(len(left), 2)
                self.assertFalse(self.results(path).exists())
                left[0].write_bytes(b"half a picture")
                if by_hand:   # Nothing is missing any more, but the files left behind go.
                    self.export_by_hand(path)
                    (self.results(path) / "pl_intensity_full_spectrum.png").write_bytes(b"")
                self.settle(self.bridge())
                self.assertFalse(hidden.exists())
                pictures = list(self.results(path).glob("fixed_*/*.png"))
                self.assertEqual(len(pictures), len(BG) + len(TG))
                self.assertTrue(all(p.read_bytes().startswith(b"\x89PNG") for p in pictures))
                self.assertEqual(len(list(self.results(path).glob("fixed_*/*.mp4"))), 2)

    def test_reasons_are_shown_and_reflection_is_left_alone(self):
        gap = write_scan(self.root, points=10, record=False)
        write_scan(self.root, "YZ900~big~pa_PIXIS", mode="Ref", laser=None)
        bridge = self.bridge()
        self.settle(bridge)
        self.settle(bridge)
        self.assertEqual([(Path(r["file"]).name, r["reason"]) for r in bridge.plAutoSaveDetails()], [(gap.name, "2 of 12 points are missing.")])
        self.assertFalse((self.root / "Processed Data" / "Megasweep").exists())

    def test_a_failure_is_tried_again_and_an_update_saves_no_old_scan(self):
        path = write_scan(self.root)
        with patch("ui_qt.quick.megasweep_auto.run", side_effect=RuntimeError("disk full")):
            bridge = self.bridge()
            self.settle(bridge)
        self.assertIn("disk full", bridge.plAutoSave["first"])
        bridge.settings.remove("pl/auto_save_scans_since")   # An earlier version had only the switch.
        bridge._optical_init()
        bridge._optical_timer.stop()
        self.settle(bridge)
        self.assertEqual(bridge.plAutoSaveDetails(), [])
        self.assertFalse(self.results(path).exists())


if __name__ == "__main__":
    unittest.main()
