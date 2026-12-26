"""D2E-based reference choice and unattended saving, on synthetic sources only."""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import numpy as np

from PySide6.QtCore import QSettings

from core import drr_auto_ledger as ledger
from core.drr_quick_review import Recommendation, recommend_backgrounds
from core.drr_reference_score import D2eChoice, order_by_residual, quality, rank_references, residuals
from core.load_cancellation import LoadCancellation, LoadCancelled, load_scope
from tests import test_quick_drr_workflow as workflow


def item(kind, number=1):
    return Recommendation(f"{kind}_{number}.csv", kind, "", ())


class ReferenceChoiceTests(unittest.TestCase):
    def order(self, levels, preferred=""):
        items = [item(k, n) for k, n in levels]
        return order_by_residual(items, {x.source: v for x, v in zip(items, levels.values())}, preferred)

    def test_clear_interference_loses_even_when_nearer_or_preferred(self):
        ranked = self.order({("bn", 1): 200., ("n", 1): 100.}, "bn")
        self.assertEqual([x.kind for x in ranked], ["n", "bn"])
        self.assertEqual(quality(ranked[1]), "high_residual")
        self.assertFalse(ranked[0].uncertain)

    def test_close_types_use_last_choice_then_acquisition_order(self):
        levels = {("p", 1): 100., ("n", 1): 110., ("bn", 1): 180.}
        self.assertEqual(self.order(levels, "n")[0].kind, "n")
        self.assertFalse(self.order(levels, "n")[0].uncertain)
        for preferred in ("", "bn"):
            first = self.order(levels, preferred)[0]
            self.assertEqual((first.kind, first.uncertain), ("p", True))

    def test_nearer_file_of_one_type_wins_unless_far_worse(self):
        self.assertEqual(self.order({("n", 1): 160., ("n", 2): 100.})[0].source, "n_1.csv")
        self.assertEqual(self.order({("n", 1): 210., ("n", 2): 100.})[0].source, "n_2.csv")

    def test_type_is_judged_by_its_quietest_file(self):
        ranked = self.order({("n", 1): 140., ("n", 2): 115., ("p", 1): 100.}, "n")
        self.assertEqual(ranked[0].source, "n_1.csv")

    def test_unscored_references_leave_the_existing_order(self):
        items = (item("bn"), item("n"))
        self.assertEqual(order_by_residual(items, {"bn_1.csv": 3., "n_1.csv": None}), items)

    def test_strong_peaks_and_unshared_edges_do_not_count(self):
        quiet = np.full(100, 2.)
        peaks = quiet.copy()
        peaks[40:60] = 1e4
        edge = quiet.copy()
        edge[:5] = np.nan
        self.assertEqual(residuals([quiet, peaks, edge]), [2., 2., 2.])
        self.assertEqual(residuals([quiet, np.full(100, np.nan)]), [None, None])


class LitRangeTests(unittest.TestCase):
    energy = np.linspace(1.5, 2., 1000)

    def spectrum(self, left=False, right=False):
        level = 20000 + 4000 * np.sin(self.energy * 9)
        if left:
            level *= np.clip(.3 + .7 * np.arange(1000) / 40, 0, 1)
        if right:
            level *= np.clip((950 - np.arange(1000)) / 60, 0, 1)
        return 600 + level + np.random.default_rng(1).normal(0, 20, 1000)

    def test_each_side_is_cut_only_where_the_spectrum_falls_steeply(self):
        from core.drr_lit_range import lit_range
        first, last = self.energy[[0, -1]]
        self.assertIsNone(lit_range(self.energy, self.spectrum()))
        low, high = lit_range(self.energy, self.spectrum(left=True))
        self.assertAlmostEqual(low, self.energy[40], delta=.005)
        self.assertEqual(high, last)
        low, high = lit_range(self.energy, self.spectrum(right=True))
        self.assertEqual(low, first)
        self.assertAlmostEqual(high, self.energy[890], delta=.005)
        # The original wavelength order gives the same energies.
        self.assertEqual(lit_range(self.energy[::-1], self.spectrum(right=True)[::-1]), (low, high))

    def test_gradual_spectra_and_sharp_resonances_are_kept(self):
        from core.drr_lit_range import lit_range
        slope = np.linspace(3000, 30000, 1000)
        self.assertIsNone(lit_range(self.energy, slope))
        resonance = self.spectrum()
        resonance[150:158] *= np.r_[1.5, 2, 2.5, 2.8, .4, .3, .5, .8]
        self.assertIsNone(lit_range(self.energy, resonance))


class BatchTests(unittest.TestCase):
    def test_only_equal_unshifted_maps_agree(self):
        from core.drr_batches import agrees, compare_maps
        gate, energy = np.meshgrid(np.linspace(-3, 3, 61), np.linspace(0, 1, 120), indexing="ij")

        def peak(offset=0.):
            return np.exp(-((energy - .5 - .08 * (gate - offset)) / .02) ** 2)
        noise = np.random.default_rng(2).normal(0, .02, gate.shape)
        self.assertTrue(agrees(compare_maps(peak(), peak() + noise)))
        self.assertEqual(compare_maps(peak(), peak(.2))[1], -2)
        self.assertFalse(agrees(compare_maps(peak(), peak(.2))))
        self.assertFalse(agrees(compare_maps(peak(), peak()[:-1])))
        self.assertFalse(agrees(compare_maps(peak(), noise)))


class LedgerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.exports = self.root / "Processed Data/DRR"
        self.exports.mkdir(parents=True)

    def test_only_alternates_are_hidden_and_never_without_a_default(self):
        entry = dict(files=["a.csv"], default="n", superseded=["old"],
                     results=dict(n=dict(metadata=["n"]), bn=dict(metadata=["bn"])))
        ledger.update(self.root, ledger.group_id(["a.csv"]), lambda _: entry)
        self.assertFalse(ledger.alternates(self.root))
        (self.exports / "n").touch()
        (self.exports / "bn").touch()
        self.assertEqual(ledger.alternates(self.root), {"bn", "old"})
        ledger.set_default(self.root, ["a.csv"], "bn")
        self.assertEqual(ledger.alternates(self.root), {"n", "old"})
        self.assertTrue(ledger.read(self.root)[ledger.group_id(["a.csv"])]["manual"])

    def test_damaged_record_is_reported_and_retained(self):
        path = self.exports / ledger.NAME
        path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            ledger.update(self.root, "x", lambda _: dict(files=[], results={}))
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")
        self.assertFalse(ledger.alternates(self.root))
        from core.report.catalog import collect
        with self.assertRaises(ValueError):
            collect(self.root)


