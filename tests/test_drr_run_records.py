"""Scans the event log does not list: accepted only when other records confirm them."""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
import unittest

from core.drr_quick_review import (IN_PROGRESS, _validate_group, navigate_group, pending_backgrounds,
                                   read_review_catalog, recommend_backgrounds, review_catalog)
from tests.drr_dual_detector_helpers import dual_run


class DualDetectorCatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "YZ900"
        self.root.mkdir()

    def accepted(self):
        """Files that pass both the catalog and the check made before processing."""
        _, catalog, _ = read_review_catalog(self.root)
        good, errors = set(), {}
        for path in catalog:
            try:
                _validate_group((path,), catalog)
                good.add(path)
            except ValueError as exc:
                errors[path] = str(exc)
        return good, errors

    def reasons(self):
        return {Path(name).name: reason for name, reason in review_catalog(self.root).skipped}

    def test_all_scans_of_both_detectors_are_separate_complete_groups(self):
        from core.drr_quick_review import _complete, _groups
        paths = {**dual_run(self.root, "run-a", ["TG−1BG=0"], points=31),
                 **dual_run(self.root, "run-b", ["TGonly", "BGonly"])}
        self.assertEqual(self.accepted(), (set(paths.values()), {}))
        self.assertEqual(self.reasons(), {})
        _, catalog, active = read_review_catalog(self.root)
        groups = _groups(catalog)
        self.assertEqual(sorted(map(len, groups)), [1] * 6)
        self.assertTrue(all(_complete(group, catalog) for group in groups))
        self.assertFalse(active)
        entry = catalog[paths["TGonly", "pixis"]]
        self.assertEqual((entry.run, entry.rows, entry.settings), (("run-b", "run-b"), 21, (760, 80, 25, "lightfield")))
        self.assertTrue(navigate_group(self.root, (), "latest"))

    def test_yz900_records_with_their_own_run_ids_are_confirmed(self):
        # 301 points, and 302 = 151 + 151 in one experiment that numbers each scan from 1.
        for shared in False, True:
            with self.subTest(shared_id=shared):
                paths = {**dual_run(self.root, "run-p1-c", ["TG−1BG=0"], points=301, shared_id=shared, hours_ago=.1),
                         **dual_run(self.root, "run-p1-ab", ["TGonly", "BGonly"], points=151, shared_id=shared, hours_ago=.3)}
                record = json.loads((self.root / "Initial Data/run-p1-c.experiment.metadata.json").read_text(encoding="utf-8"))
                self.assertEqual((record["acquisitions"]["count"], record["summary"]["completed_points"]), (0, 301))
                self.assertNotIn(record["run_id"], paths["TG−1BG=0", "pixis"].read_text(encoding="utf-8"))
                # The files are a few minutes old: only the experiment record can confirm them so soon.
                self.assertEqual(self.accepted(), (set(paths.values()), {}))
                self.assertEqual(self.reasons(), {})

    def test_a_cancelled_experiment_of_another_position_does_not_spread(self):
        good = dual_run(self.root, "exp-p1", ["TGonly"], hours_ago=3)
        bad = dual_run(self.root, "exp-p2", ["TGonly"], sample="YZ900_p2", hours_ago=2, status="cancelled", open_point=True)
        self.assertEqual(self.accepted(), (set(good.values()), {}))
        self.assertEqual(set(self.reasons()), {p.name for p in bad.values()})
        # One incomplete pair keeps a scan out even if its experiment ended normally.
        dual_run(self.root, "exp-p2", ["TGonly"], sample="YZ900_p2", hours_ago=2)
        self.assertEqual(len(self.accepted()[0]), 4)
        pairs, = self.root.rglob("YZ900_p2*_pairs.jsonl")
        pairs.write_text(pairs.read_text(encoding="utf-8").replace('"status": "complete"', '"status": "incomplete"', 1),
                         encoding="utf-8")
        self.assertEqual(self.accepted()[0], set(good.values()))

    def test_a_repeated_filename_belongs_to_the_latest_experiment(self):
        dual_run(self.root, "exp-1", ["TGonly"], hours_ago=5, status="cancelled")
        paths = dual_run(self.root, "exp-2", ["TGonly"], hours_ago=2)
        self.assertEqual(self.accepted(), (set(paths.values()), {}))
        dual_run(self.root, "exp-3", ["TGonly"], hours_ago=1, status="failed")
        self.assertEqual(self.accepted(), (set(), {}))

    def test_background_of_the_same_detector_is_recommended(self):
        paths = dual_run(self.root, "run-a", ["TGonly", "BNbackground"])
        for detector in ("pixis", "andor_ingaas"):
            with self.subTest(detector):
                name = paths["TGonly", detector].relative_to(self.root).as_posix()
                self.assertEqual([x.source for x in recommend_backgrounds(self.root, (name,))],
                                 [paths["BNbackground", detector].relative_to(self.root).as_posix()])

    def test_running_failed_and_unknown_runs_stay_out(self):
        for status, reason in (("running", IN_PROGRESS), ("failed", "failed"), ("cancelled", "cancelled"),
                               ("archived?", "archived?"), ("", "missing")):
            with self.subTest(status):
                paths = dual_run(self.root, "run-a", ["TGonly"], status=status)
                self.assertEqual(self.accepted(), (set(), {}))
                reasons = self.reasons()
                self.assertEqual(set(reasons), {p.name for p in paths.values()})
                self.assertTrue(all(reason in text for text in reasons.values()), reasons)

    def test_unfinished_and_short_scans_stay_out(self):
        dual_run(self.root, "run-a", ["TGonly"], open_point=True)
        self.assertEqual(self.accepted(), (set(), {}))
        self.assertIn("1 unfinished point.", " ".join(self.reasons().values()))
        dual_run(self.root, "run-a", ["TGonly"], drop=1)
        good, errors = self.accepted()
        self.assertFalse(good)
        self.assertEqual(len(errors), 2)
        # One scan of an experiment is unfinished. Then its total cannot be right for the others.
        paths = dual_run(self.root, "run-a", ["TGonly", "BGonly"], open_point=True)
        self.assertEqual(self.accepted(), (set(), {}))
        self.assertIn("of the same experiment is not complete", self.reasons()[paths["TGonly", "pixis"].name])

    def test_an_experiment_record_alone_is_not_enough(self):
        paths = dual_run(self.root, "run-a", ["TGonly", "BGonly"], pairs=False)
        self.assertEqual(self.accepted(), (set(), {}))
        self.assertEqual(set(self.reasons()), {p.name for p in paths.values()})
        self.assertIn("pair record of this scan is missing", " ".join(self.reasons().values()))

    def test_records_that_cannot_be_understood_never_confirm_completion(self):
        dual_run(self.root, "run-a", ["TGonly"])
        pairs, = self.root.rglob("*_pairs.jsonl")
        pairs.write_text(json.dumps(dict(a=1)) + "\n", encoding="utf-8")
        self.assertEqual(self.accepted()[0], set())
        self.assertIn("could not be read", " ".join(self.reasons().values()))
        pairs.unlink()
        record, = self.root.rglob("*.experiment.metadata.json")
        record.write_text("{", encoding="utf-8")
        self.assertEqual(self.accepted()[0], set())
        self.assertIn("could not be read", " ".join(self.reasons().values()))

    def test_a_single_detector_without_records_needs_a_settled_even_sweep(self):
        paths = dual_run(self.root, "run-a", ["TGonly"], record=False, pairs=False)
        # Both files of the paired writer wait for their records, however quiet they are.
        self.assertEqual(self.accepted(), (set(), {}))
        for path in paths.values():
            os.utime(path)
        review = review_catalog(self.root)
        self.assertEqual({reason for _, reason in review.skipped}, {IN_PROGRESS})
        self.assertAlmostEqual(review.recheck, time() + 600, delta=30)
        # Files without a detector column come from a single one and keep the earlier rule.
        for path in paths.values():
            path.write_text(path.read_text(encoding="utf-8").replace("backend", "station", 1), encoding="utf-8")
            os.utime(path, (time() - 3600,) * 2)
        self.assertEqual(self.accepted(), (set(paths.values()), {}))
        path = paths["TGonly", "pixis"]
        os.utime(path)
        review = review_catalog(self.root)
        self.assertEqual(dict(review.skipped)[path.relative_to(self.root).as_posix()], IN_PROGRESS)
        self.assertAlmostEqual(review.recheck, time() + 600, delta=30)
        lines = path.read_text(encoding="utf-8").splitlines()
        path.write_text("\n".join(lines[:8] + lines[12:]) + "\n", encoding="utf-8")
        os.utime(path, (time() - 3600,) * 2)
        good, errors = self.accepted()
        self.assertNotIn(path, good)
        self.assertIn("uneven", errors[path])

    def test_a_log_that_lists_files_still_decides(self):
        paths = dual_run(self.root, "run-a", ["TGonly"])
        path = paths["TGonly", "pixis"]
        log, = self.root.rglob("*.events.jsonl")
        for end, reason in (("file_failed", "failed"), ("file_stopped", "stopped"), (None, "")):
            common = dict(file_id="1", run_id="run-a", experiment_id="run-a", utc="2026-01-01T00:00:00Z",
                          output=dict(file="REF/" + path.name))
            rows = [dict(common, event="file_started"), *([dict(common, event=end)] if end else [])]
            log.write_text("".join(json.dumps(x) + "\n" for x in rows), encoding="utf-8")
            self.assertEqual(self.accepted(), (set(), {}))
            reasons = self.reasons()
            self.assertIn(reason, reasons[path.name])
            self.assertEqual(reasons[paths["TGonly", "andor_ingaas"].name], "Not listed in the acquisition log.")

    def test_a_background_being_measured_is_waited_for(self):
        paths = dual_run(self.root, "run-a", ["TGonly"], hours_ago=.3)
        reference = dual_run(self.root, "run-b", ["BNbackground"], status="running", hours_ago=.05)
        name = paths["TGonly", "pixis"].relative_to(self.root).as_posix()
        self.assertEqual(pending_backgrounds(self.root, (name,)),
                         (reference["BNbackground", "pixis"].relative_to(self.root).as_posix(),))


if __name__ == "__main__":
    unittest.main()
