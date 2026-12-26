"""All cuts of a scan in one export: names, one scale, reuse, cancelling and reading back. All data is made up."""
import csv
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from core.megasweep import slice_export
from core.megasweep.slice_export import SeriesCancelled, export_slices, plan, slice_record
from core.megasweep.axis_names import file_token
from core.megasweep.workflow import cut_axes, load_dataset
from ui_qt.quick.megasweep_state import new_state

ENERGY = np.linspace(1.60, 1.80, 60)


def write_scan(folder, names=("BG_set", "TG_set"), first=(-2., -1., 0., 1.), second=(-1., 0., 2.), *, second_fast=False, readbacks=()):
    """A reflection scan with one line whose strength follows both axes, and its reference spectrum."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    points = [(a, b) for b in second for a in first] if not second_fast else [(a, b) for a in first for b in second]
    wave = 1239.841984 / ENERGY
    path = folder / "YZ900~scan.csv"
    with path.open("w", newline="") as stream:
        rows = csv.writer(stream)
        rows.writerow([*names, *readbacks, *(f"{w:.5f}" for w in wave)])
        for a, b in points:
            line = 1000 * (1 + .02 * (3 + a + b) * np.exp(-((ENERGY - 1.7 - .004 * a) / .01) ** 2))
            rows.writerow([a, b, *([a + b, a - b] if readbacks else []), *(f"{v:.6f}" for v in line)])
    background = folder / "YZ900_Nback.csv"
    with background.open("w", newline="") as stream:
        csv.writer(stream).writerows([[f"{w:.5f}" for w in wave], [1000.] * len(wave)])
    return path, background


def settings(**values):
    return dict(new_state("Reflection")["values"], view="slice", cut_type="x", background_role="n", auto_background_scale=False,
                background_scale=1., export_dpi=60, **values)


def table(path):
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


class SliceExportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()

    def scan(self, *args, **options):
        path, background = write_scan(self.root / "data", *args, **options)
        return load_dataset(path, "Reflection"), [str(background)]

    def test_both_axes_with_one_scale(self):
        data, background = self.scan()
        p = settings()
        self.assertEqual(plan(data, p)["counts"], [("BG", 4), ("TG", 3)])
        paths, notices = export_slices(data, p, background, self.root / "out")
        self.assertEqual(notices, [])
        folders = sorted(path.name for path in (self.root / "out").iterdir())
        self.assertEqual(folders, ["fixed_BG_DRR_N", "fixed_TG_DRR_N"])
        folder = self.root / "out" / "fixed_BG_DRR_N"
        rows = table(folder / "index.csv")
        self.assertEqual([row["png"] for row in rows][0], "fixed_BG_-2.000V_DRR.png")
        self.assertEqual([float(row["fixed_value"]) for row in rows], [-2, -1, 0, 1])
        for row in rows:
            self.assertEqual(row["csv_sha256"], sha256((folder / row["csv"]).read_bytes()).hexdigest())
        self.assertTrue((folder / "fixed_BG_DRR.mp4").stat().st_size)
        self.assertEqual({Image.open(path).size for path in folder.glob("*.png")}, {Image.open(folder / rows[0]["png"]).size})
        record = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual((record["status"], record["count"], record["movie"], record["same_scale"]), ("complete", 4, "fixed_BG_DRR.mp4", True))
        low, high = record["view"]["clim"]
        # One scale means the range over every cut, so no single cut decides it.
        self.assertGreater(high, .11)
        self.assertLess(low, high)
        one = slice_record(folder / rows[0]["png"])
        other = slice_record(folder / rows[3]["png"])
        self.assertEqual((one["parameters"]["vmin"], one["parameters"]["vmax"]), (low, high))
        self.assertEqual((other["parameters"]["vmin"], other["parameters"]["cut_value"]), (low, 1.))

    def test_the_table_gives_back_the_numbers(self):
        data, background = self.scan()
        export_slices(data, settings(), background, self.root / "out")
        from core.megasweep.workflow import analyze
        cut = analyze(data, settings(cut_value=1.), background)["data"]
        path = self.root / "out" / "fixed_BG_DRR_N" / "fixed_BG_+1.000V_DRR.csv"
        with path.open(encoding="utf-8") as stream:
            header, *rows = csv.reader(stream)
        count = len(cut["energy"])
        self.assertEqual((header[0], header[count + 1]), ("TG (V)", "fixed_axis"))
        np.testing.assert_array_equal(np.array(header[1:count + 1], np.float32), np.asarray(cut["energy"], np.float32))
        np.testing.assert_array_equal(np.array([row[1:count + 1] for row in rows], np.float32), np.asarray(cut["spectra"], np.float32))
        self.assertEqual([float(row[0]) for row in rows], [-1, 0, 2])

    def test_folders_are_reused_or_new(self):
        data, background = self.scan()
        out = self.root / "out"
        export_slices(data, settings(), background, out)
        before = {path: path.stat().st_mtime_ns for path in out.rglob("*.*")}
        export_slices(data, settings(), background, out)
        self.assertEqual(before, {path: path.stat().st_mtime_ns for path in out.rglob("*.*")})
        export_slices(data, settings(cmap="RdBu"), background, out)
        export_slices(data, settings(), background, out, same_scale=False)
        names = {path.name for path in out.iterdir()}
        self.assertEqual(names, {f"fixed_{axis}_DRR_N{end}" for axis in ("BG", "TG") for end in ("", "_002", "_own")})
        own = json.loads((out / "fixed_BG_DRR_N_own" / "settings.json").read_text())
        self.assertEqual((own["same_scale"], own["view"]["color_mode"]), (False, "frame"))
        # Typed limits win over the choice.
        export_slices(data, settings(color_auto=False, vmin=-.1, vmax=.3), background, self.root / "typed", same_scale=False)
        typed = json.loads((self.root / "typed" / "fixed_BG_DRR_N" / "settings.json").read_text())
        self.assertEqual((typed["same_scale"], typed["view"]["clim"]), (True, [-.1, .3]))

    def test_cancelled_and_continued(self):
        data, background = self.scan()
        out, seen = self.root / "out", []
        with self.assertRaises(SeriesCancelled):
            export_slices(data, settings(), background, out, cancelled=lambda: any("2 of 4" in text for text in seen),
                          progress=lambda current, total, text: seen.append(text))
        folder = out / "fixed_BG_DRR_N"
        self.assertEqual(len(list(folder.glob("*.png"))), 2)
        self.assertEqual(len(table(folder / "index.csv")), 2)
        self.assertEqual(json.loads((folder / "settings.json").read_text())["status"], "incomplete")
        self.assertFalse(list(folder.glob("*.tmp")))
        kept = {path: path.stat().st_mtime_ns for path in folder.glob("*.png")}
        export_slices(data, settings(), background, out)
        self.assertEqual({path: path.stat().st_mtime_ns for path in kept}, kept)
        self.assertEqual((len(table(folder / "index.csv")), sorted(p.name for p in out.iterdir())),
                         (4, ["fixed_BG_DRR_N", "fixed_TG_DRR_N"]))

    def test_a_failed_movie_keeps_the_pictures(self):
        data, background = self.scan()
        with patch.object(slice_export, "export_movie", side_effect=RuntimeError("no encoder")):
            paths, notices = export_slices(data, settings(), background, self.root / "out")
        self.assertEqual(notices[0], "The BG movie could not be made: no encoder")
        folder = self.root / "out" / "fixed_BG_DRR_N"
        self.assertEqual((len(list(folder.glob("*.png"))), len(list(folder.glob("*.csv"))), list(folder.glob("*.mp4"))), (4, 5, []))
        self.assertIsNone(json.loads((folder / "settings.json").read_text())["movie"])

    def test_the_axes_are_those_of_the_scan(self):
        for number, (names, fast, expected) in enumerate((
                (("Doping_set", "Vbias_set"), False, [("Doping", "V"), ("Vbias", "V")]),
                (("Vbias_set", "Doping_set"), True, [("Vbias", "V"), ("Doping", "V")]),
                (("Doping_axis_a_set", "Vbias_axis_b_set"), True, [("Doping", "V"), ("Vbias", "V")]),
                (("E-field_set", "Vbias_set"), False, [("E-field", "V"), ("Vbias", "V")]),
                (("Field_axis_a_set (T)", "Temperature_axis_b_set (K)"), False, [("Field", "T"), ("Temperature", "K")]))):
            with self.subTest(names=names):
                readbacks = ("BG_meas", "TG_meas") if number < 3 else ()
                path, background = write_scan(self.root / str(number), names, second_fast=fast, readbacks=readbacks)
                data = load_dataset(path, "Reflection")
                p = settings()
                p["transformed"] = False
                self.assertEqual({(axis["name"], axis["unit"]) for axis in cut_axes(data, p)}, set(expected))
                out = self.root / f"out{number}"
                p["cut_type"] = cut_axes(data, p)[0]["key"]
                export_slices(data, p, [str(background)], out)
                self.assertEqual({path.name for path in out.iterdir()}, {f"fixed_{file_token(name)}_DRR_N" for name, _ in expected})
                name, unit = expected[1]
                row = table(out / f"fixed_{file_token(name)}_DRR_N" / "index.csv")[0]
                self.assertEqual((row["fixed_axis"], row["unit"]), (name, unit))
                self.assertIn(f"{ {'Doping': 'D', 'E-field': 'E'}.get(name, name)} = ", row["title"])
                self.assertTrue(row["csv"].endswith(unit + "_DRR.csv"), row["csv"])
                with (out / f"fixed_{file_token(name)}_DRR_N" / row["csv"]).open() as stream:
                    self.assertEqual(next(csv.reader(stream))[0], f"{expected[0][0]} ({expected[0][1]})")

    def test_a_picture_of_a_series_opens_again(self):
        from core.pptx_figure_index import FigureIndex
        from ui_qt.quick.report_scans import prepare
        data, background = self.scan()
        out = self.root / "Processed Data" / "Megasweep" / "scan"
        export_slices(data, settings(), background, out)
        png = out / "fixed_BG_DRR_N" / "fixed_BG_+1.000V_DRR.png"
        index = FigureIndex(self.root)
        for records in (index.find_png(png), index.lookup_image(png.read_bytes())):
            record, = records
            self.assertEqual((record.png_path, record.workflow, record.snapshot["parameters"]["cut_value"]), (png, "megasweep", 1.))
        self.assertEqual(len(index.scan()), 7)
        opened = []
        class Child:
            def open_report_figure(self, root, recipe): opened.append(recipe)
        prepare(self.root, png, png.with_name("settings.json"), "megasweep")(Child())
        self.assertEqual((opened[0]["source_path"], opened[0]["parameters"]["cut_value"]), (data["source_path"], 1.))


if __name__ == "__main__":
    unittest.main()
