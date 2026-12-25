"""Each scan of a run is saved once it is complete. Backgrounds are replaced only as agreed. Synthetic sources only."""
from __future__ import annotations

import json
import os
from pathlib import Path
from time import perf_counter, time
import unittest
from unittest.mock import patch

from core import drr_auto_ledger as ledger
from core.drr_quick_review import IN_PROGRESS, recommend_backgrounds, review_catalog
from core.drr_reference_match import rank
from core.drr_run_plan import read_plan, report
from core.drr_run_records import read_run
from tests.drr_dual_detector_helpers import SCHEDULE, as_list, as_record, as_table, dual_run, planned_points
from tests import test_drr_auto_process as process
from tests.test_drr_auto_safety import Case
from ui_qt.quick import drr_auto_process as auto

LINE = "TG−1.25BG={}".format
FIFTEEN = [(LINE(-12), 5), (LINE(-10), 7), (LINE(-8), 9), (LINE(-6), 11), (LINE(-4), 13), (LINE(-2), 14),
           ("pBackground", 5), ("nBackground", 5), (LINE(0), 14), (LINE(2), 13), (LINE(4), 11), (LINE(6), 9),
           (LINE(8), 8), (LINE(10), 7), (LINE(12), 5)]


class Stages(Case):
    """One finished run, shown as it was on disk at an earlier moment. Names and file times never change."""

    def measure(self, plan=FIFTEEN, run="run", hours_ago=.12, **kwargs):
        before = set(self.root.rglob("*"))
        paths = dual_run(self.root, run, [label for label, _ in plan], points=dict(plan), hours_ago=hours_ago,
                         plan=plan, **kwargs)
        found = [p for p in self.root.rglob("*") if p.is_file() and p not in before]
        self.whole = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in found}
        self.plan, self.name = plan, run
        self.scans = [(label, [paths[label, "pixis"], paths[label, "andor_ingaas"],
                               next(p for p in found if p.name.endswith("_pairs.jsonl") and f"_{label}_" in p.name)])
                      for label, _ in plan]
        return paths

    def show(self, complete, partial=0, *, status="running", stopped=False):
        """The first ``complete`` scans and ``partial`` points of the next one."""
        kept = complete + bool(partial)
        for path, (data, stamp) in self.whole.items():
            index = next((i for i, (_, files) in enumerate(self.scans) if path in files), None)
            if index is not None and index >= kept:
                path.unlink(missing_ok=True)
                continue
            if index == complete:
                lines = data.decode("utf-8").splitlines(True)
                data = "".join(lines[:partial * 2 if path.suffix == ".jsonl" else partial + 1]).encode("utf-8")
                if stopped and path.suffix == ".jsonl":
                    line = json.loads(lines[partial * 2])
                    data += "".join(json.dumps(dict(line, status=s)) + "\n" for s in ("writing", "incomplete")).encode()
            elif path.name.endswith(".metadata.json"):
                record = json.loads(data)
                files = [dict(path="REF/" + p.name, role="raw") for _, group in self.scans[:kept] for p in group]
                record.update(status=status, files=record["files"][:2] + (files if status != "running" else []))
                points = sum(n for _, n in self.plan[:complete]) + partial
                if status == "running":
                    record.update(completed_utc=None, result={}, summary={})
                else:
                    record["summary"] = dict(completed_points=points)
                    record["result"] = dict(status=status, summary=record["summary"])
                data = json.dumps(record, ensure_ascii=False).encode("utf-8")
            if not path.exists() or path.read_bytes() != data:
                path.write_bytes(data)
            os.utime(path, ns=(stamp, stamp))
            if index == complete and status == "running":
                os.utime(path, (time() - 20,) * 2)  # Written a moment ago.

    def accepted(self):
        root, catalog, _ = review_catalog(str(self.root)).snapshot
        return {p.name for p in catalog}

    def names(self, *labels):
        return {p.name for label, files in self.scans if label in labels for p in files if p.suffix == ".csv"}

    def saved(self):
        return {name for entry in ledger.read(self.root).values() if entry["complete"]
                for name in (Path(n).name for n in entry["files"])}


