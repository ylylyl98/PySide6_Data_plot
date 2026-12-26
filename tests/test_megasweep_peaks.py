"""Likely peaks of made-up gate scans, how they are followed and the range that is recommended for each."""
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
    return peaks.track_peaks(ENERGY, spectra, x, y, intensity=(spectra + 1) * 1000, background=np.full(ENERGY.size, 1000.), **more)


def track_near(result, center):
    """The track of a feature with this center at each point."""
    off = [np.nanmedian(np.abs(track - center)) for track in result.energies]
    assert off and min(off) < .002, off
    return int(np.argmin(off))


class PeakTests(unittest.TestCase):
    def test_moving_weak_peak_beside_a_strong_one(self):
        moving = 1.845 + .0012 * (BG + TG)
        for phase in (0, np.pi, np.pi / 2):
            with self.subTest(phase=phase):
                spectra = scan([(moving, .03, .004, phase), (1.79, .4, .006, .5)], ripple=.01, tilt=.05)
                result = follow(spectra)
                track = track_near(result, moving)
                self.assertTrue(result.certain[track])
                self.assertGreater(np.isfinite(result.energies[track]).mean(), .95)
                self.assertLess(np.nanpercentile(np.abs(result.energies[track] - moving), 95), .0015)
                chosen = peaks.recommend_range(result, track)
                reach = .004 if phase == np.pi / 2 else .002
                self.assertLess(chosen.low, np.percentile(moving, 4) - reach)
                self.assertGreater(chosen.high, np.percentile(moving, 96) + reach)
                self.assertGreater(chosen.low, 1.79 + .012, "The strong neighbour is in the range")
                self.assertLess(chosen.high, moving.max() + .02)
                self.assertFalse(chosen.mixed)

    def test_nothing_is_marked_without_peaks(self):
        for spectra in (scan([], ripple=.02, tilt=.2), scan([]), np.zeros((BG.size, ENERGY.size))):
            result = follow(spectra)
            self.assertEqual(len(result.energies), 0)
            self.assertEqual([m for i in range(0, BG.size, 7) for m in peaks.marks(result.finder, spectra[i], result, i)], [])

    def test_a_peak_of_a_part_of_the_map_leaves_the_rest_empty(self):
        strength = np.where(np.abs(BG + TG) < 1.5, .03, 0.)
        result = follow(scan([(1.85, strength, .004, np.pi / 2), (1.77, .2, .006, 0)], ripple=.01))
        track = track_near(result, 1.85)
        found = np.isfinite(result.energies[track])
        self.assertGreater(found[strength > 0].mean(), .9)
        self.assertEqual(found[strength == 0].sum(), 0)
        chosen = peaks.recommend_range(result, track)
        self.assertTrue(1.838 < chosen.low < 1.846 and 1.854 < chosen.high < 1.862, chosen)
        absent, present = np.flatnonzero(strength == 0)[0], np.flatnonzero(strength > 0)[0]
        near = lambda frame: [m for m in peaks.marks(result.finder, scan([(1.85, strength, .004, np.pi / 2)])[frame], result, frame)
                              if abs(m["center"] - 1.85) < .003]
        self.assertEqual(near(absent), [])
        self.assertEqual([m["certain"] for m in near(present)], [True])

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

    def test_a_peak_that_passes_the_place_of_its_neighbour_is_reported(self):
        moving = 1.80 + .004 * (BG + TG)
        result = follow(scan([(moving, .1, .003, 0), (moving + .03, .1, .003, 0)]))
        chosen = peaks.recommend_range(result, track_near(result, moving))
        self.assertTrue(chosen.mixed)
        self.assertLess(chosen.low, np.percentile(moving, 5))
        self.assertGreater(chosen.high, np.percentile(moving, 95))

    def test_the_mark_is_on_the_point_further_from_the_background(self):
        for phase, expected in ((0, 1.85), (np.pi, 1.85), (np.pi / 2 + .6, None)):
            spectra = scan([(1.85, .1, .004, phase)], noise=.0003)
            result = follow(spectra)
            mark, = peaks.marks(result.finder, spectra[0], result, 0)
            shape = line(1.85, .004, phase)
            self.assertAlmostEqual(mark["energy"], expected or ENERGY[np.abs(shape).argmax()], delta=.0015)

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


if __name__ == "__main__":
    unittest.main()
