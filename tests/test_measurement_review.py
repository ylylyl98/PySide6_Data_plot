"""The read-only check of what each CSV is and which image it would get."""
import contextlib
import io
import os
from pathlib import Path
import tempfile
import time
import unittest

import numpy as np

from core import measurement_kind as kinds
from core.measurement_review import main, open_folder, report, review_file
from tests.measurement_record_helpers import IDLE, USED, gate_run, motion_run


class ReviewTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "YZ900"
        self.root.mkdir()

    def review(self, path):
        finding = review_file(open_folder(self.root), path)
        return finding, "\n".join(f"{a}: {b}" for a, b in finding.lines)


class MotionTest(ReviewTest):
    def test_full_turn_behind_and_before_the_sample(self):
        for place, pattern, factor in (("hwpOUT", 4, 1), ("hwpIN", 8, 2), ("", 8, 2)):
            with self.subTest(place=place):
                path = motion_run(self.root, f"YZ900_ref_7mW900nm_{place}_450nmc_0.2sx1_motion_sweep_stage", pattern=pattern)
                found, text = self.review(path)
                self.assertEqual((found.kind, found.save), (kinds.SHG, True), text)
                self.assertIn(f"{pattern} lobes in one turn, ×{factor}", text)
                self.assertRegex(text, r"Angle: xc \d+\.\d+ ± ")
                self.assertIn("Peak found at 450.", text)

    def test_filename_against_the_data_gives_no_angle(self):
        found, text = self.review(motion_run(self.root, "YZ900_900nm_hwpIN_450nmc_motion_sweep_stage", pattern=4))
        self.assertTrue(found.save)
        self.assertIn("Angle: none.", text)
        self.assertIn("The filename says the half-wave plate is before the sample", text)

    def test_no_signal_keeps_the_default_window_and_gives_no_angle(self):
        found, text = self.review(motion_run(self.root, "YZ900_900nm_450nmc_motion_sweep_stage", amplitude=0.))
        self.assertTrue(found.save)
        self.assertIn("No reliable peak, the default window is used", text)
        self.assertIn("Angle: none.", text)

    def test_missing_last_point_of_a_full_turn(self):
        found, text = self.review(motion_run(self.root, "YZ900_900nm_450nmc_motion_sweep_stage", planned=73, status="failed",
                                             acquired="partial"))
        self.assertTrue(found.save, text)
        self.assertIn("1 point missing", text)

    def test_unfinished_sweeps(self):
        few = np.arange(0., 60., 5.)
        for name, options, expected in (
                ("stopped", dict(angles=few, planned=72, status="stopped", acquired="partial"), "Too short for an angular fit: ended after 55°"),
                ("running", dict(status="running", acquired="running", hours_ago=.01), "Still being measured"),
                ("cut", dict(cut=20), "not written to the end"),
                ("never", dict(status="failed", acquired="not_started"), "not started")):
            with self.subTest(name):
                found, text = self.review(motion_run(self.root, f"YZ900_900nm_450nmc_{name}", **options))
                self.assertFalse(found.save)
                self.assertIn(expected, text)

    def test_an_ended_sweep_counts_by_the_turn_it_covers(self):
        turn = np.arange(0., 360., 2.)
        for name, options, expected in (
                ("cancelled", dict(angles=turn[:160], planned=180, status="cancelled", acquired="partial"),
                 "The image would say: 318° of a full turn, 20 points missing"),
                ("gap", dict(angles=np.delete(turn, 90), planned=180, status="failed", acquired="partial"), "say: 1 point missing"),
                ("no plan", dict(angles=np.delete(turn, 90), record=False, manifest=False), "say: 1 point missing"),
                ("quiet", dict(angles=turn[:160], record=False, manifest=False), "say: 318° of a full turn"),
                ("no final record", dict(status="running", acquired="running"), "unchanged for ten minutes")):
            with self.subTest(name):
                found, text = self.review(motion_run(self.root, f"YZ900_900nm_450nmc_{name}", **options))
                self.assertTrue(found.save, text)
                self.assertIn(expected, text)
                self.assertRegex(text, r"Angle: xc \d")

    def test_a_file_written_after_the_end_of_its_record_is_not_ended(self):
        path = motion_run(self.root, "YZ900_900nm_450nmc_again")
        os.utime(path)
        found, text = self.review(path)
        self.assertFalse(found.save)
        self.assertIn("Still being measured", text)

    def test_a_short_turn_names_its_angle(self):
        found, text = self.review(motion_run(self.root, "YZ900_900nm_450nmc_short", angles=np.arange(0., 17.)))
        self.assertEqual((found.kind, found.save), (kinds.UNKNOWN, False))
        self.assertIn("rot2 turned only 16° in 17 points, not a full turn", text)

    def test_complete_half_turn_counts(self):
        found, text = self.review(motion_run(self.root, "YZ900_900nm_450nmc_half", angles=np.arange(0., 181., 5.)))
        self.assertTrue(found.save, text)

    def test_stage_sweeps_and_other_light_are_no_shg(self):
        stage = dict(rot1=IDLE, rot2=IDLE, stage=USED)
        found, _ = self.review(motion_run(self.root, "YZ900_900nm_450nmc_stage", axes=stage))
        self.assertEqual((found.kind, found.save), (kinds.POWER, False))
        found, text = self.review(motion_run(self.root, "YZ900_1100nm_450nmc_x", meter=730.))
        self.assertEqual((found.kind, found.save), (kinds.UNKNOWN, False))
        self.assertIn("no excitation wavelength is twice the center", text)

    def test_older_file_without_a_record(self):
        path = motion_run(self.root, "$SHG_YZ900_ref$~$77K$~$901nm3mW$", record=False, manifest=False)
        text = path.read_text(encoding="utf-8").replace("rot2_requested,rot2_actual", "Vbg,SHG_angle", 1)
        rows = text.splitlines()
        path = self.root / path.name
        path.write_text("\n".join([rows[0], *("0," + row.split(",", 1)[1] for row in rows[1:])]) + "\n", encoding="utf-8")
        os.utime(path, (time.time() - 3600,) * 2)
        found, text = self.review(path)
        self.assertEqual((found.kind, found.save), (kinds.SHG, True), text)
        self.assertIn("4 lobes in one turn", text)

    def test_wavelength_in_the_name_and_on_the_power_meter(self):
        for name, light in (("a_900_7mWnm_450nmc", (900.,)), ("a_9mW900nm_hwpIN_532nm", (900., 532.)), ("a_450nmc", ())):
            self.assertEqual(kinds.light_in_name(name + ".csv"), light)
        found, text = self.review(motion_run(self.root, "YZ900_900_7mWnm_450nmc_x", meter=730.))
        self.assertTrue(found.save, text)
        self.assertIn("The power meter was set to 730 nm, not to 900 nm", text)


