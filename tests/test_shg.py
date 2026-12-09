import tempfile
import unittest
from dataclasses import fields, replace
from pathlib import Path
from unittest.mock import patch

import numpy as np

from core.export import export_shg_results
from core.shg import (
    ShgSettings,
    ShgSweepData,
    inspect_shg_csv,
    load_shg_sweep_csv,
    process_shg_sweep,
    resolve_shg_center,
)


FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _synthetic_data() -> tuple[ShgSweepData, np.ndarray]:
    wavelength = np.linspace(507.0, 523.0, 321)
    sigma = 0.35
    amplitudes = np.array([80.0, 140.0, 40.0])
    baseline = 800.0 + 2.2 * (wavelength - 515.0) + 0.06 * (wavelength - 515.0) ** 2
    spectra = np.vstack(
        [baseline + amplitude * np.exp(-0.5 * ((wavelength - 515.0) / sigma) ** 2) for amplitude in amplitudes]
    )
    expected_area = amplitudes * sigma * np.sqrt(2.0 * np.pi)
    data = ShgSweepData(
        source_file="synthetic.csv",
        wavelength_nm=wavelength,
        spectra=spectra,
        sweep_axis=("rot1", "rot1", "rot1"),
        target_angle_deg=np.array([1.0, 0.0, 2.0]),
        measured_angle_deg=np.array([1.01, -0.01, 2.02]),
        move_error_deg=np.array([0.01, 0.01, 0.02]),
        move_ok=np.array([True, True, False]),
        acquisition_ok=np.array([True, True, True]),
        source_rows=np.array([2, 3, 4]),
        detected_columns={"measured_angle": "measured position"},
    )
    return data, expected_area