class PerScanTests(Stages):
    def test_fifteen_scans_share_a_run_and_the_fifth_is_being_measured(self):
        self.measure()
        self.show(4, partial=6)
        done = self.names(*(label for label, _ in FIFTEEN[:4]))
        self.assertEqual(self.accepted(), done)
        found = self.drain()
        self.assertEqual(self.saved(), done)
        self.assertEqual(found.progress, f"Saved 4 of 13 scans · Measuring {LINE(-4)}")
        self.assertEqual({r for _, r in found.skipped}, {IN_PROGRESS})
        # The fifth has all its points, but the sixth has not begun.
        before = self.files()
        self.show(5)
        self.assertEqual(self.accepted(), done)
        self.show(5, partial=1)
        self.drain()
        self.assertEqual(self.saved(), done | self.names(LINE(-4)))
        self.assert_kept(before)
        # The end of the run adds the rest and saves nothing a second time.
        self.show(6, partial=2)
        self.drain()
        self.show(8, partial=2)
        self.drain()
        before, entries = self.files(), ledger.read(self.root)
        self.assertEqual((len(entries), {k for e in entries.values() for k in e["results"]}), (12, {"self", "self-first"}))
        self.show(15, status="completed")
        self.drain(60)
        self.assert_kept(before)
        entries = ledger.read(self.root)
        self.assertEqual(len(entries), 26)
        for entry in entries.values():
            self.assertLessEqual({"n", "p"}, set(entry["results"]))
            self.assertEqual({len(r["metadata"]) for r in entry["results"].values()},
                             {len(entry["results"]["n"]["metadata"])})
        before = self.files()
        self.drain(1)
        self.assertEqual(self.files(), before)

    def test_a_background_measured_later_is_added_once_after_the_run(self):
        plan = [(LINE(-2), 7), ("pBackground", 5), ("nBackground", 5), (LINE(0), 7)]
        self.measure(plan)
        self.show(1, partial=2)
        self.drain()
        self.show(3, partial=3)
        self.drain()  # Both are measured now, but the run goes on.
        self.assertEqual({k for e in ledger.read(self.root).values() for k in e["results"]}, {"self", "self-first"})
        real, done = auto.save, []
        with patch.object(auto, "save", lambda prepared, params: done.append(prepared.files) or real(prepared, params)):
            self.show(4, status="completed")
            self.drain()
        self.assertEqual(sorted(done), sorted((p.relative_to(self.root).as_posix(),)
                                              for label in (LINE(-2), LINE(0)) for p in self.root.rglob(f"*_{label}_*.csv")))
        self.assertEqual({frozenset(e["results"]) for e in ledger.read(self.root).values() if "BG=-2" in e["files"][0]},
                         {frozenset({"p", "n", "self", "self-first"})})

    def test_a_run_cancelled_in_its_second_scan(self):
        plan = [(LINE(-10), 9), ("pBackground", 7), ("nBackground", 7)]
        paths = self.measure(plan)
        self.show(1, partial=5, status="cancelled", stopped=True)
        self.assertEqual(self.accepted(), self.names(LINE(-10)))
        found = self.drain()
        self.assertEqual({r for _, r in found.skipped}, {"Stopped after 5 of 7 points."})
        self.assertEqual(found.progress, "")
        for entry in ledger.read(self.root).values():
            self.assertEqual(set(entry["results"]), {"self", "self-first"})
        reference = str(paths["pBackground", "pixis"])
        *_, fits = rank(str(self.root), [(reference, "P")], [str(paths[LINE(-10), "pixis"])])
        self.assertFalse(fits[reference].usable)
        self.assertIn("5 of 7", fits[reference].note)

    def test_a_finished_background_of_a_cancelled_run_is_used(self):
        self.measure([("pBackground", 5), (LINE(2), 9)], run="stopped", hours_ago=.5)
        self.show(1, partial=4, status="cancelled", stopped=True)
        dual_run(self.root, "later", ["TGonly"], points=9)
        self.drain()
        self.assertEqual({frozenset(e["results"]) for e in ledger.read(self.root).values()},
                         {frozenset({"p"})})

    def changed(self, change, *, status="running"):
        """What is accepted after a change of the stored plan."""
        self.show(1, partial=3, status=status)
        record = next(p for p in self.whole if p.name.endswith(".metadata.json"))
        data = json.loads(record.read_text(encoding="utf-8"))
        plan = data["settings"]["requested"]["executed_plan"]
        change(plan, plan["acquisition_schedule"]["$table"]["columns"])
        record.write_text(json.dumps(data), encoding="utf-8")
        return self.accepted()

    def test_every_stored_form_of_a_column_is_read(self):
        self.measure([(LINE(-1), 7), ("pBackground", 5), ("nBackground", 5), (LINE(-12), 7), (LINE(2), 9)])
        self.assertEqual([(x.label, x.points) for x in self.plan_read().scans], self.plan)
        self.assertEqual(self.plan_read().problem, "")

        def dictionary(column):
            every = [v for n, v in column["runs"] for _ in range(n)]
            known = sorted(set(every))
            return dict(kind="dictionary", values=known, indices=[known.index(v) for v in every])

        def runs(column):
            return dict(kind="runs", runs=[[1, v] for v in column["values"]])
        root = "#/settings/requested/executed_plan/"
        for change in (lambda p, c: None, lambda p, c: c.update(row_i=dictionary(c["row_i"])),
                       lambda p, c: c["gate_point"]["columns"].update(point_total=dictionary(c["gate_point"]["columns"]["point_total"])),
                       lambda p, c: c["gate_point"]["columns"].update(point_i=runs(c["gate_point"]["columns"]["point_i"])),
                       lambda p, c: c["row"]["columns"].update(condition_label=dictionary(c["row"]["columns"]["condition_label"])),
                       lambda p, c: c.update(ctx=dict(kind="records", columns={"Rotation1 Angle (deg)": dict(kind="constant", value=3)})),
                       lambda p, c: c.pop("seq_i"),  # It is not needed.
                       lambda p, c: (p.update(shared=c["row_i"]), c.update(row_i={"$ref": root + "shared"})),
                       lambda p, c: (p.update(shared=[LINE(-1)]), c["row"]["columns"]["condition_label"]["runs"][0].__setitem__(
                           1, {"$ref": root + "shared/0"})),
                       lambda p, c: p.update(acquisition_schedule=as_list(self.points()))):
            self.assertEqual(self.changed(change), self.names(LINE(-1)))

    def points(self):
        return planned_points([(i + 3, label, n, 1) for i, (label, n) in enumerate(self.plan)])

    def test_repeats_at_two_angles_one_after_another_and_in_turns(self):
        """``row.repeat`` stays 1. The points of one repeat, angle and row are a scan, not one entry of a column."""
        scans, table = [(2, LINE(0), 40, 4), (10, "PBackground", 6, 1), (11, "NBackground", 6, 1)], None
        expected = [(label, n) for _ in range(2) for _, label, n, repeats in scans for _ in range(repeats)]
        for turns in False, True:
            rows = planned_points(scans, (25., 65.), turns=turns)
            for stored in as_table(rows), as_list(rows):
                plan = read_plan(as_record(stored))
                self.assertEqual((plan.problem, [(x.label, x.points) for x in plan.scans]), ("", expected))
            table = table or as_table(rows)["$table"]["columns"]
        self.assertIn([52, 0], table["repeat_i"]["runs"])  # Both backgrounds and the next angle share one entry.
        self.assertEqual({"constant", "runs", "values", "records", "dictionary"},
                         {kind for kind in ("constant", "runs", "values", "records", "dictionary") if f"'{kind}'" in str(table)})

    def test_a_large_list_with_references_is_read_once(self):
        scans = [(i + 6, LINE(i), 230 + 5 * i, 4 if i in (5, 17, 28) else 1) for i in range(29)]
        rows = planned_points(scans, (25., 65.))
        self.assertGreater(len(rows), 15000)
        self.measure([(LINE(0), 7), (LINE(2), 7)])
        record = next(p for p in self.whole if p.name.endswith(".metadata.json"))
        self.show(1, partial=3)
        data = json.loads(record.read_text(encoding="utf-8"))
        data["settings"]["requested"]["executed_plan"]["acquisition_schedule"] = as_list(rows)
        record.write_text(json.dumps(data), encoding="utf-8")
        with patch("core.drr_run_records.read_plan", side_effect=read_plan) as read:
            started = perf_counter()
            self.survey()
            self.assertLess(perf_counter() - started, 10)
            for path in self.scans[1][1]:  # The measurement goes on.
                path.write_bytes(self.whole[path][0])
                self.survey()
            self.assertEqual(read.call_count, 1)
        info = record.stat()
        plan = read_run(record, info.st_size, info.st_mtime_ns).plan
        self.assertEqual((plan.problem, [(x.label, x.points) for x in plan.scans]),
                         ("", [(label, n) for _ in range(2) for _, label, n, repeats in scans for _ in range(repeats)]))

    def test_a_reference_must_lead_to_a_value_of_the_same_record(self):
        for ref, reason in ((SCHEDULE + "9/row", "leads nowhere"), (SCHEDULE + "0/none", "leads nowhere"),
                            (SCHEDULE + "1/row", "leads in a circle"), ("other.json#/row", "does not lead into this record"),
                            (5, "does not lead into this record")):
            rows = as_list(planned_points([(3, LINE(0), 5, 1)]))
            rows[1]["row"] = {"$ref": ref}
            plan = read_plan(as_record(rows))
            self.assertEqual(plan.scans, ())
            self.assertRegex(plan.problem, "column row.condition_label: .*" + reason)
        rows[1]["row"], rows[2]["row"] = {"$ref": SCHEDULE + "2/row"}, {"$ref": SCHEDULE + "1/row"}
        self.assertIn("leads in a circle", read_plan(as_record(rows)).problem)

    def test_scans_in_turns_are_saved_once_their_own_points_are_complete(self):
        self.measure([(LINE(0), 7), (LINE(2), 7), (LINE(4), 9)])

        def turns(plan, columns):
            """The first two scans alternate point by point."""
            points = self.points()
            plan["acquisition_schedule"] = as_table([dict(points[i], seq_i=n) for n, i in enumerate(
                [x for i in range(7) for x in (i, i + 7)] + list(range(14, 23)))])
        self.assertEqual(self.changed(turns), self.names(LINE(0)))  # The other has 3 of 7 points.

    def test_one_planned_scan_stored_as_constants(self):
        self.measure([(LINE(-1), 7)])
        self.assertEqual([(x.label, x.points) for x in self.plan_read().scans], self.plan)

    def plan_read(self):
        record = next(p for p in self.whole if p.name.endswith(".metadata.json"))
        return read_plan(json.loads(self.whole[record][0].decode("utf-8")))

    def test_a_plan_that_cannot_be_read_is_reported_and_nothing_is_guessed(self):
        self.measure([(LINE(-1), 7), (LINE(-12), 7), (LINE(2), 9)], hours_ago=.05)

        for change, reason, status in (
                (lambda p, c: c.pop("row_i"), "column row_i is missing", auto.UNREAD),
                (lambda p, c: c["row_i"].update(kind="other"), "column row_i is stored in an unknown way (kind 'other')", auto.UNREAD),
                (lambda p, c: c["gate_point"]["columns"]["point_total"].update(runs=[[23, 23]]), "cannot be divided", auto.UNREAD),
                (lambda p, c: c["row"]["columns"]["condition_label"].update(runs=[[7, "a"], [7, "b"], [9, "c"]]),
                 "no planned scan fits", auto.UNREAD),
                (lambda p, c: p.pop("acquisition_schedule"), "holds no planned points", auto.UNPLANNED)):
            with self.subTest(reason):
                self.assertEqual(self.changed(change), set())
                found = self.survey()
                self.assertFalse(found.files)
                self.assertEqual(found.progress, status)
                self.assertTrue(found.unread and all(reason in why for _, why in found.unread), found.unread)

    def test_the_command_shows_a_real_record_and_changes_nothing(self):
        self.measure([(LINE(-2), 7), ("pBackground", 6), ("nBackground", 5)])
        self.show(1, partial=4, status="cancelled", stopped=True)
        record = next(p for p in self.whole if p.name.endswith(".metadata.json"))
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob("*") if p.is_file()}
        lines = "\n".join(report(record))
        for text in ("column seq_i: values", "Plan: 3 scans, 18 points", f"{LINE(-2)}: planned 7, measured 7, save now: yes",
                     "pBackground: planned 6, measured 4, save now: no (Stopped after 4 of 6 points)",
                     "nBackground: planned 5, measured 0, save now: no (not begun)"):
            self.assertIn(text, lines)
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob("*") if p.is_file()})

    def test_missing_evidence_stops_only_its_own_scan(self):
        self.measure([(LINE(n), 7) for n in (0, 2, 4)])
        self.show(2, partial=2)
        both = self.names(LINE(0), LINE(2))
        self.assertEqual(self.accepted(), both)
        (_, andor, pairs) = self.scans[1][1]
        text = pairs.read_text(encoding="utf-8")
        pairs.write_text("".join(text.splitlines(True)[:-1]), encoding="utf-8")
        self.assertEqual(self.accepted(), self.names(LINE(0)))
        pairs.write_text(text, encoding="utf-8")
        andor.unlink()
        self.assertEqual(self.accepted(), self.names(LINE(0)))
        # A row that is missing in one CSV is found before anything is written.
        self.show(1, partial=2)
        for path in self.scans[0][1][:2]:
            path.write_text("".join(path.read_text(encoding="utf-8").splitlines(True)[:-1]), encoding="utf-8")
        found = self.survey()
        with self.assertRaises(ValueError):
            self.prepare(found)

    def test_a_program_that_ended_without_a_record_releases_its_last_scan(self):
        self.measure([(LINE(0), 7), (LINE(2), 7)])
        self.show(2)
        review = review_catalog(str(self.root))
        self.assertEqual({p.name for p in review.snapshot[1]}, self.names(LINE(0)))
        self.assertGreater(review.recheck, time())
        now = time()
        with patch("core.drr_quick_review.time.time", lambda: now + 900):
            self.assertEqual(self.accepted(), self.names(LINE(0), LINE(2)))
            self.show(1, partial=5)
            self.assertEqual(self.accepted(), self.names(LINE(0)))


    def test_a_file_seen_before_its_first_row_is_read_again(self):
        self.measure([(LINE(0), 7), (LINE(2), 7)])
        self.show(1)
        for path in self.scans[0][1][:2]:
            text, stamp = path.read_text(encoding="utf-8"), path.stat().st_mtime_ns
            path.write_text(text.splitlines(True)[0], encoding="utf-8")
            os.utime(path, ns=(stamp, stamp))
        self.assertEqual(self.accepted(), set())
        self.show(1, partial=2)
        self.assertEqual(self.accepted(), self.names(LINE(0)))