class GateTest(ReviewTest):
    def test_pl_with_and_without_events(self):
        for events in (True, False):
            path, = gate_run(self.root, [f"YZ900_p1_3.6KPL_5uW_660nm_730nmc_TGonly_{events}"], laser=660., events=events)
            found, text = self.review(path)
            self.assertTrue(found.save, text)
            self.assertIn("event log" if events else "older format without events", text)

    def test_cancelled_experiment_keeps_its_finished_scan(self):
        done, open_ = gate_run(self.root, ["YZ900_p1_3.6KPL_730nmc_TGonly", "YZ900_p1_3.6KPL_730nmc_BGonly"], laser=660.,
                               status="cancelled", stopped=("YZ900_p1_3.6KPL_730nmc_BGonly", 9))
        self.assertTrue(self.review(done)[0].save)
        found, text = self.review(open_)
        self.assertFalse(found.save)
        self.assertIn("was stopped after 9 of 21 points", text)

    def test_reflection_recorded_as_pl(self):
        name = "YZ900_p1_3.6KPL_730nmc_0.2sx10_{}_PIXIS"
        scan, open_, _ = gate_run(self.root, [name.format(x) for x in ("TGonly", "BGonly", "BNbackground")],
                                  status="cancelled", stopped=(name.format("BGonly"), 9))
        for path, measured in ((scan, "Measured: yes"), (open_, "was stopped after 9 of 21 points")):
            found, text = self.review(path)
            self.assertFalse(found.save)
            self.assertIn(kinds.LOOKS_REFLECTED, text)
            self.assertIn(measured, text)
        # Another wavelength range is no background of this scan, and a missing laser alone says nothing.
        other, = gate_run(self.root, ["YZ900_p3_3.6KPL_5uW_1100nmc_2sx1_TGonly_WinSpec"], hours_ago=3.)
        found, text = self.review(other)
        self.assertTrue(found.save, text)
        self.assertIn("The laser wavelength is not recorded.", text)

    def test_type_and_filename_must_agree(self):
        reflection, = gate_run(self.root, ["YZ900_p1_3.6KREF_730nmc_TGonly"], mode="Ref")
        self.assertEqual(self.review(reflection)[0].kind, kinds.REF)
        both, = gate_run(self.root, ["YZ900_p2_3.6KREF_730nmc_TGonly"], mode="PL", hours_ago=3.)
        found, text = self.review(both)
        self.assertEqual((found.kind, found.save), (kinds.UNKNOWN, False))
        self.assertIn("The record says PL, but the filename says REF", text)


class CommandTest(ReviewTest):
    def test_prints_everything_and_changes_nothing(self):
        path = motion_run(self.root, "YZ900_900nm_450nmc_x")
        gate_run(self.root, ["YZ900_p1_3.6KPL_730nmc_TGonly"], laser=660.)
        gone = motion_run(self.root, "YZ900_900nm_450nmc_gone")
        gone.unlink()
        (self.root.parent / "Notes").mkdir()
        before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in self.root.parent.rglob("*")}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            main(["--below", str(self.root.parent)])
        text = output.getvalue()
        self.assertEqual(before, {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in self.root.parent.rglob("*")})
        self.assertIn(path.name, text)
        self.assertIn("1 of 1 listed CSV files are not here: YZ900_900nm_450nmc_gone.csv", text)
        self.assertRegex(text, r"1 SHG, an image would be saved")
        self.assertRegex(text, r"1 PL, an image would be saved")
        self.assertNotIn("Notes", text)

    def test_since_and_the_motion_folder_itself(self):
        motion_run(self.root, "YZ900_900nm_450nmc_x", hours_ago=48.)
        *lines, counts = report(self.root / "motion_sweep")
        self.assertEqual(sum(counts.values()), 1)
        self.assertEqual(lines[0], f"Folder: {self.root}")
        self.assertFalse(list(report(self.root, time.time() - 3600))[-1])


if __name__ == "__main__":
    unittest.main()
