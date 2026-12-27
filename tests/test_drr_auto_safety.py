"""Auto Save never touches existing results and needs full evidence. Synthetic sources only."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
import errno
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QSettings

from core import drr_auto_ledger as ledger, export
from core.drr_quick_review import _validate_group, review_catalog, review_inventory
from tests.drr_dual_detector_helpers import dual_run
from tests import test_drr_auto_process as process
from ui_qt.quick import drr_auto_process as auto
from ui_qt.quick.drr_workflow import DrrRequest, export_drr

BEFORE_THIS = "d0238c38e8530e06743774401036e246a1adbce0"  # the version on the lab PCs before this one


class Case(unittest.TestCase):
    setUpClass = classmethod(process.AutoSaveTests.setUpClass.__func__)
    base_csv = process.AutoSaveTests.base_csv

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "YZ900"
        self.root.mkdir()
        self.exports = self.root / "Processed Data/DRR"
        self.settings = QSettings(str(self.root.parent / "settings.ini"), QSettings.IniFormat)
        self.skipped = {}
        trash = patch("PySide6.QtCore.QFile.moveToTrash", side_effect=AssertionError("Nothing may be recycled."))
        trash.start()
        self.addCleanup(trash.stop)

    def survey(self, **kwargs):
        return auto.survey(str(self.root), **{**dict(since=0., backlog=False, skipped=self.skipped), **kwargs})

    def prepare(self, found=None):
        found = found or self.survey()
        request = DrrRequest((), y_axis="tg", experiment_folder=str(self.root))
        prepared = auto.prepare(str(self.root), request, found.files, found.snapshot)
        return prepared, auto.display_params(self.settings, prepared)

    def drain(self, limit=12):
        """Process group after group as the timer does."""
        for _ in range(limit):
            found = self.survey()
            if not found.files:
                return found
            auto.save(*self.prepare(found))
        self.fail(f"{found.files} is processed again and again")

    def by_hand(self, prepared, params, index=0, **changes):
        """Save one map as a person does, and tell the ledger as the window does."""
        kind, _, product = prepared.results[index]
        raw, second = params[index]
        outputs = export_drr(product, folder=str(self.root), raw_params=replace(raw, **changes), second_params=second,
                             view="raw")
        name = outputs["raw_dat"].with_suffix(".metadata.json").name
        ledger.set_default(self.root, prepared.files, kind, metadata=[name])
        return name

    def files(self):
        return {p: p.read_bytes() for p in self.exports.iterdir() if not p.name.startswith(".")}

    def assert_kept(self, before):
        self.assertEqual({p: p.read_bytes() for p in before if p.is_file()}, before)

    def entry(self, files):
        return ledger.read(self.root)[ledger.group_id(files)]


class NothingIsReplacedTests(Case):
    def test_a_measured_reference_changes_only_the_default(self):
        dual_run(self.root, "scan", ["TGonly"], hours_ago=2)
        self.drain()
        before = self.files()
        dual_run(self.root, "bn", ["BNbackground"])
        self.drain()
        self.assert_kept(before)
        for entry in ledger.read(self.root).values():
            self.assertEqual((entry["default"], set(entry["results"])), ("bn", {"bn", "self", "self-first"}))
        # A report shows the measured background, not the frames it replaced.
        from core.report.catalog import collect
        self.assertEqual({m["drr_background"] for m in collect(self.root, every_background=True)}, {"BN"})

    def test_an_old_manual_entry_without_ownership_is_manual_as_a_whole(self):
        entry = dict(files=["a.csv"], results=dict(self=dict(metadata=["last"]), bn=dict(metadata=["bn"])),
                     default="bn", manual=True, complete=True)
        ledger.update(self.root, "g", lambda _: entry)
        self.assertEqual(ledger.owned(ledger.read(self.root)["g"]), {"last", "bn"})
        self.assertFalse(ledger.automatic(self.root))

    def test_choosing_an_automatic_result_does_not_claim_it(self):
        path = dual_run(self.root, "scan", ["TGonly"])["TGonly", "pixis"]
        dual_run(self.root, "bn", ["BNbackground"], hours_ago=.5)
        self.drain()
        files = [path.relative_to(self.root).as_posix()]
        entry = ledger.set_default(self.root, files, "bn")
        self.assertTrue(entry["manual"])
        self.assertTrue(set(entry["results"]["bn"]["metadata"]) <= ledger.automatic(self.root))

    def test_a_manual_save_during_preparation_wins_and_is_never_rewritten(self):
        dual_run(self.root, "scan", ["TGonly"])
        prepared, params = self.prepare()
        name = self.by_hand(prepared, params, cmap="jet")
        before = self.files()
        self.assertIsNone(auto.save(prepared, params))  # Prepared without knowing that choice.
        self.assert_kept(before)
        self.assertEqual(self.files(), before)
        self.drain()
        self.assert_kept(before)
        self.assertNotIn(name, ledger.automatic(self.root))
        entry = self.entry(prepared.files)
        self.assertEqual((entry["default"], entry["own"]), ("self", [name]))

    def test_an_automatic_save_never_reuses_an_equal_manual_result(self):
        dual_run(self.root, "scan", ["TGonly"])
        prepared, params = self.prepare()
        _, _, product = prepared.results[0]
        manual = export_drr(product, folder=str(self.root), raw_params=params[0][0], second_params=params[0][1], view="pair")
        before = self.files()
        for _ in range(2):
            outputs = export_drr(product, folder=str(self.root), raw_params=params[0][0], second_params=params[0][1],
                                 view="pair", fresh=True)
            self.assertFalse(set(outputs.values()) & set(manual.values()))
        self.assert_kept(before)
        # A wide picture shares the new DAT, not an older one.
        raw, second = (replace(p, png_width_scale=1.5) for p in params[0])
        outputs = export_drr(product, folder=str(self.root), raw_params=raw, second_params=second, view="pair", fresh=True)
        self.assertTrue(outputs["raw_png_wide"].is_file())
        self.assertTrue(outputs["raw_png_wide"].name.startswith(outputs["raw_dat"].stem))
        self.assert_kept(before)

    def test_a_manual_save_between_two_automatic_ones_keeps_its_place(self):
        dual_run(self.root, "scan", ["TGonly"])
        prepared, params = self.prepare()
        names = []

        def export(product, **kwargs):
            if not names:
                names.append(self.by_hand(prepared, params, cmap="jet"))
            return export_drr(product, **kwargs)
        with patch("ui_qt.quick.drr_workflow.export_drr", side_effect=export):
            entry, _, _ = auto.save(prepared, params)
        self.assertIn(names[0], entry["results"]["self"]["metadata"])
        self.assertNotIn(names[0], entry.get("superseded", ()))
        self.assertEqual((entry["default"], entry["manual"], entry["own"]), ("self", True, names))

    def test_a_lock_that_cannot_be_opened_is_busy_not_free(self):
        dual_run(self.root, "scan", ["TGonly"])
        lease = ledger.FolderLease()
        with patch.object(Path, "open", side_effect=PermissionError("locked")), self.assertRaises(OSError):
            lease.hold(str(self.root), create=True)
        self.assertTrue(lease.hold(str(self.root), create=True))
        lease.release()

    def test_a_drive_without_locks_stops_auto_save_with_a_reason(self):
        dual_run(self.root, "scan", ["TGonly"])
        target = "msvcrt.locking" if os.name == "nt" else "fcntl.flock"
        for code, held in ((errno.EACCES, True), (errno.EAGAIN, True), (errno.ENOLCK, False), (errno.EINVAL, False)):
            with self.subTest(code), patch(target, side_effect=OSError(code, "lock")):
                if held:
                    self.assertIs(ledger.FolderLease().hold(str(self.root), create=True), False)
                else:
                    with self.assertRaisesRegex(OSError, "does not lock files. Save by hand here"):
                        auto._leased_survey(ledger.FolderLease(), str(self.root), since=0., backlog=False, skipped={})
        self.assertFalse(list(self.root.rglob("*.dat")))

    def need_links(self):
        """Skip where this Windows user may not create symbolic links. Any other error is a failure."""
        probe = self.root / "link probe"
        try:
            probe.symlink_to("missing")
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            self.skipTest("Windows does not let this user create symbolic links (WinError 1314).")
        probe.unlink()

    def save_while_a_name_is_taken(self, step, ending, width, take, kept):
        """``take`` gives a name of the result to another program right before it is used."""
        real, stem = export._promote, export._unique_result_stem
        dual_run(self.root, f"scan{step}", ["TGonly"], sample=f"YZ900_p{step}")
        prepared, _ = self.prepare()
        params = auto.display_params(self.settings, prepared, width=width)
        foreign = []

        def write(path):
            if not foreign:
                foreign.append(path)
                take(path)

        def promote(temporary, path, exclusive):
            self.assertTrue(exclusive)
            if path.name.endswith(ending):
                write(path)
            real(temporary, path, exclusive)

        def choose(folder, base, suffixes):
            name = stem(folder, base, suffixes)
            if ending in ("chosen", "link"):
                write(folder / f"{name}.dat")
            return name
        with patch.object(export, "_promote", promote), patch.object(export, "_unique_result_stem", choose):
            entry, paths, errors = auto.save(prepared, params)
        path, = foreign
        self.assertEqual((entry["complete"], errors), (True, ()))
        self.assertTrue(kept(path))
        self.assertNotIn(path, paths)
        self.assertNotIn(path.name, ledger.automatic(self.root))
        for name in (n for r in entry["results"].values() for n in r["metadata"]):
            self.assertEqual(len(ledger.outputs_of(self.root, name)), 3 if width == 1. else 4)
            self.assertNotIn(path, ledger.outputs_of(self.root, name))
        self.drain()

    def test_files_written_meanwhile_by_another_program_are_kept(self):
        """At any moment and for any of the files, also for a link to a missing file."""
        step = 0
        for width in 1., 1.5:
            for ending in ".dat", "_Self.png", f"_{width}x.png", ".metadata.json", "chosen", "link":
                if ending == f"_{width}x.png" and width == 1.:
                    continue
                step += 1
                with self.subTest(ending=ending, width=width):
                    if ending == "link":
                        self.need_links()
                        self.save_while_a_name_is_taken(step, ending, width, lambda p: p.symlink_to("missing"), Path.is_symlink)
                    else:
                        self.save_while_a_name_is_taken(step, ending, width, lambda p: p.write_bytes(b"by hand"),
                                                        lambda p: p.read_bytes() == b"by hand")

    def test_a_simulated_link_to_a_missing_file_keeps_its_name(self):
        """The same without the right to create links: the system reports the name as taken, but no file is there."""
        lexists = os.path.lexists
        for step, width in enumerate((1., 1.5), 1):
            with self.subTest(width=width):
                taken, refused, seen = set(), [], []

                def creating(real):
                    def create(source, target, *args, **kwargs):
                        if Path(target) in taken:
                            refused.append(Path(target))
                            raise FileExistsError(errno.EEXIST, "exists", str(target))
                        return real(source, target, *args, **kwargs)
                    return create

                def listed(path):
                    if Path(path) in taken:
                        seen.append(Path(path))
                        return True
                    return lexists(path)
                # Windows creates a new file by renaming, the others by a hard link.
                with patch("os.rename", creating(os.rename)), patch("os.link", creating(os.link)), \
                        patch("os.path.lexists", listed):
                    self.save_while_a_name_is_taken(step, "link", width, taken.add, lambda p: not lexists(p))
                self.assertEqual(refused, list(taken))  # Tried once, then another name was chosen.
                self.assertIn(refused[0], seen)

    def test_a_new_file_is_only_created_also_without_hard_links(self):
        path, other = self.root / "a.dat", self.root / "b.tmp"
        for links in True, False:
            with self.subTest(links=links), patch("os.link", **({"wraps": os.link} if links else {
                    "side_effect": OSError(errno.ENOTSUP, "no links")})):
                other.write_text("new", encoding="utf-8")
                export._promote(other, path, True)
                self.assertEqual((path.read_text(encoding="utf-8"), other.exists()), ("new", False))
                other.write_text("other", encoding="utf-8")
                with self.assertRaises(FileExistsError):
                    export._promote(other, path, True)
                self.assertEqual(path.read_text(encoding="utf-8"), "new")
                path.unlink()


class EvidenceTests(Case):
    def accepted(self):
        catalog = review_catalog(self.root).snapshot[1]
        good = set()
        for path in catalog:
            try:
                _validate_group((path,), catalog)
                good.add(path)
            except ValueError:
                pass
        return good

    def reasons(self):
        return " ".join(reason for _, reason in review_catalog(self.root).skipped)

    def pair(self):
        path, = self.root.rglob("*_pairs.jsonl")
        return path, [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def rewrite(self, path, rows):
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def cut(self, paths, rows):
        for path in paths.values():
            path.write_text("\n".join(path.read_text(encoding="utf-8").splitlines()[:rows + 1]) + "\n", encoding="utf-8")

    def test_every_missing_or_contradicting_record_waits(self):
        def other_run(pair, rows, record, data, paths):
            self.rewrite(pair, [{**r, "run_id": "unrelated"} for r in rows])

        def reopened(pair, rows, record, data, paths):
            self.rewrite(pair, [*rows, rows[-2]])

        def no_count(pair, rows, record, data, paths):
            data["result"]["summary"] = data["summary"] = {}
            record.write_text(json.dumps(data), encoding="utf-8")

        def wrong_count(pair, rows, record, data, paths):
            data["result"]["summary"]["completed_points"] = data["summary"]["completed_points"] = 22
            record.write_text(json.dumps(data), encoding="utf-8")

        def partner_unlisted(pair, rows, record, data, paths):
            data["files"] = [f for f in data["files"] if "InGaAs.csv" not in f["path"]]
            record.write_text(json.dumps(data), encoding="utf-8")

        cases = dict(other_run=(other_run, "another scan"), reopened=(reopened, "1 unfinished point"),
                     no_count=(no_count, "no point count"), wrong_count=(wrong_count, "reports 22 points"),
                     no_pairs=(lambda pair, *_: pair.unlink(), "pair record of this scan is missing"),
                     no_record=(lambda p, r, record, *_: record.unlink(), "No experiment record lists this file"),
                     no_partner=(lambda *a: a[-1]["TGonly", "andor_ingaas"].unlink(), "other detector"),
                     partner_unlisted=(partner_unlisted, ""))
        for name, (damage, reason) in cases.items():
            with self.subTest(name):
                paths = dual_run(self.root, "scan", ["TGonly"], hours_ago=3)
                self.assertEqual(self.accepted(), set(paths.values()))
                pair, rows = self.pair()
                record, = self.root.rglob("*.experiment.metadata.json")
                damage(pair, rows, record, json.loads(record.read_text(encoding="utf-8")), paths)
                self.assertEqual(self.accepted(), set())
                self.assertIn(reason, self.reasons())
                self.assertFalse(self.survey().files)

    def test_a_missing_row_of_one_detector_stops_both(self):
        paths = dual_run(self.root, "scan", ["TGonly"])
        self.cut({k: p for k, p in paths.items() if k[1] == "andor_ingaas"}, 20)
        self.assertEqual(self.accepted(), set())

    def test_a_running_repeat_never_borrows_the_earlier_record(self):
        dual_run(self.root, "old", ["TGonly"], hours_ago=5)
        for partial in False, True:
            with self.subTest(partial=partial):
                paths = dual_run(self.root, "new", ["TGonly"], status="running", points=31 if partial else 21)
                if partial:  # Exactly as many points as the earlier experiment had.
                    self.cut(paths, 21)
                    pair, rows = self.pair()
                    self.rewrite(pair, rows[:42])
                self.assertEqual(self.accepted(), set())
                self.assertFalse(self.survey().files)
        (self.root / "Initial Data/new.experiment.metadata.json").unlink()
        self.assertEqual(self.accepted(), set())

    def test_an_old_file_event_never_confirms_a_repeat(self):
        paths = dual_run(self.root, "scan", ["TGonly"], status="running")
        log, = self.root.rglob("*.events.jsonl")
        path = paths["TGonly", "pixis"]
        common = dict(file_id="1", run_id="old", experiment_id="old", utc="2026-01-01T00:00:00Z",
                      output=dict(file="REF/" + path.name))
        self.rewrite(log, [dict(common, event="file_started"), dict(common, event="file_completed", csv_rows=21)])
        self.assertEqual(self.accepted(), set())

    def test_a_repeat_that_starts_before_the_export_stops_it(self):
        paths = dual_run(self.root, "old", ["TGonly"], hours_ago=5)
        prepared, params = self.prepare()
        # The partner changed. The exported file itself did not.
        other = next(p for p in paths.values() if p.relative_to(self.root).as_posix() not in prepared.files)
        other.write_text(other.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        self.assertIsNone(auto.save(prepared, params))
        self.assertFalse(list(self.root.rglob("*.dat")))
        self.assertFalse(ledger.read(self.root))

    def test_single_detector_files_without_records_keep_the_quiet_rule(self):
        path = dual_run(self.root, "scan", ["TGonly"], record=False, pairs=False)["TGonly", "pixis"]
        for other in self.root.rglob("*InGaAs.csv"):
            other.unlink()
        self.assertEqual(self.accepted(), set())  # Its columns come from the paired writer.
        path.write_text(path.read_text(encoding="utf-8").replace("backend", "station", 1), encoding="utf-8")
        os.utime(path, (time() - 3600,) * 2)
        self.assertEqual(self.accepted(), {path})


    def test_dual_detector_files_never_use_a_simpler_rule(self):
        """Nothing beside them, a damaged header or an incomplete pair record: they wait."""
        def no_records(paths, pair, rows):
            for path in (self.root / "Initial Data").rglob("*"):
                if path.is_file() and path.suffix != ".csv":
                    path.unlink()

        def replaced(old, new, detector="pixis"):
            def damage(paths, pair, rows):
                path = paths["TGonly", detector]
                path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
            return damage

        def without_records(damage):
            return lambda *args: (damage(*args), no_records(*args))

        def row(change):
            def damage(paths, pair, rows):
                change(rows[-1])
                self.rewrite(pair, rows)
            return damage

        def cut(detector, change):
            def damage(paths, pair, rows):
                path = paths["TGonly", detector]
                path.write_text(change(path.read_text(encoding="utf-8")), encoding="utf-8")
            return damage

        def short(text):
            return text.rsplit(",", 40)[0] + "\n"
        cases = dict(
            no_records=no_records, no_run_column=without_records(replaced("run_id", "id")),
            no_point_column=without_records(replaced("point_id", "point")),
            no_detector=replaced(",andor_ingaas,", ",,", "andor_ingaas"),
            pair_without_run=row(lambda r: r.pop("run_id")), pair_without_detectors=row(lambda r: r.pop("detectors")),
            pair_with_one_detector=row(lambda r: r["detectors"].popitem()),
            **{f"{name}_{d}": cut(d, change) for d in ("pixis", "andor_ingaas") for name, change in (
                ("short_row", short), ("empty_cell", lambda t: t.rsplit(",", 1)[0] + ",\n"), ("open_row", str.rstrip))})
        for name, damage in cases.items():
            with self.subTest(name):
                paths = dual_run(self.root, "scan", ["TGonly"], hours_ago=30)
                self.assertEqual(self.accepted(), set(paths.values()))
                damage(paths, *self.pair())
                for path in paths.values():
                    os.utime(path, (time() - 86400,) * 2)
                self.assertFalse(self.accepted())

    def test_an_old_file_event_never_confirms_a_repeat_right_after_it(self):
        for gap in 2, 10:
            with self.subTest(gap=gap):
                paths = dual_run(self.root, "scan", ["TGonly"], status="running")
                path = paths["TGonly", "pixis"]
                first = datetime.fromisoformat(path.read_text(encoding="utf-8").splitlines()[1].split(",")[3])
                common = dict(file_id="1", run_id="old", experiment_id="old", output=dict(file="REF/" + path.name))
                self.rewrite(self.root / "Initial Data/old.experiment.events.jsonl", [
                    dict(common, event="file_started", utc=(first - timedelta(minutes=9)).isoformat()),
                    dict(common, event="file_completed", csv_rows=21, utc=(first - timedelta(seconds=gap)).isoformat())])
                os.utime(path, (first.timestamp() + 45,) * 2)
                self.assertFalse(self.accepted())

    def reason(self, path):
        return dict(review_catalog(self.root).skipped).get(path.relative_to(self.root).as_posix(), "")

    def test_a_repeat_numbered_before_the_detector_has_its_own_records(self):
        """ABC_001_PIXIS.csv, ABC_001_Andor_InGaAs.csv and ABC_001_pairs.jsonl, under a new experiment id."""
        for named in True, False:  # With and without the CSV names in the pair records.
            with self.subTest(named=named):
                first = dual_run(self.root, "first", ["TGonly"], hours_ago=5)
                again = dual_run(self.root, "second", ["TGonly"], repeat="_001", points=31)
                pair, = self.root.rglob("*_001_pairs.jsonl")
                old, = set(self.root.rglob("*_pairs.jsonl")) - {pair}
                if not named:
                    for path in pair, old:
                        rows = list(map(json.loads, path.read_text(encoding="utf-8").splitlines()))
                        for detector in (d for r in rows for d in r.get("detectors", {}).values()):
                            del detector["file"]
                        self.rewrite(path, rows)
                self.assertTrue(all("_001_" in p.name for p in again.values()))
                self.assertEqual(self.accepted(), {*first.values(), *again.values()})
                rows = pair.read_text(encoding="utf-8")
                pair.unlink()  # The record of the other run never stands in.
                self.assertEqual(self.accepted(), set(first.values()))
                self.assertIn("pair record of this scan is missing", self.reasons())
                pair.write_text(old.read_text(encoding="utf-8"), encoding="utf-8")
                self.assertEqual(self.accepted(), set(first.values()))
                self.assertIn("its run_id differs from the CSV", self.reasons())
                pair.write_text(rows, encoding="utf-8")
                old.unlink()
                self.assertEqual(self.accepted(), set(again.values()))

    def test_a_scan_in_numbered_csvs_alone_is_complete(self):
        """ABC_PIXIS_002.csv holds the whole scan when ABC_PIXIS.csv existed before."""
        for repeat in "", "_001":
            with self.subTest(repeat=repeat):
                paths = dual_run(self.root, "scan" + repeat, ["TGonly"], repeat=repeat)
                pair = next(p for p in self.root.rglob("*_pairs.jsonl") if ("_001_" in p.name) == bool(repeat))
                record = self.root / f"Initial Data/scan{repeat}.experiment.metadata.json"
                moved = set()
                for path in paths.values():
                    new = path.with_name(path.stem + "_002.csv")
                    os.replace(path, new)
                    moved.add(new)
                    for text in pair, record:
                        text.write_text(text.read_text(encoding="utf-8").replace(
                            json.dumps(path.name)[1:-1], json.dumps(new.name)[1:-1]), encoding="utf-8")
                    # A file of that name from another program, without any record of its own.
                    path.write_text("Vbg,Vtg,700,701\n0,0,1,1\n", encoding="utf-8")
                self.assertTrue(moved <= self.accepted())

    def test_one_part_of_a_split_scan_is_never_the_whole(self):
        """ABC_PIXIS.csv and ABC_PIXIS_002.csv after the wavelength axis changed, also in a repeat."""
        for repeat in "", "_001":
            with self.subTest(repeat=repeat):
                dual_run(self.root, "scan" + repeat, ["TGonly"], repeat=repeat, split=12)
                self.assertEqual(len(list(self.root.rglob(f"*TGonly{repeat}_[PA]*.csv"))), 4)
                self.assertFalse(self.accepted())
                for path in self.root.rglob("*.csv"):
                    self.assertIn("split over several CSV files", self.reason(path))
                self.assertFalse(self.survey().files)

    def test_a_replaced_sibling_never_hides_that_a_scan_lost_its_end(self):
        """Both TG CSVs and their pair record hold 90 of 151 points. The experiment had 302."""
        for replaced in "one CSV", "whole scan", "running scan", "same points", "nothing", "numbered repeat":
            for points in 90, 151:
                with self.subTest(replaced=replaced, points=points):
                    folder = self.root / f"{replaced} {points}".replace(" ", "_")
                    first = dual_run(folder, "first", ["TGonly", "BGonly"], points=151, hours_ago=5)
                    for path in folder.rglob("*TGonly*"):
                        rows = path.read_text(encoding="utf-8").splitlines()
                        path.write_text("\n".join(rows[:2 * points if path.suffix == ".jsonl" else points + 1]) + "\n",
                                        encoding="utf-8")
                    if replaced == "one CSV":
                        other = dual_run(self.root / "other", "second", ["BGonly"], points=101)
                        first["BGonly", "pixis"].write_bytes(other["BGonly", "pixis"].read_bytes())
                    elif replaced != "nothing":
                        dual_run(folder, "second", ["BGonly"], points=151 if replaced == "same points" else 101,
                                 status="running" if replaced == "running scan" else "completed",
                                 repeat="_001" if replaced == "numbered repeat" else "")
                    review = review_catalog(folder)
                    accepted = {p for (scan, _), p in first.items() if scan == "TGonly"} & set(review.snapshot[1])
                    # The total is only confirmed while every pair record of the experiment is still its own.
                    confirmed = points == 151 and replaced in ("one CSV", "nothing", "numbered repeat")
                    self.assertEqual(len(accepted), 2 if confirmed else 0)
                    if not confirmed:
                        reasons = {reason for name, reason in review.skipped if "TGonly" in name}
                        self.assertEqual(len(reasons), 1)
                        self.assertIn("reports 302 points, its pair records hold 241" if replaced in (
                            "one CSV", "nothing", "numbered repeat") else "total of 302 points cannot be confirmed", *reasons)

    def test_a_damaged_record_of_one_scan_stops_its_experiment(self):
        dual_run(self.root, "first", ["TGonly", "BGonly"], hours_ago=5)
        pair = next(p for p in self.root.rglob("*_pairs.jsonl") if "BGonly" in p.name)
        self.rewrite(pair, list(map(json.loads, pair.read_text(encoding="utf-8").splitlines()))[:-1])
        self.assertFalse(self.accepted())


class RetryTests(Case):
    def failing(self, *endings, error=PermissionError):
        """The first DAT with each of these names cannot be written."""
        real, left = export._promote, list(endings)

        def promote(temporary, path, exclusive):
            for ending in left:
                if path.name.endswith(ending + ".dat"):
                    left.remove(ending)
                    raise error("busy")
            real(temporary, path, exclusive)
        return patch.object(export, "_promote", promote)

    def dats(self):
        return sorted(p.name for p in self.exports.glob("*.dat"))

    def test_only_the_failed_map_is_saved_again(self):
        """The D2E of the default, of the other frame, of both, or the DR/R map itself."""
        cases = ["Self_d2E"], ["First_d2E"], ["Self_d2E", "First_d2E"], ["Self"], ["Self", "Self_d2E"]
        for number, endings in enumerate(cases):
            with self.subTest(endings):
                dual_run(self.root, f"scan{number}", ["TGonly"], sample=f"YZ900_p{number}")
                for detector in range(2):
                    before = len(self.dats())
                    prepared, params = self.prepare()
                    with self.failing(*endings):
                        try:
                            entry, _, errors = auto.save(prepared, params)
                            self.assertTrue(errors and not entry["complete"])
                        except ValueError:
                            self.assertEqual(len(endings), 2)
                    kept = self.files()
                    # Both frames are written by this program, whatever is missing.
                    self.assertTrue({p.name for p in kept if p.name.endswith(".metadata.json")} <= ledger.automatic(self.root))
                    self.assertFalse({n for e in ledger.read(self.root).values() for n in ledger._part_names(e)}
                                     - ledger.alternates(self.root))  # Reports and history wait for the whole background.
                    found = self.survey()
                    self.assertEqual(found.files, prepared.files)
                    entry, _, errors = auto.save(*self.prepare(found))
                    self.assertEqual((entry["complete"], entry["default"], set(entry["results"]), errors, "parts" in entry),
                                     (True, "self", {"self", "self-first"}, (), False))
                    self.assertEqual(len(self.dats()) - before, 4, self.dats())  # Nothing was written twice.
                    self.assert_kept(kept)
                self.assertFalse(self.survey().files)

    def test_a_failed_default_reference_is_added_beside_the_others(self):
        dual_run(self.root, "scan", ["TGonly", "nBackground", "pBackground"], points=dict(
            TGonly=21, nBackground=9, pBackground=9))
        for _ in range(2):
            prepared, params = self.prepare()
            default = prepared.results[0][0]
            before = len(self.dats())
            with self.failing("d2E"):
                entry, _, _ = auto.save(prepared, params)
            self.assertEqual((entry["missing"], entry["default"] == default), ([default], False))
            kept = self.files()
            entry, _, _ = auto.save(*self.prepare())
            self.assertEqual((entry["complete"], entry["default"], set(entry["results"])), (True, default, {"n", "p"}))
            self.assertEqual(len(self.dats()) - before, 4)
            self.assert_kept(kept)
        self.assertFalse(self.survey().files)

    def test_a_save_ended_between_two_maps_continues_with_the_second(self):
        class Killed(BaseException):
            pass
        dual_run(self.root, "scan", ["TGonly"])
        prepared, params = self.prepare()
        # Without ``finish``, as after the process ended.
        with self.failing("d2E", error=Killed), patch.object(ledger, "finish"), self.assertRaises(Killed):
            auto.save(prepared, params)
        kept = self.files()
        self.assertEqual(len(self.dats()), 1)
        found = self.survey()
        self.assertEqual(found.files, prepared.files)
        entry, _, _ = auto.save(*self.prepare(found))
        self.assertTrue(entry["complete"] and not entry["manual"])
        self.assertEqual((len(self.dats()), "own" in entry and entry["own"]), (4, False))
        self.assert_kept(kept)

    def test_a_finished_map_is_not_used_after_the_measurement_changed(self):
        dual_run(self.root, "scan", ["TGonly"], hours_ago=5)
        with self.failing("Self_d2E", "First_d2E"), self.assertRaises(ValueError):
            auto.save(*self.prepare())
        kept = self.files()
        dual_run(self.root, "again", ["TGonly"], points=31)
        entry, _, _ = auto.save(*self.prepare())
        self.assertTrue(entry["complete"])
        self.assertTrue(set(entry["superseded"]) and not set(entry["superseded"])
                        & {n for r in entry["results"].values() for n in r["metadata"]})
        self.assertEqual(len(self.dats()), 6)
        self.assert_kept(kept)

    def test_a_reference_that_does_not_fit_is_explained(self):
        def measured(path, **changes):
            text = path.read_text(encoding="utf-8")
            for old, new in changes.values():
                self.assertIn(old, text)
                text = text.replace(old, new)
            path.write_text(text, encoding="utf-8")

        def sweep(path):
            head, *rows = path.read_text(encoding="utf-8").splitlines()
            cells = [row.split(",") for row in rows]
            path.write_text("\n".join([head, *(",".join([*c[:8], *[str(i)] * 4, *c[12:]]) for i, c in enumerate(cells))]) + "\n",
                            encoding="utf-8")
        cases = dict(
            exposure=(lambda p: measured(p, x=(",80.0,", ",160.0,")), "Exposure 160 ms instead of 80 ms."),
            center=(lambda p: measured(p, x=(",760.0,", ",750.0,")), "Center wavelength 750 nm instead of 760 nm."),
            averages=(lambda p: measured(p, x=(",500.0,4,", ",500.0,8,")), "Number of averages 8 instead of 4."),  # Andor
            sweep=(sweep, "Its gate voltages change during the measurement."))
        for number, (name, (change, reason)) in enumerate(cases.items()):
            with self.subTest(name):
                paths = dual_run(self.root, name, ["TGonly", "nBackground", "pBackground"], sample=f"YZ900_p{number}",
                                 points=dict(TGonly=21, nBackground=9, pBackground=9))
                detector = "andor_ingaas" if name == "averages" else "pixis"  # PIXIS stores means. Their number is free.
                path = paths["nBackground", detector]
                change(path)
                rows = self.drain().skipped
                source = path.relative_to(self.root).as_posix()
                self.assertEqual([x for x in rows if x[0] == source], [
                    (source, f"Not used as a background for {paths['TGonly', detector].name}: {reason}")])
                self.assertEqual(len(rows), number + 1)  # The other detector and other spots are not concerned.
                self.assertEqual(set(self.entry([paths["TGonly", detector].relative_to(self.root).as_posix()])["results"]), {"p"})
        # The reason is recorded: it is shown again after a restart, and gone with its cause.
        self.assertEqual(self.survey().skipped, rows)
        path.unlink()
        self.assertNotIn(source, [x[0] for x in self.survey().skipped])

    def test_a_reference_measured_later_that_does_not_fit_is_explained(self):
        dual_run(self.root, "scan", ["TGonly"], hours_ago=3)
        self.assertFalse(self.drain().skipped)
        before = self.files()
        path = dual_run(self.root, "n", ["nBackground"], points=9)["nBackground", "pixis"]
        path.write_text(path.read_text(encoding="utf-8").replace(",80.0,", ",160.0,"), encoding="utf-8")
        rows = self.drain().skipped
        self.assertEqual([x[0] for x in rows], [path.relative_to(self.root).as_posix()])
        self.assertIn("Exposure 160 ms instead of 80 ms.", rows[0][1])
        self.assert_kept(before)

    def test_a_missing_frame_is_unfinished_and_added_later(self):
        dual_run(self.root, "scan", ["TGonly"])
        prepared, params = self.prepare()

        def export(product, **kwargs):
            if product.request.background_mode == "self-first":
                raise PermissionError("locked")
            return export_drr(product, **kwargs)
        with patch("ui_qt.quick.drr_workflow.export_drr", side_effect=export):
            entry, _, errors = auto.save(prepared, params)
        self.assertTrue(errors)
        self.assertEqual((entry["complete"], entry["frames"], entry["missing"]), (False, False, ["self-first"]))
        self.assertFalse(entry.get("seen"))
        before = self.files()
        found = self.survey()
        self.assertEqual(found.files, prepared.files)
        entry, _, _ = auto.save(*self.prepare(found))
        self.assertEqual((entry["complete"], set(entry["results"]), entry["default"], entry["missing"]),
                         (True, {"self", "self-first"}, "self", []))
        self.assert_kept(before)
        self.assertEqual(len(self.files()) - len(before), 6)  # Only the missing frame: DAT, PNG, metadata of two maps.

    def test_a_background_that_keeps_failing_writes_nothing_twice(self):
        dual_run(self.root, "scan", ["TGonly"])
        dual_run(self.root, "bn", ["BNbackground"], hours_ago=.5)
        from ui_qt.quick import drr_review
        real = drr_review._preview_product

        def failing(request, choice, *args, **kwargs):
            if choice.kind == "bn":
                raise PermissionError("locked")
            return real(request, choice, *args, **kwargs)
        found = self.survey()
        with patch.object(drr_review, "_preview_product", failing):
            entry, _, _ = auto.save(*self.prepare(found))
            before = self.files()
            self.assertEqual((entry["default"], entry["missing"]), ("self", ["bn"]))
            for _ in range(2):
                again = self.survey()
                self.assertEqual(again.files, found.files)
                auto.save(*self.prepare(again))
            self.assertEqual(self.files(), before)
        entry, _, _ = auto.save(*self.prepare(self.survey()))
        self.assertEqual((entry["default"], entry["complete"], entry["missing"]), ("bn", True, []))
        self.assert_kept(before)

    def test_an_interrupted_save_continues_with_the_missing_frame(self):
        from core.load_cancellation import LoadCancelled
        dual_run(self.root, "scan", ["TGonly"])
        prepared, params = self.prepare()
        calls = []

        def export(product, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise LoadCancelled()
            return export_drr(product, **kwargs)
        with patch("ui_qt.quick.drr_workflow.export_drr", side_effect=export), self.assertRaises(LoadCancelled):
            auto.save(prepared, params)
        before = self.files()
        found = self.survey()
        self.assertEqual(found.files, prepared.files)
        auto.save(*self.prepare(found))
        self.assertEqual(len(self.files()), 2 * len(before))
        self.assert_kept(before)

    def test_a_failed_group_is_tried_again_later_or_after_a_change(self):
        dual_run(self.root, "scan", ["TGonly"])
        found = self.survey()
        key = ledger.group_id(found.files)
        self.skipped[key] = found.signature, time() + 60
        second = self.survey()
        self.assertNotIn(second.files, ((), found.files))
        self.skipped[ledger.group_id(second.files)] = second.signature, time() + 90
        waiting = self.survey()
        self.assertFalse(waiting.files)
        self.assertAlmostEqual(waiting.recheck, time() + 60, delta=5)
        self.skipped[key] = found.signature, time() - 1
        self.assertEqual(self.survey().files, found.files)
        # Any repaired companion file counts, not only the CSV.
        self.skipped[key] = found.signature, time() + 60
        pair, = self.root.rglob("*_pairs.jsonl")
        os.utime(pair, (time() - 50,) * 2)
        self.assertTrue(self.survey().files)

    def test_a_locked_record_or_csv_is_read_again(self):
        dual_run(self.root, "scan", ["TGonly"])
        opened, read = Path.open, Path.read_text
        for suffix in "_pairs.jsonl", ".experiment.metadata.json", ".csv":
            with self.subTest(suffix):
                from core import drr_run_records as records
                records._GROWING.clear()
                for cached in records.read_run, records.read_pairs, records.read_head:
                    cached.cache_clear()

                def locked(real):
                    def call(path, *args, **kwargs):
                        if path.name.endswith(suffix):
                            raise PermissionError("in use")
                        return real(path, *args, **kwargs)
                    return call
                with patch.object(Path, "open", locked(opened)), patch.object(Path, "read_text", locked(read)):
                    review = review_catalog(self.root)
                    self.assertFalse(review.snapshot[1])
                    self.assertLess(review.recheck, time() + 120)
                self.assertEqual(len(review_catalog(self.root).snapshot[1]), 2)

    def test_a_locked_reference_postpones_the_group(self):
        dual_run(self.root, "scan", ["TGonly"])
        reference = dual_run(self.root, "bn", ["BNbackground"], hours_ago=.5)
        found = self.survey()
        from core import drr_quick_review as review
        review._profile.cache_clear()
        real = review.inspect_csv_gate_profile

        def locked(path, **kwargs):
            if Path(path) in reference.values():
                raise PermissionError("in use")
            return real(path, **kwargs)
        with patch.object(review, "inspect_csv_gate_profile", locked), self.assertRaises(OSError):
            self.prepare(found)
        self.drain()
        self.assertEqual({e["default"] for e in ledger.read(self.root).values()}, {"bn"})


class RepeatTests(Case):
    def saved_earlier(self, **kwargs):
        paths = dual_run(self.root, "old", ["TGonly"], hours_ago=8)
        prepared, params = self.prepare()
        name = self.by_hand(prepared, params)
        os.utime(self.exports / name, (time() - 7 * 3600,) * 2)
        return paths, prepared, name

    def test_an_earlier_manual_result_does_not_stand_for_the_repeat(self):
        _, prepared, name = self.saved_earlier()
        before = self.files()
        self.assertFalse(ledger.read(self.root))
        dual_run(self.root, "new", ["TGonly"], hours_ago=1)
        self.drain()
        entry = self.entry(prepared.files)
        self.assertEqual(set(entry["results"]), {"self", "self-first"})
        self.assertNotIn(name, [n for r in entry["results"].values() for n in r["metadata"]])
        self.assertNotIn(name, ledger.automatic(self.root))
        self.assert_kept(before)

    def test_a_manual_result_still_counts_after_its_file_was_touched(self):
        paths, prepared, _ = self.saved_earlier()
        for path in paths.values():
            os.utime(path)
        self.drain()
        self.assertEqual(self.entry(prepared.files)["default"], "self")
        self.assertTrue(self.entry(prepared.files)["own"])

    def test_a_repeat_starts_a_new_entry_beside_the_manual_one(self):
        dual_run(self.root, "old", ["TGonly"], hours_ago=8)
        self.drain()
        key, entry = next(iter(ledger.read(self.root).items()))
        name = entry["results"]["self-first"]["metadata"][0]
        ledger.set_default(self.root, entry["files"], "self-first", metadata=[name])
        for path in self.exports.glob("*.metadata.json"):
            os.utime(path, (time() - 7 * 3600,) * 2)
        before = self.files()
        dual_run(self.root, "new", ["TGonly"], hours_ago=1)
        self.drain()
        self.assert_kept(before)
        entry = ledger.read(self.root)[key]
        self.assertFalse(entry["manual"])
        self.assertNotIn(name, [n for r in entry["results"].values() for n in r["metadata"]])
        self.assertFalse({name} & (set(entry["superseded"]) | ledger.automatic(self.root)))

    def test_touching_a_finished_scan_writes_nothing(self):
        paths = dual_run(self.root, "scan", ["TGonly"], hours_ago=8)
        self.drain()
        before = self.files()
        for path in paths.values():
            os.utime(path)
        self.drain()
        self.assertEqual(self.files(), before)


class RollbackTests(Case):
    def test_the_version_before_this_one_refuses_the_new_record(self):
        repo = Path(__file__).resolve().parents[1]
        archive = subprocess.run(["git", "archive", BEFORE_THIS, "core", "ui_qt"], cwd=repo, capture_output=True)
        if archive.returncode:
            self.skipTest("The earlier version is not in this clone.")
        dual_run(self.root, "scan", ["TGonly"], hours_ago=2)
        self.drain()
        ledger.set_default(self.root, next(iter(ledger.read(self.root).values()))["files"], "self-first")
        dual_run(self.root, "bn", ["BNbackground"])
        self.drain()
        record = (self.exports / ledger.NAME).read_bytes()
        before = self.files()
        code = ("import sys; from unittest.mock import patch\n"
                "def recycle(name): print('recycled', name); return True\n"
                "with patch('PySide6.QtCore.QFile.moveToTrash', side_effect=recycle):\n"
                "    from ui_qt.quick.drr_auto_process import survey\n"
                "    try: survey(sys.argv[1], since=0, backlog=True, skipped={}, waited={}); print('surveyed')\n"
                "    except ValueError as exc: print('refused', exc)\n")
        with TemporaryDirectory() as folder:
            with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
                tar.extractall(folder, filter="data")

            def old():
                run = subprocess.run([sys.executable, "-c", code, str(self.root)], cwd=folder, capture_output=True,
                                     text=True, env={**os.environ, "PYTHONPATH": folder})
                self.assertEqual(run.returncode, 0, run.stderr)
                return run.stdout
            self.assertIn("refused Unsupported automatic DRR record.", old())
            self.assertEqual((self.exports / ledger.NAME).read_bytes(), record)
            # The written steps: move the record away, then Auto Save may be used again.
            (self.exports / ledger.NAME).rename(self.exports / "drr_auto_backup.json")
            result = old()
            self.assertIn("surveyed", result)
            self.assertNotIn("recycled", result)
        self.assert_kept(before)

    def test_a_record_of_the_earlier_version_is_read_and_moved_on(self):
        self.exports.mkdir(parents=True)
        entry = dict(files=["a.csv"], results=dict(self=dict(source="", metadata=["last"])), default="self", complete=True)
        path = self.exports / ledger.NAME
        path.write_text(json.dumps(dict(version=1, groups=dict(g=entry))), encoding="utf-8")
        self.assertEqual(ledger.read(self.root), dict(g=entry))
        ledger.update(self.root, "g", lambda e: {**e, "seen": []})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["version"], 2)


class FolderTests(Case):
    def bridge(self, folder):
        from ui_qt.quick.application_bridge import QuickApplicationBridge
        self.settings.setValue("drr/last_folder", str(folder))
        self.settings.setValue("data/last_folder", str(folder))
        bridge = QuickApplicationBridge(settings=self.settings)
        self.addCleanup(bridge.close)
        bridge.restoreSourceFolder()
        return bridge

    def test_a_folder_chosen_in_drr_is_followed_even_when_the_page_is_left_at_once(self):
        other = self.root.parent / "YZ365"
        other.mkdir()
        bridge = self.bridge(other)
        bridge._auto_timer.stop()
        bridge.selectWorkflow("drr")
        bridge._auto_tick()
        job = bridge._auto_job
        bridge.setSourcePath(str(self.root))
        bridge.selectWorkflow("pl")
        self.assertEqual((bridge._auto_folder, bridge.settings.value("drr/last_folder")), (str(self.root),) * 2)
        self.assertTrue(job.cancelled)
        bridge._auto_tick()
        self.assertEqual(bridge._auto_job.folder, str(self.root))

    def test_a_result_finished_after_a_switch_is_reported_for_its_own_sample(self):
        bridge = self.bridge(self.root)
        bridge._auto_timer.stop()
        bridge._auto_folder = str(self.root)
        bridge._auto_submit("save", lambda: None, ("a.csv",))
        job, calls = bridge._auto_job, []
        bridge._auto_cancel()
        bridge._auto_folder = str(self.root.parent)
        with patch.object(bridge, "_auto_report", lambda paths, folder=None: calls.append((paths, folder))):
            bridge._auto_finished(job, "save", ("a.csv",), ({}, ["a.dat"], ()), "")
        self.assertEqual(calls, [(["a.dat"], str(self.root))])

    def test_a_selection_inside_initial_data_uses_the_sample_folder(self):
        dual_run(self.root, "scan", ["TGonly"])
        bridge = self.bridge(self.root / "Initial Data/REF")
        self.assertEqual(bridge._auto_folder, str(self.root))
        bridge.selectWorkflow("drr")
        bridge.setSourcePath(str(self.root / "Initial Data/REF"))
        self.assertEqual(bridge._auto_folder, str(self.root))


class ActivityTests(Case):
    def test_touched_files_of_an_old_sample_are_not_recent(self):
        from core.measurement_activity import measured_recently
        dual_run(self.root, "old", ["TGonly"], hours_ago=240)
        for path in self.root.rglob("*.csv"):
            os.utime(path)
        self.assertEqual((measured_recently(self.root), self.survey().recent), (False, False))
        dual_run(self.root, "new", ["BGonly"])
        self.assertEqual((measured_recently(self.root), self.survey().recent), (True, True))

    def test_a_changed_folder_is_listed_once_and_a_growing_file_opened_once(self):
        paths = dual_run(self.root, "scan", ["TGonly"], status="running", hours_ago=.02)
        opened, real = [], Path.open

        def count(path, *args, **kwargs):
            if path.suffix == ".csv":
                opened.append(path)
            return real(path, *args, **kwargs)
        with patch.object(Path, "open", count):
            for step in range(3):
                for path in paths.values():
                    with real(path, "a", encoding="utf-8") as stream:
                        stream.write("\n")
                    os.utime(path, (time() + step,) * 2)
                inventory = review_inventory(str(self.root))
                with patch("core.drr_quick_review.review_inventory", side_effect=AssertionError("listed again")):
                    self.assertFalse(self.survey(inventory=inventory).files)
        self.assertEqual(sorted(opened), sorted(paths.values()))


if __name__ == "__main__":
    unittest.main()
