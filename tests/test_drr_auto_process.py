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

    def test_waits_for_reference_then_adds_a_later_type(self):
        group = self.base_csv("TGonly", 14)
        self.base_csv("n_background", 15, reference=True, complete=False)
        from datetime import datetime, timezone
        log = self.root / "sample.experiment.events.jsonl"
        now = datetime.now(timezone.utc).isoformat()
        rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        rows[-1]["utc"] = now
        log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        bridge = self.auto()
        self.assertIsNone(self.entry(group))
        self.assertIn("Waiting", bridge._auto_message)
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(rows[-1], event="file_completed", csv_rows=9, csv_closed=True)) + "\n")
        self.settle(bridge)
        self.assertEqual(self.entry(group)["default"], "n", bridge._auto_error)
        self.reference("BNbackground", 16, ripple=.02)
        self.settle(bridge)
        self.assertEqual((self.entry(group)["default"], set(self.entry(group)["results"])),
                         ("n", {"n", "bn"}))

    def test_a_new_reference_is_compared_before_anything_is_replaced(self):
        from ui_qt.quick import drr_auto_process as auto
        group = self.base_csv("TGonly", 14)
        old = self.reference("n_background_a", 40)
        bridge = self.auto()
        exports, trash = self.root / "Processed Data/DRR", []

        def recycle(path):
            trash.append(Path(path).name)
            Path(path).unlink()
            return True

        def state():
            return {p.name: p.stat().st_mtime_ns for p in exports.iterdir() if not p.name.startswith(".")}
        before, first = state(), self.entry(group)
        self.assertEqual(first["results"]["n"]["source"], old.name)
        with patch("PySide6.QtCore.QFile.moveToTrash", side_effect=recycle), \
                patch.object(auto, "_reported", return_value=False):
            # Farther away: compared in memory, nothing is written.
            self.reference("n_background_b", 58)
            self.settle(bridge)
            self.assertEqual(bridge._auto_error, "")
            self.assertEqual(before, state())
            self.assertGreater(len(self.entry(group)["seen"]), len(first["seen"]))
            self.assertEqual(self.entry(group)["results"]["n"]["source"], old.name)
            # Nearer: becomes the choice and replaces the old files.
            near = self.reference("n_background_c", 15)
            self.settle(bridge)
        entry = self.entry(group)
        self.assertEqual(entry["results"]["n"]["source"], near.name, bridge._auto_error)
        self.assertEqual(len(list(exports.glob("*_d2E*.dat"))), 1)
        self.assertEqual(len(list(exports.glob("*.dat"))), 2)
        self.assertTrue(trash)
        self.assertFalse(entry["superseded"])

    def test_a_reported_default_keeps_its_replaced_files(self):
        from ui_qt.quick import drr_auto_process as auto
        group = self.base_csv("TGonly", 14)
        self.reference("n_background_a", 40)
        bridge = self.auto()
        old = self.entry(group)["results"]["n"]["metadata"]
        with patch.object(auto, "_reported", return_value=True), \
                patch("PySide6.QtCore.QFile.moveToTrash", return_value=False):
            self.reference("n_background_c", 15)
            self.settle(bridge)
        self.assertEqual(self.entry(group)["superseded"], old)
        self.assertTrue(all((self.root / "Processed Data/DRR" / n).is_file() for n in old))

    def test_self_last_is_only_a_temporary_default(self):
        group = self.base_csv("TGonly", 14)
        bridge = self.auto()
        entry = self.entry(group)
        self.assertEqual(entry["default"], "self", bridge._auto_error)
        self.assertEqual(entry["results"]["self"]["quality"], "temporary")
        exports, trash = self.root / "Processed Data/DRR", []
        temporary = entry["results"]["self"]["metadata"]

        def recycle(path):
            trash.append(Path(path).name)
            Path(path).unlink()
            return True
        with patch("PySide6.QtCore.QFile.moveToTrash", side_effect=recycle), \
                patch("ui_qt.quick.drr_auto_process._reported", return_value=False):
            self.reference("n_background", 15)
            self.settle(bridge)
        entry = self.entry(group)
        self.assertEqual((entry["default"], set(entry["results"])), ("n", {"n"}))
        self.assertTrue(set(temporary) <= set(trash))
        self.assertEqual(len(list(exports.glob("*.dat"))), 2)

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
        found = survey(str(self.root), since=since, backlog=False, skipped={}, waited={})
        self.assertEqual(found.files, (new.name,))
        self.assertEqual(found.backlog, 2)
        log = self.root / "sample.experiment.events.jsonl"
        events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        for event in events:
            event.pop("run_id")
        log.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
        found = survey(str(self.root), since=since, backlog=False, skipped={}, waited={})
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
        with patch("PySide6.QtCore.QFile.moveToTrash", side_effect=AssertionError):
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
        average = SimpleNamespace(measurement_files=(group.name, "another_repeat.csv"))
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
        average = SimpleNamespace(measurement_files=(group.name, other.name))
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

    def test_agreeing_batches_get_one_average_that_replaces_the_older_one(self):
        first, second = self.aged("TGonly", 14, 30), self.aged("TGonly_001", 16, 10)
        self.reference("n_background", 15)
        self.reference("BNbackground", 13, ripple=.02)
        exports, trash = self.root / "Processed Data/DRR", []

        def recycle(path):
            trash.append(Path(path).name)
            Path(path).unlink()
            return True
        with patch("core.drr_batches._SHIFT", 1), patch("ui_qt.quick.drr_auto_process._reported", return_value=False), \
                patch("PySide6.QtCore.QFile.moveToTrash", side_effect=recycle):
            bridge = self.auto()
            old = self.entry(first, second)
            self.assertTrue(old and old["average"], bridge._auto_error)
            self.assertEqual((old["default"], set(old["results"])), ("n", {"n", "bn"}))
            self.assertEqual(len(ledger.read(self.root)), 3)
            self.assertFalse(trash)
            third = self.aged("TGonly_002", 18, 1)
            self.settle(bridge)
        new = self.entry(first, second, third)
        self.assertTrue(new and new["average"], bridge._auto_error)
        self.assertIsNone(self.entry(first, second))
        for row in old["results"].values():
            self.assertTrue(set(row["metadata"]) <= set(trash))
        self.assertEqual(sum(bool(e.get("average")) for e in ledger.read(self.root).values()), 1)
        # Every batch keeps its own result: three groups and one average.
        self.assertEqual(len(list(exports.glob("*.dat"))), 16)
        stamps = {p: p.stat().st_mtime_ns for p in exports.iterdir()}
        with patch("core.drr_batches._SHIFT", 1):
            self.settle(bridge)
        self.assertEqual(stamps, {p: p.stat().st_mtime_ns for p in exports.iterdir()})

    def test_reported_average_keeps_its_figure_and_its_files(self):
        from core.report.catalog import collect
        from core.report.project import Report
        first, second = self.aged("TGonly", 14, 30), self.aged("TGonly_001", 16, 10)
        self.reference("n_background", 15)
        exports = self.root / "Processed Data/DRR"
        with TemporaryDirectory() as folder, patch("core.drr_batches._SHIFT", 1), \
                patch("ui_qt.quick.drr_auto_process._reported", return_value=True):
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
