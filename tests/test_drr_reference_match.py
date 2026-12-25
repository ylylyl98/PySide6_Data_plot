"""References are sorted by the same rule that the automatic results use."""
import os
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import time
import unittest

import numpy as np

from core.drr_quick_review import read_review_catalog, recommend_backgrounds
from core.drr_reference_match import File, compare, fit, names_apart, rank, reference_kind

SCAN = "YZ900_p5_1.67KREF_760nmc_0.25sx4_TGonly_PIXIS.csv"
WAVES = {"PIXIS": np.linspace(700., 820., 24), "Andor_InGaAs": np.linspace(1180., 1020., 24)}


def write(folder, name, minutes=0, *, waves=None, sweep=None, dead=False):
    """One made-up CSV, measured ``minutes`` after the scan."""
    waves = WAVES["Andor_InGaAs" if "InGaAs" in name else "PIXIS"] if waves is None else waves
    sweep = reference_kind(name) == "CSV" if sweep is None else sweep
    gates = np.linspace(-1., 1., 5) if sweep else np.zeros(5)
    path = folder / name
    signal = np.full((5, len(waves)), 100.) + np.arange(5)[:, None] * .01
    if dead:
        signal[:, 3] = -1.
    np.savetxt(path, np.column_stack((gates, gates, signal)),
               delimiter=",", header="Vbg,Vtg," + ",".join(f"{w:.4f}" for w in waves), comments="", encoding="utf-8")
    stamp = 1_760_000_000 + minutes * 60
    os.utime(path, (stamp, stamp))
    return path


def name(kind, point="p5", exposure="0.25sx4", center="760nmc", kelvin="1.67K", detector="PIXIS", extra=""):
    return f"YZ900_{point}_{kelvin}REF_{center}_{exposure}_{extra}{kind}_{detector}.csv"


