import csv
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.report.peak_plot import collect_peak_plots


_SOURCE = "YZ354_pan1_9T_1.67K_RotIn49deg.csv"
_HEADER = ("peak_id", "feature_kind", "B_T", "branch", "E_peak_eV", "delta_E_eV", "status",
           "delta_E_Kp_minus_K_eV")


class PeakPlotTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name).resolve()
        self.root = self.parent / "Experiment"
        self.directory = self.root / "Processed Data" / "MCD Peak Shift"

    def export(self, folder, name="Valley.csv", **metadata):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        self.write_csv(path)
        self.write_metadata(path, **metadata)
        return path

    @staticmethod
    def write_csv(path, count=15):
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(_HEADER)
            for field in range(count):
                writer.writerow((1, "peak", field, "B increasing", 1.61, -0.001, "tracked", 0.002))

    @staticmethod
    def write_metadata(path, **metadata):
        payload = dict(workflow="MCD Peak Shift", output=path.name, created_utc="2026-10-01T01:02:03Z",
                       source_descriptor={"name": rf"Z:\unshared\{_SOURCE}"}, analysis_id="Peak_281",
                       analysis_identity={"result_type": "Valley splitting"})
        payload.update(metadata)
        path.with_suffix(".metadata.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_legacy_csv_renders_all_rows_and_portable_identity(self):
        path = self.export(self.directory / "Source_PeakShift")
        (entry,) = collect_peak_plots(self.root)
        self.assertEqual(entry["source"], _SOURCE)
        self.assertEqual(entry["device"], "YZ354")
        self.assertEqual(entry["position"], "pan1")
        self.assertEqual(entry["date"], "2026-10-01")
        self.assertEqual(entry["product"], "Valley splitting")
        self.assertTrue(entry["editable"])
        self.assertEqual(entry["png"], "")
        self.assertEqual(entry["dat_sha256"], sha256(path.read_bytes()).hexdigest())
        self.assertEqual(entry["dat"], path.relative_to(self.root).as_posix())
        self.assertNotIn("unshared", json.dumps(entry, default=lambda v: "image"))
        self.assertTrue(entry["generated_png"].startswith(b"\x89PNG"))
        self.assertFalse(path.with_suffix(".png").exists())
        from core.mcd_peak_figure import _legacy, _SPLITTING
        _, series, _ = _legacy(path.read_bytes(), {}, _SPLITTING)
        self.assertEqual(series[0]["x"], list(range(15)))
        self.assertEqual(series[0]["y"], [2.] * 15)
        self.write_metadata(path, source_descriptor={"name": "/other/private/" + _SOURCE})
        self.assertEqual(collect_peak_plots(self.root), [entry])

    def test_incremental_batch_can_read_explicit_external_csv_only(self):
        path = self.export(self.parent / "Selected output")
        self.export(self.parent / "Selected output", "Unselected.csv")
        self.assertEqual(collect_peak_plots(self.root), [])
        (entry,) = collect_peak_plots(self.root, [path])
        self.assertEqual(entry["dat"], "Valley.csv")
        self.assertEqual(entry["metadata"], "Valley.metadata.json")
        self.assertNotIn(str(self.parent), json.dumps(entry, default=lambda v: "image"))
        across_boundary = self.root / ".." / "Selected output" / path.name
        self.assertEqual(collect_peak_plots(self.root, [across_boundary]), [])

    def test_invalid_sidecars_and_empty_exports_are_ignored(self):
        self.export(self.directory, "Wrong.csv", output="../Wrong.csv")
        self.export(self.directory, "Other.csv", workflow="MCD")
        empty = self.export(self.directory, "Empty.csv")
        self.write_csv(empty, count=0)
        missing = self.directory / "Missing.csv"
        self.write_csv(missing)
        self.assertEqual(collect_peak_plots(self.root), [])

    def test_symlink_csv_and_sidecars_are_ignored(self):
        original = self.export(self.parent / "External")
        self.directory.mkdir(parents=True)
        linked_csv = self.directory / original.name
        local_csv = self.directory / "Local.csv"
        self.write_csv(local_csv)
        try:
            linked_csv.symlink_to(original)
            local_csv.with_suffix(".metadata.json").symlink_to(original.with_suffix(".metadata.json"))
        except OSError:
            self.skipTest("Creating symlinks is unavailable")
        self.write_metadata(linked_csv)
        self.assertEqual(collect_peak_plots(self.root), [])
