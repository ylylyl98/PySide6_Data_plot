"""Version history, portable cards and local bindings of averaged exports."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from core.report.library import ReportLibrary, binding_report
from core.report.project import Report


class ReportAverageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.root = self.folder / "experiment"
        self.plots = self.root / "Processed Data" / "DRR"
        self.plots.mkdir(parents=True)
        self.output = self.folder / "shared"
        self.output.mkdir()
        self.lib = ReportLibrary(self.folder / "pc1.json")
        self.base = self.export(1)
        self.high = self.export(8)

    def export(self, count, *, day=None, group="a"):
        day = day or count
        name = f"{group}_avg{count}_day{day}"
        png = self.plots / f"{name}.png"
        dat = png.with_suffix(".dat")
        meta = png.with_suffix(".metadata.json")
        Image.new("RGB", (20, 16), (day, count, ord(group))).save(png)
        dat.write_bytes(name.encode())
        meta.write_text("{}", encoding="utf-8")
        return dict(id=sha256(name.encode()).hexdigest()[:24], device="YZ98001", position="pan1",
                    product="Linear", workflow="DRR", source=f"{name}.csv", title=name,
                    png=png.relative_to(self.root).as_posix(), png_sha256=sha256(png.read_bytes()).hexdigest(),
                    dat=dat.relative_to(self.root).as_posix(), dat_sha256=sha256(dat.read_bytes()).hexdigest(),
                    metadata=meta.relative_to(self.root).as_posix(), editable=True,
                    average_key="same-conditions", average_count=count, average_base=count == 1,
                    average_members=[f"{group}{i}" for i in range(count)] if count > 1 else ["baseline"],
                    # The single scan came first, then one repeat per hour.
                    average_sources=[[f"{group}{i}", "", f"2026-01-01T{i + 1:02d}:00:00+00:00"] for i in range(count)]
                    if count > 1 else [["baseline", "", "2026-01-01T00:00:00+00:00"]],
                    exported_utc=f"2026-01-{day:02d}T12:00:00+00:00")

    def ingest(self, entries, *, action="link", report=None, lib=None, root=None):
        lib = lib or self.lib
        root = root or self.root
        payload = dict(root=str(root), output=str(self.output), device="YZ98001") if action == "link" else {}
        paths = [root / e["png"] for e in entries] if action == "auto" else None
        with patch("core.report.catalog.collect", return_value=entries):
            saved, _, _ = lib.run(action, report.id if report else "", payload, paths=paths)
        return Report(saved.folder, saved.device)

    def held(self, report):
        return [item["export_id"] for item in report.data.get("held_averages", ())]

    def assert_history(self, report, *entries):
        self.assertEqual(len(report.data["figures"]), 1)
        row = report.data["figures"][0]
        self.assertEqual(row["average_id"], entries[-1]["id"])
        self.assertEqual(row["dat_sha256"], entries[-1]["dat_sha256"])
        self.assertEqual([v["export_id"] for v in row["versions"]], [e["id"] for e in entries])
        for version, entry in zip(row["versions"], entries):
            self.assertEqual(version["average_count"], entry["average_count"])
            self.assertEqual(version["dat_sha256"], entry["dat_sha256"])
            self.assertEqual(report.image(version["src"]).read_bytes(), (self.root / entry["png"]).read_bytes())
        return row

    def test_first_import_sorts_history_and_repeat_import_is_idempotent(self):
        mid = self.export(4)
        entries = [self.high, self.base, mid]
        report = self.ingest(entries)
        row = self.assert_history(report, self.base, mid, self.high)
        cfg = self.lib.config()["figures"]
        self.assertEqual(list(cfg), [report.token(row["id"])])
        item = cfg[report.token(row["id"])]
        self.assertEqual(Path(item["png"]), self.root / self.high["png"])
        self.assertEqual(binding_report(item)[1], report.image(row["versions"][-1]["src"]))
        files = [report.catalog, report.html, self.lib.path]
        original = [p.read_bytes() for p in files]
        for action in ("import", "startup", "auto"):
            self.ingest(list(reversed(entries)), action=action, report=report)
            self.assertEqual([p.read_bytes() for p in files], original)

    def test_auto_upgrade_preserves_card_layout_and_late_intermediate(self):
        report = self.ingest([self.base])
        key = self.base["id"]
        token = report.token(key)
        self.lib.run("figure", report.id, dict(id=key, note="Keep me", section="", title="Gate", hidden=False))
        report = self.ingest([self.high], action="auto", report=report)
        self.assert_history(report, self.base, self.high)
        mid = self.export(4, day=18)
        report = self.ingest([mid], action="auto", report=report)
        row = self.assert_history(report, self.base, self.high)
        self.assertEqual(self.held(report), [mid["id"]])
        self.assertEqual(row["id"], key)
        self.assertEqual(report.arranged()[0]["note"], "Keep me")
        self.assertEqual(self.lib.config()["figures"][token]["dat_sha256"], self.high["dat_sha256"])

    def test_partial_second_pc_retains_synced_latest_without_local_binding(self):
        report = self.ingest([self.high])
        token = report.token(self.high["id"])
        pc2 = ReportLibrary(self.folder / "pc2.json")
        root2 = self.folder / "second experiment"
        shutil.copytree(self.root, root2)
        for key in ("png", "metadata", "dat"):
            (root2 / self.high[key]).unlink()
        report = self.ingest([self.base], lib=pc2, root=root2)
        for action in ("startup", "import", "auto"):
            report = self.ingest([self.base], lib=pc2, root=root2, report=report, action=action)
            row = self.assert_history(report, self.high)
            self.assertEqual(self.held(report), [self.base["id"]])
            self.assertEqual(row["id"], self.high["id"])
            self.assertNotIn(token, pc2.config()["figures"])
        for key in ("png", "metadata", "dat"):
            shutil.copy2(self.root / self.high[key], root2 / self.high[key])
        before = report.catalog.read_bytes()
        self.ingest([self.high], lib=pc2, root=root2, report=report, action="auto")
        self.assertEqual(report.catalog.read_bytes(), before)
        self.assertEqual(Path(pc2.config()["figures"][token]["png"]), root2 / self.high["png"])
        self.assertEqual(Path(self.lib.config()["figures"][token]["png"]), self.root / self.high["png"])

    def test_same_count_uses_export_time_not_import_order(self):
        report = self.ingest([self.high])
        later, earlier = self.export(8, day=15), self.export(8, day=2)
        for entry in (later, earlier, self.high):
            report = self.ingest([entry], action="auto", report=report)
        row = self.assert_history(report, self.high, later)
        self.assertEqual(self.held(report), [earlier["id"]])
        item = self.lib.config()["figures"][report.token(row["id"])]
        self.assertEqual(item["dat_sha256"], later["dat_sha256"])

    def test_drr_focus_ranges_have_separate_histories_after_rescan(self):
        first, second, third = [[1.4, 1.8], [-4, 4]], [[1.6, 1.8], [-4, 4]], [[1.4, 1.8], [-2, 2]]
        base = dict(self.base, average_limits=first)
        left, right, gate = [dict(self.export(2, day=day), average_limits=limits)
                             for day, limits in zip((4, 5, 6), (first, second, third))]
        latest = [dict(self.export(8, day=day), average_limits=limits)
                  for day, limits in zip((15, 16, 17), (first, second, third))]
        entries = [*latest, gate, left, right, base]
        report = self.ingest(entries)
        histories = {r["id"]: [v["export_id"] for v in r["versions"]] for r in report.data["figures"]}
        self.assertEqual(histories, {base["id"]: [base["id"], left["id"], latest[0]["id"]],
                                     right["id"]: [right["id"], latest[1]["id"]],
                                     gate["id"]: [gate["id"], latest[2]["id"]]})
        before = report.catalog.read_bytes()
        pc2 = ReportLibrary(self.folder / "pc2.json")
        root2 = self.folder / "second experiment"
        shutil.copytree(self.root, root2)
        self.ingest(list(reversed(entries)), lib=pc2, root=root2)
        self.assertEqual(report.catalog.read_bytes(), before)
        self.assertEqual(len(pc2.config()["figures"]), 3)

    def test_drr_small_cross_count_drift_is_compatible_until_ranges_compete(self):
        wide = [[1.4, 1.8], [-4, 4]]
        shifted = [[1.401, 1.8], [-4, 4]]
        base = dict(self.base, average_limits=wide)
        mid = dict(self.export(2), average_limits=shifted)
        high = dict(self.high, average_limits=wide)
        report = self.ingest([high, mid, base])
        self.assert_history(report, base, mid, high)

        alt = dict(self.export(8, day=7), average_limits=shifted)
        report = self.ingest([alt], action="auto", report=report)
        self.assertEqual({r["average_id"] for r in report.data["figures"]}, {high["id"], alt["id"]})

    def test_drr_nearby_same_count_view_does_not_take_exact_match_in_batch(self):
        wide = [[1.4, 1.8], [-4, 4]]
        mid = dict(self.export(2), average_limits=wide)
        high = dict(self.high, average_limits=wide)
        alt = dict(self.export(8, day=7), average_limits=[[1.401, 1.8], [-4, 4]])
        report = self.ingest([high, alt, mid])
        histories = {r["id"]: [v["export_id"] for v in r["versions"]] for r in report.data["figures"]}
        self.assertEqual(histories, {alt["id"]: [alt["id"]], mid["id"]: [mid["id"], high["id"]]})

    def test_drr_legacy_range_evidence_is_revalidated_without_replacing_versions(self):
        report = self.ingest([self.base, self.high])
        base = dict(self.base, average_limits=[[1.4, 1.8], [-4, 4]])
        high = dict(self.high, average_limits=[[1.4, 1.8], [-4, 4]])
        alt = dict(self.export(8, day=7), average_limits=[[1.6, 1.8], [-4, 4]])
        report = self.ingest([base, high, alt], action="startup", report=report)
        row = report.figure(base["id"])
        self.assertEqual([v["export_id"] for v in row["versions"]], [base["id"], high["id"]])
        self.assertEqual([v["average_limits"] for v in row["versions"]],
                         [base["average_limits"], high["average_limits"]])
        self.assertEqual(report.figure(alt["id"])["average_id"], alt["id"])

    def test_drr_unavailable_legacy_range_does_not_swallow_a_same_count_view(self):
        report = self.ingest([self.high])
        alt = dict(self.export(8, day=7), average_limits=[[1.6, 1.8], [-4, 4]])
        report = self.ingest([alt], action="auto", report=report)
        self.assertEqual({r["id"] for r in report.data["figures"]}, {self.high["id"], alt["id"]})
        report = self.ingest([self.base], action="auto", report=report)
        self.assertEqual({r["id"] for r in report.data["figures"]},
                         {self.high["id"], alt["id"], self.base["id"]})

    def test_remote_upgrade_invalidates_old_binding_and_scan_removes_it(self):
        report = self.ingest([self.base])
        token = report.token(self.base["id"])
        old = self.lib.config()["figures"][token]
        pc2 = ReportLibrary(self.folder / "pc2.json")
        report = self.ingest([self.high], lib=pc2)
        with self.assertRaises(ValueError):
            binding_report(old)
        for action in ("auto", "startup"):
            report = self.ingest([self.base], report=report, action=action)
            self.assert_history(report, self.base, self.high)
            self.assertEqual(pc2.config()["figures"][token]["dat_sha256"], self.high["dat_sha256"])
            self.assertNotIn(token, self.lib.config()["figures"])

    def legacy_cards(self):
        return self.ingest([{k: v for k, v in e.items() if not k.startswith("average_") and k != "exported_utc"}
                            for e in (self.base, self.high)])

    def test_old_unannotated_cards_keep_their_ids_and_versions(self):
        report = self.legacy_cards()
        before = [(f["id"], [(v["src"], v["when"]) for v in f["versions"]]) for f in report.data["figures"]]
        report = self.ingest([self.high, self.base], action="import", report=report)
        newest = self.export(12)
        report = self.ingest([newest], action="auto", report=report)
        after = [(f["id"], [(v["src"], v["when"]) for v in f["versions"]]) for f in report.data["figures"]]
        self.assertEqual(before[0], after[0])
        self.assertEqual((before[1][0], before[1][1]), (after[1][0], after[1][1][:1]))
        self.assertEqual(report.figure(self.high["id"])["average_id"], newest["id"])

    def test_upgrade_does_not_delete_curated_card(self):
        report = self.legacy_cards()
        self.lib.run("figure", report.id, dict(id=self.high["id"], note="Curated", section="",
                                               title="My plot", hidden=False))
        report = self.ingest([self.high, self.base], action="startup", report=report)
        self.assertEqual(len(report.data["figures"]), 2)
        self.assertEqual({f["id"]: f["note"] for f in report.arranged()}[self.high["id"]], "Curated")

    def test_confirmed_correction_appends_the_smaller_average(self):
        clean = self.export(7, day=15)  # Without the last repeat.
        report = self.ingest([self.high])
        report = self.ingest([self.high, clean], action="startup", report=report)
        self.assert_history(report, self.high)
        self.assertEqual(self.held(report), [clean["id"]])
        with patch("core.report.catalog.collect", return_value=[self.high, clean]):
            report, _, _ = self.lib.run("correction", report.id, dict(id=clean["id"], reason="Lamp drift"))
        self.assert_history(report, self.high, clean)
        self.assertEqual(self.held(report), [])
        self.assertNotIn("Lamp drift", report.html.read_text(encoding="utf-8"))

    def test_single_scan_reexports_alone_are_not_averaged(self):
        other = self.export(1, day=7)
        report = self.ingest([self.base, other])
        report = self.ingest([other, self.base], action="startup", report=report)
        self.assertEqual({f["id"] for f in report.data["figures"]}, {self.base["id"], other["id"]})
        self.assertEqual(len(self.lib.config()["figures"]), 2)

    def single(self, run, limits=None):
        entry = self.export(1, day=run + 1)
        entry.update(average_members=[f"single{run}"],
                     average_sources=[[f"single{run}", "", f"2026-01-01T00:{run:02d}:00+00:00"]], drr_view_key=f"view{run}",
                     average_limits=limits or [[1.77, 1.96], [-13, 20]])
        if run:
            entry["average_run"] = run
        return entry

    def test_numbered_single_requires_a_unique_matching_window(self):
        first = self.single(1, [[1.76, 1.95], [-13, 20]])
        second = self.single(2)
        high = dict(self.high, average_limits=second["average_limits"])
        report = self.ingest([first, second])
        report = self.ingest([high], report=report, action="auto")
        self.assertEqual([v["average_count"] for v in report.figure(second["id"])["versions"]], [1, 8])
        self.assertEqual(report.figure(first["id"])["average_count"], 1)

    def test_other_results_only_fold_matching_views_without_changing_history(self):
        from core.report.averages import mark_earlier_results
        from core.report.project import _cards

        def pair(view, lo, count=1, background="N", **changes):
            return [dict(self.base, id=view+kind, product=kind, view_group=view,
                         average_key=kind+background, average_count=count, average_base=count == 1,
                         average_limits=[[lo, lo+.19], [-13, 20]], drr_background=background,
                         **changes) for kind in ("DR/R", "D2E")]

        old = pair("old", 1.76)
        newest = pair("new", 1.77, 12)
        extra = pair("extra", 1.77)
        self_bg = pair("self", 1.77, 12, "Last")
        detail = pair("detail", 1.74)
        gate = pair("gate", 1.77)
        for item in gate:
            item["average_limits"][1] = [-12, 20]
        arranged = pair("manual", 1.77)
        layout = dict(order=[arranged[0]["id"]], figures={})
        rows = old + newest + extra + self_bg + detail + gate + arranged
        _cards(rows, {})
        mark_earlier_results(rows, layout)
        self.assertEqual([r["id"] for r in rows if r.get("earlier_for")], [r["id"] for r in old+extra])
        self.assertEqual({r["earlier_for"] for r in old+extra}, {newest[0]["card"]})

        for alternative in (pair("alternative", 1.77, 12), newest[:1]):
            current = pair("first", 1.77)
            rows = current + alternative + (newest if len(alternative) > 1 else [])
            for row in rows:
                row.pop("card", None)
            _cards(rows, {})
            mark_earlier_results(rows, layout)
            self.assertFalse(any("earlier_for" in r for r in current))

    def test_sync_time_tracks_data_publication_not_browser_or_layout_refresh(self):
        report = self.ingest([self.base])
        stamp = report.data["synced_utc"]
        self.assertIn(stamp, report.html.read_text(encoding="utf-8"))
        report.data["synced_utc"] = "2025-01-01T00:00:00+00:00"
        report.publish(force=True)
        report = self.ingest([self.base], report=report, action="startup")
        self.assertEqual(report.data["synced_utc"], "2025-01-01T00:00:00+00:00")
        report = self.ingest([self.high], report=report, action="auto")
        self.assertNotEqual(report.data["synced_utc"], "2025-01-01T00:00:00+00:00")

    def test_two_matching_numbered_singles_are_independent(self):
        first, second = self.single(1), self.single(2)
        high = dict(self.high, average_limits=first["average_limits"])
        report = self.ingest([first, high, second])
        self.assertEqual(len(report.data["figures"]), 3)
        self.assertEqual(report.figure(high["id"])["average_count"], 8)

    def test_rescan_never_splits_a_saved_history(self):
        first, original = self.single(1), self.single(0)
        high = dict(self.high, average_limits=first["average_limits"])
        report = self.ingest([first, high])
        self.assert_history(report, first, high)
        report = self.ingest([original], action="auto", report=report)
        self.assertEqual(len(report.data["figures"]), 2)
        entries = [first, original, high]
        report = self.ingest(entries, action="startup", report=report)
        self.assertEqual([v["export_id"] for v in report.figure(first["id"])["versions"]], [first["id"], high["id"]])
        self.assertEqual([v["export_id"] for v in report.figure(original["id"])["versions"]], [original["id"]])
        before = report.catalog.read_bytes()
        self.ingest(entries[::-1], action="import", report=report)
        self.assertEqual(before, report.catalog.read_bytes())

    def test_verified_legacy_baseline_does_not_swallow_a_late_numbered_single(self):
        original, later = self.single(0), self.single(1)
        high = dict(self.high, average_limits=original["average_limits"])
        report = self.ingest([original, high])
        version = report.figure(original["id"])["versions"][0]
        for key in ("average_base", "drr_view_key"):
            version.pop(key, None)
        report.publish()
        report = self.ingest([original, high], action="import", report=report)
        report = self.ingest([later], action="auto", report=report)
        self.assertEqual(report.figure(later["id"])["average_count"], 1)
        self.assertEqual(len(report.figure(original["id"])["versions"]), 2)

    def test_different_repeat_sets_and_ambiguous_baseline_stay_separate(self):
        second = self.export(8, group="b")
        report = self.ingest([self.high, second])
        report = self.ingest([self.base], action="auto", report=report)
        self.assertEqual({r["id"] for r in report.data["figures"]},
                         {self.high["id"], second["id"], self.base["id"]})
        mid = self.export(4, group="b")
        report = self.ingest([mid], action="auto", report=report)
        self.assertEqual([v["export_id"] for v in report.figure(second["id"])["versions"]], [second["id"]])
        self.assertEqual(self.held(report), [mid["id"]])

    def test_initial_import_does_not_assign_baseline_to_arbitrary_repeat_set(self):
        second = self.export(8, group="b")
        report = self.ingest([self.base, self.high, second])
        self.assertEqual({r["id"] for r in report.data["figures"]},
                         {self.high["id"], second["id"], self.base["id"]})
        original = report.catalog.read_bytes()
        self.ingest([second, self.high, self.base], action="startup", report=report)
        self.assertEqual(report.catalog.read_bytes(), original)

    def test_edited_preview_survives_historical_and_full_rescans(self):
        report = self.ingest([self.high])
        key = self.high["id"]
        token = report.token(key)
        before = report.image(report.figure(key)["versions"][-1]["src"])
        edit = BytesIO()
        Image.new("RGB", (24, 18), "teal").save(edit, "PNG")
        preview = report.append(key, before, edit.getvalue())
        report.publish()
        report = self.ingest([self.base], action="auto", report=report)
        report = self.ingest([self.high, self.base], action="startup", report=report)
        versions = report.figure(key)["versions"]
        self.assertEqual([v["average_count"] for v in versions], [8, 8])
        self.assertNotIn("export_id", versions[-1])
        self.assertEqual(report.image(versions[-1]["src"]), preview)
        self.assertEqual(preview.read_bytes(), edit.getvalue())
        self.assertEqual(binding_report(self.lib.config()["figures"][token])[1], preview)
        model = json.loads(report.html.read_text("utf-8").split('id="model">')[1].split("</script>")[0])
        public = model["figures"][0]["versions"]
        self.assertEqual(public, [{k: v[k] for k in ("src", "when", "average_count", "source")}
                                  for v in versions])
