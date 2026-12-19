"""Synthetic energy derivatives, independent of a measurement folder or GUI."""
from dataclasses import replace
import unittest

import numpy as np

from core.loader import DataCube
from core.load_cancellation import LoadCancellation, LoadCancelled, load_scope
from core.processing import apply_sg_derivative_energy
from ui_qt.quick.drr_workflow import DrrRequest, process_drr


def spectrum(width=20, noise=.01):
    x = np.arange(-160, 161)
    gates = np.arange(9)
    z = np.exp(-4*np.log(2)*((x[None, :] - gates[:, None])/width)**2)
    z += noise * np.random.default_rng(5432).normal(size=z.shape)
    return DataCube(1.8 + x*.00025, gates, z, "Gate", "Synthetic", "DR/R")


class D2eTests(unittest.TestCase):
    def process(self, source, mode="auto", **kwargs):
        return process_drr(source, DrrRequest((), d2e_mode=mode, **kwargs))

    def test_auto_responds_to_width_and_noise_and_replays_manually(self):
        source = spectrum()
        original = source.Z.copy()
        result = self.process(source)
        self.assertEqual(result.d2e.method, "gaussian")
        self.assertIsNone(result.second_window)
        self.assertIsNone(result.d2e.polyorder)
        self.assertGreater(self.process(spectrum(36)).d2e.sigma_mev,
                           self.process(spectrum(9)).d2e.sigma_mev)
        self.assertGreater(self.process(spectrum(noise=.04)).d2e.sigma_mev,
                           self.process(spectrum(noise=.001)).d2e.sigma_mev)
        self.assertEqual(result.d2e, self.process(replace(source, Z=-source.Z*5)).d2e)
        replay = self.process(source, "gaussian", gaussian_sigma_mev=result.d2e.sigma_mev)
        np.testing.assert_array_equal(result.second.Z, replay.second.Z)
        np.testing.assert_array_equal(original, source.Z)
        self.assertIs(result.raw, source)
        self.assertLess(result.second.Z[0, 160], 0)
        self.assertAlmostEqual(result.d2e.sigma_points, result.d2e.sigma_mev/.25)
        self.assertIn("pts", result.d2e.summary)

    def test_actual_energy_coordinates_seams_and_missing_windows(self):
        source = spectrum()
        x = source.energy**2
        z = np.tile(4*x*x + 3*x + 12, (2, 1))
        z[:, 160:] += 10
        z[0, 60] = np.nan
        for order in (slice(None), slice(None, None, -1)):
            cube = replace(source, energy=x[order], gate=source.gate[:2], Z=z[:, order],
                           drr_background_boundaries=(x[160],))
            result = self.process(cube, "weighted", window=15, polyorder=4)
            expected = np.full_like(z, 8.)
            expected[:, :7] = expected[:, -7:] = expected[:, 153:167] = np.nan
            expected[0, 53:68] = np.nan
            np.testing.assert_allclose(result.second.Z[:, order], expected, atol=1e-6)
            np.testing.assert_array_equal(result.second.energy, cube.energy)

    def test_wavelength_grid_uses_same_energy_bandwidth_at_both_ends(self):
        # An equally spaced detector wavelength axis has 65% variation in dE.
        x = 1240 / np.linspace(798., 623., 1340)
        centers = [110, 1210]
        y = sum(np.exp(-4*np.log(2)*((x-x[i])/.005)**2) for i in centers)
        source = DataCube(x, np.arange(2), np.vstack((y, -y)), "Gate", "Uneven", "DR/R")
        result = self.process(source, "weighted", window=51, polyorder=4)
        peaks = result.second.Z[0, centers]
        self.assertAlmostEqual(peaks[0]/peaks[1], 1, delta=.001)
        np.testing.assert_allclose(result.second.Z[0], -result.second.Z[1])
        self.assertTrue(np.all(peaks < 0))
        # Convolution of a unit-height Gaussian of width s with G''(sigma)
        # has a known curvature at its center independent of detector spacing.
        gaussian = self.process(source, "gaussian", gaussian_sigma_mev=1.14)
        s = .005/np.sqrt(8*np.log(2))
        expected = -s / (s**2 + .00114**2)**1.5
        np.testing.assert_allclose(gaussian.second.Z[0, centers], expected, rtol=1e-5)
        np.testing.assert_allclose(gaussian.second.Z[0], -gaussian.second.Z[1])
        noisy = replace(source, Z=source.Z + .04*np.random.default_rng(0).normal(size=source.Z.shape))
        selected = self.process(noisy)
        self.assertEqual(selected.d2e.method, "gaussian")
        self.assertGreater(selected.d2e.sigma_mev, self.process(source).d2e.sigma_mev)
        reversed_source = replace(noisy, energy=x[::-1], Z=noisy.Z[:, ::-1])
        reversed_result = self.process(reversed_source)
        np.testing.assert_allclose(selected.second.Z, reversed_result.second.Z[:, ::-1])
        self.assertEqual(selected.d2e, reversed_result.d2e)

    def test_gaussian_isolates_gaps_nan_and_reference_changes(self):
        source = spectrum()
        x = source.energy.copy()
        x[210:] += .1
        z = np.tile(4*x*x + 3*x + 12, (2, 1))
        z[:, 110:] += 10
        z[:, 210:] -= 20
        z[0, 60] = np.nan
        cube = replace(source, energy=x, gate=source.gate[:2], Z=z,
                       drr_background_boundaries=(x[110],))
        result = self.process(cube, "gaussian", gaussian_sigma_mev=1.)
        self.assertAlmostEqual(result.d2e.sigma_points, 4.)
        values = result.second.Z
        self.assertTrue(np.isnan(values[:, [0, 109, 110, 209, 210, -1]]).all())
        self.assertTrue(np.isnan(values[0, 40:81]).all())
        self.assertTrue(np.isfinite(values[1, [60, 160, 260]]).all())
        np.testing.assert_allclose(values[np.isfinite(values)], 8., atol=1e-6)

    def test_auto_keeps_adjacent_narrow_peaks_on_measured_axis(self):
        from scipy.signal import find_peaks
        x = 1240 / np.linspace(798., 623., 1340)
        centers = [1.903, 1.910, 1.916, 1.923]
        y = sum(np.exp(-.5*((x-center)/.0013)**2) for center in centers)
        z = y + .01*np.random.default_rng(4242).normal(size=(7, len(x)))
        cube = DataCube(x, np.arange(7), z, "Gate", "Narrow peaks", "DR/R")
        result = self.process(cube)
        self.assertEqual(result.d2e.method, "gaussian")
        for row in result.second.Z:
            peaks, _ = find_peaks(-row, height=1e5, prominence=1e5)
            np.testing.assert_allclose(x[peaks], centers, atol=.0004)

    def test_invalid_gaussian_settings_do_not_affect_raw(self):
        source = spectrum()
        for sigma in (0, -1, np.inf, np.nan, .0001, 100):
            result = self.process(source, "gaussian", gaussian_sigma_mev=sigma)
            self.assertIs(result.raw, source)
            self.assertIsNone(result.second)
            self.assertIn("Gaussian", result.second_error)
        x = source.energy.copy()
        x[50] = x[49]
        for mode in ("auto", "gaussian"):
            result = self.process(replace(source, energy=x), mode)
            self.assertIsNone(result.second)
            self.assertIn("ordered", result.second_error)

    def test_auto_does_not_differentiate_an_exported_derivative_again(self):
        source = spectrum()
        source.import_metadata = {"processing": {"derivative_order": 2}}
        result = self.process(source)
        self.assertIs(result.raw, source)
        self.assertIsNone(result.second)
        self.assertIn("already a derivative", result.second_error)

    def test_uninformative_data_uses_original_sg_and_protects_raw(self):
        source = spectrum()
        flat = replace(source, Z=np.ones_like(source.Z))
        for cube in (flat, replace(source, energy=source.energy[:41], Z=source.Z[:, :41])):
            auto = self.process(cube, window=13, polyorder=4)
            self.assertEqual((auto.d2e.method, auto.second_window, auto.d2e.polyorder), ("sg", 21, 2))
            np.testing.assert_array_equal(auto.second.Z, self.process(cube, "sg").second.Z)
        short = replace(source, energy=source.energy[:4], Z=source.Z[:, :4])
        result = self.process(short)
        self.assertIs(result.raw, short)
        self.assertIsNone(result.second)
        self.assertTrue(result.second_error)
        for mode in ("sg", "weighted"):
            self.assertIsNone(self.process(source, mode, polyorder=1).second)

    def test_auto_does_not_change_first_or_mixed_derivative(self):
        source = spectrum()
        for second in (2, ("mixed", 5)):
            result = self.process(source, raw_derivative=1, second_derivative=second, window=9)
            expected = apply_sg_derivative_energy(source, derivative=1, window_length=9)[0]
            np.testing.assert_array_equal(result.raw.Z, expected.Z)
            if second != 2:
                self.assertIsNone(result.d2e)
                expected = apply_sg_derivative_energy(source, derivative=second, window_length=9)[0]
                np.testing.assert_array_equal(result.second.Z, expected.Z)

    def test_calibrated_bn_retains_validated_settings(self):
        source = spectrum()
        for mode in ("auto", "gaussian", "weighted"):
            result = process_drr(source, DrrRequest((), d2e_mode=mode, window=17), certified_bn=True)
            self.assertEqual((result.d2e.method, result.second_window), ("sg", 17))
            self.assertIn("BN", result.d2e.summary)
            np.testing.assert_array_equal(result.second.Z, self.process(source, "sg", window=17).second.Z)

    def test_cancellation(self):
        cancel = LoadCancellation()
        with load_scope(cancel):
            cancel.cancel()
            with self.assertRaises(LoadCancelled):
                self.process(spectrum())