class ShgLoaderTests(unittest.TestCase):
    def test_motion_sweep_uses_rot2_readback_and_requested_position(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample_1100nm_450nmc_motion_sweep_stage.csv"
            path.write_text("rot2_requested,rot2_actual,condition_index,443,450,457\n"
                            "0,0.005,1,10,20,10\n1,0.992,1,11,22,11\n", encoding="utf-8")
            self.assertTrue(inspect_shg_csv(folder, path.name))
            data = load_shg_sweep_csv(folder, path.name)
            self.assertEqual(data.sweep_axis, ("rot2", "rot2"))
            self.assertEqual(data.angle_unit, ("deg", "deg"))
            self.assertEqual(data.detected_columns["target_angle"], "rot2_requested")
            np.testing.assert_allclose(data.measured_angle_deg, [.005, .992])
            np.testing.assert_allclose(data.move_error_deg, [.005, .008])

    def test_motion_sweep_disambiguates_rotations_and_rejects_a_linear_stage(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            def load(name, header, lines):
                path = Path(folder) / name
                path.write_text(header + ",443,450,457\n" + "".join(line + ",10,20,10\n" for line in lines),
                                encoding="utf-8")
                return load_shg_sweep_csv(folder, path.name)
            header = "rot1_requested,rot1_actual,rot2_requested,rot2_actual"
            for name, second, expected in (("one", "1,1,0,0", "rot1"), ("two", "0,0,1,1", "rot2")):
                result = load(name + ".csv", header, ["0,0,0,0", second])
                self.assertEqual(result.sweep_axis, (expected, expected))
            with self.assertRaisesRegex(ValueError, "both Rot1 and Rot2"):
                load("both.csv", header, ["0,0,0,0", "1,1,1,1"])
            with self.assertRaisesRegex(ValueError, "missing a measured angle"):
                load("stage.csv", "stage_requested,stage_actual", ["1,1"])
            self.assertFalse(inspect_shg_csv(folder, "stage.csv"))

    def test_acquisition_center_precedes_filename_and_ignores_excitation(self) -> None:
        content = (
            "measured_value,center_nm,446,448,449,450,451,452,454\n"
            "0,450,1,1,2,4,2,1,1\n"
            "1,450,1,1,3,5,3,1,1\n"
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "900nm_460nmc_motion_sweep.csv"
            path.write_text(content, encoding="utf-8")
            measured = load_shg_sweep_csv(folder, path.name)

        settings = ShgSettings()
        resolved, sources = resolve_shg_center(settings, (measured,))
        self.assertEqual(measured.detected_columns["acquisition_center"], "center_nm")
        self.assertEqual(resolved.integration_controls(), (450.0, 2.0, 1.0, 4.0))
        self.assertEqual((resolved.gate_min_nm, resolved.gate_max_nm), (448.0, 452.0))
        self.assertEqual((resolved.left_min_nm, resolved.right_max_nm), (443.0, 457.0))
        self.assertEqual(sources, ("csv",))

        named = replace(measured, acquisition_centers_nm=())
        resolved, sources = resolve_shg_center(settings, (named,))
        self.assertEqual(resolved.peak_center_nm, 460.0)
        self.assertEqual(sources, ("filename",))

        estimated = replace(named, source_file="900nm_motion_sweep.csv")
        resolved, sources = resolve_shg_center(settings, (estimated,))
        self.assertEqual(resolved.peak_center_nm, 450.0)
        self.assertEqual(sources, ("wavelength_midpoint",))

    def test_automatic_center_conflicts_allow_manual_override(self) -> None:
        reference, _ = _synthetic_data()
        settings = ShgSettings()
        reference = replace(reference, acquisition_centers_nm=(515.0,))
        sample = replace(reference, source_file="sample.csv", acquisition_centers_nm=(516.0,))
        mixed = replace(reference, acquisition_centers_nm=(515.0, 516.0))
        with self.assertRaisesRegex(ValueError, r"multiple acquisition centers.*515–516 nm"):
            resolve_shg_center(settings, (mixed,))
        with self.assertRaisesRegex(ValueError, r"different automatic peak centers.*sample.csv: 516 nm.*common center"):
            resolve_shg_center(settings, (reference, sample))
        self.assertEqual(
            resolve_shg_center(settings, (mixed, sample), automatic=False), (settings, ("manual", "manual")),
        )

    def test_tab_table_accepts_measured_value_and_position_error_headers(self) -> None:
        content = (
            "sweep_axis\ttarget_value\tmeasured_value\tposition_error\tvalue_unit\t"
            "move_attempts\tmove_ok\tacquisition_ok\t508.0\t515.0\t522.0\n"
            "rot1\t1\t0.99442\t0.00558\tdeg\t1\t1\t1\t590\t700\t580\n"
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "measured_value.csv"
            path.write_text(content, encoding="utf-8")
            self.assertTrue(inspect_shg_csv(folder, path.name))
            data = load_shg_sweep_csv(folder, path.name)

        self.assertEqual(data.detected_columns["measured_angle"], "measured_value")
        self.assertEqual(data.detected_columns["move_error"], "position_error")
        self.assertTrue(np.allclose(data.measured_angle_deg, [0.99442]))
        self.assertTrue(np.allclose(data.move_error_deg, [0.00558]))

    def test_wide_table_loader_uses_measured_position_and_numeric_headers(self) -> None:
        file_name = "shg_wide_table.csv"
        self.assertTrue(inspect_shg_csv(str(FIXTURES), file_name))
        data = load_shg_sweep_csv(str(FIXTURES), file_name)
        self.assertEqual(data.source_file, file_name)
        self.assertTrue(np.allclose(data.measured_angle_deg, [0.9919, -0.0025]))
        self.assertTrue(np.allclose(data.target_angle_deg, [1.0, 0.0]))
        self.assertEqual(data.wavelength_nm.tolist(), [508.0, 510.0, 512.0, 514.0, 515.0, 516.0, 518.0, 520.0, 522.0])
        self.assertEqual(data.spectra.shape, (2, 9))
        self.assertEqual(data.move_ok.tolist(), [True, False])
        self.assertEqual(data.acquisition_ok.tolist(), [True, True])
        self.assertEqual(data.source_rows.tolist(), [2, 3])


class ShgProcessingTests(unittest.TestCase):
    def test_clipped_sidebands_use_measured_points_at_450_nm(self) -> None:
        data, expected_area = _synthetic_data()
        wavelength = data.wavelength_nm - 65.0
        recorded = (wavelength >= 443.0) & (wavelength <= 456.0)
        data = replace(data, wavelength_nm=wavelength[recorded], spectra=data.spectra[:, recorded])
        settings = ShgSettings(
            peak_center_nm=450.0, gate_min_nm=448.0, gate_max_nm=452.0,
            left_min_nm=442.0, left_max_nm=447.0, right_min_nm=453.0, right_max_nm=458.0,
            background_method="local_quadratic",
        )

        result = process_shg_sweep(data, settings)

        self.assertEqual(result.settings, settings)
        np.testing.assert_allclose(result.integrated_area, expected_area, rtol=0.02, atol=0.1)
        sidebands = result.sideband_usage
        self.assertTrue(sidebands.clipped)
        self.assertEqual(sidebands.left.range_nm, (443.0, 447.0))
        self.assertEqual(sidebands.left.points, 81)
        self.assertEqual(sidebands.right.range_nm, (453.0, 456.0))
        self.assertEqual(sidebands.right.points, 61)
        self.assertIn("limited to the recorded range", sidebands.describe())

    def test_incomplete_gate_and_insufficient_sidebands_explain_adjustments(self) -> None:
        data, _ = _synthetic_data()
        wavelength = data.wavelength_nm - 65.0
        recorded = (wavelength >= 446.0) & (wavelength <= 452.5)
        data = replace(data, wavelength_nm=wavelength[recorded], spectra=data.spectra[:, recorded])
        settings = ShgSettings(
            peak_center_nm=450.0, gate_min_nm=448.0, gate_max_nm=452.0,
            left_min_nm=443.0, left_max_nm=447.0, right_min_nm=453.0, right_max_nm=457.0,
        )
        with self.assertRaisesRegex(ValueError, r"446–452.5 nm.*right sideband 453–457 nm has 0.*gap or width"):
            process_shg_sweep(data, settings)
        with self.assertRaisesRegex(ValueError, r"peak gate 448–453 nm.*446–452.5 nm.*peak center and ± half-range"):
            process_shg_sweep(data, replace(settings, gate_max_nm=453.0))

        sparse = np.isin(wavelength, [445.0, 447.0, 448.0, 450.0, 452.0, 456.0])
        full_data, _ = _synthetic_data()
        sparse_data = replace(full_data, wavelength_nm=wavelength[sparse], spectra=full_data.spectra[:, sparse])
        with self.assertRaisesRegex(ValueError, r"at least four.*left sideband 443–447 nm has 2.*right sideband 453–457 nm has 1"):
            process_shg_sweep(sparse_data, settings)

    def test_none_integrates_gate_only_and_leaves_missing_noise_unestimated(self) -> None:
        data, _ = _synthetic_data()
        wavelength = data.wavelength_nm - 65.0
        recorded = (wavelength >= 448.0) & (wavelength <= 452.0)
        data = replace(data, wavelength_nm=wavelength[recorded], spectra=data.spectra[:, recorded])
        settings = ShgSettings(
            peak_center_nm=450.0, gate_min_nm=448.0, gate_max_nm=452.0,
            background_method="none", remove_cosmic_rays=False,
        )

        result = process_shg_sweep(data, settings)

        self.assertIsNone(result.sideband_usage)
        np.testing.assert_allclose(result.integrated_area, np.trapezoid(data.spectra, data.wavelength_nm, axis=1))
        self.assertTrue(np.isnan(result.baseline_rms).all())
        self.assertTrue(np.isnan(result.area_uncertainty).all())

    def test_row_missing_one_sideband_is_flagged(self) -> None:
        data, _ = _synthetic_data()
        data.spectra[0, data.wavelength_nm <= 512] = np.nan
        result = process_shg_sweep(data, ShgSettings(remove_cosmic_rays=False))

        self.assertIn("INSUFFICIENT_SIDEBAND_POINTS", result.quality_flags[0])
        self.assertFalse(result.included[0])
        self.assertTrue(result.included[1])

    def test_local_methods_ignore_previously_loaded_external_background(self) -> None:
        from core import shg
        data, _ = _synthetic_data()
        # A stale background must neither cost a second cleanup nor cause local
        # processing to fail after switching away from external subtraction.
        background = replace(data, source_file="old-background.csv",
                             wavelength_nm=np.array([np.nan]), spectra=np.array([[np.nan]]))
        for method in ("local_linear", "local_quadratic", "none"):
            with self.subTest(method=method):
                settings = ShgSettings(background_method=method)
                expected = process_shg_sweep(data, settings)
                with patch.object(shg, '_remove_cosmic_ray_spikes', wraps=shg._remove_cosmic_ray_spikes) as clean:
                    actual = process_shg_sweep(data, settings, background=background)
                    self.assertEqual(clean.call_count, 1)
                for field in fields(actual):
                    value, reference = getattr(actual, field.name), getattr(expected, field.name)
                    if isinstance(value, np.ndarray):
                        np.testing.assert_array_equal(value, reference)
                    else:
                        self.assertTrue(value is reference or value == reference, field.name)

    def test_cosmic_ray_inside_gate_is_removed_before_integration(self) -> None:
        data, expected_area = _synthetic_data()
        spike_index = int(np.argmin(np.abs(data.wavelength_nm - 513.0)))
        spiked_spectra = np.asarray(data.spectra, float).copy()
        spiked_spectra[0, spike_index] += 4000.0
        spiked_data = ShgSweepData(**{**data.__dict__, "spectra": spiked_spectra})

        uncleaned = process_shg_sweep(
            spiked_data,
            ShgSettings(background_method="local_quadratic", remove_cosmic_rays=False),
        )
        cleaned = process_shg_sweep(
            spiked_data,
            ShgSettings(background_method="local_quadratic", remove_cosmic_rays=True),
        )

        self.assertGreater(abs(uncleaned.integrated_area[0] - expected_area[0]), 50.0)
        self.assertTrue(cleaned.cosmic_ray_mask[0, spike_index])
        self.assertEqual(cleaned.cosmic_pixels_removed[0], 1)
        self.assertIn("COSMIC_RAY_REMOVED", cleaned.quality_flags[0])
        self.assertAlmostEqual(cleaned.integrated_area[0], expected_area[0], delta=1.0)

    def test_cosmic_ray_in_sideband_does_not_bias_background_fit(self) -> None:
        data, expected_area = _synthetic_data()
        spike_index = int(np.argmin(np.abs(data.wavelength_nm - 510.0)))
        spiked_spectra = np.asarray(data.spectra, float).copy()
        spiked_spectra[1, spike_index] += 3000.0
        spiked_data = ShgSweepData(**{**data.__dict__, "spectra": spiked_spectra})

        result = process_shg_sweep(
            spiked_data,
            ShgSettings(background_method="local_quadratic", remove_cosmic_rays=True),
        )

        self.assertTrue(result.cosmic_ray_mask[1, spike_index])
        self.assertAlmostEqual(result.integrated_area[1], expected_area[1], delta=1.0)

    def test_integration_gate_may_touch_sideband_boundaries(self) -> None:
        data, expected_area = _synthetic_data()
        settings = ShgSettings(
            gate_min_nm=512.0,
            gate_max_nm=518.0,
            background_method="local_quadratic",
        )
        result = process_shg_sweep(data, settings)
        self.assertTrue(np.allclose(result.integrated_area, expected_area, rtol=0.02, atol=0.1))

    def test_quadratic_sideband_fit_recovers_known_gaussian_area(self) -> None:
        data, expected_area = _synthetic_data()
        settings = ShgSettings(background_method="local_quadratic")
        result = process_shg_sweep(data, settings)
        self.assertTrue(np.allclose(result.integrated_area, expected_area, rtol=0.02, atol=0.1))
        self.assertTrue(np.allclose(result.peak_wavelength_nm, 515.0, atol=0.06))
        self.assertEqual(result.included.tolist(), [True, True, False])
        self.assertEqual(result.cosmic_pixels_removed.tolist(), [0, 0, 0])
        self.assertIn("MOVE_FAILED", result.quality_flags[2])

    def test_angle_calibration_wrap_and_include_failed_rows(self) -> None:
        data, _expected_area = _synthetic_data()
        settings = ShgSettings(
            background_method="local_quadratic",
            angle_scale=2.0,
            angle_offset_deg=1.0,
            angle_wrap_deg=2.0,
            include_failed_rows=True,
        )
        result = process_shg_sweep(data, settings)
        self.assertTrue(np.allclose(result.measured_angle_deg, [1.02, 0.98, 1.04]))
        self.assertEqual(result.included.tolist(), [True, True, True])

    def test_external_background_is_scaled_from_sidebands(self) -> None:
        data, expected_area = _synthetic_data()
        wavelength = data.wavelength_nm
        reference = 600.0 + 1.3 * (wavelength - 515.0) + 0.04 * (wavelength - 515.0) ** 2
        peak_only = data.spectra - (
            800.0 + 2.2 * (wavelength - 515.0) + 0.06 * (wavelength - 515.0) ** 2
        )
        measured = 1.25 * reference + 15.0 + 0.2 * (wavelength - 515.0) + peak_only
        external_data = ShgSweepData(
            **{**data.__dict__, "spectra": measured, "source_file": "measured.csv"}
        )
        background = ShgSweepData(
            **{
                **data.__dict__,
                "spectra": np.vstack([reference, reference]),
                "sweep_axis": ("background", "background"),
                "target_angle_deg": np.array([0.0, 1.0]),
                "measured_angle_deg": np.array([0.0, 1.0]),
                "move_error_deg": np.zeros(2),
                "move_ok": np.ones(2, dtype=bool),
                "acquisition_ok": np.ones(2, dtype=bool),
                "source_rows": np.array([2, 3]),
                "source_file": "background.csv",
            }
        )
        result = process_shg_sweep(
            external_data,
            ShgSettings(background_method="external"),
            background=background,
        )
        self.assertTrue(np.allclose(result.integrated_area, expected_area, rtol=0.02, atol=0.1))
        self.assertEqual(result.background_file, "background.csv")

        overlap = (wavelength >= 510.0) & (wavelength <= 520.0)
        limited_reference = replace(background,
            wavelength_nm=wavelength[overlap], spectra=background.spectra[:, overlap],
        )
        result = process_shg_sweep(external_data, ShgSettings(background_method="external"),
                                   background=limited_reference)
        self.assertTrue(result.sideband_usage.clipped)
        self.assertEqual(result.sideband_usage.left.range_nm, (510.0, 512.0))
        self.assertEqual(result.sideband_usage.right.range_nm, (518.0, 520.0))
        np.testing.assert_allclose(result.integrated_area, expected_area, rtol=0.02, atol=0.1)

    def test_export_is_sorted_by_measured_angle_and_includes_settings(self) -> None:
        data, _expected_area = _synthetic_data()
        settings = ShgSettings(background_method="local_quadratic")
        result = process_shg_sweep(data, settings)
        with tempfile.TemporaryDirectory() as folder:
            paths = export_shg_results(folder, data=data, result=result, settings=settings)
            lines = paths["csv"].read_text(encoding="utf-8").splitlines()
            self.assertIn("measured_angle_deg", lines[0])
            self.assertIn("source_row", lines[0])
            self.assertIn("background_subtracted_integrated_area_counts_nm", lines[0])
            self.assertIn("integration_half_range_nm", lines[0])
            self.assertIn("cosmic_pixels_removed", lines[0])
            self.assertIn("cosmic_ray_flag", lines[0])
            self.assertTrue(lines[1].startswith("rot1,0,-0.01"))
            self.assertIn("synthetic.csv", lines[1])
            settings_text = paths["settings"].read_text(encoding="utf-8")
            self.assertIn('"background_method": "local_quadratic"', settings_text)
            self.assertIn('"integration_source": "cosmic_cleaned_background_subtracted_spectrum"', settings_text)
            self.assertIn('"cosmic_threshold_mad": 8.0', settings_text)
            self.assertIn('"integration_half_range_nm": 2.0', settings_text)
            self.assertIn('"sideband_candidates": {', settings_text)


if __name__ == "__main__":
    unittest.main()
