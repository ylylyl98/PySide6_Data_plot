"""Automatic window, multiplier and spike removal of SHG sweeps on invented spectra."""
import unittest
from dataclasses import replace

import numpy as np

from core.shg import ShgSweepData, process_shg_sweep
from core.shg_angle import decide, plate_in_name, turn
from core.shg_auto import analyze, compare, process_sweep, standard_settings
from core.shg_window import shared_window

WAVES, ANGLES = np.linspace(309., 589., 1024), np.arange(0., 360., 2.)


def line(center, height, sigma):
    return lambda w: height * np.exp(-((w - center) / sigma) ** 2 / 2)


def sweep(*, peak=450.9, height=300., sigma=1., noise=4., spikes=40, extra=None, waves=WAVES, factor=2, center=20.):
    rng = np.random.default_rng(0)
    signal = height * (.03 + .97 * np.cos(np.deg2rad(2 * factor * (ANGLES - center))) ** 2)
    spectra = 600 + signal[:, None] * line(peak, 1., sigma)(waves) + rng.normal(0, noise, (ANGLES.size, waves.size))
    if extra is not None:
        spectra += extra(waves)
    for _ in range(spikes):
        spectra[rng.integers(ANGLES.size), rng.integers(waves.size)] += rng.uniform(300, 9000)
    n = ANGLES.size
    return ShgSweepData("invented.csv", waves, spectra, ("rot2",) * n, ANGLES, ANGLES, np.zeros(n), np.ones(n, bool),
                        np.ones(n, bool), np.arange(n) + 2, {})


class WindowTest(unittest.TestCase):
    def test_finds_the_peak_and_its_background(self):
        for name, options, sides in (
                ("plain", {}, "both"), ("weak", dict(height=20.), "both"), ("wide", dict(sigma=2.), "both"),
                ("strong neighbour", dict(height=60., extra=line(461., 400., 1.)), "both"),
                ("laser light", dict(extra=line(441., 5000., .4)), "both"),
                ("luminescence", dict(extra=line(520., 3000., 40.)), "both"),
                ("short spectrum", dict(waves=np.linspace(448., 480., 120)), "right")):
            with self.subTest(name):
                window = analyze(sweep(**options), 450.).window
                self.assertTrue(window.found, window.message)
                self.assertAlmostEqual(window.peak_nm, 450.9, delta=.15)
                self.assertGreaterEqual(window.gate[1] - window.gate[0], 4.)
                self.assertEqual(window.sides, sides)

    def test_background_keeps_clear_of_another_signal(self):
        window = analyze(sweep(extra=line(457.5, 60., .6)), 450.).window
        self.assertGreater(window.right[0], 458.)

    def test_the_width_follows_the_width_of_the_peak(self):
        for sigma, low, high in ((.4, 4., 4.2), (1., 5.5, 6.), (1.3, 6., 6.), (2., 7., 8.)):
            for noise in (1., 25.):
                gate = analyze(sweep(sigma=sigma, noise=noise), 450.).window.gate
                self.assertTrue(low - .01 <= gate[1] - gate[0] <= high + .01, (sigma, noise, gate))

    def test_a_signal_that_ignores_the_angle_is_not_the_peak(self):
        for factor in (1, 2):
            found = analyze(sweep(height=25., peak=452., noise=8., extra=line(447., 60., 2.), factor=factor), 450.)
            self.assertFalse(found.window.found)
            self.assertIn("not the one that changes with the angle", found.problem)

    def test_a_peak_that_turns_itself_counts_beside_a_background_that_turns_more(self):
        broad = 400 * np.exp(-((WAVES - 443.) / 3.) ** 2 / 2) / (1 + np.exp((WAVES - 450.) / .8))
        for own, found in ((.4, True), (0., False)):
            data = sweep(height=0., noise=2., spikes=0, factor=1)
            turn = np.cos(np.deg2rad(4 * (ANGLES - 20)))
            data.spectra[:] += np.outer(300 * (1 + own * turn), line(450.9, 1., 1.2)(WAVES)) + np.outer(.36 + .35 * turn, broad)
            result = analyze(data, 450.)
            self.assertEqual((result.window.found, result.fit is not None), (found, found), result.problem)
            if found:
                self.assertAlmostEqual(result.fit.x_center_deg, 20, delta=.5)
                self.assertIn("changes with the angle as well", result.window.message)
            else:
                self.assertIn("not the one that changes with the angle", result.problem)

    def test_a_background_that_turns_against_the_peak_does_not_hide_it(self):
        hump = 300 * np.exp(-((WAVES - 445.) / 5.) ** 2 / 2)
        for factor in (1, 2):
            for shift, own in ((180, .3), (90, .3), (180, 0.), (90, 0.)):
                with self.subTest(factor=factor, shift=shift, own=own):
                    data = sweep(height=0., noise=2., spikes=0)
                    phase = np.deg2rad(4 * factor * (ANGLES - 20))
                    data.spectra[:] += (np.outer(300 * (1 + own * np.cos(phase)), line(450.9, 1., 1.4)(WAVES))
                                        + np.outer(.5 + .4 * np.cos(phase - np.deg2rad(shift)), hump))
                    found = analyze(data, 450.)
                    if own:
                        self.assertEqual(found.multiplier.value, factor, found.problem)
                        self.assertIn("changes with the angle as well", found.window.message)
                        self.assertLess(abs(found.fit.x_center_deg - 20 * factor), found.fit.x_center_uncertainty_deg + .02)
                    else:  # Its area has clear lobes all the same: those of the background that is subtracted.
                        self.assertIn("not the one that changes with the angle", found.problem)
                        self.assertIsNone(found.fit)

    def test_a_background_that_turns_too_enters_the_error(self):
        step = 40 / (1 + np.exp((WAVES - 451.) / .5)) * np.exp(-((WAVES - 447.) / 12.) ** 2)
        errors = []
        for turning in (0., .2):
            data = sweep(height=120., noise=2., spikes=0, factor=1, sigma=1.4)
            data.spectra[:] += np.outer(1 + turning * np.sin(np.deg2rad(4 * (ANGLES - 20))), step)
            fit = analyze(data, 450.).fit
            self.assertLess(abs(fit.x_center_deg - 20), 2 * fit.x_center_uncertainty_deg)
            self.assertGreaterEqual(fit.x_center_uncertainty_deg, fit.window_uncertainty_deg)
            errors.append(fit.window_uncertainty_deg)
        self.assertGreater(errors[1], 2 * errors[0])
        manual = process_sweep(data, standard_settings(450.9))
        self.assertIsNone(manual.fit.window_uncertainty_deg)
        self.assertNotIn("window_uncertainty_deg", manual.fit.to_dict())
        found = analyze(data, 450.)
        twist = compare(found, found).twist
        self.assertAlmostEqual(twist.delta_x_center_uncertainty_deg, 2 ** .5 * found.fit.x_center_uncertainty_deg)

    def test_no_certain_peak_keeps_the_usual_window_and_gives_no_angle(self):
        for name, options in (("none", dict(height=0.)), ("edge", dict(peak=456.3)), ("broad", dict(sigma=8.)),
                              ("hot pixel", dict(height=0., extra=lambda w: np.where(np.arange(w.size) == 517, 400., 0.)))):
            with self.subTest(name):
                found = analyze(sweep(**options), 450.)
                self.assertEqual((found.window.found, found.window.gate, found.fit), (False, (448., 452.), None))
                self.assertIn("the default window is used", found.problem)

    def test_one_window_for_reference_and_sample(self):
        first, second = (analyze(sweep(peak=p), 450.).window for p in (450., 451.5))
        both = shared_window((first, second), standard_settings(450.))
        self.assertEqual(both.gate, (first.gate[0], second.gate[1]))


