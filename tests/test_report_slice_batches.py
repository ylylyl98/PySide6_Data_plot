"""Megasweep cuts and exported series in the report: one entry for a series, and what each entry states. All data is made up."""
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.megasweep.slice_export import SeriesCancelled, export_slices
from core.megasweep.workflow import analyze, export_result, load_dataset
from core.report.catalog import collect
from core.report import acquisition
from core.report.gate_maps import FIELDS, NEW_FIELDS
from core.report.project import Report
from core.report.public import public_report
from tests.test_megasweep_slice_export import settings, write_scan


class SliceBatchReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve() / "YZ900"
        self.path, background = write_scan(self.root / "megasweep")
        self.data, self.background = load_dataset(self.path, "Reflection"), [str(background)]
        self.out = self.root / "Processed Data" / "Megasweep" / "scan"

    def report(self, name="report", automatic=True):
        report = Report(self.root.parent / name, "YZ900")
        if automatic: report.data["automatic"] = True
        return report

    def test_a_report_made_by_hand_states_the_same(self):
        export_slices(self.data, settings(), self.background, self.out)
        for values in (dict(view="rc_p2p"), dict(view="rc_peak", rc_feature="dip"), dict(cut_value=0.)):
            p = {**settings(), "energy_min": 1.67, "energy_max": 1.73, **values}
            export_result(analyze(self.data, p, self.background), self.out, parameters=p)
        found = []
        for automatic in (True, False):
            report = self.report(f"report {automatic}", automatic)
            report.ingest(self.root, collect(self.root))
            figures = {f["id"]: f for f in public_report(report)["figures"]}
            found.append({key: {k: v for k, v in f.items() if k in (*FIELDS, *NEW_FIELDS, "slice_batch_latest", *acquisition.published())} for key, f in figures.items()})
        self.assertEqual(found[0], found[1])
        self.assertEqual(len(found[1]), 5)
        named = set().union(*found[1].values())
        self.assertLessEqual({"map_quantity", "map_method", "acquisition_id", "slice_fixed_axis", "slice_fixed_value", "slice_count", "slice_batch_latest"}, named)

    def test_a_cancelled_series_is_in_no_report(self):
        seen = []
        with self.assertRaises(SeriesCancelled):
            export_slices(self.data, settings(), self.background, self.out, cancelled=lambda: any("BG: 2 of 4" in text for text in seen),
                          progress=lambda current, total, text: seen.append(text))
        folder = self.out / "fixed_BG_DRR_N"
        pictures = {path: path.stat().st_mtime_ns for path in folder.glob("*.png")}
        self.assertGreaterEqual(len(pictures), 2)
        self.assertFalse(list(folder.glob("*.mp4")))
        report = self.report()
        for batch in (None, list(pictures)):  # The whole folder, or these pictures by name.
            self.assertEqual(list(collect(self.root, batch, *(["megasweep"] if batch else []))), [])
            report.ingest(self.root, collect(self.root, batch, *(["megasweep"] if batch else [])))
        self.assertEqual(public_report(report)["figures"], [])
        # A copy of the folder can have its pictures before its settings, or half of them.
        stated = (folder / "settings.json").read_bytes()
        for content in (None, b"", stated[:200]):
            if content is None: (folder / "settings.json").unlink()
            else: (folder / "settings.json").write_bytes(content)
            self.assertEqual(list(collect(self.root)), [], content)
        (folder / "settings.json").write_bytes(stated)
        # Another export adds what is missing. Then both series are there.
        export_slices(self.data, settings(), self.background, self.out)
        self.assertEqual({path: path.stat().st_mtime_ns for path in pictures}, pictures)
        report.ingest(self.root, collect(self.root))
        self.assertEqual({f["title"]: f["slice_count"] for f in public_report(report)["figures"]}, {"fixed_BG_DRR_N": 4, "fixed_TG_DRR_N": 3})

    def test_a_figure_without_an_image_checksum_stops_no_update(self):
        export_slices(self.data, settings(), self.background, self.out)
        report = self.report()
        old = dict(id="old", position="", workflow="DRR", product="DR/R", dat="old.dat", dat_sha256="b" * 64, versions=[dict(src="images/old.png", when="1")])
        report.data["figures"] = [dict(old)]
        for _ in range(2):  # The second time, the series is known as well.
            report.ingest(self.root, collect(self.root))
            self.assertEqual(report.data["figures"][0], old)
            self.assertEqual({f["title"] for f in report.data["figures"][1:]}, {"fixed_BG_DRR_N", "fixed_TG_DRR_N"})

    def test_a_series_is_one_entry(self):
        paths, _ = export_slices(self.data, settings(), self.background, self.out)
        report = self.report()
        report.ingest(self.root, collect(self.root, [Path(p) for p in paths], "megasweep"))
        first = public_report(report)["figures"]
        self.assertEqual(len(first), 2)
        report.ingest(self.root, collect(self.root))  # The whole folder brings nothing else.
        self.assertEqual(public_report(report)["figures"], first)
        figure = next(f for f in first if f["slice_fixed_axis"] == "BG")
        folder = self.out / "fixed_BG_DRR_N"
        self.assertEqual({key: figure[key] for key in ("slice_varying_axis", "slice_fixed_unit", "slice_quantity", "map_background", "slice_count",
                                                      "slice_color_scale", "slice_movie", "slice_batch_latest", "title", "product")},
                         dict(slice_varying_axis="TG", slice_fixed_unit="V", slice_quantity="DRR", map_background="N", slice_count=4,
                              slice_color_scale="shared", slice_movie="fixed_BG_DRR.mp4", slice_batch_latest=True, title="fixed_BG_DRR_N", product="Slices"))
        view = json.loads((folder / "settings.json").read_text(encoding="utf-8"))["view"]
        self.assertEqual([figure["vmin"], figure["vmax"]], view["clim"])
        self.assertNotIn("lever_arm_ratio", figure)
        bound = figure["versions"][-1]["data_file"]
        self.assertEqual((bound["content"], bound["name"], bound["size_bytes"]), ("megasweep_slices", "index.csv", (folder / "index.csv").stat().st_size))
        self.assertNotIn(str(self.root), json.dumps(first))
        # Another scale is another batch, and the last one counts.
        import time
        time.sleep(1.1)
        paths, _ = export_slices(self.data, settings(cmap="RdBu"), self.background, self.out)
        report.ingest(self.root, collect(self.root, [Path(p) for p in paths], "megasweep"))
        batches = [f for f in public_report(report)["figures"] if f["slice_fixed_axis"] == "BG"]
        self.assertEqual({f["title"]: f["slice_batch_latest"] for f in batches}, {"fixed_BG_DRR_N": False, "fixed_BG_DRR_N_002": True})
        self.assertEqual(len({f["acquisition_id"] for f in public_report(report)["figures"]}), 1)

    def test_every_file_names_the_axes_alike(self):
        """The report, the tables, the settings and the folders. A reader compares them."""
        from core.megasweep.workflow import load_dataset
        pl = load_dataset(self.data["source_path"], "PL")
        for data, backgrounds in ((self.data, self.background), (pl, [])):
            for more, names in ((dict(cut_type="x"), {"BG": "TG", "TG": "BG"}),
                                (dict(cut_type="doping", transformed=True, ratio=.5), {"doping": "efield", "efield": "doping"})):
                with self.subTest(mode=data["mode"], names=names):
                    out = self.root / "Processed Data" / "Megasweep" / f"{data['mode']} {len(more)}"
                    paths, _ = export_slices(data, dict(settings(), **more), backgrounds, out)
                    report = self.report(f"report {data['mode']} {len(more)}")
                    report.ingest(self.root, collect(self.root, [Path(p) for p in paths], "megasweep"))
                    stated = {f["title"]: (f["slice_fixed_axis"], f["slice_varying_axis"]) for f in public_report(report)["figures"]}
                    self.assertEqual({fixed for fixed, _ in stated.values()}, set(names))
                    for folder in out.iterdir():
                        if not folder.is_dir(): continue
                        fixed, varying = stated[folder.name]
                        self.assertEqual(varying, names[fixed])
                        self.assertEqual(folder.name.split("_")[1], fixed)
                        record = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
                        self.assertEqual((record["fixed"]["name"], record["varying"]["name"]), (fixed, varying))
                        self.assertEqual(record["movie"].split("_")[1], fixed)
                        with (folder / "index.csv").open(encoding="utf-8", newline="") as stream: rows = list(csv.DictReader(stream))
                        self.assertEqual({row["fixed_axis"] for row in rows}, {fixed})
                        for row in rows:
                            self.assertEqual({row[key].split("_")[1] for key in ("csv", "png")}, {fixed})
                            with (folder / row["csv"]).open(encoding="utf-8", newline="") as stream: cells = list(csv.reader(stream))
                            self.assertEqual((cells[1][cells[0].index("fixed_axis")], cells[0][0]), (f"{fixed} (V)", f"{varying} (V)"))

    def test_maps_and_cuts_of_one_scan_belong_together(self):
        for values in (dict(view="rc_p2p"), dict(view="rc_peak"), dict(cut_value=0.), dict(cut_type="efield", cut_value=0., ratio=1., transformed=True),
                       dict(cut_value=1., color_auto=False, vmin=0., vmax=.2)):
            p = {**settings(), "energy_min": 1.67, "energy_max": 1.73, **values}
            export_result(analyze(self.data, p, self.background), self.out, parameters=p)
        report = self.report()
        report.ingest(self.root, collect(self.root))
        figures = public_report(report)["figures"]
        self.assertEqual((len(figures), len({f["acquisition_id"] for f in figures})), (5, 1))
        maps = {f["map_quantity"]: f for f in figures if "map_quantity" in f}
        self.assertEqual(maps["rc_p2p"]["energy_range_ev"], [1.67, 1.73])
        zero, = (f for f in figures if f.get("slice_fixed_axis") == "BG" and "vmin" not in f)
        self.assertEqual((zero["slice_fixed_value"], zero["slice_fixed_unit"], zero["slice_varying_axis"]), (0, "V", "TG"))
        typed, = (f for f in figures if "vmin" in f)
        self.assertEqual((typed["vmin"], typed["vmax"], typed["cmap"]), (0, .2, "RdBu_r"))
        field, = (f for f in figures if f.get("slice_fixed_axis") == "efield")
        self.assertEqual((field["lever_arm_ratio"], field["lever_arm_convention"], field["slice_varying_axis"]), (1, "TG+rBG", "doping"))
        # Entries from before stay as they are when the folder is read again.
        for row in report.data["figures"]:
            row["gate_map"] = {k: v for k, v in row["gate_map"].items() if k not in NEW_FIELDS} if "map_quantity" in row["gate_map"] else {}
        before = public_report(report)["figures"]
        report.ingest(self.root, collect(self.root))
        self.assertEqual(public_report(report)["figures"], before)


if __name__ == "__main__":
    unittest.main()
