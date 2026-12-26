"""Likely peaks of made-up gate scans, how they are followed and the range that is recommended for each."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from core.megasweep import peaks
from core.megasweep.megasweep_analysis import compute_rc_at_energy_map, compute_rc_peak_to_peak_map

ENERGY = np.linspace(1.70, 1.95, 500)
BG, TG = (axis.ravel() for axis in np.meshgrid(np.linspace(-6, 6, 30), np.linspace(-6, 6, 24), indexing="ij"))


def line(center, width, phase):
    """A resonance: a peak at phase 0, a dip at pi, one after the other at pi/2."""
    return (np.exp(1j * phase) * 1j / ((ENERGY - center) / width + 1j)).real


def scan(features, noise=.001, ripple=0., tilt=0., seed=1):
    """``features`` give center, strength, width and phase at each point."""
    clean = tilt * (ENERGY - 1.8) / .1 + ripple * np.sin(2 * np.pi * ENERGY / .08)
    spectra = np.tile(clean, (BG.size, 1))
    for center, strength, width, phase in features:
        for i in range(BG.size):
            spectra[i] += np.broadcast_to(strength, BG.shape)[i] * line(np.broadcast_to(center, BG.shape)[i], width, phase)
    return spectra + np.random.default_rng(seed).normal(0, noise, spectra.shape)


def follow(spectra, x=BG, y=TG, **more):
    return peaks.track_peaks(ENERGY, spectra, x, y, grouping=peaks.gate_grouping(x, y, (1, 1), (-1, 1)),
                             background=np.full(ENERGY.size, 1000.), **more)


def track_near(result, center):
    """The track of a feature with this center at each point."""
    off = [np.nanmedian(np.abs(track - center)) for track in result.energies]
    assert off and min(off) < .0035, off  # The high point of a line with a dip beside it is not its center.
    return int(np.argmin(off))


def dense_scan(noise=.0006):
    """Many points at each doping: a strong peak and a weak narrow one, on channels of 0.4 meV."""
    energy = np.linspace(1.70, 1.95, 625)
    x, y = (axis.ravel() for axis in np.meshgrid(np.linspace(-6, 6, 60), np.linspace(-6, 6, 50), indexing="ij"))
    weak, strong = 1.85 + .0006 * (y - x), 1.775 + .0005 * (x + y)
    resonance = lambda center, width, phase: (np.exp(1j * phase) * 1j / ((energy - center[:, None]) / width + 1j)).real
    spectra = .012 * resonance(weak, .0016, np.pi / 2) + .25 * (1 + .03 * (x + y))[:, None] * resonance(strong, .004, .7)
    return energy, spectra + np.random.default_rng(5).normal(0, noise, spectra.shape), x, y, weak, strong


class PeakTests(unittest.TestCase):
    def test_places_in_a_dense_scan_lie_between_the_channels(self):
        energy, spectra, x, y, weak, strong = dense_scan()
        found = peaks.track_peaks(energy, spectra, x, y, grouping=peaks.gate_grouping(x, y, (1, 1), (-1, 1)), background=np.full(energy.size, 1000.))
        self.assertEqual(sorted(found.direct), [False, True])
        for direct, center in ((True, strong), (False, weak)):
            with self.subTest(direct=direct):
                i = list(found.direct).index(direct)
                there = np.isfinite(found.energies[i])
                self.assertGreater(there.mean(), .5)
                scatter = [np.std((places[i] - center)[there]) for places in (found.energies, found.channels[0])]
                self.assertLess(scatter[0], .75 * scatter[1])
                self.assertGreater(np.unique(found.energies[i, there]).size, 20 * np.unique(found.channels[0, i, there]).size)
                # Nothing else depends on the finer place.
                self.assertLessEqual(np.nanmax(abs(found.energies[i] - found.channels[0, i])), .5001 * (energy[1] - energy[0]))
                from dataclasses import replace
                whole = replace(found, energies=found.channels[0], high=found.channels[1], low=found.channels[2], channels=None)
                self.assertEqual(peaks.recommend_range(found, i), peaks.recommend_range(whole, i))

    def test_spectra_without_values_do_not_hide_a_peak(self):
        energy, spectra, x, y, _, _ = dense_scan()
        spectra[::40] = np.nan
        found = peaks.track_peaks(energy, spectra, x, y, grouping=peaks.gate_grouping(x, y, (1, 1), (-1, 1)), background=np.full(energy.size, 1000.))
        self.assertEqual(sorted(found.direct), [False, True])
        self.assertTrue(np.isnan(found.energies[:, ::40]).all())

    def test_one_peak_has_a_largest_span_and_step(self):
        config, doping = peaks.PeakConfig(), np.arange(40)
        self.assertTrue(peaks._bounded(1.8 + .0014 * doping, doping, config))
        self.assertFalse(peaks._bounded(1.8 + .0016 * doping, doping, config), "Farther than one peak goes")
        self.assertFalse(peaks._bounded(1.8 + .026 * (doping > 20), doping, config), "Farther than one peak jumps")
        self.assertTrue(peaks._bounded(1.8 + .024 * (doping > 20), doping, config))

    def test_marks_follow_the_peak_of_the_shown_spectrum(self):
        moving = 1.845 + .0012 * (BG + TG)
        there = BG + TG > -6
        result = follow(scan([(moving, .03 * there, .004, 0), (1.79, .4, .006, .5)]))
        track = track_near(result, np.where(there, moving, np.nan))
        fixed = next(m["energy"] for m in peaks.marks(None, scan=result) if m["peak"] == track)
        for frame in (0, 200, 600):
            with self.subTest(frame=frame):
                found = peaks.marks(None, scan=result, frame=frame)
                self.assertEqual(sorted(m["peak"] for m in found), list(range(len(result.energies))))
                mark = next(m for m in found if m["peak"] == track)
                self.assertEqual(mark["here"], bool(there[frame]))
                if there[frame]: self.assertLess(abs(mark["energy"] - moving[frame]), .001)
                else: self.assertEqual(mark["energy"], fixed)

    def test_moving_weak_peak_beside_a_strong_one(self):
        moving = 1.845 + .0012 * (BG + TG)
        for phase in (0, np.pi, np.pi / 2):
            with self.subTest(phase=phase):
                spectra = scan([(moving, .03, .004, phase), (1.79, .4, .006, .5)], ripple=.01, tilt=.05)
                result = follow(spectra)
                track = track_near(result, moving)
                self.assertTrue(result.certain[track])
                self.assertGreater(np.isfinite(result.energies[track]).mean(), .95)
                off = result.energies[track] - moving
                self.assertLess(np.nanpercentile(np.abs(off - np.nanmedian(off)), 95), .0008)
                self.assertLess(abs(np.nanmedian(off)), .0035 if phase == np.pi / 2 else .0003)
                chosen = peaks.recommend_range(result, track)
                reach = .004 if phase == np.pi / 2 else .002
                self.assertLess(chosen.low, np.percentile(moving, 4) - reach)
                self.assertGreater(chosen.high, np.percentile(moving, 96) + reach)
                self.assertGreater(chosen.low, 1.79 + .012, "The strong neighbour is in the range")
                self.assertLess(chosen.high, moving.max() + .02)
                self.assertEqual(chosen.mixed_fraction, 0)

    def test_nothing_is_marked_without_peaks(self):
        for spectra in (scan([], ripple=.02, tilt=.2), scan([]), np.zeros((BG.size, ENERGY.size))):
            self.assertEqual(peaks.marks(None, scan=follow(spectra)), [])

    def test_a_peak_of_a_part_of_the_map_leaves_the_rest_empty(self):
        strength = np.where(np.abs(BG + TG) < 1.5, .03, 0.)
        result = follow(scan([(1.85, strength, .004, np.pi / 2), (1.77, .2, .006, 0)], ripple=.01))
        track = track_near(result, 1.85)
        found = np.isfinite(result.energies[track])
        self.assertGreater(found[strength > 0].mean(), .85)
        self.assertLess(found[strength == 0].mean(), .01)
        chosen = peaks.recommend_range(result, track)
        self.assertTrue(1.838 < chosen.low < 1.847 and 1.853 < chosen.high < 1.862, chosen)

    def test_missing_points_and_lost_spectra(self):
        moving = 1.83 + .001 * (BG - TG)
        spectra = scan([(moving, .05, .004, 0)])
        keep = np.random.default_rng(3).random(BG.size) > .15
        spectra[::17] = np.nan
        spectra[5, 100] = np.nan
        spectra[6, 200:202] += 3  # A cosmic ray.
        result = follow(spectra[keep], BG[keep], TG[keep])
        track = track_near(result, moving[keep])
        lost = ~np.isfinite(spectra[keep]).any(axis=1)
        self.assertTrue(np.isnan(result.energies[track][lost]).all())
        self.assertGreater(np.isfinite(result.energies[track][~lost]).mean(), .97)
        self.assertLess(np.nanmax(np.abs(result.energies[track] - moving[keep])), .002)

    def test_a_sudden_jump_is_one_peak_with_one_mark(self):
        doping = BG + TG
        center = np.where((doping > -1.) & (doping < .6), 1.852, np.where(doping > 5, 1.829, 1.84)) + .0001 * (TG - BG)
        spectra = scan([(center, .03, .0025, np.pi / 2), (1.79, .3 + .1 * np.tanh(BG), .006, 0)], ripple=.01)
        result = follow(spectra)
        moved = track_near(result, center + .0025)
        self.assertEqual(sum(np.nanmedian(row) > 1.81 for row in result.energies), 1)
        found = np.isfinite(result.energies[moved])
        self.assertGreater(found.mean(), .85)
        error = np.abs(result.energies[moved] - center)[found]
        self.assertLess(np.percentile(error, 95), .004)
        chosen = peaks.recommend_range(result, moved)
        self.assertTrue(1.80 < chosen.low < 1.829 and 1.852 < chosen.high < 1.86, chosen)
        marks = peaks.marks(None, scan=result)
        self.assertEqual([round(m["energy"], 2) for m in marks][0], 1.79)
        self.assertEqual(len(marks), 2, marks)
        self.assertTrue(all(m["certain"] for m in marks))
        self.assertEqual(marks[1]["energy"], result.energies[moved, np.nanargmax(result.contrast[moved])])

    def test_wide_strong_peaks_get_a_mark_each(self):
        strength = .3 + .1 * np.tanh(BG)
        result = follow(scan([(1.76 + .0003 * BG, strength, .010, 0), (1.86, strength[::-1], .012, 0)]))
        self.assertEqual([round(m["energy"], 2) for m in peaks.marks(None, scan=result) if m["certain"]], [1.76, 1.86])

    def test_the_height_of_strong_and_weak_peaks(self):
        strong = .3 + .1 * np.tanh(BG)
        clean = scan([(1.76, strong, .010, 0), (1.86, .03, .003, np.pi / 2)], noise=0, tilt=.3)
        result = follow(clean + np.random.default_rng(1).normal(0, .001, clean.shape))
        big, small = track_near(result, 1.76), track_near(result, 1.86)
        self.assertEqual((bool(result.direct[big]), bool(result.direct[small])), (True, False))
        frame = 300
        read = lambda place: np.interp(place, ENERGY, clean[frame])
        self.assertAlmostEqual(result.contrast[big, frame], read(result.high[big, frame]) - read(result.low[big, frame]), delta=.004)
        # Without the wide background that the strong line and the tilt make there.
        flat = follow(scan([(1.76, .3, .010, 0), (1.86, .03, .003, np.pi / 2)]))
        self.assertAlmostEqual(np.nanmedian(result.contrast[small]), np.nanmedian(flat.contrast[track_near(flat, 1.86)]), delta=.001)
        self.assertGreater(np.nanmin(result.contrast), 0)

    def test_a_side_outside_the_spectrum_has_no_height(self):
        energy = np.linspace(1.8, 1.9, 201)
        spectra = np.tile(.02 * np.exp(-((energy - 1.85) / .004) ** 2), (3, 1))
        height = lambda *places, direct=False: peaks.peak_height(energy, spectra, spectra, *map(np.array, places), direct)
        found = height([1.85, 1.805, 1.84], [1.842, 1.812, 1.85])
        np.testing.assert_array_equal(np.isfinite(found), [True, False, False])
        self.assertAlmostEqual(height([1.85] * 3, [1.842] * 3, direct=True)[0], .02 * (1 - np.exp(-4)), delta=1e-4)

    def test_places_are_finer_than_the_channels(self):
        moving = 1.85 + .0001 * (BG + TG)
        result = follow(scan([(moving, .3 + .02 * np.tanh(BG), .008, 0)], noise=.0005))
        track = track_near(result, moving)
        self.assertLess(np.nanstd(result.energies[track] - moving), .25 * (ENERGY[1] - ENERGY[0]))

    def test_only_neighbours_without_a_known_direction(self):
        result = peaks.track_peaks(ENERGY, scan([(1.84 + .0012 * (BG + TG), .05, .004, 0)]), BG, TG)
        self.assertGreater(np.isfinite(result.energies[track_near(result, 1.84 + .0012 * (BG + TG))]).mean(), .9)

    def test_a_feature_of_the_background_is_uncertain(self):
        spectra = scan([(1.85, .05 + .02 * np.tanh(BG), .004, 0)])
        for background, certain in ((np.full(ENERGY.size, 1000.), True), (1000 * (1 - .1 * line(1.85, .004, 0)), False),
                                    (np.where(ENERGY > 1.83, 5., 1000.), False)):
            result = peaks.track_peaks(ENERGY, spectra, BG, TG, background=background)
            self.assertEqual(bool(result.certain[track_near(result, 1.85)]), certain)

    def test_settings_scan_order_and_cancel(self):
        spectra = scan([(1.85, .05, .004, 0)])
        repeated = np.r_[BG[:200], BG[:200]], np.r_[TG[:200], TG[:200]]
        result = follow(spectra[:400], *repeated)
        self.assertGreater(np.isfinite(result.energies[track_near(result, 1.85)]).mean(), .95)
        self.assertIsNone(peaks.track_peaks(ENERGY[:5], spectra[:, :5], BG, TG))
        with self.assertRaises(InterruptedError):
            follow(spectra, cancelled=lambda: True)

    def test_existing_maps_keep_their_values(self):
        spectra = scan([(1.85, .05, .004, 0)])
        window = (ENERGY >= 1.84) & (ENERGY <= 1.86)
        np.testing.assert_array_equal(compute_rc_peak_to_peak_map(spectra, ENERGY, 1.84, 1.86),
                                      spectra[:, window].max(axis=1) - spectra[:, window].min(axis=1))
        np.testing.assert_allclose(compute_rc_at_energy_map(spectra, ENERGY, 1.8451), [np.interp(1.8451, ENERGY, row) for row in spectra],
                                   rtol=1e-9)


NAMES = ("Vbg_axis_a_set", "Vtg_axis_b_set")


class FollowedMapTests(unittest.TestCase):
    """The maps of one peak, through the same functions as the page and the saved files."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.center = 1.845 + .0012 * (BG + TG)  # By more than its width, so it is not a strong peak in one place.
        self.strength = np.where(BG - TG > 9, 0, .05)
        contrast = scan([(self.center, self.strength, .003, 0), (1.79, .3 + .1 * np.tanh(BG), .006, 0)])
        self.background = self.folder / "YZ900_Nback.csv"
        wave = [f"{w:.6f}" for w in 1239.841984 / ENERGY]
        self.background.write_text("\n".join((",".join(wave), ",".join(["1000"] * ENERGY.size))) + "\n")
        self.data = dict(mode="Reflection", source_path=str(self.folder / "YZ900.csv"), Intensity=1000 * (1 + contrast), energy=ENERGY,
                         wavelength=np.array(wave, float), x_data=BG, y_data=TG, x_name=NAMES[0], y_name=NAMES[1], top_gate_axis="y",
                         axis_space="gate")
        from core.megasweep.peak_maps import scan_peaks
        found = scan_peaks(self.data, np.full(ENERGY.size, 1000.), dict(ratio=1., convention="TG+rBG", peak_groups="doping"))
        self.mark = next(m["energy"] for m in peaks.marks(None, scan=found) if m["energy"] > 1.81)

    def map(self, **values):
        from core.megasweep.workflow import analyze
        return analyze(self.data, dict(dict(energy_min=1.82, energy_max=1.87), **values), [str(self.background)])

    def test_both_maps_follow_the_same_peak(self):
        both = self.map(view="rc_both", p2p_mode="peak", rc_feature="track", track_energy=self.mark)
        height, place = both["data"]["z_flat"], both["second"]["data"]["z_flat"]
        index = both["data"]["idx_flat"]
        there = self.strength[index] > 0
        np.testing.assert_array_equal(np.isfinite(height), np.isfinite(place))
        self.assertGreater(np.isfinite(place)[there].mean(), .9)
        self.assertLess(np.isfinite(place)[~there].mean(), .05)
        self.assertLess(np.nanpercentile(np.abs(place - self.center[index]), 95), .001)
        self.assertEqual((both["export_label"], both["second"]["export_label"]),
                         ("rc_p2p_tracked_1.82-1.87eV", "rc_position_tracked_1.82-1.87eV"))
        self.assertIn("Tracked RC peak-to-peak 1.82–1.87 eV", both["title"])
        self.assertEqual(len(self.data["_peak_scans"]), 1)
        self.assertEqual((both["signal_label"], both["second"]["signal_label"]),
                         ("Tracked RC peak-to-peak (linear baseline)", "Tracked RC peak position (eV)"))
        self.assertIn("eV · linear baseline", both["title"])
        strong = self.map(view="rc_p2p", p2p_mode="peak", track_energy=1.79, energy_min=1.77, energy_max=1.81)
        self.assertEqual((strong["signal_label"], strong["diagnostics"]["tracked_p2p"]), ("Tracked RC peak-to-peak", "direct"))
        self.assertNotIn("baseline", strong["title"])
        # Outside the range is empty, never the edge of the range.
        lower = self.map(view="rc_peak", rc_feature="track", track_energy=self.mark, energy_max=1.846)["data"]["z_flat"]
        self.assertTrue(np.isnan(lower[self.center[index] > 1.847]).all())
        self.assertGreater(np.isfinite(lower[there & (self.center[index] < 1.845)]).mean(), .9)

    def test_a_range_without_a_peak_is_an_empty_map(self):
        from core.megasweep.workflow import export_result
        empty = self.map(view="rc_p2p", p2p_mode="peak", energy_min=1.90, energy_max=1.92)
        self.assertTrue(np.isnan(empty["data"]["z_flat"]).all())
        self.assertEqual(len(export_result(empty, self.folder / "out")), 3)
        from core.megasweep.figure_text import empty_note
        self.assertEqual(empty_note(empty), "No peak was found in this range")

    def test_another_peak_never_stands_in_for_the_chosen_one(self):
        from core.megasweep.figure_text import empty_note
        # The strong peak is in this range, the chosen one is not.
        for chosen in (self.mark, 1.90):
            both = self.map(view="rc_both", p2p_mode="peak", rc_feature="track", track_energy=chosen, energy_min=1.77, energy_max=1.81)
            for part in (both, both["second"]):
                self.assertTrue(np.isnan(part["data"]["z_flat"]).all())
                self.assertEqual(empty_note(part), "The chosen peak was not found in this range")
        self.assertEqual(empty_note(self.map(view="rc_p2p", p2p_mode="peak", track_energy=self.mark)), "")
        self.assertEqual(empty_note(self.map(view="rc_p2p")), "")

    def test_the_height_follows_the_scale_of_the_reference(self):
        one, two = (self.map(view="rc_p2p", p2p_mode="peak", track_energy=self.mark, background_scale=s)["data"]["z_flat"] for s in (1., 2.))
        np.testing.assert_allclose(two, one / 2)

    def test_saved_files_state_the_method(self):
        from core.megasweep.workflow import export_result
        from core.report.gate_maps import fields
        out = self.folder / "out"
        fixed = self.map(view="rc_p2p", rc_feature="auto")
        spectra, window = self.data["Intensity"] / 1000 - 1, (ENERGY >= 1.82) & (ENERGY <= 1.87)
        np.testing.assert_allclose(np.sort(fixed["data"]["z_flat"]), np.sort(np.ptp(spectra[:, window], axis=1)))
        first = export_result(fixed, out)
        recipe = json.loads(Path(first[2]).read_text())["parameters"]
        self.assertFalse({"p2p_mode", "track_energy", "peak_groups"} & set(recipe), "A map in a fixed range changed its record")
        self.assertEqual(export_result(self.map(view="rc_p2p", rc_feature="track", track_energy=self.mark), out), first)
        saved = {}
        for name, values in (("p2p", dict(view="rc_p2p", p2p_mode="peak")), ("place", dict(view="rc_peak", rc_feature="track")),
                             ("auto", dict(view="rc_peak", rc_feature="auto"))):
            png = Path(export_result(self.map(track_energy=self.mark, **values), out)[1])
            saved[name] = fields(png, json.loads(png.with_suffix(".json").read_text()))
        self.assertEqual([saved[n].get("map_baseline") for n in ("p2p", "place", "auto")], ["linear", None, None])
        self.assertEqual({name: (f["map_method"], f.get("peak_energy_ev"), f["energy_range_ev"]) for name, f in saved.items()},
                         {"p2p": ("tracked_peak", self.mark, [1.82, 1.87]), "place": ("tracked_peak", self.mark, [1.82, 1.87]),
                          "auto": ("auto", None, [1.82, 1.87])})
        self.assertEqual(fields(Path(first[1]), json.loads(Path(first[2]).read_text()))["map_method"], "fixed_range")
        self.assertFalse([p.name for p in out.iterdir() if "_00" in p.name])

    def test_directions_in_which_a_peak_can_jump(self):
        from core.megasweep.peak_maps import grouping
        values = dict(ratio=.5, convention="TG+rBG", peak_groups="doping")
        gates = grouping(self.data, values)
        np.testing.assert_allclose(gates.jump, TG + .5 * BG)
        self.assertIsNone(grouping(self.data, dict(values, peak_groups="adjacent")))
        for names, jump in ((("Doping", "Vbias"), BG), (("Vbias", "Doping"), TG)):
            np.testing.assert_allclose(grouping(dict(self.data, x_name=names[0], y_name=names[1]), values).jump, jump)
        self.assertIsNone(grouping(dict(self.data, x_name="a", y_name="b"), values))


if __name__ == "__main__":
    unittest.main()