class MultiplierTest(unittest.TestCase):
    def test_lobes_decide_and_the_name_only_confirms(self):
        for factor in (1, 2):
            found = analyze(sweep(factor=factor), 450.)
            self.assertEqual((found.multiplier.value, found.lobes), (factor, 4 * factor))
            self.assertAlmostEqual(found.fit.x_center_deg, 20. * factor, delta=.2)
        found = analyze(sweep(factor=1), 450., "a_hwpIN_b.csv")
        self.assertIsNone(found.multiplier.value)
        self.assertIsNone(found.fit)

    def test_only_a_clear_difference_decides(self):
        for one, two, named, expected in ((.03, .95, 2, 2), (.98, .001, None, 1), (.72, .02, None, 1), (.2, .77, 2, 2),
                                          (.74, .06, 2, None), (.4, .45, 2, None), (.12, .5, 2, None), (.3, .01, None, None),
                                          (.75, .5, None, None), (None, None, None, None), (-.4, .9, None, 2)):
            self.assertEqual(decide(one, two, named).value, expected, (one, two, named))

    def test_names_and_turns(self):
        self.assertEqual([plate_in_name(x) for x in ("a_hwpIN_532nm", "a_hwpOUT", "hwpIN_hwpOUT", "a_hwpinner")], [2, 1, None, None])
        self.assertTrue(turn(np.arange(360.)).full)
        self.assertTrue(turn(np.arange(0., 361., 5.)).full)
        self.assertFalse(turn(np.arange(0., 181.)).full)


class SpikeTest(unittest.TestCase):
    def test_a_narrow_peak_keeps_its_height_at_every_angle(self):
        clean, dirty = sweep(sigma=.25, spikes=0, noise=1.), sweep(sigma=.25, spikes=0, noise=1.)
        dirty.spectra[45, np.argmin(np.abs(WAVES - 451.6))] += 4000.
        settings = standard_settings(450.9)
        expected = process_shg_sweep(clean, replace(settings, remove_cosmic_rays=False)).integrated_area
        for data in (clean, dirty):
            np.testing.assert_allclose(process_shg_sweep(data, settings).integrated_area, expected, atol=6.)
        self.assertEqual(int(process_shg_sweep(dirty, settings).cosmic_pixels_removed[45]), 1)


if __name__ == "__main__":
    unittest.main()
