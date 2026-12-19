import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from core.report.catalog import collect


STEM = "YZ301_pan1_9T_3.6KREF_700nmc_0.4sx10_RotIn30deg_TG−1BG=0_PIXIS"


def source(number=None, *, stem=STEM, folder="Initial Data/REF", revision="1"):
    name = stem + (f"_rep{number:02d}" if number is not None else "") + ".csv"
    return dict(role="measurement", filename=name, name=f"{folder}/{name}", sha256=revision * 64)


class AverageKeyTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def entry(self, sources, *, workflow="DRR", count=None, stem=None, width=1., derivative=None,
              background="BN", scan="TG+BG (V)", ref="px", created="2026-12-18T10:30:00+08:00",
              limits=None):
        directory = self.root / "Processed Data" / workflow
        directory.mkdir(parents=True, exist_ok=True)
        stem = stem or f"scan_avg{len(sources)}_DR_R_BN"
        dat = directory / (stem + ".dat")
        png = directory / (stem + ".png")
        dat.write_text("Energy\t1\t2\n1\t2\t3\n2\t3\t4\n")
        Image.new("RGB", (3, 3)).save(png)
        processing = dict(y_axis_label=scan, derivative_order=derivative, background_kind=background.lower())
        if count is not None:
            processing["average_count"] = count
        figure = dict(plot=dict(png_width_scale=width), data_file=dat.name, created_utc=created,
                      png_background=background)
        if limits is not None:
            figure["plot"].update(zip(("xlim", "ylim"), limits))
        if workflow == "PL":
            figure["role"] = "linear"
        payload = dict(operation=workflow, processing=processing, created_utc="2025-01-01T00:00:00Z",
                       sources=[dict(role="background", name=f"{ref}.csv"), *sources],
                       outputs=[png.name, dat.name], figures={png.name: figure})
        dat.with_suffix(".metadata.json").write_text(json.dumps(payload), encoding="utf-8")
        item, = collect(self.root, [png, dat])
        return item

    def test_baseline_repeats_and_changed_reference_are_one_series(self):
        first = self.entry([source()], count=1)
        members = [source(i) for i in range(1, 9)]
        pair = self.entry(members[:2], count=2)
        full = self.entry(members, count=8)
        updated = self.entry(members[::-1], ref="pan1", count=8, stem="scan_avg8_DR_R_BN_01")
        self.assertRegex(first["average_key"], r"^[a-f0-9]{32}$")
        self.assertEqual(first["exported_utc"], "2026-12-18T02:30:00.000000+00:00")
        self.assertTrue(first["average_base"])
        for item in (pair, full, updated):
            self.assertEqual(item["average_key"], first["average_key"])
            self.assertFalse(item["average_base"])
        self.assertEqual(updated["average_count"], 8)
        self.assertEqual(full["average_members"], sorted(set(updated["average_members"])))
        self.assertEqual(len(set(full["average_members"])), 8)
        self.assertLess(set(pair["average_members"]), set(full["average_members"]))
        for member in full["average_members"]:
            self.assertRegex(member, r"^[a-f0-9]{32}$")
        changed = self.entry([source(1), source(2, revision="2")])
        self.assertNotEqual(pair["average_members"], changed["average_members"])

    def test_drr_uses_each_figure_range_without_changing_legacy_key(self):
        members = [source(1), source(2)]
        legacy = self.entry(members)
        clipped = self.entry(members, limits=((1.4, 1.8), [2, -1]))
        partial = self.entry(members, limits=([1, 2], "bad range"))
        self.assertNotIn("average_limits", legacy)
        self.assertEqual(clipped["average_key"], legacy["average_key"])
        self.assertEqual(clipped["average_limits"], [[1.4, 1.8], [2., -1.]])
        self.assertEqual(partial["average_limits"], [[1., 2.], None])
        pl = self.entry(members, workflow="PL", limits=((1.4, 1.8), [2, -1]))
        self.assertNotIn("average_limits", pl)

    def test_distinct_measurements_products_and_widths_remain_separate(self):
        base = self.entry([source()])
        variants = [self.entry([source(stem=STEM.replace("30deg", "75deg"))]),
                    self.entry([source(folder="Initial Data/other")]),
                    self.entry([source()], width=2.), self.entry([source()], derivative=2),
                    self.entry([source()], background="PN"), self.entry([source()], scan="BG"),
                    self.entry([source()], workflow="PL")]
        self.assertEqual(len({item["average_key"] for item in [base, *variants]}), 8)
        pl = self.entry([source(1), source(2)], workflow="PL", stem="scan_PL_linear", count=2)
        self.assertEqual(pl["average_key"], variants[-1]["average_key"])

    def test_ambiguous_incomplete_or_nonconsecutive_inputs_do_not_merge(self):
        for group in ([source(2), source(3)], [source(1), source(3)], [source(1), source(1)],
                      [source(), source(1)], [source(1), source(2, folder="other")],
                      [source(1), source(2, stem=STEM.replace("pan1", "pan2"))],
                      [source(stem=STEM + "_rep01_001")], [source(stem="unknown")]):
            self.assertEqual(self.entry(group)["average_key"], "")
        self.assertEqual(self.entry([source()], count=8)["average_key"], "")
        self.assertEqual(self.entry([source()], stem="scan_avg8_DR_R_BN")["average_key"], "")
        self.assertEqual(self.entry([source()], workflow="PL", stem="single_PL_linear")["average_key"], "")
