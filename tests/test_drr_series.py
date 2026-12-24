"""Confirmed region presets, stable average figures and publication checks."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from core import drr_auto_ledger as ledger, drr_region_presets as regions
from core.report import average_series
from core.report.average_order import compare
from core.report.project import Report
from core.report.public import check_history, check_publishable, continuation_links, public_report

NAME = "YZ98001_p1n1_9T_3.6KREF_700nmc_0.4sx10_RotIn{}deg_TG+1BG={}_PIXIS.csv"


class PresetTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.energy = np.linspace(1.58, 2.02, 1340)

    def test_series_shares_angles_and_voltages_but_not_spot_center_or_axis(self):
        key = regions.series_key([NAME.format(30, -6)])
        self.assertTrue(key)
        for other in (NAME.format(75, 0), NAME.format(30, "-9_Rev")):
            self.assertEqual(regions.series_key([other]), key)
        for old, new in (("p1n1", "pxn1"), ("700nmc", "665nmc"), ("TG+1BG", "TG-1BG"), ("9T", "0T"), ("YZ98001", "YZ98002")):
            self.assertNotEqual(regions.series_key([NAME.format(30, 0).replace(old, new)]), key)
        self.assertEqual(regions.series_key(["plain.csv"]), "")

    def test_only_the_confirmed_energy_range_is_covered(self):
        names = [NAME.format(30, 0)]
        regions.confirm(self.root, names, (1.8114, 1.85), (1.8, 1.96))
        found = regions.presets(self.root, [NAME.format(75, 6)])
        self.assertEqual(regions.choose(found, (1.8, 1.96), [self.energy]), (1.8114, 1.85))
        self.assertEqual(regions.choose(found, (1.59, 1.97), [self.energy]), ())
        # A region needs enough energy points for its own color limits.
        self.assertEqual(regions.choose(found, (1.8112, 1.96), [self.energy]), ())
        regions.confirm(self.root, names, (1.75,), (1.58, 2.02))
        found = regions.presets(self.root, names)
        self.assertEqual(regions.choose(found, (1.59, 1.97), [self.energy]), (1.75,))
        self.assertEqual(regions.choose(found, (1.8, 1.96), [self.energy]), (1.8114, 1.85))
        regions.confirm(self.root, names, (1.76,), (1.58, 2.02))
        self.assertEqual(len(regions.presets(self.root, names)), 2)
        self.assertTrue(regions.clear(self.root, names))
        self.assertFalse(regions.presets(self.root, names))

    def test_damaged_record_is_kept_and_reported(self):
        path = regions._path(self.root)
        path.parent.mkdir(parents=True)
        path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            regions.confirm(self.root, [NAME.format(30, 0)], (1.8,), (1.6, 2.))
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")


def hour(n):
    return f"2026-01-{1 + n // 24:02d}T{n % 24:02d}:00:00+00:00"


def sources(*numbers, prefix="m"):
    """Source files named after the hour they were measured in."""
    return [[f"{prefix}{n}", "", hour(n)] for n in numbers]


class SeriesReportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "experiment"
        (self.root / "Processed Data/DRR").mkdir(parents=True)
        self.report = Report(self.root.parent / "report", "YZ98001")

    def entry(self, name, day, *, batches=(), background="N", product="DR/R", limits=((1.6, 2.), (-5., 5.)), **extra):
        png = self.root / "Processed Data/DRR" / f"{name}.png"
        Image.new("RGB", (8, 6), tuple(sha256(name.encode()).digest()[:3])).save(png)
        png.with_suffix(".dat").write_bytes(name.encode())
        row = dict(id=sha256(name.encode()).hexdigest()[:24], device="YZ98001", position="p1", product=product,
                   workflow="DRR", source=f"{name}.csv", title=name, png=png.relative_to(self.root).as_posix(),
                   png_sha256=sha256(png.read_bytes()).hexdigest(), dat=f"Processed Data/DRR/{name}.dat",
                   dat_sha256=sha256(name.encode()).hexdigest(), metadata=f"{name}.metadata.json", editable=True,
                   view_group=name, drr_background=background, average_key="same", average_count=1, average_base=True,
                   average_members=["single"], average_limits=[list(x) for x in limits],
                   exported_utc=f"2026-01-{day:02d}T12:00:00+00:00", **extra)
        row["average_sources"] = (sources(*(int(b) + 26 if b.isdigit() else ord(b) - 97 for b in batches))
                                  or [["single", "", hour(0)]])
        if batches:
            average_series.label(row, dict(series="s1", batches=batches), len(batches))
        return row

    def figures(self):
        return {f["title"]: f for f in self.report.data["figures"]}

    def test_changed_membership_appends_to_one_stable_figure(self):
        single = self.entry("single", 1)
        first = self.entry("first", 2, batches=("a", "b"))
        second = self.entry("second", 3, batches=("a", "b", "c"))
        self.report.ingest(self.root, [single, first])
        before = {f["title"]: f["id"] for f in self.report.data["figures"]}
        self.assertEqual(len(before), 2)
        for _ in range(2):  # A repeated scan adds nothing.
            accepted = self.report.ingest(self.root, [single, second])
        rows = self.figures()
        self.assertEqual({rows["single"]["id"], rows["second"]["id"]}, set(before.values()))
        self.assertEqual(rows["second"]["id"], before["first"])
        self.assertEqual(len(rows["single"]["versions"]), 1)
        versions = rows["second"]["versions"]
        self.assertEqual([v["average_batches"] for v in versions], [["a", "b"], ["a", "b", "c"]])
        self.assertEqual([v["dat_sha256"] for v in versions], [first["dat_sha256"], second["dat_sha256"]])
        self.assertIn((before["first"], second["dat"]), {(a["id"], a["dat"]) for a in accepted})
        figure = next(f for f in public_report(self.report)["figures"] if f["id"] == before["first"])
        self.assertNotIn("average_batches", json.dumps(figure))
        self.assertEqual([v["dat_sha256"] for v in figure["versions"]], [v["dat_sha256"] for v in versions])

    def test_backgrounds_products_and_detail_views_stay_separate(self):
        entries = [self.entry("n", 2, batches=("a", "b")), self.entry("bn", 2, batches=("a", "b"), background="BN"),
                   self.entry("d2e", 2, batches=("a", "b"), product="d²(DR/R)/dE²"),
                   self.entry("detail", 3, batches=("a", "b"), limits=((1.8, 1.9), (-5., 5.))),
                   self.entry("late", 1, batches=("a", "b"))]
        self.report.ingest(self.root, entries[:4])
        self.assertEqual(len(self.report.data["figures"]), 4)
        self.report.ingest(self.root, entries)
        self.assertEqual(len(self.report.data["figures"]), 4)
        row = self.figures()["n"]
        self.assertEqual([v["export_id"] for v in row["versions"]], [entries[0]["id"]])

    def test_full_figures_continue_under_a_new_id(self):
        with patch.object(average_series, "MAX_VERSIONS", 2):
            for day in range(1, 6):
                self.report.ingest(self.root, [self.entry(f"v{day}", day, batches=("a", str(day)))])
            rows = self.report.data["figures"]
            self.assertEqual([len(r["versions"]) for r in rows], [2, 2, 1])
            self.assertEqual(len({r["id"] for r in rows}), 3)
            self.assertEqual([r.get("continues") for r in rows], [None, rows[0]["id"], rows[1]["id"]])
            for name in ("product", "position", "drr_background", "average_series"):
                self.assertEqual(len({r[name] for r in rows}), 1)
            # The field waits for the website. Published keys stay as they were.
            for figure in public_report(self.report)["figures"]:
                self.assertFalse([k for k in figure if "continue" in k or k.startswith("part")])
            exports = [v["export_id"] for r in rows for v in r["versions"]]
            self.assertEqual(len(set(exports)), 5)
            self.report.layout["figures"][rows[0]["id"]] = dict(note="kept")
            self.assertEqual({r["note"] for r in self.report.arranged()}, {"kept"})

    def test_repeat_averages_continue_a_full_figure(self):
        def repeat(count, day):
            row = self.entry(f"avg{count}", day)
            row.update(average_count=count, average_base=count == 1, average_members=[f"m{i}" for i in range(count)],
                       average_sources=sources(*range(count)))
            return row
        rows = [repeat(n, n) for n in range(1, 7) if n != 3]
        with patch.object(average_series, "MAX_VERSIONS", 2):
            for row in rows:
                self.report.ingest(self.root, [row])
            before = json.dumps(self.report.data["figures"], sort_keys=True)
            self.report.ingest(self.root, rows)
            self.report.ingest(self.root, [repeat(3, 3)])  # A late, older result.
            figures = self.report.data["figures"]
        self.assertEqual(before, json.dumps(figures, sort_keys=True))
        first, second, third = figures[:3]
        self.assertEqual([len(f["versions"]) for f in figures[:2]], [2, 2])
        self.assertEqual((second["continues"], third["continues"]), (first["id"], second["id"]))
        self.assertEqual(first["id"], rows[0]["id"])

    def average(self, name, count, day, *, group="m", hour=12):
        row = self.entry(name, day)
        row.update(average_count=count, average_base=count == 1, average_members=[f"{group}{i}" for i in range(count)],
                   average_sources=sources(*range(count), prefix=group),
                   exported_utc=f"2026-01-{day:02d}T{hour:02d}:00:00+00:00", measured_utc=[f"day {day - 1}", f"day {day}"])
        return row

    def assert_grown(self, before):
        """Every saved version keeps its place and content."""
        after = {f["id"]: f["versions"] for f in self.report.data["figures"]}
        for key, versions in before.items():
            self.assertEqual(after[key][:len(versions)], versions)

    def saved(self):
        return {f["id"]: json.loads(json.dumps(f["versions"])) for f in self.report.data["figures"]}

    def test_late_older_averages_are_kept_locally_until_a_newer_one_exists(self):
        for rolling in (False, True):
            with self.subTest(rolling=rolling):
                self.report = Report(self.root.parent / f"late{rolling}", "YZ98001")
                def make(name, count, day):
                    row = self.average(name, count, day)
                    if rolling:
                        average_series.label(row, dict(series="s", batches=[f"b{i}" for i in range(count)]), count)
                    return row
                current, late, newer = make("current", 4, 5), make("late", 2, 3), make("newer", 6, 8)
                self.report.ingest(self.root, [current])
                before = self.saved()
                for _ in range(2):
                    self.report.ingest(self.root, [current, late])
                self.assertEqual(self.saved(), before)
                held, = self.report.data["held_averages"]
                self.assertEqual((held["export_id"], held["figure"]), (late["id"], self.report.data["figures"][0]["id"]))
                self.assertTrue(self.report.image(held["src"]).is_file())
                self.assertNotIn(late["png_sha256"], json.dumps(public_report(self.report)))
                self.report.ingest(self.root, [current, late, newer])
                self.assert_grown(before)
                figure, = self.report.data["figures"]
                self.assertEqual([v["export_id"] for v in figure["versions"]], [current["id"], newer["id"]])
                self.assertEqual(figure["versions"][-1]["measured_utc"], newer["measured_utc"])
                self.assertEqual(figure["average_count"], 6)
                members = "average_batches" if rolling else "average_members"
                self.assertEqual([len(v[members]) for v in figure["versions"]], [4, 6])

    def test_identical_retry_adds_nothing_but_returning_to_a_result_does(self):
        for limit in (256, 2):  # A retry of the last version must not open a continuation either.
            with self.subTest(limit=limit), patch.object(average_series, "MAX_VERSIONS", limit):
                self.report = Report(self.root.parent / f"retry{limit}", "YZ98001")
                first, second = self.average("first", 2, 2), self.average("second", 4, 3)
                self.report.ingest(self.root, [first, second])
                before = json.dumps(self.report.data["figures"], sort_keys=True)
                # The same files exported again get another ID and a later time.
                retry = dict(second, id="f" * 24, exported_utc="2026-01-04T12:00:00+00:00")
                old_retry = dict(first, id="e" * 24, exported_utc="2026-01-02T13:00:00+00:00")
                for _ in range(2):
                    self.report.ingest(self.root, [first, second, retry, old_retry])
                self.assertEqual(json.dumps(self.report.data["figures"], sort_keys=True), before)
                self.assertFalse(self.report.data.get("held_averages"))
                again = dict(first, id="d" * 24, average_count=4, average_members=second["average_members"],
                             average_sources=second["average_sources"],
                             exported_utc="2026-01-05T12:00:00+00:00")
                self.report.ingest(self.root, [again])
                self.assertEqual(sum(len(f["versions"]) for f in self.report.data["figures"]), 3)

    def rolling(self, name, numbers, day):
        row = self.entry(name, day, batches=("a", "b"))
        row.update(average_count=len(numbers), average_sources=sources(*numbers),
                   average_batches=[f"batch{n}" for n in numbers])
        return row

    def current(self):
        return self.report.data["figures"][-1]["versions"][-1]["export_id"]

    def states(self):
        return {h["export_id"]: h["state"] for h in self.report.data.get("held_averages", ())}

    def test_window_that_drops_old_batches_is_the_new_current_result(self):
        # Twelve batches, then one new and five expired: 12 -> 8.
        twelve = self.rolling("twelve", range(0, 48, 4), 3)
        eight = self.rolling("eight", range(20, 52, 4), 4)
        self.assertEqual((twelve["average_count"], eight["average_count"]), (12, 8))
        self.report.ingest(self.root, [twelve])
        before = self.saved()
        # An old window exported later does not come back, whatever its size.
        old = self.rolling("old", range(0, 44, 3), 9)
        for _ in range(2):
            self.report.ingest(self.root, [old, eight, twelve])
            self.assert_grown(before)
            self.assertEqual([v["average_count"] for v in self.report.data["figures"][0]["versions"]], [12, 8])
        self.assertEqual(self.current(), eight["id"])
        self.assertEqual(self.states(), {old["id"]: "older"})
        version = self.report.data["figures"][0]["versions"][-1]
        self.assertEqual(version["average_batches"], eight["average_batches"])
        self.assertEqual(version["average_sources"], eight["average_sources"])

    def test_same_window_accepts_added_batches_and_explained_removals_only(self):
        part = self.rolling("part", [0, 4, 12], 3)
        filled = self.rolling("filled", [0, 4, 8, 12], 4)
        self.report.ingest(self.root, [part, filled])
        self.assertEqual(self.current(), filled["id"])
        before = self.saved()
        clean = self.rolling("clean", [0, 4, 12], 5)
        clean["average_count"] = 3
        self.report.ingest(self.root, [clean])
        self.assertEqual((self.saved(), self.states()), (before, {clean["id"]: "review"}))
        self.assertTrue(self.report.data["held_averages"][0]["reason"])
        with self.assertRaises(ValueError):
            self.report.confirm_correction(clean["id"], " ")
        self.report.confirm_correction(clean["id"], "The sample drifted in batch 8.")
        for _ in range(2):
            self.report.ingest(self.root, [part, filled, clean])
            self.assertEqual((self.current(), self.states()), (clean["id"], {}))
            self.assertEqual(len(self.report.data["figures"][0]["versions"]), 3)
        self.assert_grown(before)
        # The excluded batch does not return unnoticed. A clean, longer window is current.
        bad, good = self.rolling("bad", [4, 8, 12, 16], 6), self.rolling("good", [4, 12, 16], 7)
        self.report.ingest(self.root, [bad, good])
        self.assertEqual((self.current(), self.states()), (good["id"], {bad["id"]: "review"}))
        self.assertNotIn("drifted", json.dumps(public_report(self.report)))

    def test_correction_may_remove_the_latest_batch(self):
        full, clean = self.rolling("full", [0, 4, 8], 3), self.rolling("clean", [0, 4], 4)
        self.report.ingest(self.root, [full])
        self.report.ingest(self.root, [full, clean])
        self.assertEqual((self.current(), self.states()), (full["id"], {clean["id"]: "older"}))
        self.report.confirm_correction(clean["id"], "Batch 8 was interrupted.")
        self.report.ingest(self.root, [full, clean])
        self.assertEqual((self.current(), self.states()), (clean["id"], {}))

    def test_missing_evidence_waits_until_it_is_known(self):
        current = self.rolling("current", [0, 4, 8], 3)
        unclear = self.rolling("unclear", [4, 8, 12], 4)
        evidence = unclear.pop("average_sources")
        self.report.ingest(self.root, [current])
        before = self.saved()
        for _ in range(2):
            self.report.ingest(self.root, [unclear])
            self.assertEqual((self.saved(), self.states()), (before, {unclear["id"]: "review"}))
        self.report.ingest(self.root, [dict(unclear, average_sources=evidence)])
        self.assertEqual((self.current(), self.states()), (unclear["id"], {}))

    def test_partly_overlapping_manual_average_is_its_own_figure_once(self):
        for cross in (False, True):
            self.report = Report(self.root.parent / f"overlap{cross}", "YZ98001")
            first, second = self.average("first", 4, 2), self.average("second", 4, 3)
            second.update(average_members=["m2", "m3", "m4", "m5"], average_sources=sources(2, 3, 4, 5))
            if cross:
                second["cross_batch"] = True
            again = dict(second, id="f" * 24, exported_utc="2026-01-05T12:00:00+00:00")
            for batch in ([first, second], [first, second, again], [again]):
                self.report.ingest(self.root, [dict(e) for e in batch])
                self.assertEqual([(f["id"], len(f["versions"])) for f in self.report.data["figures"]],
                                 [(first["id"], 1), (second["id"], 1)])

    def test_order_rules(self):
        def state(old, new, *, later=True, base=False, **row):
            entry = dict(average_base=base, exported_utc="3" if later else "1", average_sources=new)
            return compare(dict(average_base=False, exported_utc="2", average_sources=old, **row), entry)[0]
        old = sources(0, 4, 8)
        remeasured = [*old[:2], ["m8", "", hour(20)]]
        copied = [[p, "same", t] for p, _, t in old], [[p, "same", hour(40)] for p, _, _ in old]
        for expected, args, options in (
                ("newer", (old, old), {}), ("older", (old, old), dict(later=False)),
                ("newer", (old, sources(12)), dict(later=False)), ("older", (old, sources(0, 4)), {}),
                ("older", (old, sources(0, 8)), dict(later=False)), ("review", (old, sources(0, 8)), {}),
                ("review", (old, sources(0, 2, 8)), {}), ("review", (old, sources(0, 4, 6, 8)), dict(later=False)),
                ("newer", (old, remeasured), {}), ("older", (*copied,), dict(later=False)),
                ("older", (old, sources(0, prefix="x")), dict(base=True)),
                ("review", (old, sources(9, prefix="x")), dict(base=True)), ("review", (old, []), {})):
            with self.subTest(args=args, options=options):
                self.assertEqual(state(*args, **options), expected)

    def test_equal_pixels_from_other_members_are_a_new_version(self):
        for rolling in (False, True):
            self.report = Report(self.root.parent / f"equal{rolling}", "YZ98001")
            first = self.average("same", 2, 2)
            second = dict(first, id="f" * 24, average_count=3, average_members=["m0", "m1", "m2"],
                          average_sources=sources(0, 1, 2),
                          exported_utc="2026-01-03T12:00:00+00:00")
            if rolling:
                average_series.label(first, dict(series="s", batches=["a", "b"]), 2)
                average_series.label(second, dict(series="s", batches=["a", "c"]), 2)
            for _ in range(2):
                self.report.ingest(self.root, [first, second])
                self.assertEqual([len(f["versions"]) for f in self.report.data["figures"]], [2])

    def test_only_a_newer_result_opens_a_continuation_after_256_versions(self):
        rows = []
        for i in range(257):
            row = self.average(f"n{i}", 4, 1)
            row["exported_utc"] = f"2026-01-02T{i // 60:02d}:{i % 60:02d}:00+00:00"
            rows.append(row)
        self.report.ingest(self.root, rows[:256])
        full = self.saved()
        self.assertEqual([len(v) for v in full.values()], [256])
        retry = dict(rows[255], id="f" * 24, exported_utc="2026-01-02T04:15:30+00:00")
        late = self.average("late", 2, 1)
        self.report.ingest(self.root, [*rows[:256], retry, late])
        self.assertEqual(self.saved(), full)
        self.assertEqual([h["export_id"] for h in self.report.data["held_averages"]], [late["id"]])
        for _ in range(2):
            self.report.ingest(self.root, [*rows, retry, late])
        self.assert_grown(full)
        old, new = self.report.data["figures"]
        self.assertEqual((len(old["versions"]), len(new["versions"]), new["continues"]), (256, 1, old["id"]))
        check_history(dict(figures=[dict(id=old["id"], versions=full[old["id"]])]), public_report(self.report))

    def test_hidden_predecessor(self):
        with patch.object(average_series, "MAX_VERSIONS", 1):
            self.report.ingest(self.root, [self.average(f"v{i}", i, i) for i in (2, 3, 4)])
        self.report.ingest(self.root, [self.average("other", 2, 9, group="x")])
        a, b, c, other = [f["id"] for f in self.report.data["figures"]]
        show, hide = dict(hidden=False), dict(hidden=True)
        self.assertEqual(continuation_links(self.report, public_report(self.report)), {b: a, c: b})
        # Never published: absent, without a link to an earlier figure.
        self.report.layout["figures"] = {a: show, b: hide, c: show}
        model = public_report(self.report)
        self.assertEqual([f["id"] for f in model["figures"]], [a, c, other])
        self.assertEqual(continuation_links(self.report, model), {})
        # Published before: same place, ID, versions and links, hidden only in DPTK.
        self.report.layout.update(figures={b: hide}, order=[other])
        published = [a, b, other]
        model = public_report(self.report, published)
        self.assertEqual([f["id"] for f in model["figures"]], [*published, c])
        self.assertEqual(continuation_links(self.report, model), {b: a, c: b})
        self.assertNotIn(b, [f["id"] for f in self.report._page_model()["figures"]])
        # The continuation of a hidden, published figure still follows it.
        self.report.layout.update(figures={a: hide}, order=[])
        self.assertEqual([f["id"] for f in public_report(self.report, [a])["figures"]], [a, b, c, other])
        self.assertEqual([f["id"] for f in public_report(self.report)["figures"]], [other])
        self.assertNotIn("continue", json.dumps(model))

    def test_edits_also_continue_and_keep_the_full_figure(self):
        def edit(color):
            data = BytesIO()
            Image.new("RGB", (5, 5), color).save(data, "PNG")
            return data.getvalue()
        single = self.entry("single", 1)
        self.report.ingest(self.root, [single])
        with patch.object(average_series, "MAX_VERSIONS", 2):
            key = single["id"]
            path = self.report.append(key, self.report.image(self.report.figure(key)["versions"][-1]["src"]), edit("red"))
            path = self.report.append(key, path, edit("blue"))
            old, new = self.report.data["figures"]
            self.assertEqual((len(old["versions"]), len(new["versions"]), old["id"]), (2, 1, key))
            self.assertEqual(self.report.current(key)["id"], new["id"])
            with self.assertRaises(ValueError):
                self.report.append(key, path, edit("green"))
            accepted = self.report.ingest(self.root, [single])
            self.assertEqual([a["id"] for a in accepted], [new["id"]])
            self.assertEqual(len(self.report.data["figures"]), 2)

    def test_hand_made_average_over_distant_batches_is_not_merged(self):
        single = self.entry("single", 1)
        both = self.entry("both", 2, cross_batch=True)
        both.update(average_count=2, average_base=False, average_members=["a", "b"], average_sources=sources(1, 9))
        for _ in range(2):
            self.report.ingest(self.root, [single, both])
            self.assertEqual([len(f["versions"]) for f in self.report.data["figures"]], [1, 1])
        # A history that was published merged stays whole.
        other = Report(self.root.parent / "older", "YZ98001")
        plain = {k: v for k, v in both.items() if k != "cross_batch"}
        other.ingest(self.root, [single, plain])
        self.assertEqual([len(f["versions"]) for f in other.data["figures"]], [2])
        other.ingest(self.root, [single, both])
        self.assertEqual([len(f["versions"]) for f in other.data["figures"]], [2])

    def test_distant_source_files_are_recognized_from_the_saved_record(self):
        from types import SimpleNamespace
        from core.report.average_key import average_fields
        png = self.root / "Processed Data/DRR/a_avg2.png"
        record = SimpleNamespace(png_path=png, dat_path=png.with_suffix(".dat"), workflow="drr", plot={})
        conditions = dict(device="YZ98001", position="p1", mixed_device=False)

        def fields(hour):
            sources = [dict(role="measurement", filename=f"scan_rep0{i}.csv", source_path=str(self.root / f"scan_rep0{i}.csv"),
                            modified_utc=f"2026-01-01T{h:02d}:00:00+00:00") for i, h in ((1, 1), (2, hour))]
            return average_fields(self.root, record, {}, sources, conditions, "DR/R")
        png.write_bytes(b"x")
        near, far = fields(6), fields(9)
        self.assertTrue(near["average_key"] and far["average_key"])
        self.assertNotIn("cross_batch", near)
        self.assertTrue(far["cross_batch"])

    def test_invalid_map_or_position_is_not_published(self):
        self.report.ingest(self.root, [self.entry("single", 1)])
        with self.assertRaises(ValueError):
            check_publishable(public_report(self.report))
        self.report.set_map(self.root / "Processed Data/DRR/single.png")
        check_publishable(public_report(self.report))
        self.report.point("p1", x=.5, y=.5)
        check_publishable(public_report(self.report))
        for value in (None, 1.2, float("nan")):
            self.report.data["points"][0]["x"] = value
            with self.assertRaises(ValueError):
                check_publishable(public_report(self.report))


class EveryBackgroundTests(SeriesReportTests):
    """All measured backgrounds, one stable figure each, with a moving default."""
    # Only borrow the helpers.
    for _name in [n for n in dir(SeriesReportTests) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def setUp(self):
        super().setUp()
        self.report.data["drr_backgrounds"] = 1

    def result(self, name, kind, day, default, *, product="DR/R", measurement="m1", **extra):
        return self.entry(name, day, background=kind, product=product, drr_measurement=measurement,
                          drr_slot=f"{measurement}-{kind}-{product}", drr_recommended=default,
                          drr_batches=["run-1"], **extra) | dict(view_group=f"{measurement}-{kind}-")

    def public(self):
        return {f["title"]: f for f in public_report(self.report)["figures"]}

    def test_fields_need_the_opt_in(self):
        self.report.data.pop("drr_backgrounds")
        self.report.ingest(self.root, [self.entry("n", 1)])
        self.assertNotIn("drr_", json.dumps(self.public()["n"]).replace("drr_background", ""))
        self.assertNotIn("drr_group", self.report.data["figures"][0])

    def test_default_follows_the_latest_comparison(self):
        def rows(default):
            return [self.result(f"{k}{i}", k, 1, default, product=p) for k in ("N", "P", "BN")
                    for i, p in enumerate(("DR/R", "d²(DR/R)/dE²"))]
        self.report.ingest(self.root, rows("N"))
        first = self.public()
        self.assertEqual(len({f["drr_group"] for f in first.values()}), 1)
        self.assertEqual({t for t, f in first.items() if f["drr_default"]}, {"N0", "N1"})
        self.report.ingest(self.root, rows("P"))
        second = self.public()
        self.assertEqual({t for t, f in second.items() if f["drr_default"]}, {"P0", "P1"})
        self.assertEqual({t for t, f in second.items() if f["drr_default"] is False}, {"N0", "N1", "BN0", "BN1"})
        for title, figure in first.items():
            self.assertEqual({**figure, "drr_default": 0}, {**second[title], "drr_default": 0})
        version = second["P0"]["versions"][0]
        self.assertEqual((version["drr_is_average"], version["drr_batch_ids"]), (False, ["run-1"]))

    def test_a_background_saved_twice_marks_one_card(self):
        rows = [self.result(f"{name}{i}", "N", day, "N", product=p) | dict(view_group=name, drr_slot=f"{name}{i}")
                for name, day in (("a", 1), ("b", 2)) for i, p in enumerate(("DR/R", "d²(DR/R)/dE²"))]
        self.report.ingest(self.root, [*rows, self.result("p", "P", 1, "N")])
        marked = {t: f["drr_default"] for t, f in self.public().items() if "drr_default" in f}
        self.assertEqual(marked, {"b0": True, "b1": True, "p": False})
        self.assertEqual(len({self.public()[t]["card"] for t in ("b0", "b1")}), 1)
        self.assertEqual(len(self.public()), 5)

    def test_replaced_reference_appends_to_the_same_figure(self):
        old, other = self.result("old", "P", 1, "N"), self.result("n", "N", 1, "N")
        self.report.ingest(self.root, [old, other])
        before = public_report(self.report)
        new = self.result("new", "P", 2, "P")
        for _ in range(2):
            accepted = self.report.ingest(self.root, [new, other])
        after = public_report(self.report)
        check_history(before, after)
        self.assertEqual([f["id"] for f in after["figures"]], [f["id"] for f in before["figures"]])
        figure = self.public()["new"]
        self.assertEqual(figure["id"], old["id"])
        self.assertEqual([v["dat_sha256"] for v in figure["versions"]], [old["dat_sha256"], new["dat_sha256"]])
        self.assertEqual({t for t, f in self.public().items() if f["drr_default"]}, {"new"})
        self.assertIn((old["id"], new["dat"]), {(a["id"], a["dat"]) for a in accepted})

    def test_replacements_continue_a_full_figure(self):
        with patch.object(average_series, "MAX_VERSIONS", 2):
            for day in range(1, 4):
                self.report.ingest(self.root, [self.result(f"v{day}", "P", day, "P")])
            rows = self.report.data["figures"]
            self.assertEqual([len(r["versions"]) for r in rows], [2, 1])
            self.assertEqual([r.get("drr_default") for r in rows], [None, True])
            self.assertEqual(len({r["drr_group"] for r in rows}), 1)

    def test_wrong_angle_reference_is_never_the_default(self):
        bad = self.result("bad", "N", 2, "", drr_mismatch=["In 75°"]) | dict(view_group="hand", drr_slot="")
        self.report.ingest(self.root, [bad])
        # An earlier release published False here. The correction removes it.
        self.report.data["figures"][0]["drr_default"] = False
        before = public_report(self.report)
        for good in (None, "P", "N"):
            extra = [self.result("good", good, 1, "")] if good else []
            self.report.ingest(self.root, [bad, *extra])
            self.assertIn("drr_group", self.public()["bad"])
            self.assertNotIn("drr_default", self.public()["bad"])
        self.assertTrue(self.public()["good"]["drr_default"])
        check_history(before, public_report(self.report))

    def test_hidden_figures_are_not_restored(self):
        rows = [self.result("n", "N", 1, "N"), self.result("p", "P", 1, "N")]
        self.report.ingest(self.root, rows)
        self.report.layout["figures"][rows[1]["id"]] = dict(hidden=True)
        self.report.ingest(self.root, rows)
        self.assertEqual(set(self.public()), {"n"})

    def test_growing_average_keeps_its_group_apart_from_the_single_scan(self):
        one = self.result("one", "N", 1, "", measurement="a")
        self.report.ingest(self.root, [one])
        both = [self.entry(f"{k}2", 2, batches=("a", "b"), background=k, drr_measurement="ab", drr_recommended="N")
                for k in ("N", "P")]
        self.report.ingest(self.root, [one, *both])
        groups = {t: f["drr_group"] for t, f in self.public().items()}
        self.assertEqual(groups["N2"], groups["P2"])
        self.assertNotEqual(groups["N2"], groups["one"])
        self.report.ingest(self.root, [one, *(self.entry(f"{k}3", 3, batches=("a", "b", "c"), background=k,
                                                        drr_measurement="abc", drr_recommended="N") for k in ("N", "P"))])
        after = self.public()
        self.assertEqual({after["N3"]["drr_group"], after["P3"]["drr_group"]}, {groups["N2"]})
        self.assertTrue(after["N3"]["versions"][-1]["drr_is_average"])

    def test_both_frames_reach_a_report_only_without_a_reference(self):
        results = {k: dict(metadata=[k]) for k in ("self", "self-first")}
        for name in results:
            (self.root / "Processed Data/DRR" / name).touch()
        ledger.update(self.root, "g", lambda _: dict(files=["a"], results=results, default="self-first"))
        self.assertEqual(ledger.alternates(self.root), {"self"})
        self.assertEqual(ledger.alternates(self.root, every=True), frozenset())
        shown = {n: (r["group"], r["default"]) for n, r in ledger.results(self.root).items()}
        self.assertEqual(shown, {"self": ("g", "self-first"), "self-first": ("g", "self-first")})

    def test_first_and_last_share_one_group_with_one_default(self):
        self.report.ingest(self.root, [self.entry(name, day, background=name, drr_measurement="m", drr_recommended="First")
                                       for day, name in enumerate(("First", "Last"), 1)])
        first, last = (self.public()[name] for name in ("First", "Last"))
        self.assertEqual(first["drr_group"], last["drr_group"])
        self.assertEqual((first["drr_default"], last["drr_default"]), (True, False))

    def test_record_lists_every_current_result(self):
        results = {k: dict(metadata=[k]) for k in ("n", "p", "self")}
        for name in "n", "p", "self", "old":
            (self.root / "Processed Data/DRR" / name).touch()
        ledger.update(self.root, "g", lambda _: dict(files=["a"], results=results, default="n", superseded=["old"]))
        self.assertEqual(ledger.alternates(self.root), {"p", "self", "old"})
        self.assertEqual(ledger.alternates(self.root, every=True), {"self", "old"})
        self.assertEqual(ledger.results(self.root)["p"], dict(group="g", kind="p", default="n", order=0))
        # A replaced alternate may be online. Its files must stay.
        entry = ledger.update(self.root, "g", lambda e: {**e, "results": {**e["results"], "p": dict(metadata=["p2"])}})
        self.assertEqual(set(entry["shown"]), {"n", "p", "p2"})


class SavingTests(unittest.TestCase):
    def test_interrupted_save_is_announced_until_it_finishes(self):
        with TemporaryDirectory() as folder:
            key = ledger.begin(folder, ["a.csv"])
            self.assertEqual(ledger.unfinished(folder), {key: frozenset()})
            ledger.finish(folder, key)
            self.assertFalse(ledger.read(folder))
            result = dict(source="", metadata=["n"])
            ledger.update(folder, key, lambda _: dict(files=["a.csv"], results=dict(n=result), default="n", complete=True))
            ledger.begin(folder, ["a.csv"])
            self.assertEqual(ledger.unfinished(folder), {key: frozenset({"n"})})
            ledger.finish(folder, key)
            self.assertFalse(ledger.unfinished(folder))

    def test_a_series_outlives_its_members(self):
        with TemporaryDirectory() as folder:
            ledger.update(folder, "old", lambda _: dict(files=["a", "b"], results=dict(n=dict(metadata=["m"])),
                                                        default="n", average=True, series="s", since="1"))
            self.assertEqual(ledger.series_of(folder, ["b", "c"]), "s")
            self.assertNotEqual(ledger.series_of(folder, ["c", "d"]), "s")
            self.assertEqual(ledger.averages(folder), {"m": dict(series="s", batches=())})


if __name__ == "__main__":
    unittest.main()