class ReferenceMatchTests(unittest.TestCase):
    def note(self, reference, scan=SCAN):
        found = fit(File(reference, reference_kind(reference)), [File(scan)])
        return found.key[1], found.usable, found.note, found.unknown

    def test_only_equal_conditions_come_first_and_differences_are_named(self):
        self.assertEqual(self.note(name("nBackground")), (0, True, "", ""))
        for reference, note in (
                (name("nBackground", exposure="0.5sx4"), "500 ms ≠ 250 ms"),
                (name("nBackground", point="p5n2"), "p5n2 ≠ p5"),
                (name("nBackground", center="1100nmc"), "1100 nm ≠ 760 nm"),
                (name("nBackground", kelvin="20K"), "20 K ≠ 1.67 K"),
                (name("BNbackground", exposure="0.5sx4"), "500 ms ≠ 250 ms"),
                (name("nBackground", point="p6", exposure="0.5sx4"), "p6 ≠ p5 · 500 ms ≠ 250 ms")):
            with self.subTest(reference=reference):
                self.assertEqual(self.note(reference), (2, False, note, ""))
        optical = SCAN.replace("TGonly", "9T_RotIn4deg_2uW_TGonly")
        self.assertEqual(self.note(name("nBackground", extra="0T_RotIn94deg_1uW_"), optical)[2],
                         "0 T ≠ 9 T · RotIn 94° ≠ 4° · 1 µW ≠ 2 µW")

    def test_an_unrecorded_condition_is_no_difference_but_sorts_later(self):
        for reference, unknown in (("YZ900_1.67KREF_760nmc_0.25sx4_Pbackground_001.csv", "spot"),
                                   ("YZ900_p5_1.67KREF_760nmc_nBackground_PIXIS.csv", "exposure")):
            with self.subTest(reference=reference):
                self.assertEqual(self.note(reference), (1, False, "", unknown))

    def test_a_bn_spot_is_no_evidence(self):
        self.assertEqual(self.note(name("BNbackground", point="p9")), (0, True, "", ""))

    def test_accumulations_matter_only_where_the_csv_is_not_known_to_hold_their_mean(self):
        for kind in "BNbackground", "nBackground", "pBackground":
            self.assertEqual(self.note(name(kind, exposure="0.25sx8")), (0, True, "", ""))
        scan = SCAN.replace("PIXIS", "Andor_InGaAs")
        self.assertEqual(self.note(name("nBackground", exposure="0.25sx8", detector="Andor_InGaAs"), scan)[:3],
                         (2, False, "×8 ≠ ×4"))
        self.assertEqual(self.note(name("BNbackground", exposure="0.25sx8", detector="Andor_InGaAs"), scan),
                         (1, True, "×8 ≠ ×4", ""))
        logged = (760., 250., 4, "a")
        self.assertTrue(compare(name("nBackground"), SCAN, (760., 250., 25, "a"), logged).usable)
        self.assertFalse(compare(name("nBackground"), SCAN, (760., 500., 25, "a"), logged).usable)

    def test_logged_settings_count_as_well(self):
        reference, logged = name("nBackground"), (760., 250., 4, "a")
        self.assertTrue(compare(reference, SCAN, logged, logged).usable)
        self.assertEqual(compare(reference, SCAN, (760., 500., 4, "a"), logged).apart, (("exposure", 500., 250.),))
        self.assertFalse(compare(reference, SCAN, logged, ()).usable)

    def test_all_selected_scans_must_fit(self):
        other = SCAN.replace("0.25sx4", "0.5sx4")
        found = fit(File(name("nBackground"), "N"), [File(SCAN), File(other)])
        self.assertEqual((found.usable, found.note), (False, "250 ms ≠ 500 ms"))
        for_one = found.key
        for_none = fit(File(name("nBackground", exposure="1sx4"), "N"), [File(SCAN), File(other)]).key
        for_both = fit(File(name("nBackground"), "N"), [File(SCAN), File(SCAN.replace("TGonly", "BGonly"))]).key
        self.assertEqual(sorted((for_none, for_both, for_one)), [for_both, for_one, for_none])

    def test_a_map_names_its_detector_center_in_another_way(self):
        scan = "YZ900~tg-8to+7x6_bg-8to+7x7~VbNC~760nm_0.25sx4~p5_PIXIS.csv"
        self.assertEqual(names_apart((((scan,), (name("nBackground"),)),), complete=False), "")
        self.assertEqual(names_apart((((scan,), (name("nBackground", center="1100nmc", exposure="0.5sx4"),)),),
                                     complete=False), "1100 nm ≠ 760 nm · 500 ms ≠ 250 ms")

    def test_the_list_and_the_automatic_results_agree(self):
        """Random folders: exactly what the list calls fitting is what an automatic result would use."""
        choose = random.Random(7)
        used = total = 0
        for _ in range(6):
            with TemporaryDirectory() as temporary:
                folder = Path(temporary).resolve()
                scan = write(folder, SCAN)
                files = []
                for index in range(24):
                    changes = {key: value for key, value in dict(point="p5n2", exposure=choose.choice(("0.5sx4", "0.25sx8")),
                               center="1100nmc", kelvin="20K").items() if choose.random() < .15}
                    kind = choose.choice(("BNbackground", "nBackground", "pBackground", "N_back", "background")) + f"_{index:02}"
                    files.append(write(folder, name(kind, **changes), choose.randrange(-300, 300),
                                       waves=WAVES["PIXIS"] + 1 if choose.random() < .1 else None,
                                       sweep=choose.random() < .1, dead=choose.random() < .1))
                snapshot = read_review_catalog(str(folder))
                automatic = {item.source for item in recommend_backgrounds(str(folder), (scan.name,), snapshot=snapshot)}
                *_, fits = rank(folder, [(str(path), reference_kind(path.name)) for path in files], [str(scan)])
                self.assertEqual({Path(path).name for path, found in fits.items() if found.usable}, automatic)
                used, total = used + len(automatic), total + len(files)
        self.assertTrue(0 < used < total)

    def test_the_gates_are_checked_whatever_the_log_holds(self):
        from core.drr_quick_review import _Capture, reference_gate_problem
        with TemporaryDirectory() as temporary:
            path = write(Path(temporary).resolve(), name("nBackground"), sweep=True)
            entry = _Capture(0., 0., ("a", "b"), 1, "", 1, 1, 5, (760., 250., 4, {"a": 1}))
            self.assertEqual(reference_gate_problem(path, entry), "Gate voltages change")

    def test_every_way_to_write_a_reference_name(self):
        for text, kind in (("N_back", "N"), ("P-back", "P"), ("Pbackground_2", "P"), ("BNbackground", "BN"),
                           ("background", "Background"), ("TGonly", "CSV")):
            self.assertEqual(reference_kind(name(text)), kind)
        self.assertEqual(self.note(name("background")), (1, False, "", "BN, P or N"))
        behind = "YZ900_Pback_{}_1.67KREF_760nmc_0.25sx4_PIXIS.csv"
        self.assertEqual(self.note(behind.format("p6"))[2:], ("p6 ≠ p5", ""))
        self.assertEqual(self.note(behind.format("p5"))[2:], ("", ""))
        self.assertEqual(self.note(name("nBackground", detector="Andor_InGaAs"))[2], "Andor InGaAs ≠ PIXIS")
        mapped = "YZ900~tg-8to+7x6_bg-8to+7x7~VbNC~{}nm_0.25sx4~p5_PIXIS.csv"
        for center, unknown in (("760", ""), ("532", "wavelength")):
            found = fit(File(name("nBackground", center="760nm"), "N"), [File(mapped.format(center))], complete=False)
            self.assertEqual((found.note, found.unknown), ("", unknown))

    def test_the_time_and_the_header_decide_between_equal_names(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary).resolve()
            scan = write(folder, SCAN)
            far, near = write(folder, name("nBackground_1"), -90), write(folder, name("pBackground"), 20)
            axis = write(folder, name("nBackground_2"), 1, waves=WAVES["PIXIS"][:12])
            detector = write(folder, name("nBackground", center="1100nmc", exposure="0.5sx4", detector="Andor_InGaAs"), 1)
            sweep = write(folder, name("nBackground_3"), 1, sweep=True)
            dead = write(folder, name("nBackground_4"), 1, dead=True)
            *_, fits = rank(folder, [(str(p), "N") for p in (far, near, axis, detector, sweep, dead)], [str(scan)])
        order = sorted(fits, key=lambda path: fits[path].key)
        self.assertEqual([Path(p) for p in order[:2]], [near, far])
        self.assertEqual({fits[str(axis)].note, fits[str(detector)].note, fits[str(sweep)].note, fits[str(dead)].note},
                         {"700–757 nm ≠ 700–820 nm", "Andor InGaAs ≠ PIXIS", "Gate voltages change",
                          "Signal missing or not positive"})

    def test_hundreds_of_references_are_compared_quickly(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary).resolve()
            scan = write(folder, SCAN)
            files = [(str(write(folder, name(f"nBackground_{i:03}", exposure=("0.25sx4", "0.5sx4")[i % 2]), i)), "N") for i in range(400)]
            start = time.perf_counter()
            fits = next(rank(folder, files, [str(scan)]))
            elapsed = time.perf_counter() - start
        self.assertEqual(sum(found.usable for found in fits.values()), 200)
        self.assertLess(elapsed, 10)


if __name__ == "__main__":
    unittest.main()