class AutoSaveTests(unittest.TestCase):
    # Borrow the helpers without collecting that class's tests again.
    setUpClass = classmethod(workflow.QuickDrrWorkflowTests.setUpClass.__func__)
    bridge = workflow.QuickDrrWorkflowTests.bridge
    review_wait = workflow.QuickDrrWorkflowTests.review_wait
    wait_plot = workflow.QuickDrrWorkflowTests.wait_plot
    csv = workflow.QuickDrrWorkflowTests.csv
    base_csv = workflow.QuickDrrWorkflowTests.review_csv

    def setUp(self):
        trash = patch("PySide6.QtCore.QFile.moveToTrash", side_effect=AssertionError("Nothing may be recycled."))
        trash.start()
        self.addCleanup(trash.stop)
        fonts = os.environ.get("MPLCONFIGDIR")
        workflow.QuickDrrWorkflowTests.setUp(self)
        # Rebuilding the font cache for every test takes longer than the test.
        os.environ["MPLCONFIGDIR"] = fonts or str(Path(gettempdir()) / "dptk-test-matplotlib")

    def wait(self, predicate, *, timeout=30):
        # sleep releases the GIL, which QTest.qWait keeps from the save thread.
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            sleep(.01)
        self.fail("Native DRR operation did not finish")

    def reference(self, name, minute, ripple=0., **kwargs):
        path = self.base_csv(name, minute, reference=True, **kwargs)
        if ripple:
            lines = path.read_text(encoding="utf-8").splitlines()
            wave = 1 + ripple * np.sin(np.arange(161) * .9)
            rows = [lines[0]]
            for line in lines[1:]:
                cells = line.split(",")
                rows.append(",".join([*cells[:2], *(str(float(v) * w) for v, w in zip(cells[2:], wave))]))
            path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return path

    def auto(self, *, since=0.):
        bridge = self.bridge()
        bridge.setSourcePath(str(self.root))
        bridge.settings.setValue("drr/auto_save_since", since)
        bridge._auto_enabled = True
        bridge._auto_timer.start()
        self.settle(bridge)
        return bridge

    def settle(self, bridge):
        """Run until a new survey finds nothing that is ready to process."""
        idle, real = [], bridge._auto_surveyed

        def surveyed(found):
            real(found)
            if found is not None and not found.files:
                idle.append(found)
        bridge._auto_token = None
        with patch.object(bridge, "_auto_surveyed", surveyed):
            bridge._auto_tick()
            self.wait(lambda: idle and bridge._auto_job is None, timeout=90)

    def entry(self, *paths):
        return ledger.read(self.root).get(ledger.group_id([p.name for p in paths]))

    def restarted(self, folder=None, *, since=0., **values):
        """A new session on the PL page that reopens the last folder, as after a start."""
        from ui_qt.quick.application_bridge import QuickApplicationBridge
        settings = QSettings(str(self.root / "settings.ini"), QSettings.IniFormat)
        for key, value in {"data/last_folder": str(folder or self.root), "drr/auto_save": True,
                           "drr/auto_save_since": since,
                           **{"drr/" + k: v for k, v in values.items()}}.items():
            settings.setValue(key, value)
        bridge = QuickApplicationBridge(settings=settings)

        def close():
            bridge.close()
            self.app.processEvents()
        self.addCleanup(close)
        bridge.restoreSourceFolder()
        return bridge

    def test_restored_folder_is_processed_without_opening_drr(self):
        group = self.base_csv("TGonly", 14)
        self.reference("n_background", 15)
        bridge = self.restarted()
        self.wait(lambda: bridge._auto_folder == str(self.root))
        self.assertIsNone(bridge._drr_display)
        self.settle(bridge)
        self.assertEqual(bridge._workflow, "pl")
        self.assertEqual(self.entry(group)["default"], "n", bridge._auto_error)
        self.assertTrue(list((self.root / "Processed Data/DRR").glob("*d2E.png")))
        # Opening DR/R keeps the folder. Selecting another one there moves on.
        bridge.selectWorkflow("drr")
        self.settle(bridge)
        self.assertEqual((bridge._auto_folder, bridge._auto_restored), (str(self.root), ""))
        other = self.root / "other"
        other.mkdir()
        bridge.setSourcePath(str(other))
        self.settle(bridge)
        self.assertEqual(bridge._auto_folder, str(other))

    def test_an_unavailable_last_folder_is_explained_and_checked_again(self):
        missing = self.root / "share" / "REF"
        with patch("ui_qt.quick.shell_services._RESTORE_RETRY_MS", 50):
            bridge = self.restarted(missing)
            self.wait(lambda: "not available" in bridge._auto_snapshot()["autoMessage"])
            bridge._auto_tick()
            self.assertIsNone(bridge._auto_job)
            self.assertEqual((bridge._folder, bridge._auto_folder), ("", ""))
            self.assertEqual(sum("not available" in line for line in bridge._log), 1)
            missing.mkdir(parents=True)
            self.wait(lambda: bridge._auto_folder == str(missing))
        self.assertEqual(bridge._folder, str(missing))
        self.assertEqual(bridge._auto_restore_notice, "")

    def test_a_share_that_does_not_answer_blocks_neither_start_nor_closing(self):
        from threading import Event
        answer = Event()
        self.addCleanup(answer.set)
        with patch("ui_qt.quick.shell_services._folder_available", lambda _: answer.wait(30)):
            started = monotonic()
            bridge = self.restarted()
            self.assertLess(monotonic() - started, 5)
            self.assertIn("Checking the last folder", bridge._auto_snapshot()["autoMessage"])
            other = self.root / "other"
            other.mkdir()
            bridge.setSourcePath(str(other))
            answer.set()
            # The other page keeps its new folder. DR/R still has its last sample.
            self.wait(lambda: not bridge._auto_restore_notice)
            self.assertEqual((bridge._folder, bridge._auto_folder), (str(other), str(self.root)))
            started = monotonic()
            bridge.close()
            self.assertLess(monotonic() - started, 5)

    def test_other_pages_never_replace_the_last_drr_sample(self):
        old, new = self.root / "YZ365", self.root / "YZ900"
        for folder in (old, new):
            folder.mkdir()
        for page in ("pl", "cmp", "power", "mcd", "shg", "megasweep"):
            with self.subTest(page):
                (self.root / "settings.ini").unlink(missing_ok=True)
                bridge = self.session()
                last = lambda key: bridge.settings.value(key)
                bridge.setSourcePath(str(old))
                bridge.selectWorkflow(page)
                bridge.selectWorkflow("drr")
                bridge.setSourcePath(str(new))
                bridge.selectWorkflow(page)
                self.app.processEvents()
                # Looking at another page is no choice of a folder.
                self.assertEqual((last("data/last_folder"), last("drr/last_folder")), (str(new),) * 2)
                bridge.close()
                bridge = self.session()
                bridge.restoreSourceFolder()
                self.assertEqual((bridge._folder, bridge._auto_folder), (str(new),) * 2)
                # Choosing a folder on that page is one, but not for DR/R.
                bridge.selectWorkflow(page)
                bridge.setSourcePath(str(old))
                self.app.processEvents()
                self.assertEqual((last("data/last_folder"), last("drr/last_folder")), (str(old), str(new)))
                bridge.close()
                bridge = self.session()
                bridge.restoreSourceFolder()
                self.assertEqual((bridge._folder, bridge._auto_folder), (str(old), str(new)))
                bridge.selectWorkflow("drr")
                self.assertEqual(bridge._folder, str(new))
                bridge.close()

    def test_a_folder_chosen_before_opening_drr_is_used_there(self):
        old, new = self.root / "YZ365", self.root / "YZ900"
        for folder in (old, new):
            folder.mkdir()
        bridge = self.restarted(old, last_folder=str(old))
        bridge.setSourcePath(str(new))
        bridge.selectWorkflow("drr")
        bridge._auto_tick()
        self.assertEqual((bridge._folder, bridge._auto_folder), (str(new),) * 2)
        self.assertEqual(bridge.settings.value("drr/last_folder"), str(new))

    def test_a_file_opened_directly_makes_its_sample_the_last_one(self):
        from PySide6.QtCore import QUrl
        old = self.root / "YZ365"
        old.mkdir()
        bridge = self.session()
        bridge.selectWorkflow("drr")
        bridge.setSourcePath(str(old))
        from tests.drr_dual_detector_helpers import dual_run
        sample = self.root / "YZ900"
        sample.mkdir()
        path = dual_run(sample, "run-a", ["TGonly"])["TGonly", "pixis"]
        bridge.selectFiles([QUrl.fromLocalFile(str(path))])
        self.review_wait(bridge)
        self.assertEqual(bridge.settings.value("drr/last_folder"), str(sample))

    def test_a_restored_parent_folder_is_not_processed(self):
        self.base_csv("TGonly", 14)
        self.reference("n_background", 15)
        (self.root / "YZ900" / "REF").mkdir(parents=True)
        bridge = self.restarted()
        self.wait(lambda: bridge._auto_folder)
        self.settle(bridge)
        self.assertIn("parent folder", bridge._auto_snapshot()["autoMessage"])
        self.assertFalse((self.root / "Processed Data").exists())
        # Opening the folder in DR/R is a decision of the user and works as before.
        bridge.selectWorkflow("drr")
        self.settle(bridge)
        self.assertTrue(list(self.root.rglob("*.dat")), bridge._auto_error)

    def test_measurements_of_other_workflows_in_a_restored_folder_are_left_alone(self):
        path = self.base_csv("TGonly", 14)
        log = self.root / "sample.experiment.events.jsonl"
        for old, new in (("3.6KREF", "3.6KPL"), ("3.6KPL", "3.6K")):
            renamed = path.with_name(path.name.replace(old, new))
            log.write_text(log.read_text(encoding="utf-8").replace(path.name, renamed.name), encoding="utf-8")
            path = path.rename(renamed)
            with self.subTest(name=path.name):
                bridge = self.restarted()
                self.wait(lambda: bridge._auto_folder)
                self.settle(bridge)
                self.assertIn("No reflection", bridge._auto_snapshot()["autoMessage"])
                self.assertFalse((self.root / "Processed Data").exists())

    def test_dual_detector_scans_without_file_events_are_saved_with_both_frames(self):
        from tests.drr_dual_detector_helpers import dual_run
        paths = {**dual_run(self.root, "run-a", ["TG−1BG=0"], points=31),
                 **dual_run(self.root, "run-b", ["TGonly", "BGonly"])}
        before = {p: p.read_bytes() for p in (self.root / "Initial Data").rglob("*") if p.is_file()}
        # A scan the user already saved is left alone.
        bridge = self.bridge()
        bridge.setSourcePath(str(self.root))
        bridge.setParameter("autoPreview", True)
        done = paths["TGonly", "pixis"]
        bridge._review_select((str(done),))
        self.review_wait(bridge)
        bridge.invoke("export")
        self.review_wait(bridge)
        exports = self.root / "Processed Data/DRR"
        saved = {p: p.read_bytes() for p in exports.iterdir() if not p.name.startswith(".")}
        self.assertTrue(any(p.suffix == ".dat" for p in saved), bridge.snapshot["status"])
        bridge._auto_enabled = True
        bridge.settings.setValue("drr/auto_save_since", 0.)
        self.settle(bridge)
        entries = {tuple(e["files"]): e for e in ledger.read(self.root).values()}
        wanted = {(p.relative_to(self.root).as_posix(),) for p in paths.values()}
        self.assertEqual(set(entries), wanted, bridge._auto_error)
        for entry in entries.values():
            self.assertEqual((entry["default"], set(entry["results"]), entry["complete"]), ("self", {"self", "self-first"}, True))
        self.assertEqual(len(list(exports.glob("*d2E*.png"))), 12)
        # One frame of this group was saved by hand. Only the other one is added.
        entry = entries[(done.relative_to(self.root).as_posix(),)]
        self.assertEqual(set(entry["own"]), {p.name for p in saved if p.name.endswith(".metadata.json")})
        self.assertEqual(saved, {p: p.read_bytes() for p in saved})
        self.assertEqual(before, {p: p.read_bytes() for p in before})

    def session(self, **values):
        from ui_qt.quick.application_bridge import QuickApplicationBridge
        settings = QSettings(str(self.root / "settings.ini"), QSettings.IniFormat)
        for key, value in values.items():
            settings.setValue("drr/" + key, value)
        bridge = QuickApplicationBridge(settings=settings)
        self.addCleanup(bridge.close)
        return bridge

    def test_auto_save_starts_on_and_every_choice_is_kept(self):
        from time import time
        before = time()
        bridge = self.session()
        self.assertTrue(bridge._auto_enabled and bridge._auto_timer.isActive())
        since = bridge._auto_since()
        self.assertTrue(before <= since <= time())
        bridge.close()
        # A restart keeps the moment, so work finished in between is caught up.
        sleep(.02)
        bridge = self.session()
        self.assertEqual((bridge._auto_enabled, bridge._auto_since()), (True, since))
        bridge.selectWorkflow("drr")
        bridge.setParameter("autoSave", False)
        bridge.close()
        for _ in range(2):
            bridge = self.session()
            self.assertFalse(bridge._auto_enabled or bridge._auto_timer.isActive())
            self.assertEqual(bridge._auto_since(), since)
            bridge.close()

    def test_a_missing_or_damaged_moment_means_now_and_never_everything(self):
        from time import time
        for value in (None, "damaged"):
            before = time()
            bridge = self.session(auto_save=True, **({} if value is None else dict(auto_save_since=value)))
            self.assertGreaterEqual(bridge._auto_since(), before)
            bridge.settings.remove("drr/auto_save_since")
            bridge.close()

    def test_work_finished_while_closed_is_saved_after_a_restart(self):
        bridge = self.session()
        since = bridge._auto_since()
        bridge.close()
        group = self.base_csv("TGonly", 14)
        (self.root / "sample.experiment.events.jsonl").unlink()  # Then the file time counts.
        os.utime(group, (since + 60,) * 2)
        with patch("core.drr_quick_review.time.time", lambda: since + 600):
            bridge = self.restarted(since=since)
            self.wait(lambda: bridge._auto_folder)
            self.settle(bridge)
        self.assertTrue(self.entry(group), bridge._auto_error)

    def test_two_windows_never_save_the_same_group_twice(self):
        groups = [self.base_csv(name, minute) for name, minute in (("TGonly", 14), ("BGonly", 16))]
        self.reference("n_background", 15)
        first, second = self.restarted(), self.restarted()
        self.wait(lambda: first._auto_folder and second._auto_folder)
        saves, waits = [], []
        for bridge in (first, second):
            real = bridge._auto_saved
            bridge._auto_saved = lambda files, *a, real=real: (saves.append(files), real(files, *a))
        deadline = monotonic() + 60
        while monotonic() < deadline:
            for bridge in (first, second):
                bridge._auto_tick()
                waits.append("Another DPTK window" in bridge._auto_message)
            self.app.processEvents()
            if first._auto_token and second._auto_token and first._auto_job is second._auto_job is None:
                break
            sleep(.01)
        self.assertEqual(sorted(saves), sorted((g.name,) for g in groups), (first._auto_error, second._auto_error))
        self.assertTrue(any(waits))
        self.assertEqual(len(list(self.root.rglob("*.dat"))), 4)

    def test_the_folder_lock_ends_with_its_process(self):
        import subprocess
        import sys
        code = ("import os, sys; from core.drr_auto_ledger import FolderLease; "
                "print(FolderLease().hold(sys.argv[1], create=True), flush=True); os._exit(9)")
        lease = ledger.FolderLease()
        self.assertIsNone(lease.hold(str(self.root)))
        result = subprocess.run([sys.executable, "-c", code, str(self.root)], capture_output=True, text=True,
                                cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(result.stdout.strip(), "True", result.stderr)
        self.assertTrue(lease.hold(str(self.root)))
        self.assertFalse(ledger.FolderLease().hold(str(self.root)))
        lease.release()

    def catch_up_samples(self, hours_ago=2., **kwargs):
        from time import time
        from tests.drr_dual_detector_helpers import dual_run
        paths = {**dual_run(self.root, "run-a", ["TG−1BG=0"], hours_ago=hours_ago + 1, **kwargs),
                 **dual_run(self.root, "run-b", ["TGonly", "BGonly"], hours_ago=hours_ago, **kwargs)}
        return paths, time()

    def test_recent_older_groups_are_saved_newest_first_without_asking(self):
        paths, now = self.catch_up_samples()
        bridge = self.restarted(since=now)
        self.wait(lambda: bridge._auto_folder)
        order, running = [], []
        real = bridge._auto_saved

        def saved(files, *args):
            order.append(files[0])
            running.append((bridge._auto_snapshot()["autoRunning"], bridge._auto_count))
            real(files, *args)
        bridge._auto_saved = saved
        self.settle(bridge)
        self.assertEqual(len(order), 6, bridge._auto_error)
        self.assertEqual({"TG−1BG=0" in name for name in order[:4]}, {False})
        self.assertEqual(running, [(True, n) for n in range(6, 0, -1)])
        self.assertEqual((bridge._auto_snapshot()["autoRunning"], bridge._auto_count), (False, 0))

    def test_groups_of_an_older_sample_wait_for_the_button(self):
        paths, now = self.catch_up_samples(hours_ago=8 * 24)
        bridge = self.restarted(since=now)
        self.wait(lambda: bridge._auto_folder)
        self.settle(bridge)
        self.assertEqual(bridge._auto_count, 6)
        self.assertFalse(list(self.root.rglob("*.dat")))
        bridge._auto_process_unsaved()
        self.wait(lambda: not bridge._auto_backlog and bridge._auto_job is None, timeout=90)
        self.assertEqual(len(ledger.read(self.root)), 6, bridge._auto_error)

    def test_older_groups_wait_while_a_measurement_runs(self):
        from ui_qt.quick.drr_auto_process import survey
        from tests.drr_dual_detector_helpers import dual_run
        paths, now = self.catch_up_samples()
        look = lambda **kwargs: survey(str(self.root), since=now, skipped={},
                                       **{"backlog": False, "catch_up": True, **kwargs})
        self.assertTrue(look().old)
        running = dual_run(self.root, "run-c", ["BNbackground"], status="running", hours_ago=.02)
        found = look()
        self.assertEqual((found.files, found.backlog, found.paused), ((), 6, True))
        self.assertLessEqual(found.recheck, now + 90)
        self.assertTrue(look(backlog=True).old)  # An explicit request does not wait.
        for path in running.values():
            os.utime(path, (now - 3600,) * 2)
        with patch("ui_qt.quick.drr_auto_process.time", lambda: now + 3600):
            self.assertTrue(look().old)

    def test_stopping_ends_the_catch_up_for_the_session_but_not_new_work(self):
        from time import time
        paths, now = self.catch_up_samples()
        bridge = self.restarted(since=now)
        self.wait(lambda: bridge._auto_folder)
        bridge._auto_tick()
        self.wait(lambda: bridge._auto_catching and bridge._auto_stage == "save" and bridge._auto_job is not None)
        bridge._auto_process_unsaved()
        self.settle(bridge)
        self.assertEqual(len(ledger.read(self.root)), 1)
        self.assertTrue(all(e["complete"] for e in ledger.read(self.root).values()))
        self.assertEqual((bridge._auto_count, bridge._auto_catching), (5, False))
        bridge._auto_parameter(False)
        bridge._auto_parameter(True)
        bridge.settings.setValue("drr/auto_save_since", now)
        self.settle(bridge)
        self.assertEqual(len(ledger.read(self.root)), 1)
        from tests.drr_dual_detector_helpers import dual_run
        dual_run(self.root, "run-c", ["TGonly"], sample="YZ900_p2", hours_ago=-1)
        for path in self.root.rglob("*_p2_*"):
            os.utime(path, (time() + 5,) * 2)
        self.settle(bridge)
        self.assertEqual(len(ledger.read(self.root)), 3, bridge._auto_error)

    def save_by_hand(self, bridge, path, frame):
        """Choose one frame as background and press Save, as a person does."""
        enabled, bridge._auto_enabled = bridge._auto_enabled, False
        bridge.selectWorkflow("drr")
        bridge.setSourcePath(str(self.root))
        bridge._review_select((str(path),))
        self.review_wait(bridge)
        from ui_qt.quick.drr_auto_process import temporary_choice
        bridge._review_preview(temporary_choice(frame), manual=True)
        self.review_wait(bridge)
        bridge.invoke("export")
        self.review_wait(bridge)
        bridge._auto_enabled = enabled
        self.assertIn("Export completed", bridge.snapshot["status"])

    def payloads(self, entry):
        base = self.root / "Processed Data/DRR"
        return {kind: [json.loads((base / n).read_text(encoding="utf-8")) for n in row["metadata"]]
                for kind, row in entry["results"].items()}

    @patch("ui_qt.quick.drr_auto_process._QUIET_SECONDS", 0)  # Without the pause before a saved group changes.
    def test_both_frames_are_saved_with_their_gates_and_can_be_switched(self):
        group = self.base_csv("TGonly", 14)
        bridge = self.auto()
        entry = self.entry(group)
        self.assertEqual((entry["default"], set(entry["results"])), ("self", {"self", "self-first"}), bridge._auto_error)
        self.assertIn("Self Last", bridge._auto_message)
        self.assertIn("Self First", bridge._auto_message)
        for kind, label, row in (("self", "Last", -1), ("self-first", "First", 0)):
            for payload in self.payloads(entry)[kind]:
                self.assertEqual(payload["png_background"], label)
                self.assertTrue(payload["display_title"].endswith(label))
                frame = payload["reference_frame"]
                self.assertEqual((frame["frame"], frame["TG"] > 0, frame["BG"]), (label.lower(), row < 0, 0))
        from core.loader import load_dat
        for kind, row in (("self", -1), ("self-first", 0)):
            name = next(n for n in entry["results"][kind]["metadata"] if "d2E" not in n)
            cube = load_dat(self.root / "Processed Data/DRR" / name.replace(".metadata.json", ".dat"))
            zero = np.abs(cube.Z).max(axis=1) < 1e-9
            self.assertEqual(np.flatnonzero(zero).tolist(), [len(cube.gate) - 1 if row else 0])
        # A report shows both frames as backgrounds of one measurement.
        from core.report.catalog import collect
        maps = [m for m in collect(self.root, every_background=True) if m["workflow"] == "DRR"]
        self.assertEqual(sorted((m["drr_background"], m["product"]) for m in maps),
                         sorted((b, p) for b in ("First", "Last") for p in {m["product"] for m in maps}))
        self.assertEqual((len(maps), len({m["drr_measurement"] for m in maps}), {m["drr_recommended"] for m in maps}),
                         (4, 1, {"Last"}))
        self.assertEqual({m["drr_background"] for m in collect(self.root)}, {"Last"})
        bridge._review_select((str(group),))
        self.review_wait(bridge)
        review = bridge.snapshot["drrReview"]
        self.assertEqual([c["text"] for c in review["choices"]], ["Self Last · temporary", "Self First · temporary"])
        bridge.setParameter("reviewReference", review["choices"][1]["source"])
        self.review_wait(bridge)
        self.assertEqual(bridge._drr_products.request.background_mode, "self-first")
        self.assertEqual((self.entry(group)["default"], bool(self.entry(group).get("manual"))), ("self-first", False))
        self.assertEqual(bridge.snapshot["drrReview"]["choices"][bridge.snapshot["drrReview"]["selected"]]["text"],
                         "Self First · temporary")
        # Comparing the frames does not keep a measured reference from taking over.
        self.reference("n_background", 15)
        self.settle(bridge)
        self.assertEqual((self.entry(group)["default"], set(self.entry(group)["results"])),
                         ("n", {"n", "self", "self-first"}))

    def check_missing_frame(self, frame, other):
        from tests.drr_dual_detector_helpers import dual_run
        path = dual_run(self.root, "run-" + frame, ["TGonly"], sample=f"YZ_{frame}")["TGonly", "andor_ingaas"]
        bridge = self.bridge()
        bridge._auto_enabled = False
        exports = self.root / "Processed Data/DRR"
        before = set(exports.iterdir()) if exports.is_dir() else set()
        self.save_by_hand(bridge, path, frame)
        saved = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in set(exports.iterdir()) - before
                 if not p.name.startswith(".")}
        names = {p.name for p in saved if p.name.endswith(".metadata.json")}
        self.assertTrue(names)
        bridge._auto_enabled = True
        bridge.settings.setValue("drr/auto_save_since", 0.)
        self.settle(bridge)
        key = ledger.group_id([path.relative_to(self.root).as_posix()])
        entry = ledger.read(self.root)[key]
        self.assertEqual((entry["default"], set(entry["results"]), set(entry["own"])),
                         (frame, {"self", "self-first"}, names), bridge._auto_error)
        self.assertEqual(set(entry["results"][frame]["metadata"]), names)
        self.assertFalse(names & set(entry["results"][other]["metadata"]))
        self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns) for p in saved}, saved)
        files = set(exports.iterdir())
        self.settle(bridge)
        self.assertEqual(set(exports.iterdir()), files)
        # A reference measured later is added. Every file stays, automatic or not.
        everything = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in files if not p.name.startswith(".")}
        dual_run(self.root, "ref-" + frame, ["BNbackground"], sample=f"YZ_{frame}")
        self.settle(bridge)
        entry = ledger.read(self.root)[key]
        self.assertEqual((entry["default"], set(entry["results"])), (frame, {frame, other, "bn"}), bridge._auto_error)
        self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns) for p in everything}, everything)

    def test_first_saved_by_hand_gets_only_last(self):
        self.check_missing_frame("self-first", "self")

    def test_last_saved_by_hand_gets_only_first(self):
        self.check_missing_frame("self", "self-first")

    def test_the_yz900_folder_gets_one_more_frame_in_each_of_six_groups(self):
        from tests.drr_dual_detector_helpers import dual_run
        paths = {**dual_run(self.root, "run-p1-c", ["TG−1BG=0"], points=31, hours_ago=3),
                 **dual_run(self.root, "run-p1-ab", ["TGonly", "BGonly"], hours_ago=2)}
        raw = {p: p.read_bytes() for p in (self.root / "Initial Data").rglob("*") if p.is_file()}
        bridge = self.bridge()
        bridge._auto_enabled = False
        for (_, detector), path in paths.items():
            self.save_by_hand(bridge, path, "self-first" if detector == "andor_ingaas" else "self")
        bridge.close()
        exports = self.root / "Processed Data/DRR"
        saved = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in exports.iterdir()
                 if p.suffix in (".png", ".dat") or p.name.endswith(".metadata.json")}
        # The updated app starts for the first time: Auto Save is on, everything here is older.
        settings = QSettings(str(self.root / "settings.ini"), QSettings.IniFormat)
        from time import time
        bridge = self.restarted(since=time())
        self.wait(lambda: bridge._auto_folder)
        self.settle(bridge)
        entries = {e["files"][0]: e for e in ledger.read(self.root).values()}
        self.assertEqual(len(entries), 6, bridge._auto_error)
        for (_, detector), path in paths.items():
            entry = entries[path.relative_to(self.root).as_posix()]
            self.assertEqual((entry["default"], set(entry["results"])),
                             ("self-first" if detector == "andor_ingaas" else "self", {"self", "self-first"}))
        self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns) for p in saved}, saved)
        self.assertEqual({p: p.read_bytes() for p in raw}, raw)
        new = [p for p in exports.iterdir() if p not in saved and not p.name.startswith(".")]
        self.assertEqual([len([p for p in new if p.suffix == s]) for s in (".png", ".dat")], [12, 12])
        self.assertEqual(bridge.snapshot["drrAuto"]["skipped"], 0)

    def test_groups_with_both_frames_or_a_reference_saved_by_hand_are_skipped(self):
        group, other = self.base_csv("TGonly", 14), self.base_csv("BGonly", 13)
        bridge = self.bridge()
        bridge._auto_enabled = False
        for frame in "self", "self-first":
            self.save_by_hand(bridge, group, frame)
        self.save_by_hand(bridge, other, "self")
        bridge._auto_enabled = True
        bridge.settings.setValue("drr/auto_save_since", 0.)
        self.reference("n_background", 15)
        self.settle(bridge)
        self.assertEqual((ledger.read(self.root), bridge._auto_count), ({}, 0), bridge._auto_error)

    def test_default_frame_follows_the_last_choice_for_each_detector(self):
        from tests.drr_dual_detector_helpers import dual_run
        first = dual_run(self.root, "run-a", ["TGonly"])
        bridge = self.bridge()
        bridge._auto_enabled = False
        self.save_by_hand(bridge, first["TGonly", "andor_ingaas"], "self-first")
        self.save_by_hand(bridge, first["TGonly", "pixis"], "self")
        self.assertEqual({d: k for d, (k, _) in bridge._auto_frames().items()},
                         {"andor_ingaas": "self-first", "lightfield": "self"})
        second = dual_run(self.root, "run-b", ["BGonly"])
        plain = self.base_csv("BGonly", 14)
        # Saves made before this version are read from their metadata.
        bridge.settings.remove("drr/self_frames")
        bridge._auto_enabled = True
        bridge.settings.setValue("drr/auto_save_since", 0.)
        self.settle(bridge)
        entries = {e["files"][0]: e for e in ledger.read(self.root).values()}
        default = lambda path: entries[path.relative_to(self.root).as_posix()]["default"]
        self.assertEqual((default(second["BGonly", "andor_ingaas"]), default(second["BGonly", "pixis"]), default(plain)),
                         ("self-first", "self", "self"), bridge._auto_error)
        self.assertEqual(bridge._auto_frames()["andor_ingaas"][0], "self-first")
        # Another sample starts with the remembered choice.
        from ui_qt.quick.drr_auto_process import frame_choice
        other = self.root / "elsewhere"
        path = dual_run(other, "run-c", ["TGonly"])["TGonly", "andor_ingaas"]
        self.assertEqual(frame_choice(other, (path.relative_to(other).as_posix(),), bridge._auto_frames())[1][0],
                         "self-first")

    def test_a_record_of_an_earlier_version_gets_the_missing_frame_once(self):
        group = self.base_csv("TGonly", 14)
        bridge = self.auto()
        key, entry = next(iter(ledger.read(self.root).items()))
        for name in entry["results"].pop("self-first")["metadata"]:
            for path in ledger.outputs_of(self.root, name):
                path.unlink()
        del entry["frames"]
        ledger.update(self.root, key, lambda _: entry)
        files = {p: p.read_bytes() for p in (self.root / "Processed Data/DRR").iterdir() if not p.name.startswith(".")}
        self.settle(bridge)
        self.assertEqual(set(self.entry(group)["results"]), {"self", "self-first"}, bridge._auto_error)
        self.assertEqual({p: p.read_bytes() for p in files}, files)
        self.assertTrue(self.entry(group)["frames"])

    def test_every_page_shows_the_state_of_auto_save(self):
        self.base_csv("TGonly", 14)
        self.reference("n_background", 15)
        bridge = self.restarted()
        status = lambda: bridge.snapshot["drrAuto"]
        self.wait(lambda: bridge._auto_folder)
        self.assertEqual((status()["text"], status()["folder"]), ("Checking this folder…", self.root.name))
        self.settle(bridge)
        for page in "pl", "cmp", "report", "drr":
            bridge.selectWorkflow(page)
            self.assertEqual((status()["enabled"], status()["path"]), (True, str(self.root)), page)
        bridge._auto_message = ""
        self.assertEqual(status()["text"], "Checked. No older data to process.")
        self.settle(bridge)
        bridge.selectWorkflow("pl")
        bridge.setParameter("autoSave", False)
        self.assertEqual((status()["enabled"], status()["tone"]), (False, "off"))
        self.assertFalse(bridge.settings.value("drr/auto_save", type=bool))
        bridge.setParameter("autoSave", True)
        self.assertTrue(bridge._auto_enabled and bridge._auto_timer.isActive())

    def test_skipped_files_are_listed_with_reasons_and_logged_once(self):
        from tests.drr_dual_detector_helpers import dual_run
        dual_run(self.root, "run-short", ["TGonly"], drop=3)
        dual_run(self.root, "run-odd", ["BGonly"], sample="YZ900_p2", status="failed")
        bridge = self.restarted()
        self.wait(lambda: bridge._auto_folder)
        with self.assertLogs("dptk", "WARNING") as log:
            self.settle(bridge)
        status = bridge.snapshot["drrAuto"]
        rows = bridge.autoSaveDetails()
        self.assertEqual((status["skipped"], len(rows), status["tone"]), (4, 4, "warning"))
        self.assertTrue(all(r["reason"] for r in rows))
        self.assertEqual(status["first"], f"{Path(rows[0]['file']).name}: {rows[0]['reason']}")
        text = "\n".join(log.output)
        for row in rows:
            self.assertEqual(text.count(row["file"]), 1)
        with self.assertNoLogs("dptk", "WARNING"):
            self.settle(bridge)

    def test_a_failed_group_is_logged_and_listed(self):
        from ui_qt.quick import drr_auto_process as auto
        group = self.base_csv("TGonly", 14)
        self.reference("n_background", 15)
        bridge = self.restarted()
        self.wait(lambda: bridge._auto_folder)
        with patch.object(auto, "save", side_effect=OSError("disk full")), self.assertLogs("dptk", "WARNING") as log:
            self.settle(bridge)
        self.assertEqual(bridge.autoSaveDetails(), [dict(file=group.name, reason="Processing failed: disk full")])
        self.assertEqual("\n".join(log.output).count("disk full"), 1)
        self.assertEqual(bridge.snapshot["drrAuto"]["skipped"], 1)

    def test_saves_every_background_and_restores_the_quietest_default(self):
        group = self.base_csv("TGonly", 14)
        self.reference("BNbackground", 13, ripple=.02)
        n = self.reference("n_background", 5)
        before = {p: p.read_bytes() for p in self.root.glob("*.csv")}
        bridge = self.auto()
        entry = self.entry(group)
        self.assertEqual((entry["default"], set(entry["results"]), entry["complete"]),
                         ("n", {"bn", "n"}, True), bridge._auto_error)
        self.assertEqual(entry["results"]["bn"]["quality"], "high_residual")
        exports = self.root / "Processed Data/DRR"
        self.assertEqual(len(list(exports.glob("*.dat"))), 4)
        self.assertEqual(len(list(exports.glob("*d2E.png"))), 2)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.glob("*.csv")})
        plots = [json.loads((exports / next(m for m in r["metadata"] if "d2E" in m)).read_text(encoding="utf-8"))
                 for r in entry["results"].values()]
        for plot in (p["plot"] for p in plots):
            self.assertEqual(plot["vmin"], -plot["vmax"])
        self.assertGreater(len({p["plot"]["vmax"] for p in plots}), 1)
        for key in ("xlim", "ylim", "split_scale"):
            self.assertEqual(len({json.dumps(p["plot"][key]) for p in plots}), 1, key)
        self.assertEqual(len({p["processing"].get("gaussian_sigma_mev") for p in plots}), 1)

        # Reopening uses the default although an alternate was written last.
        bridge._review_select((str(group),))
        self.review_wait(bridge)
        self.assertEqual(bridge._drr_backgrounds, (n.name,), bridge.snapshot["status"])
        plot = json.loads((exports / next(m for m in entry["results"]["n"]["metadata"] if "d2E" not in m))
                          .read_text(encoding="utf-8"))["plot"]
        for limit in ("vmin", "vmax"):
            self.assertAlmostEqual(bridge._drr_display._numbers["raw." + limit], plot[limit], places=3)
        review = bridge.snapshot["drrReview"]
        self.assertEqual(len(review["choices"]), 2)
        self.assertEqual(review["selected"], 0)
        from core.report.catalog import collect
        self.assertEqual({row["drr_background"] for row in collect(self.root, workflow="drr")}, {"N"})

    def test_choosing_another_saved_background_keeps_ranges_and_becomes_default(self):
        group = self.base_csv("TGonly", 14)
        bn = self.reference("BNbackground", 13, ripple=.02)
        self.reference("n_background", 5)
        bridge = self.auto()
        bridge._review_select((str(group),))
        self.review_wait(bridge)
        axes = {k: v for k, v in bridge._drr_display._numbers.items() if k.startswith(("axis.", "boundary."))}
        bridge.setParameter("reviewReference", bn.name)
        self.review_wait(bridge)
        self.assertEqual(bridge._drr_backgrounds, (bn.name,), bridge.snapshot["status"])
        self.assertEqual(axes, {k: bridge._drr_display._numbers[k] for k in axes})
        self.assertEqual((self.entry(group)["default"], self.entry(group)["manual"]), ("bn", True))
        self.assertEqual(bridge._auto_preferred(str(self.root)), "bn")
        self.reference("p_background", 6)
        self.settle(bridge)
        self.assertEqual((self.entry(group)["default"], "p" in self.entry(group)["results"]), ("bn", False))
        from core.report.catalog import collect
        self.assertEqual({row["drr_background"] for row in collect(self.root, workflow="drr")}, {"BN"})

    @patch("ui_qt.quick.drr_auto_process._QUIET_SECONDS", 0)  # Without the pause before a saved group changes.
    def test_the_first_maps_do_not_wait_for_a_reference_and_get_it_later(self):
        group = self.base_csv("TGonly", 14)
        self.base_csv("n_background", 15, reference=True, complete=False)
        from datetime import datetime, timezone
        log = self.root / "sample.experiment.events.jsonl"
        now = datetime.now(timezone.utc).isoformat()
        rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        rows[-1]["utc"] = now
        log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        bridge = self.auto()
        self.assertEqual(set(self.entry(group)["results"]), {"self", "self-first"})
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(rows[-1], event="file_completed", csv_rows=9, csv_closed=True)) + "\n")
        self.settle(bridge)
        self.assertEqual(self.entry(group)["default"], "n", bridge._auto_error)
        self.reference("BNbackground", 16, ripple=.02)
        self.settle(bridge)
        self.assertEqual((self.entry(group)["default"], set(self.entry(group)["results"])),
                         ("n", {"n", "bn", "self", "self-first"}))

    def test_a_newer_reference_of_a_saved_type_is_only_offered(self):
        group = self.base_csv("TGonly", 14)
        old = self.reference("n_background_a", 40)
        bridge = self.auto()
        exports = self.root / "Processed Data/DRR"

        def state():
            return {p.name: p.stat().st_mtime_ns for p in exports.iterdir() if not p.name.startswith(".")}
        before, first = state(), self.entry(group)
        self.assertEqual(first["results"]["n"]["source"], old.name)
        # Farther away: compared in memory, nothing is written.
        self.reference("n_background_b", 58)
        self.settle(bridge)
        self.assertEqual(bridge._auto_error, "")
        self.assertEqual(before, state())
        self.assertGreater(len(self.entry(group)["seen"]), len(first["seen"]))
        self.assertEqual(self.entry(group)["results"]["n"]["source"], old.name)
        # Nearer, but the saved one was measured in the same run within an hour as well.
        near = self.reference("n_background_c", 15)
        self.settle(bridge)
        self.assertEqual(before, state())
        self.assertEqual(self.entry(group)["newer"], {"n": near.name})
        bridge._review_select((str(group),))
        self.review_wait(bridge)
        self.assertIn(near.name, bridge.snapshot["drrReview"]["newer"])
        # Asked for: saved under new names. The old files stay, hidden from the history.
        bridge.invoke("drr-use-newer")
        self.settle(bridge)
        entry = self.entry(group)
        self.assertEqual((entry["newer"], entry["manual"], bridge.snapshot["drrReview"]["newer"]), ({}, True, ""))
        self.assertEqual(entry["results"]["n"]["source"], near.name, bridge._auto_error)
        self.assertEqual(before, {k: v for k, v in state().items() if k in before})
        self.assertEqual(len(list(exports.glob("*.dat"))), 4)
        self.assertEqual(entry["superseded"], first["results"]["n"]["metadata"])
        self.assertTrue(set(entry["superseded"]) <= ledger.alternates(self.root, every=True))

    @patch("ui_qt.quick.drr_auto_process._QUIET_SECONDS", 0)  # Without the pause before a saved group changes.
    def test_self_last_is_only_a_temporary_default(self):
        group = self.base_csv("TGonly", 14)
        bridge = self.auto()
        entry = self.entry(group)
        self.assertEqual(entry["default"], "self", bridge._auto_error)
        self.assertEqual(entry["results"]["self"]["quality"], "temporary")
        exports = self.root / "Processed Data/DRR"
        self.assertEqual(set(entry["results"]), {"self", "self-first"})
        temporary = {n for r in entry["results"].values() for n in r["metadata"]}
        self.reference("n_background", 15)
        self.settle(bridge)
        entry = self.entry(group)
        self.assertEqual((entry["default"], set(entry["results"])), ("n", {"n", "self", "self-first"}))
        self.assertEqual(len(list(exports.glob("*.dat"))), 6)
        self.assertTrue(temporary <= ledger.alternates(self.root, every=True))

    def test_repeated_measurement_with_the_same_name_is_saved_again(self):
        group = self.base_csv("TGonly", 14)
        self.reference("n_background", 15)
        bridge = self.auto()
        old = self.entry(group)["results"]["n"]["metadata"]
        exports = self.root / "Processed Data/DRR"
        kept = {name: (exports / name).read_bytes() for name in old}
        lines = group.read_text(encoding="utf-8").splitlines()
        cells = [line.split(",") for line in lines[1:]]
        group.write_text("\n".join([lines[0], *(",".join([*c[:2], *(str(float(v) * (1 + .1 * i)) for v in c[2:])])
                                                 for i, c in enumerate(cells))]) + "\n", encoding="utf-8")
        self.settle(bridge)
        new = self.entry(group)["results"]["n"]["metadata"]
        self.assertFalse(set(old) & set(new), bridge._auto_error)
        self.assertEqual(kept, {name: (exports / name).read_bytes() for name in old})
        self.assertTrue(set(old) <= ledger.alternates(self.root))

    def test_auto_save_catches_earlier_angles_in_the_same_run(self):
        from datetime import datetime, timezone
        early = self.base_csv("RotIn30deg_TGonly_Rev_PIXIS", 10)
        historical = self.base_csv("BGonly", 11, run="older")
        self.reference("n_background", 12)
        since = datetime(2026, 1, 1, 0, 15, tzinfo=timezone.utc).timestamp()
        bridge = self.auto(since=since)
        self.assertEqual(bridge._auto_count, 2)
        self.assertFalse(ledger.read(self.root))

        late = self.base_csv("RotIn75deg_TGonly_Rev_PIXIS", 20)
        self.settle(bridge)
        for group in (early, late):
            self.assertTrue(self.entry(group) and self.entry(group)["complete"], bridge._auto_error)
        self.assertIsNone(self.entry(historical))
        self.assertEqual(bridge._auto_count, 1)
        stamps = {p: p.stat().st_mtime_ns for p in self.root.rglob("*.dat")}
        self.assertTrue(stamps)
        self.settle(bridge)
        self.assertEqual(stamps, {p: p.stat().st_mtime_ns for p in self.root.rglob("*.dat")})

    def test_catch_up_requires_a_verified_run_and_completed_measurement(self):
        from datetime import datetime, timezone
        from ui_qt.quick.drr_auto_process import survey
        self.base_csv("TGonly", 10)
        self.reference("n_background", 19)
        self.base_csv("BGonly", 21, complete=False)
        self.base_csv("TGonly_old", 12, run=None)
        new = self.base_csv("TGonly_new", 20, run=None)
        since = datetime(2026, 1, 1, 0, 15, tzinfo=timezone.utc).timestamp()
        found = survey(str(self.root), since=since, backlog=False, skipped={})
        self.assertEqual(found.files, (new.name,))
        self.assertEqual(found.backlog, 2)
        log = self.root / "sample.experiment.events.jsonl"
        events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        for event in events:
            event.pop("run_id")
        log.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
        found = survey(str(self.root), since=since, backlog=False, skipped={})
        self.assertEqual(found.backlog, 2)

    def test_older_groups_need_the_explicit_batch_and_are_not_repeated(self):
        groups = [self.base_csv(name, minute) for name, minute in (("TGonly", 14), ("BGonly", 16))]
        self.reference("n_background", 15)
        bridge = self.auto(since=4e9)
        self.assertEqual(bridge.snapshot["drrReview"]["autoBacklog"], 2)
        self.assertFalse(list(self.root.rglob("*.dat")))
        bridge.invoke("drr-process-unsaved")
        self.wait(lambda: not bridge._auto_backlog and bridge._auto_job is None, timeout=90)
        self.assertTrue(all(self.entry(g)["complete"] for g in groups), bridge._auto_error)
        stamps = {p: p.stat().st_mtime_ns for p in self.root.rglob("Processed Data/DRR/*")}
        self.settle(bridge)
        self.assertEqual(stamps, {p: p.stat().st_mtime_ns for p in self.root.rglob("Processed Data/DRR/*")})

    def test_a_group_the_user_saved_is_left_alone(self):
        self.base_csv("TGonly", 14)
        self.reference("n_background", 15)
        bridge = self.bridge()
        bridge.setParameter("autoPreview", True)
        bridge.setSourcePath(str(self.root))
        self.review_wait(bridge)
        bridge.invoke("export")
        self.review_wait(bridge)
        saved = sorted(self.root.rglob("*.dat"))
        self.assertTrue(saved)
        bridge._auto_enabled = True
        bridge._auto_timer.start()
        self.settle(bridge)
        self.assertEqual(saved, sorted(self.root.rglob("*.dat")))
        self.assertFalse(ledger.read(self.root))

    def test_a_manual_save_is_added_and_the_automatic_result_is_kept(self):
        group = self.base_csv("TGonly", 14)
        self.reference("n_background", 40)
        bridge = self.auto()
        exports = self.root / "Processed Data/DRR"
        automatic = {p: p.read_bytes() for p in exports.iterdir() if not p.name.startswith(".")}
        names = self.entry(group)["results"]["n"]["metadata"]
        bridge._review_select((str(group),))
        self.review_wait(bridge)
        bridge.setParameter("d2eAuto", False)
        bridge.setParameter("d2eMode", "gaussian")
        bridge.setParameter("gaussianSigma", 9.)
        bridge.setParameter("drrView", "pair")
        self.review_wait(bridge)
        bridge.invoke("export")
        self.review_wait(bridge)
        entry = self.entry(group)
        added = set(entry["results"]["n"]["metadata"]) - set(names)
        self.assertTrue(any("d2E" in name for name in added), bridge.snapshot["status"])
        self.assertTrue(entry["manual"])
        manual = {p: p.read_bytes() for p in exports.iterdir() if not p.name.startswith(".")}
        self.assertEqual(automatic, {p: manual[p] for p in automatic})
        # A nearer reference later changes neither of them.
        self.reference("n_background_near", 15)
        self.settle(bridge)
        self.assertEqual(manual, {p: p.read_bytes() for p in exports.iterdir() if not p.name.startswith(".")})

    def test_remembered_colors_never_saturate_a_new_map(self):
        from ui_qt.quick.drr_display_state import DrrDisplayState
        self.base_csv("TGonly", 14)
        self.reference("n_background", 15)
        real = DrrDisplayState.restore_candidates

        def remembered(display, *args, **kwargs):
            real(display, *args, **kwargs)
            for product in ("raw", "second"):
                low, high = display._numbers[product + ".vmin"], display._numbers[product + ".vmax"]
                middle = (low + high) / 2
                display._numbers.update({product + ".vmin": middle, product + ".vmax": middle + (high - low) / 100})
                display._memory.protected.update((product + ".vmin", product + ".vmax"))
            display._second_auto_scale = False
        with patch.object(DrrDisplayState, "restore_candidates", remembered):
            self.auto()
        for path in (self.root / "Processed Data/DRR").glob("*.metadata.json"):
            plot = json.loads(path.read_text(encoding="utf-8"))["plot"]
            values = np.loadtxt(path.with_suffix("").with_suffix(".dat"), skiprows=3)[:, 1:]
            clipped = np.mean((values < plot["vmin"]) | (values > plot["vmax"]))
            self.assertLess(clipped, .2, path.name)
            if "d2E" in path.name:
                self.assertEqual(plot["vmin"], -plot["vmax"])

    def test_a_group_inside_a_saved_average_is_not_saved_again(self):
        from types import SimpleNamespace
        group = self.base_csv("TGonly", 14)
        self.reference("n_background", 15)
        average = SimpleNamespace(measurement_files=(group.name, "another_repeat.csv"), saved_time=4e9, metadata_path="a")
        with patch("core.drr_sources._read_all_drr_metadata", return_value=({}, [average])):
            bridge = self.auto()
            self.assertEqual(bridge.snapshot["drrReview"]["autoBacklog"], 0)
        self.assertFalse(list(self.root.rglob("*.dat")))

    def test_an_average_over_distant_batches_does_not_replace_each_group(self):
        from types import SimpleNamespace
        group, other = self.base_csv("TGonly", 14), self.base_csv("BGonly", 16)
        self.reference("n_background", 15)
        old = group.stat().st_mtime - 10 * 3600
        os.utime(other, (old, old))
        average = SimpleNamespace(measurement_files=(group.name, other.name), saved_time=4e9, metadata_path="a")
        with patch("core.drr_sources._read_all_drr_metadata", return_value=({}, [average])), \
                patch("ui_qt.quick.drr_auto_process.last_kind", return_value=""):
            bridge = self.auto()
        self.assertIsNotNone(self.entry(group), bridge._auto_error)
        self.assertIsNotNone(self.entry(other), bridge._auto_error)

    def aged(self, name, minute, hours):
        path = self.base_csv(name, minute)
        stamp = path.stat().st_mtime - hours * 3600
        os.utime(path, (stamp, stamp))
        return path

    def test_batches_with_equal_maps_and_another_or_an_unknown_condition_stay_apart(self):
        first, second = self.aged("TGonly", 14, 30), self.aged("TGonly_001", 16, 10)
        self.reference("n_background", 15)
        for path, power in ((first, 5), (second, 10)):
            stamp, lines = path.stat(), path.read_text(encoding="utf-8").splitlines()
            head, *rows = [line.split(",") for line in lines]
            path.write_text("\n".join([",".join([*head[:2], "Power_uW", *head[2:]]), *(",".join([*r[:2], str(power), *r[2:]]) for r in rows)])
                            + "\n", encoding="utf-8")
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with patch("core.drr_batches._SHIFT", 1):
            bridge = self.auto()
            entries = ledger.read(self.root)
            self.assertEqual([bool(e.get("average")) for e in entries.values()], [False, False], bridge._auto_error)
            # A match that an earlier version found is not averaged any more.
            ledger.update(self.root, ledger.group_id([first.name]), lambda e: {**e, "matches": [dict(files=[second.name], correlation=1., gap_hours=20.)]})
            self.settle(bridge)
        self.assertEqual(len(ledger.read(self.root)), 2)

    def test_agreeing_batches_get_one_average_that_replaces_the_older_one(self):
        first, second = self.aged("TGonly", 14, 30), self.aged("TGonly_001", 16, 10)
        self.reference("n_background", 15)
        self.reference("BNbackground", 13, ripple=.02)
        exports = self.root / "Processed Data/DRR"
        with patch("core.drr_batches._SHIFT", 1):
            bridge = self.auto()
            old = self.entry(first, second)
            self.assertTrue(old and old["average"], bridge._auto_error)
            self.assertEqual((old["default"], set(old["results"])), ("n", {"n", "bn"}))
            self.assertEqual(len(ledger.read(self.root)), 3)
            before = {p: p.read_bytes() for p in exports.iterdir() if not p.name.startswith(".")}
            third = self.aged("TGonly_002", 18, 1)
            self.settle(bridge)
        new = self.entry(first, second, third)
        self.assertTrue(new and new["average"], bridge._auto_error)
        self.assertIsNone(self.entry(first, second))
        for row in old["results"].values():
            self.assertTrue(set(row["metadata"]) <= set(new["superseded"]))
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertEqual(sum(bool(e.get("average")) for e in ledger.read(self.root).values()), 1)
        # Every batch keeps its own result: three groups, one average and the one it replaced.
        self.assertEqual(len(list(exports.glob("*.dat"))), 20)
        stamps = {p: p.stat().st_mtime_ns for p in exports.iterdir()}
        with patch("core.drr_batches._SHIFT", 1):
            self.settle(bridge)
        self.assertEqual(stamps, {p: p.stat().st_mtime_ns for p in exports.iterdir()})

    def test_an_average_continues_with_the_map_that_failed(self):
        from core import export
        first, second = self.aged("TGonly", 14, 30), self.aged("TGonly_001", 16, 10)
        self.reference("n_background", 15)
        self.reference("BNbackground", 13, ripple=.02)
        real, failed = export._promote, []

        def promote(temporary, path, exclusive):
            if "avg2" in path.name and path.name.endswith("d2E.dat") and not failed:
                failed.append(path)
                raise PermissionError("busy")
            real(temporary, path, exclusive)
        with patch("core.drr_batches._SHIFT", 1):
            with patch.object(export, "_promote", promote):
                bridge = self.auto()
            self.assertEqual((self.entry(first, second)["missing"], self.entry(first, second)["default"]), (["n"], "bn"))
            bridge._auto_skipped.clear()
            self.settle(bridge)
        entry = self.entry(first, second)
        self.assertEqual((entry["complete"], entry["average"], entry["default"], set(entry["results"])),
                         (True, True, "n", {"n", "bn"}))
        self.assertEqual(len(list((self.root / "Processed Data/DRR").glob("*avg2*.dat"))), 4)

    def test_reported_average_keeps_its_figure_and_its_files(self):
        from core.report.catalog import collect
        from core.report.project import Report
        first, second = self.aged("TGonly", 14, 30), self.aged("TGonly_001", 16, 10)
        self.reference("n_background", 15)
        exports = self.root / "Processed Data/DRR"
        with TemporaryDirectory() as folder, patch("core.drr_batches._SHIFT", 1):
            bridge = self.auto()
            report = Report(folder, "YZ396")
            report.ingest(self.root, collect(self.root))
            before = {f["id"]: len(f["versions"]) for f in report.data["figures"]}
            averages = {f["id"] for f in report.data["figures"] if f.get("average_series")}
            self.assertEqual((len(before), len(averages)), (6, 2), bridge._auto_error)
            files = {p: p.read_bytes() for p in exports.iterdir() if not p.name.startswith(".")}
            third = self.aged("TGonly_002", 18, 1)
            self.settle(bridge)
            report.ingest(self.root, collect(self.root))
        entry = self.entry(first, second, third)
        self.assertTrue(entry and entry["average"], bridge._auto_error)
        self.assertEqual(len(entry["batches"]), 3)
        self.assertFalse(entry.get("saving"))
        after = {f["id"]: len(f["versions"]) for f in report.data["figures"]}
        self.assertEqual(after, {k: v for k, v in after.items() if k not in before} | {
            k: v + (k in averages) for k, v in before.items()})
        self.assertEqual(len(after), 8)
        for path, data in files.items():
            self.assertEqual(path.read_bytes(), data)

    def test_the_displayed_range_never_removes_data(self):
        """Steep edges are left out of the picture. The DAT keeps every energy and value."""
        from core.drr_sources import _read_csv_spectral_sample
        lit = 1 / (1 + np.exp(-(np.arange(161) - 9) / 1.5)) / (1 + np.exp((np.arange(161) - 151) / 1.5))
        paths = [self.base_csv("TGonly", 14), self.reference("n_background", 15)]
        for path in paths:
            lines = path.read_text(encoding="utf-8").splitlines()
            rows = [line.split(",") for line in lines[1:]]
            values = [[float(v) * w + 5 for v, w in zip(row[2:], lit)] for row in rows]
            text = [[f"{v:.6f}" for v in row] for row in values]
            path.write_text("\n".join([lines[0], *(",".join([*r[:2], *t]) for r, t in zip(rows, text))]) + "\n",
                            encoding="utf-8")
        self.auto()
        energy, _ = _read_csv_spectral_sample(paths[0], max_frames=2)
        exports = sorted((self.root / "Processed Data/DRR").glob("*.metadata.json"))
        self.assertEqual(len(exports), 2)
        for path in exports:
            info = json.loads(path.read_text(encoding="utf-8"))
            low, high = info["plot"]["xlim"]
            table = np.genfromtxt(path.with_name(path.name.replace(".metadata.json", ".dat")), skip_header=1)
            axis, z = table[:, 0], table[:, 1:]
            np.testing.assert_allclose(np.sort(axis), np.sort(energy), atol=1e-6)
            self.assertGreater(low, axis.min() + .001)
            self.assertLess(high, axis.max() - .001)
            missing = ~np.isfinite(z)
            hidden = (axis < low) | (axis > high)
            if "d2E" not in path.name:
                self.assertFalse(missing.any())
                continue
            # Only an incomplete derivative window is blank, wherever the picture ends.
            self.assertFalse(missing[hidden].all())
            settings = info["processing"]
            if settings["d2e_method"] == "gaussian":
                radius = settings["gaussian_truncate"] * settings["gaussian_sigma_mev"] / 1000
                step = np.abs(np.diff(axis)).max()
                inner = (axis > axis.min() + radius + step) & (axis < axis.max() - radius - step)
                self.assertFalse(missing[inner].any())
                self.assertTrue(missing[[axis.argmin(), axis.argmax()]].all())

    def test_missing_samples_and_unusable_references_stay_blank(self):
        from dataclasses import replace
        path = workflow.QuickDrrWorkflowTests.csv(self, "gap_TG.csv", wavelengths=np.linspace(630., 690., 161))
        rows = [line.split(",") for line in path.read_text(encoding="utf-8").splitlines()]
        rows[4][3 + 60] = "nan"  # One sample of frame 4 was not delivered.
        rows[-1][3 + 110] = "0"  # The reference frame is dark here, so no ratio exists.
        path.write_text("\n".join(map(",".join, rows)) + "\n", encoding="utf-8")
        request = workflow.DrrRequest((str(path),), y_axis="tg", window=9, polyorder=2, background_mode="self-last",
                                      d2e_mode="gaussian", gaussian_sigma_mev=1.)
        products = workflow.load_drr(request)
        params = [replace(workflow.QuickDrrWorkflowTests.params(self, cube), xlim=(1.85, 1.91))
                  for cube in (products.raw, products.second)]
        outputs = workflow.export_drr(products, folder=str(self.root), raw_params=params[0],
                                      second_params=params[1], view="pair")
        for name, cube in (("raw", products.raw), ("second", products.second)):
            table = np.genfromtxt(outputs[name + "_dat"], skip_header=1)
            order = np.argsort(table[:, 0])
            expected = cube.Z[:, np.argsort(cube.energy)].T
            self.assertEqual(table.shape, (161, 10))
            np.testing.assert_array_equal(np.isnan(table[order, 1:]), ~np.isfinite(expected))
            np.testing.assert_allclose(table[order, 1:], np.where(np.isfinite(expected), expected, np.nan), rtol=1e-4)
        missing = ~np.isfinite(products.raw.Z)
        self.assertEqual(missing.sum(), 1 + len(products.raw.gate))
        self.assertTrue((~np.isfinite(products.second.Z))[missing].all())

    def test_confirmed_regions_split_new_maps_and_scale_each_region(self):
        from core import drr_region_presets as regions
        group = self.base_csv("TGonly", 14)
        self.reference("n_background", 15)
        energies = 1239.84193 / np.linspace(730, 650, 161)
        cut = float(energies[80])
        regions.confirm(self.root, [group.name], (cut,), (energies[0] - .01, energies[-1] + .01))
        record = regions._path(self.root).read_bytes()
        self.auto()
        exports = self.root / "Processed Data/DRR"
        plots = {p.name: json.loads(p.read_text(encoding="utf-8"))["plot"] for p in exports.glob("*.metadata.json")}
        self.assertEqual(len(plots), 2)
        for name, plot in plots.items():
            split = plot["split_scale"]
            self.assertAlmostEqual(split["split_x"], cut, delta=.005)
            self.assertIsNone(split["split_x2"])
            self.assertNotEqual(split["left_vmax"], split["right_vmax"])
            if "d2E" in name:
                self.assertEqual(split["left_vmin"], -split["left_vmax"])
                self.assertEqual(split["right_vmin"], -split["right_vmax"])
        self.assertEqual(regions._path(self.root).read_bytes(), record)

    def test_regions_are_confirmed_only_by_an_explicit_action(self):
        from core import drr_region_presets as regions
        group = self.base_csv("TGonly", 14)
        self.reference("n_background", 15)
        bridge = self.auto()
        bridge.setParameter("autoSave", False)
        bridge.invoke("drr-latest")
        self.review_wait(bridge)
        self.wait(lambda: bridge._drr_products is not None)
        display = bridge._drr_display
        self.assertFalse(regions._path(self.root).exists())
        bridge.invoke("drr-confirm-regions")
        self.assertFalse(regions._path(self.root).exists())
        display.setChoice("regionCount", 1)
        bridge.invoke("drr-confirm-regions")
        (cuts, view), = regions.presets(self.root, [group.name])
        self.assertEqual(cuts, (display._numbers["boundary.x0"],))
        self.assertEqual(view, (display._numbers["axis.xmin"], display._numbers["axis.xmax"]))
        self.assertIn(f"{cuts[0]:.5g}", bridge._auto_snapshot()["autoRegions"])
        bridge.invoke("drr-clear-regions")
        self.assertFalse(regions.presets(self.root, [group.name]))
        self.assertEqual(bridge._auto_snapshot()["autoRegions"], "")

    def test_batches_more_than_48_hours_apart_are_not_compared(self):
        first, second = self.aged("TGonly", 14, 60), self.aged("TGonly_001", 16, 1)
        self.reference("n_background", 15)
        with patch("core.drr_batches._SHIFT", 1):
            self.auto()
        self.assertEqual([self.entry(p)["matches"] for p in (first, second)], [[], []])
        self.assertEqual(len(ledger.read(self.root)), 2)

    def test_average_sets_do_not_share_batches(self):
        from core.drr_batches import average_sets

        def entry(name, stamp, *others):
            return dict(files=[name], stamps=[[1, stamp]], complete=True, matches=[dict(files=[o]) for o in others])
        chosen = average_sets(dict(a=entry("a", 1, "b"), b=entry("b", 2, "a", "c"), c=entry("c", 3, "b"),
                                   d=entry("d", 4), e=entry("e", 5, "f")))
        self.assertEqual([files for _, files in chosen], [("a", "b", "c"), ("e", "f")])

    def test_one_failed_background_does_not_block_the_rest_or_the_next_group(self):
        first, second = self.base_csv("TGonly", 14), self.base_csv("BGonly", 16)
        self.reference("BNbackground", 13)
        self.reference("n_background", 15)
        from ui_qt.quick import drr_review
        real = drr_review._preview_product

        def failing(request, choice, *args, **kwargs):
            if choice.kind == "bn" or Path(request.files[0]) == second:
                raise ValueError("synthetic failure")
            return real(request, choice, *args, **kwargs)
        with patch.object(drr_review, "_preview_product", failing):
            bridge = self.auto()
        self.assertEqual(set(self.entry(first)["results"]), {"n"})
        self.assertIsNone(self.entry(second))
        self.assertTrue(any("synthetic failure" in line for line in bridge._log))

    def test_real_ranking_shares_one_kernel_and_can_be_cancelled(self):
        group = self.base_csv("TGonly", 14)
        self.reference("BNbackground", 13, ripple=.02)
        self.reference("n_background", 5)
        items = recommend_backgrounds(str(self.root), (group.name,))
        self.assertEqual(items[0].kind, "bn")
        from core import drr_d2e
        kernels, real = [], drr_d2e.energy_second
        cancellation = LoadCancellation()

        def cancel(cube, **kwargs):
            cancellation.cancel()
            return real(cube, **kwargs)
        with patch.object(drr_d2e, "energy_second", cancel), self.assertRaises(LoadCancelled):
            with load_scope(cancellation):
                rank_references(str(self.root), (group.name,), items, choice=D2eChoice(sigma_mev=1.9))

        def record(cube, **kwargs):
            product, used = real(cube, **kwargs)
            kernels.append((used.method, used.sigma_mev, used.window))
            return product, used
        with patch.object(drr_d2e, "energy_second", record):
            ranked = rank_references(str(self.root), (group.name,), items)
        self.assertEqual(ranked[0].kind, "n")
        self.assertEqual((len(kernels), len(set(kernels))), (2, 1))


if __name__ == "__main__":
    unittest.main()