class ReplacementTests(Stages):
    def requested(self):
        """What the button does for every group."""
        for key in ledger.read(self.root):
            ledger.update(self.root, key, lambda e: {**e, "wanted": e.get("newer", {}), "newer": {}})

    def test_a_group_of_an_earlier_run_is_saved_again_once(self):
        dual_run(self.root, "earlier", ["TGonly"], points=7, hours_ago=5)
        self.drain()
        self.measure([("pBackground", 5), ("nBackground", 5), (LINE(0), 7)])
        self.show(1, partial=2)
        self.drain()
        self.assertEqual({frozenset(r) for r in self.results().values()}, {frozenset({"self", "self-first"})})
        self.show(3, status="completed")
        self.drain()
        self.assertEqual({frozenset(r) for k, r in self.results().items() if "TGonly" in k},
                         {frozenset({"p", "n", "self", "self-first"})})

    def test_a_hint_survives_a_new_type_and_changes_only_its_own_background(self):
        for frame in False, True:
            with self.subTest(own_frame=frame):
                sample = f"YZ900_p{1 + frame}"
                dual_run(self.root, f"scan{frame}", ["TGonly"], points=7, hours_ago=9, sample=sample)
                if frame:
                    self.drain()
                    for key, entry in ledger.read(self.root).items():
                        if sample in entry["files"][0]:
                            ledger.set_default(self.root, tuple(entry["files"]), "self-first",
                                               metadata=entry["results"]["self-first"]["metadata"])  # saved by hand
                first = dual_run(self.root, f"n1{frame}", ["nBackground"], points=5, hours_ago=20, sample=sample)
                self.drain()
                second = dual_run(self.root, f"n2{frame}", ["nBackground", "pBackground"], points=5, hours_ago=8,
                                  sample=sample, repeat="_001")
                self.drain()
                entries = [e for e in ledger.read(self.root).values() if sample in e["files"][0] and "PIXIS" in e["files"][0]]
                entry, = entries
                source = lambda kind: Path(entry["results"][kind]["source"]).name
                self.assertEqual((source("n"), source("p")), (first["nBackground", "pixis"].name, second["pBackground", "pixis"].name))
                self.assertEqual({k: Path(v).name for k, v in entry["newer"].items()}, {"n": second["nBackground", "pixis"].name})
                if frame:
                    self.assertEqual(entry["default"], "self-first")
                    continue
                ledger.set_default(self.root, tuple(entry["files"]), "p")
                kept, before = entry["results"]["p"]["metadata"], self.files()
                self.requested()
                self.drain()
                entry = ledger.read(self.root)[ledger.group_id(entry["files"])]
                self.assertEqual((source("n"), entry["results"]["p"]["metadata"], entry["default"], entry["newer"]),
                                 (second["nBackground", "pixis"].name, kept, "p", {}))
                self.assert_kept(before)

    def results(self):
        return {Path(e["files"][0]).name: {k: r.get("source", "") for k, r in e["results"].items()}
                for e in ledger.read(self.root).values()}

    def test_a_background_of_another_run_gives_way_once_after_the_run(self):
        old = dual_run(self.root, "earlier", ["nBackground"], points=5, hours_ago=5, sample="YZ900_p1", repeat="_001")
        plan = [(LINE(-2), 7), ("nBackground", 5), (LINE(0), 7)]
        paths = self.measure(plan)
        self.show(1, partial=2)
        self.drain()
        first = paths[LINE(-2), "pixis"].name
        self.assertEqual(Path(self.results()[first]["n"]).name, old["nBackground", "pixis"].name)
        before = self.files()
        self.show(2, partial=2)
        self.drain()
        self.assertEqual(Path(self.results()[first]["n"]).name, old["nBackground", "pixis"].name)
        self.show(3, status="completed")
        self.drain()
        self.assertEqual(Path(self.results()[first]["n"]).name, paths["nBackground", "pixis"].name)
        self.assert_kept(before)

    def test_a_group_a_person_chose_for_is_left_alone(self):
        dual_run(self.root, "earlier", ["nBackground"], points=5, hours_ago=5, repeat="_001")
        self.measure([(LINE(-2), 7), ("nBackground", 5), (LINE(0), 7)])
        self.show(1, partial=2)
        self.drain()
        for entry in ledger.read(self.root).values():
            ledger.set_default(self.root, tuple(entry["files"]), "n")
        kept = self.results()
        self.show(3, status="completed")
        self.drain()
        self.assertEqual({k: v for k, v in self.results().items() if k in kept}, kept)


