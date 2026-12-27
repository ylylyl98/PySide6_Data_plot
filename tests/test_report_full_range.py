"""Exercise report previews with real DR/R exports and portable report edits."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from core import loader
from core.export import export_drr_png_and_dat
from core.report import full_range
from core.report.catalog import collect
from core.report.library import ReportLibrary
from core.report.project import Report
from tests.test_drr_three_regions import example
from tests.test_report_cards import VIEWS

SOURCE = "YZ98003_pan1_2T_4KREF_610nmc_0p5sx4_RotIn45deg_TG−1BG=0_PIXIS.csv"


def model(path):
    page = path.read_text(encoding="utf-8")
    return json.loads(page.split('id="model">')[1].split("</script>")[0])


def figures(path):
    return model(path)["figures"]


class FullRangeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        parent = Path(temp.name).resolve()
        self.root = parent / "experiment"
        self.root.mkdir()
        (self.root / SOURCE).write_text("source", encoding="utf-8")
        self.folder = parent / "shared"
        self.folder.mkdir()
        self.report = Report(self.folder, "YZ98003")
        self.cube, params = example()
        self.params = replace(params, xlim=(2., 5.), ylim=(.3, 1.8))

    def export(self, order=None, **changes):
        cube = self.cube if not order else replace(self.cube, Z=-self.cube.Z)
        return export_drr_png_and_dat(
            str(self.root), cube=cube, params=replace(self.params, **changes),
            processed_name="Processed Data/DRR", export_base="scan_d2E" if order else "scan",
            metadata_input_files=[("measurement", SOURCE)], metadata_processing={"derivative_order": order},
            include_original_png=True)

    def publish(self, paths=None):
        self.report.ingest(self.root, collect(self.root, paths))
        self.report.publish()
        return [row["versions"][-1] for row in self.report.data["figures"]]

    def test_both_products_and_widths_preserve_color_regions_and_share_one_card(self):
        self.export(png_width_scale=2.)
        self.export(2, png_width_scale=2., cmap="RdBu_r")
        originals = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with patch.object(loader, "load_dat", wraps=loader.load_dat) as load, \
                patch.object(full_range, "_render", wraps=full_range._render) as render:
            versions = self.publish()
        self.assertEqual(load.call_count, 2)
        self.assertEqual(render.call_count, 4)
        for call in render.call_args_list:
            cube, full, title = call.args
            self.assertEqual(full.xlim, (1., 6.))
            self.assertEqual(full.ylim, self.params.ylim)
            self.assertEqual(full.split_scale, self.params.split_scale)
            expected = -self.cube.Z if full.cmap == "RdBu_r" else self.cube.Z
            np.testing.assert_array_equal(cube.Z, expected)
        rows = figures(self.report.html)
        self.assertEqual(sorted(row["product"] for row in rows), sorted(VIEWS))
        self.assertEqual(len({row["card"] for row in rows}), 1)
        self.assertEqual(len({v["full_src"] for v in versions}), 4)
        for row in rows:
            version, = row["versions"]
            self.assertNotIn("full_key", version)
            self.assertNotIn("full_x", version)
            with Image.open(self.report.image(version["src"])) as focus, \
                    Image.open(self.report.image(version["full_src"])) as full:
                self.assertEqual(focus.size, full.size)
                self.assertNotEqual(focus.tobytes(), full.tobytes())
        share = self.report.snapshot()
        snapshot = model(share)
        for row in snapshot["figures"]:
            src = row["versions"][0]["full_src"]
            self.assertTrue(snapshot["previews"][src].startswith("data:image/png;base64,"))
            self.assertNotIn("token", row)
        self.assertNotIn("dat_sha256", share.read_text(encoding="utf-8"))
        self.assertFalse(list(self.folder.rglob("*.dat")))
        self.assertEqual(originals, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_incremental_windows_reuse_one_preview_and_warm_scan_does_no_numeric_work(self):
        self.export()
        first, = self.publish()
        paths = self.export(xlim=(1.8, 5.3))
        with patch.object(loader, "load_dat") as load, patch.object(full_range, "_render") as render:
            versions = self.publish([paths["dat"], paths["png"]])
            self.assertEqual(len(versions), 2)
            self.assertEqual({v["full_src"] for v in versions}, {first["full_src"]})
            self.assertEqual(len(list(self.report.assets.rglob("*.png"))), 3)
            self.assertEqual(len(model(self.report.snapshot())["previews"]), 1)
            self.assertEqual(len({f["view_group"] for f in self.report.data["figures"]}), 2)
            before = self.report.html.read_bytes()
            self.report = Report(self.folder, "YZ98003")
            self.publish()
            self.assertEqual(before, self.report.html.read_bytes())
            load.assert_not_called()
            render.assert_not_called()

    def test_same_dat_style_changes_join_history_before_and_after_rescan(self):
        raw = self.export()
        self.export(2)
        self.publish()
        first = next(row for row in self.report.data["figures"] if row["product"] == "DR/R")
        original = dict(first["versions"][0])
        changed = self.export(title="Adjusted", cmap="magma", vmin=-8.)
        self.assertEqual(raw["dat"], changed["dat"])
        self.publish(changed.values())
        current = self.report.figure(first["id"])
        self.assertEqual(len(self.report.data["figures"]), 2)
        self.assertEqual(current["title"], "Adjusted")
        old, new = current["versions"]
        self.assertEqual(old["full_src"], original["full_src"])
        self.assertNotEqual(old["full_src"], new["full_src"])
        self.assertEqual(self.report.image(new["src"]).read_bytes(), changed["png"].read_bytes())
        self.assertEqual(len({f["card"] for f in figures(self.report.html)}), 1)
        before = self.report.catalog.read_bytes()
        self.report = Report(self.folder, "YZ98003")
        self.publish()
        self.assertEqual(self.report.catalog.read_bytes(), before)
        # An explicit second focus window stays separate even with the same DAT.
        self.export(xlim=(2.1, 5.))
        self.assertEqual(len(self.publish()), 3)

    def test_old_multiround_cards_keep_their_figures_previews_and_bindings(self):
        baseline = [SOURCE.replace(".csv", "_002.csv")]
        repeats = [SOURCE.replace(".csv", f"_rep{i:02d}{suffix}.csv")
                   for suffix in ("", "_001") for i in range(1, 7)]
        for name in baseline + repeats:
            (self.root / name).write_text(name, encoding="utf-8")

        def save(names, order=None, **changes):
            return export_drr_png_and_dat(
                str(self.root), cube=replace(self.cube, Z=self.cube.Z / len(names)),
                params=replace(self.params, **changes), processed_name="Processed Data/DRR",
                export_base=f"scan_avg{len(names)}" + ("_d2E" if order else ""),
                metadata_input_files=[("measurement", name) for name in names],
                metadata_processing=dict(derivative_order=order, average_count=len(names), background_kind="n"))

        for names in (baseline, repeats[::-1]):
            save(names)
            save(names, 2)
        newest = save(repeats[::-1], cmap="magma")
        legacy = collect(self.root)
        for entry in legacy:
            entry.update(average_key="", average_count=0, average_members=[], average_base=False)
            for key in ("average_limits", "average_run", "drr_view_key"):
                entry.pop(key, None)
        self.report.ingest(self.root, legacy)
        self.assertEqual(len(self.report.data["figures"]), 5)
        originals = {f["id"]: f["versions"][0]["full_src"] for f in self.report.data["figures"]}
        base = next(f for f in legacy if f["product"] == "DR/R" and f["source"] == baseline[0])
        self.report.layout["figures"][base["id"]] = dict(note="Keep this note")
        self.report.layout["order"] = [base["id"]]
        self.report.publish()
        lib = ReportLibrary(self.folder.parent / "links.json")
        with patch.object(full_range, "_render") as render:
            report, _, _ = lib.run("link", "", dict(root=str(self.root), output=str(self.folder)))
            render.assert_not_called()
        # Saved figures are published history. They are annotated, never merged away.
        self.assertEqual(len(report.data["figures"]), 5)
        self.assertEqual(sorted(f["average_count"] for f in report.data["figures"]), [1, 1, 12, 12, 12])
        self.assertEqual({v["export_id"]: v["full_src"] for f in report.data["figures"]
                          for v in f["versions"]}, originals)
        row = report.figure(base["id"])
        self.assertEqual([v["average_count"] for v in row["versions"]], [1])
        self.assertEqual(report.arranged()[0]["note"], "Keep this note")
        self.assertIn(newest["png"], [Path(v["png"]) for v in lib.config()["figures"].values()])
        before = report.catalog.read_bytes()
        lib.run("startup", report.id, {})
        self.assertEqual(report.catalog.read_bytes(), before)

    def test_already_full_and_rounding_do_not_create_previews(self):
        self.export(xlim=(1.0000000001, 5.9999999999))
        with patch.object(full_range, "_render") as render, patch.object(loader, "load_dat") as load:
            version, = self.publish()
            self.assertNotIn("full_src", version)
            self.assertEqual(version["full_x"], [1., 6.])
            self.report = Report(self.folder, "YZ98003")
            self.publish()
            load.assert_not_called()
            render.assert_not_called()

    def test_missing_one_width_does_not_block_other_previews(self):
        self.export(png_width_scale=2.)
        original = full_range._render

        def one_width(cube, params, title):
            if params.png_width_scale == 1:
                raise OSError("Temporary error")
            return original(cube, params, title)

        with self.assertLogs(full_range.__name__, "WARNING"), patch.object(full_range, "_render", one_width):
            versions = self.publish()
        self.assertEqual(sum("full_src" in v for v in versions), 1)
        with patch.object(full_range, "_render", wraps=original) as render:
            self.assertTrue(all(v.get("full_src") for v in self.publish()))
            self.assertEqual(render.call_count, 1)

    def test_average_history_uses_each_versions_own_dat(self):
        for count in (1, 2):
            names = [SOURCE] if count == 1 else [SOURCE.replace(".csv", f"_rep{i:02d}.csv") for i in (1, 2)]
            for name in names:
                (self.root / name).write_text(name, encoding="utf-8")
            cube = replace(self.cube, energy=self.cube.energy + (count - 1) * .01, Z=self.cube.Z / count)
            export_drr_png_and_dat(
                str(self.root), cube=cube, params=self.params, processed_name="Processed Data/DRR",
                export_base=f"scan_avg{count}", metadata_input_files=[("measurement", name) for name in names],
                metadata_processing={"derivative_order": None, "average_count": count})
        self.publish()
        row, = self.report.data["figures"]
        versions = row["versions"]
        self.assertEqual([v["average_count"] for v in versions], [1, 2])
        self.assertEqual([v["full_x"] for v in versions], [[1., 6.], [1.01, 6.01]])
        self.assertNotEqual(versions[0]["full_src"], versions[1]["full_src"])
        # Simulate an earlier release that saved only the focused PNGs.
        for version in versions:
            for field in ("full_x", "full_key", "full_src"):
                version.pop(field)
        self.publish()
        self.assertEqual([v["full_x"] for v in versions], [[1., 6.], [1.01, 6.01]])

    def test_changed_dat_and_missing_preview_are_recoverable(self):
        dat = self.export()["dat"]
        entries = collect(self.root)
        data = dat.read_bytes()
        dat.write_bytes(data + b"\n")
        with self.assertLogs(full_range.__name__, "WARNING"):
            self.report.ingest(self.root, entries)
        self.report.publish()
        self.assertNotIn("full_src", figures(self.report.html)[0]["versions"][0])
        dat.write_bytes(data)
        version, = self.publish()
        path = self.report.image(version["full_src"])
        path.unlink()
        self.assertNotIn("full_src", figures(self.report.snapshot())[0]["versions"][0])
        self.publish()
        self.assertTrue(path.is_file())
        self.assertEqual(len(self.report.data["figures"][0]["versions"]), 1)

    def test_report_edits_reuse_x_only_changes_and_backfill_verified_history(self):
        from ui_qt.quick.report_links import load_link, save_report_view

        self.export()
        config = self.root.parent / "links.json"
        report, _, _ = ReportLibrary(config).run("link", "", dict(root=str(self.root), output=str(self.folder)))
        row, = report.data["figures"]
        token = report.token(row["id"])
        record, cube, params, _, _, view = load_link(config, token)
        with patch.object(full_range, "_render", wraps=full_range._render) as render:
            view = save_report_view(config, token, record, cube, view, replace(params, xlim=(1.8, 5.3)))
            render.assert_not_called()
            save_report_view(config, token, record, cube, view, replace(params, cmap="magma"))
            self.assertEqual(render.call_count, 1)
        self.report = Report(self.folder, "YZ98003")
        versions = self.report.data["figures"][0]["versions"]
        expected = [v["full_src"] for v in versions]
        self.assertEqual(expected[0], expected[1])
        self.assertNotEqual(expected[0], expected[2])
        # Older catalogs have no preview fields. Recover the exact portable
        # display settings for each edit without modifying the original export.
        for version in versions:
            for key in ("full_src", "full_x", "full_key", "dat_sha256"):
                version.pop(key, None)
        self.publish()
        self.assertEqual([v["full_src"] for v in versions], expected)


if __name__ == "__main__":
    unittest.main()
