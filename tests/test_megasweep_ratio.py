"""Where the lever-arm ratio of a gate map comes from. Every name and value is made up."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.megasweep.acquisition import find_ratio, scan_conditions
from core.megasweep.axis_names import axis_decimals, axis_text
from tests.test_quick_megasweep_gate_maps import RATIO, write_scan


class RatioTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "YZ900"
        self.tables = write_scan(self.root)
        self.record, = (self.root / "megasweep").glob("*.metadata.json")

    def test_both_detectors_use_the_record(self):
        for table in self.tables.values():
            self.assertEqual(find_ratio(table), (RATIO, "record"))

    def test_the_settings_written_at_the_start(self):
        self.record.unlink()
        table = self.tables["Andor_InGaAs"]
        stem = table.stem.replace("_Andor_InGaAs", "")
        (table.parent / f"{stem}_pairs.meta.txt").write_text("points: 42\nratio: 1.3\n", encoding="utf-8")
        self.assertEqual(find_ratio(table), (RATIO, "record"))

    def test_a_renamed_table_is_found_by_its_time(self):
        table = self.tables["PIXIS"]
        renamed = table.with_name("YZ900_copy.csv")
        table.rename(renamed)
        value = json.loads(self.record.read_text(encoding="utf-8"))
        value.update(files=[], started_utc="2026-01-05T11:59:58Z", completed_utc="2026-01-05T13:00:00Z")
        self.record.write_text(json.dumps(value), encoding="utf-8")
        self.assertEqual(find_ratio(renamed), (RATIO, "record"))

    def test_other_measurements_of_the_sample(self):
        self.record.unlink()
        table = self.tables["PIXIS"]
        self.assertEqual(find_ratio(table), (None, ""))
        sweep = self.root / "Initial Data" / "YZ900_doping.csv"
        rows = [f"{RATIO * b / 10:.4f},{b / 10},1,2,3" for b in range(-50, 51)]
        sweep.write_text("\n".join(["Vtg_set,Vbg_set,700,701,702", *rows, ""]), encoding="utf-8")
        ratio, source = find_ratio(table)
        self.assertEqual(source, "sweep")
        self.assertAlmostEqual(ratio, RATIO, places=2)
        # A record of another sample or with a value nobody set does not count. One of this sample goes first.
        def other(name, sample, value):
            (sweep.parent / f"{name}.experiment.metadata.json").write_text(json.dumps(dict(
                experiment_type="line", files=[dict(path=f"{sample}_x.csv")], settings=dict(requested=dict(ratio=value)))), encoding="utf-8")
        other("a", "YZ901", 1.7)
        other("b", "YZ900", 1)
        self.assertEqual(find_ratio(table)[1], "sweep")
        other("c", "YZ900", 1.25)
        self.assertEqual(find_ratio(table), (1.25, "sample"))

    def test_conditions_name_only_what_is_known(self):
        found = scan_conditions(self.tables["PIXIS"])
        self.assertEqual((found["sample"], found["point"], found["detector"]), ("YZ900", "pa", "PIXIS 760 nm"))
        self.assertFalse(found["temperature"] or found["field"])

    def test_digits_follow_the_steps(self):
        noisy = [6.76 + .02 * i + 1e-9 for i in range(20)]
        digits = axis_decimals(noisy)
        self.assertEqual([axis_text(v, digits) for v in noisy[:3]], ["6.76", "6.78", "6.8"])
        self.assertEqual(axis_text(-1e-12, 2), "0")
        fine = [i / 3 / 1000 for i in range(50)]
        self.assertEqual(len({axis_text(v, axis_decimals(fine)) for v in fine}), len(fine))


if __name__ == "__main__":
    unittest.main()