class ReportTests(Stages):
    def test_the_first_saved_scan_of_a_running_run_is_enough_for_a_report(self):
        from core.report import automatic
        from core.report.library import ReportLibrary
        library = ReportLibrary(self.root.parent / "settings" / "report-links.json")
        automatic.set_folders(library, data=[self.root.parent])

        def refused(code):
            with self.assertRaises(automatic.NotCreated) as caught:
                automatic.create(library, str(self.root))
            self.assertEqual(caught.exception.code, code)
        self.measure([(LINE(0), 7), (LINE(2), 7)])
        self.show(1, partial=3)
        refused("old")  # Finished, but not saved yet.
        self.drain()
        with patch("core.measurement_activity.time.time", lambda: time() + 8 * 86400):
            refused("old")
        _, info, _ = automatic.create(library, str(self.root))
        self.assertEqual((info["device"], len(library.reports())), ("YZ900", 1))
        refused("linked")
        self.show(2, status="completed")
        self.drain()
        refused("linked")
        automatic.unlink(library, str(self.root))
        refused("unlinked")

    def test_an_unfinished_scan_is_not_enough(self):
        from core.measurement_activity import saved_recently
        self.measure([(LINE(0), 7), (LINE(2), 7)])
        self.show(0, partial=5, status="cancelled", stopped=True)
        self.drain()
        self.assertFalse(saved_recently(self.root))


