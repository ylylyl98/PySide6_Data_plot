"""No average mixes conditions unasked, and one that a person chose says what it mixes."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from core import average_conditions as conditions
from core.drr_quick_review import NoCompleteGroup, _groups, navigate_group, read_review_catalog
from tests import test_drr_quick_review as review

NAME = "YZ900_202612_p1_1.67KREF_690nmc_0p14sx20_TGonly"


def differs(first, second, **states):
    found = conditions.compare([conditions.state(Path(first + ".csv"), states.get("a", ())),
                                conditions.state(Path(second + ".csv"), states.get("b", ()))])
    return {key for key, _ in found.different}, set(found.partly)


class NameTests(unittest.TestCase):
    def test_every_condition_is_told_apart(self):
        cases = dict(position=("_p1_", "_p2_"), temperature=("1.67K", "4K"), center=("690nmc", "760nmc"), exposure=("0p14s", "0p2s"),
                     accumulation=("x20", "x4"), gate=("TGonly", "BGonly"), sample=("YZ900", "YZ901"), mode=("REF", "PL"))
        for key, (old, new) in cases.items():
            self.assertEqual(differs(NAME, NAME.replace(old, new)), ({key}, set()), key)
        pairs = dict(position=("_c1", "_c2"), rotation=("_RotIn39", "_RotIn84"), polarization=("_pol45", "_pol135"), magnetic_field=("_B=1T", "_B=2T"),
                     power=("_5uW", "_10uW"), detector=("_PIXIS", "_Andor"), label=("_strained", "_relaxed"))
        base = NAME.replace("_p1", "")
        for key, (old, new) in pairs.items():
            self.assertEqual(differs(base + old, base + new), ({key}, set()), key)
            if key != "label":
                self.assertEqual(differs(base + old, base), (set(), {key}), key)

    def test_repeats_and_dates_are_no_condition(self):
        for other in (NAME + "_rep2", NAME + "_rep02_003", NAME.replace("202612", "202611")):
            self.assertEqual(differs(NAME + "_rep1", other), (set(), set()), other)
        self.assertEqual(differs(NAME + "_RotIn_139", NAME + "_RotIn_184"), ({"rotation"}, set()))  # Not a repeat number.

    def test_a_scattering_power_is_the_same_and_a_step_is_not(self):
        power = lambda value: f"{NAME}_660nm_{value}uW"
        self.assertEqual(differs(power(5), power(5.2)), (set(), set()))
        self.assertEqual(differs(power(5), power(5.5)), ({"power"}, set()))
        self.assertEqual(differs(power(1000), f"{NAME}_660nm_1mW"), (set(), set()))

    def test_logged_settings_count_as_well(self):
        logged = (690., 140., 20, "setup A")
        self.assertEqual(differs(NAME, NAME, a=logged, b=logged), (set(), set()))
        self.assertEqual(differs(NAME, NAME, a=logged, b=(690., 140., 4, "setup B")), ({"accumulation", "setup"}, set()))
        self.assertEqual(differs(NAME, NAME, a=logged), (set(), {"setup"}))

    def test_missing_conditions_are_never_confirmed(self):
        same = lambda name, used=(): conditions.confirmed([(name + "_rep1.csv", ()), (name + "_rep2.csv", ())], conditions.stated(used))
        self.assertTrue(same(NAME))
        for part in ("_p1", "1.67K", "_690nmc", "_0p14sx20", "x20"):
            self.assertFalse(same(NAME.replace(part, "")), part)
        # Another file of this sample states a field. Here it is not known.
        self.assertFalse(same(NAME, [NAME + "_B=2T.csv"]))


class GroupTests(unittest.TestCase):
    source, capture, prefix = review.QuickReviewTests.source, review.QuickReviewTests.capture, NAME + "_"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.folder = self.root / "REF"
        self.folder.mkdir()
        self.log = self.root / "sample.experiment.events.jsonl"

    def groups(self):
        return sorted(sorted(p.name for p in group) for group in _groups(read_review_catalog(self.folder)[1]))

    def power(self, name, value):
        path = self.folder / name
        lines = path.read_text(encoding="utf-8").splitlines()
        path.write_text("\n".join([lines[0] + ",Power_uW", *(f"{x},{value}" for x in lines[1:])]) + "\n", encoding="utf-8")
        os.utime(path, (1000, 1000))

    def test_files_without_a_log_need_every_condition(self):
        good = [self.source(f"rep{i}", stamp=1000 + i) for i in (1, 2)]
        vague = [self.source(f"rep{i}", prefix="YZ900_p1_", stamp=1000 + i) for i in (1, 2)]
        self.assertEqual(self.groups(), sorted([good, *([x] for x in vague)]))

    def test_a_recorded_power_step_ends_a_group_and_scatter_does_not(self):
        names = [self.source(f"rep{i}", stamp=1000 + i) for i in (1, 2, 3)]
        for name, value in zip(names, (5, 5.1, 10)):
            self.power(name, value)
        self.assertEqual(self.groups(), [names[:2], names[2:]])

    def test_planned_repeats_of_one_run_need_no_complete_name(self):
        names = [self.source(f"rep{i}", prefix="YZ900_p1_") for i in (1, 2)]
        for i, name in enumerate(names, 1):
            self.capture(name, i, repeat=i, total=2)
        self.assertEqual(self.groups(), [names])
        self.assertEqual(navigate_group(self.folder, (), "latest"), tuple(names))
        self.power(names[0], 5)
        self.power(names[1], 10)
        with self.assertRaises(NoCompleteGroup):
            navigate_group(self.folder, (), "latest")

    def test_a_person_is_told_and_the_record_keeps_it(self):
        first = self.source("a", prefix=NAME + "_660nm5uW_RotIn39_")
        second = self.source("a", prefix=NAME + "_660nm10uW_RotIn84_", levels=(100,) * 3)
        files = [self.folder / first, self.folder / second]
        found = conditions.check(files, tables=True)
        self.assertEqual(conditions.warning(found), "Mixed conditions in this average: rotation RotIn 39 / RotIn 84; power 5 µW / 10 µW.")
        saved = json.loads(json.dumps(conditions.record(found, files)))
        self.assertTrue(saved["mixed"])
        self.assertEqual(saved["different"][1], dict(condition="power", values={first: "5 µW", second: "10 µW"}))
        same = [self.folder / self.source(f"rep{i}") for i in (1, 2)]
        self.assertEqual(conditions.warning(conditions.check(same, tables=True)), "")
        lines = same[1].read_text(encoding="utf-8").splitlines()
        same[1].write_text("\n".join([lines[0], *lines[:0:-1]]) + "\n", encoding="utf-8")
        self.assertIn("scan direction", conditions.warning(conditions.check(same, tables=True)))
        same[1].write_text("\n".join([lines[0], *(x.replace(",0,", ",3,", 1) for x in lines[1:])]) + "\n", encoding="utf-8")
        self.assertIn("gate sweep", conditions.warning(conditions.check(same, tables=True)))


if __name__ == "__main__":
    unittest.main()