class OtherPageTests(process.AutoSaveTests):
    """Only what is new here, with the window of the other tests."""

    def test_saving_goes_on_from_the_pl_page_with_the_sample_that_is_measured(self):
        case = Stages("run")
        other = self.root / "YZ901"
        other.mkdir()
        self.root = self.root / "YZ900"
        self.root.mkdir()
        dual_run(other, "past", ["TGonly"], hours_ago=30)
        old = time() - 30 * 3600
        for path in other.rglob("*"):
            os.utime(path, (old, old))
        case.root = self.root
        case.measure([(LINE(-2), 7), (LINE(0), 7)])
        case.show(1, partial=3)
        bridge = self.restarted(other)
        self.wait(lambda: bridge._auto_folder)
        bridge.setSourcePath(str(self.root))
        self.assertNotEqual(bridge._workflow, "drr")
        self.wait(lambda: Path(bridge._auto_folder) == self.root and len(ledger.read(self.root)) == 2
                  and bridge._auto_job is None, timeout=90)
        self.settle(bridge)
        self.assertEqual(bridge._auto_status()["text"], f"Saved 1 of 2 scans · Measuring {LINE(0)}")
        self.assertFalse(ledger.read(other))
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("Processed Data/DRR/*.dat")}
        bridge.close()
        again = self.restarted(self.root)
        self.wait(lambda: again._auto_folder)
        case.show(2, status="completed")
        self.settle(again)
        self.assertEqual(len(ledger.read(self.root)), 4, again._auto_error)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in before})

    def test_a_missing_last_folder_does_not_stop_the_sample_of_another_page(self):
        settings, self.root = self.root, self.root / "YZ900"
        self.root.mkdir()
        dual_run(self.root, "scan", ["TGonly"], points=7, hours_ago=.1)
        bridge = self.restarted(settings / "gone")
        bridge.setSourcePath(str(self.root))
        self.wait(lambda: len(ledger.read(self.root)) == 2 and bridge._auto_job is None, timeout=60)
        self.assertNotIn("not available", bridge._auto_status()["text"])


    def test_each_scan_is_saved_while_the_program_goes_on_writing(self):
        """The files grow point by point as the acquisition program writes them, seen by the running window."""
        case = Stages("run")
        case.root = self.root = self.root / "YZ900"
        self.root.mkdir()
        plan = [(LINE(-2), 7), (LINE(0), 8), (LINE(2), 9)]
        case.measure(plan, hours_ago=.05)
        case.show(0, status="running")
        for path in self.root.rglob("REF/*"):
            path.unlink()
        lines = {p: data.splitlines(True) for p, (data, _) in case.whole.items()}

        def append(path, data):
            with path.open("ab") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        bridge = self.restarted(self.root)
        self.wait(lambda: bridge._auto_folder)
        bridge._auto_timer.setInterval(20)
        saved_at = {}
        for number, (label, (pixis, andor, pairs)) in enumerate(case.scans):
            pairs.touch()
            for point in range(plan[number][1]):
                append(pairs, lines[pairs][2 * point])
                for path in (pixis, andor):  # One detector after the other.
                    if not point:
                        append(path, lines[path][0])
                        self.settle(bridge)
                    append(path, lines[path][point + 1])
                    self.settle(bridge)
                append(pairs, lines[pairs][2 * point + 1])
                self.settle(bridge)
                for entry in ledger.read(self.root).values():
                    saved_at.setdefault(Path(entry["files"][0]).name, (number, point))
                if number and not point:
                    self.assertTrue(case.names(plan[number - 1][0]) <= set(saved_at), bridge._auto_status()["text"])
        self.assertEqual(set(saved_at), case.names(LINE(-2), LINE(0)))
        self.assertEqual(set(saved_at.values()), {(1, 0), (2, 0)})
        self.assertEqual(bridge._auto_status()["text"], f"Saved 2 of 3 scans · Measuring {LINE(2)}")


for name in dir(process.AutoSaveTests):  # They run in their own module.
    if name.startswith("test_"):
        setattr(OtherPageTests, name, None)


if __name__ == "__main__":
    unittest.main()
