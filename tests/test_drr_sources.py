from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from typing import Sequence
from unittest.mock import patch

from core.drr_sources import (
    assess_background_gate_files,
    DrrSourceCache,
    discover_drr_sources,
    extract_wavelength_center_nm,
    find_saved_drr_recipe,
    guess_drr_background,
    group_drr_sources,
    inspect_csv_gate,
    inspect_csv_gate_profile,
    inspect_csv_wavelength_center,
    is_background_name,
    newest_measurement_group,
    portable_source_name,
    validate_named_wavelength_centers,
    DrrMeasurementAssignment,
    resolve_drr_background_assignments,
)
from core.provenance import verify_initial_data_working_file
from core import drr_sources as sources
from core.load_cancellation import LoadCancellation, LoadCancelled, load_scope


class DrrSourceCatalogTests(unittest.TestCase):
    def test_full_inspection_checks_plain_and_quoted_spectra_in_every_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            for delimiter in (",", "\t", ";"):
                with self.subTest(delimiter=delimiter):
                    path = Path(tmp) / "sweep.csv"
                    rows = [
                        ("Vbg", "Vbias_unused", "700", "701"),
                        ("0", "", "1.23e+23", "-2.34e+45"),
                        ("1", "", "9.12e+67", "-8.90e+99"),
                        ("2", "", '" 6.\n"', " 7_000 "),
                        ("3", "", ".5", "1e-300"),
                        ("4", "", "5", "6", "ignored trailing field"),
                    ]
                    path.write_text("\n".join(delimiter.join(row) for row in rows), encoding="utf-8")
                    complete = inspect_csv_gate_profile(path, max_rows=None)
                    self.assertTrue(complete.grid_complete)
                    self.assertEqual(complete.gate_grid, ((0.,), (1.,), (2.,), (3.,), (4.,)))
                    self.assertEqual(complete.gate_labels, ("Vbg",))
                    self.assertEqual(complete.spectral_grid, (700., 701.))

                    malformed = [
                        ("5", "", "7e309", "8"),
                        ("6", "", "9", "nan"),
                        ("7", "", "10"),
                        ("8", "", "11", '"bad"'),
                    ]
                    with path.open("a", encoding="utf-8") as handle:
                        handle.write("\n" + "\n".join(delimiter.join(row) for row in malformed))
                    incomplete = inspect_csv_gate_profile(path, max_rows=None)
                    self.assertEqual(incomplete.frame_count, 9)
                    self.assertEqual(incomplete.gate_grid, complete.gate_grid)
                    self.assertFalse(incomplete.grid_complete)

    @staticmethod
    def _write_drr_csv(
        path: Path,
        values: Sequence[float],
        *,
        varying_gates: bool = False,
        gate_value: float = 0.0,
    ) -> None:
        rows = ["Vbg,Vtg," + ",".join(str(700 + index) for index in range(len(values)))]
        for index, value in enumerate(values):
            gate = index if varying_gates else gate_value
            rows.append(f"{gate},0," + ",".join(str(item) for item in values))
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    def test_auto_resolver_accepts_one_unique_high_coverage_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            measurement = initial / "YZ_p3n1_1.67KREF_760nmc_0p05sx20_data_rep1_1.csv"
            background = initial / "YZ_p3n1_1.67KREF_760nmc_0p05sx20_back_rep1_1.csv"
            self._write_drr_csv(measurement, list(range(10, 22)), varying_gates=True)
            self._write_drr_csv(background, list(range(10, 22)))
            resolution = resolve_drr_background_assignments(
                root,
                discover_drr_sources(root),
                [portable_source_name(root, measurement)],
            )
            self.assertTrue(resolution.resolved)
            self.assertEqual(resolution.assignments[0].baseline_files, (portable_source_name(root, background),))

    def test_resolution_reuses_sample_reads_only_within_one_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            measurement = root / 'sample_760nmc_data.csv'
            background = root / 'sample_760nmc_back.csv'
            self._write_drr_csv(measurement, list(range(10, 22)), varying_gates=True)
            self._write_drr_csv(background, list(range(10, 22)))
            catalog = discover_drr_sources(root)
            with patch.object(sources, '_read_csv_spectral_sample_uncached',
                              wraps=sources._read_csv_spectral_sample_uncached) as read:
                for request in range(2):
                    result = resolve_drr_background_assignments(root, catalog, [measurement.name])
                    self.assertTrue(result.resolved)
                    self.assertEqual(read.call_count, 2 * (request + 1))
            self.assertIsNone(sources._SPECTRAL_SAMPLES.get())

    def test_matching_csv_read_cancels_between_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sample.csv'
            self._write_drr_csv(path, list(range(10, 22)), varying_gates=True)
            token = LoadCancellation()
            original = sources._as_float
            cells = []
            def convert(value):
                cells.append(value)
                if len(cells) == 50:
                    token.cancel()
                return original(value)
            with load_scope(token), patch.object(sources, '_as_float', side_effect=convert):
                with self.assertRaises(LoadCancelled):
                    sources._read_csv_spectral_sample(path, max_frames=64)
            self.assertLess(len(cells), 100)

    def test_auto_resolver_rejects_sparse_joint_background_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            measurement = initial / "sample_1.67KREF_p3n1_760nmc_0p05sx20_data.csv"
            background = initial / "sample_1.67KREF_p3n1_760nmc_0p05sx20_back.csv"
            self._write_drr_csv(measurement, list(range(10, 22)), varying_gates=True)
            self._write_drr_csv(background, [10, 11, 12] + [float("nan")] * 9)
            resolution = resolve_drr_background_assignments(
                root,
                discover_drr_sources(root),
                [portable_source_name(root, measurement)],
            )
            self.assertFalse(resolution.resolved)

    def test_auto_resolver_rejects_known_point_or_exposure_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            measurement = initial / "sample_1.67KREF_p3n1_760nmc_0p05sx20_data.csv"
            wrong_point = initial / "sample_1.67KREF_p3n2_760nmc_0p05sx20_back.csv"
            wrong_exposure = initial / "sample_1.67KREF_p3n1_760nmc_0p05sx40_back.csv"
            self._write_drr_csv(measurement, list(range(10, 22)), varying_gates=True)
            self._write_drr_csv(wrong_point, list(range(10, 22)))
            self._write_drr_csv(wrong_exposure, list(range(10, 22)))
            resolution = resolve_drr_background_assignments(
                root,
                discover_drr_sources(root),
                [portable_source_name(root, measurement)],
            )
            self.assertFalse(resolution.resolved)

    def test_auto_resolver_rejects_conflicting_constant_gate_files_in_one_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            measurement = initial / "sample_1.67KREF_p3n1_760nmc_0p05sx20_data.csv"
            background_a = initial / "sample_1.67KREF_p3n1_760nmc_0p05sx20_back_rep1_1.csv"
            background_b = initial / "sample_1.67KREF_p3n1_760nmc_0p05sx20_back_rep1_2.csv"
            self._write_drr_csv(measurement, list(range(10, 22)), varying_gates=True)
            self._write_drr_csv(background_a, list(range(10, 22)))
            self._write_drr_csv(background_b, list(range(10, 22)), gate_value=1.0)
            resolution = resolve_drr_background_assignments(
                root,
                discover_drr_sources(root),
                [portable_source_name(root, measurement)],
            )
            self.assertFalse(resolution.resolved)

    def test_resolver_uses_saved_member_assignment_without_flattening_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            output = root / "Processed Data" / "DRR"
            initial.mkdir(parents=True)
            output.mkdir(parents=True)
            measurements = [initial / "a_760nmc_data.csv", initial / "b_760nmc_data.csv"]
            backgrounds = [initial / "a_760nmc_back.csv", initial / "b_760nmc_back.csv"]
            for path in (*measurements, *backgrounds):
                path.write_text("Vbg,Vtg,740,760\n0,0,1,2\n", encoding="utf-8")
            (output / "result.metadata.json").write_text(json.dumps({
                "operation": "DR/R",
                "sources": [
                    {"role": "measurement", "source_path": str(measurements[0])},
                    {"role": "measurement", "source_path": str(measurements[1])},
                    {"role": "background", "source_path": str(backgrounds[0])},
                    {"role": "background", "source_path": str(backgrounds[1])},
                ],
                "processing": {
                    "baseline_selection": "External",
                    "baseline_which": "last",
                    "drr_background_assignments": [
                        {"measurement": str(measurements[0]), "baseline_files": [str(backgrounds[0])]},
                        {"measurement": str(measurements[1]), "baseline_files": [str(backgrounds[1])]},
                    ],
                },
            }), encoding="utf-8")
            resolution = resolve_drr_background_assignments(
                root, discover_drr_sources(root),
                [portable_source_name(root, path) for path in measurements],
            )
            self.assertEqual(resolution.numerical_path, "heterogeneous")
            self.assertEqual(
                [assignment.baseline_files for assignment in resolution.assignments],
                [(portable_source_name(root, backgrounds[0]),), (portable_source_name(root, backgrounds[1]),)],
            )

    def test_resolver_does_not_guess_when_saved_member_file_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            output = root / "Processed Data" / "DRR"
            initial.mkdir(parents=True)
            output.mkdir(parents=True)
            measurement = initial / "sample_760nmc_data.csv"
            measurement.write_text("Vbg,Vtg,740,760\n0,0,1,2\n", encoding="utf-8")
            (output / "result.metadata.json").write_text(json.dumps({
                "operation": "DR/R",
                "sources": [{"role": "measurement", "source_path": str(measurement)}],
                "processing": {
                    "baseline_selection": "External",
                    "drr_background_assignments": [{
                        "measurement": str(measurement),
                        "baseline_files": ["Initial Data/missing_back.csv"],
                    }],
                },
            }), encoding="utf-8")
            resolution = resolve_drr_background_assignments(
                root, discover_drr_sources(root), [portable_source_name(root, measurement)]
            )
            self.assertFalse(resolution.resolved)
            self.assertEqual(resolution.assignments, ())

    def test_malformed_assignment_mapping_does_not_fall_back_to_background_union(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            output = root / "Processed Data" / "DRR"
            initial.mkdir(parents=True)
            output.mkdir(parents=True)
            measurements = [initial / "a.csv", initial / "b.csv"]
            backgrounds = [initial / "bg_a.csv", initial / "bg_b.csv"]
            for path in (*measurements, *backgrounds):
                path.write_text("Vbg,Vtg,740,760\n0,0,1,2\n", encoding="utf-8")
            (output / "result.metadata.json").write_text(json.dumps({
                "operation": "DR/R",
                "sources": [
                    *({"role": "measurement", "source_path": str(path)} for path in measurements),
                    *({"role": "background", "source_path": str(path)} for path in backgrounds),
                ],
                "processing": {
                    "baseline_selection": "External",
                    "drr_background_assignments": None,
                },
            }), encoding="utf-8")
            selected = [portable_source_name(root, path) for path in measurements]
            resolution = resolve_drr_background_assignments(
                root, discover_drr_sources(root), selected
            )
            self.assertFalse(resolution.resolved)
            self.assertEqual(resolution.assignments, ())
            linked = {
                source.source: source.linked_backgrounds
                for source in discover_drr_sources(root)
                if source.source in selected
            }
            self.assertEqual(linked, {selected[0]: (), selected[1]: ()})

    def test_assignment_round_trip_is_portable(self) -> None:
        assignment = DrrMeasurementAssignment(
            measurement_file="Initial Data/a.csv",
            baseline_mode="External",
            baseline_files=("Initial Data/bg.csv",),
            baseline_which="all",
            source_recipe="Processed Data/DRR/r.metadata.json",
            selection_reason="saved member assignment",
        )
        restored = DrrMeasurementAssignment.from_mapping(assignment.to_dict())
        self.assertEqual(restored, assignment)

    def test_assignment_mapping_rejects_explicit_blank_mode(self) -> None:
        with self.assertRaises(ValueError):
            DrrMeasurementAssignment.from_mapping({
                "measurement": "m.csv",
                "baseline_mode": "",
                "baseline_files": [],
            })

    def test_discovery_cache_reuses_unchanged_file_inspections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            path = initial / "sample_laser.csv"
            path.write_text(
                "Vbg,Vtg,740,760,780\n0,0,1,2,3\n1,0,2,3,4\n",
                encoding="utf-8",
            )
            cache = DrrSourceCache()
            with (
                patch("core.drr_sources.inspect_csv_gate", wraps=inspect_csv_gate) as gate,
                patch(
                    "core.drr_sources.inspect_csv_wavelength_center",
                    wraps=inspect_csv_wavelength_center,
                ) as center,
            ):
                discover_drr_sources(root, cache=cache)
                discover_drr_sources(root, cache=cache)
                self.assertEqual(gate.call_count, 1)
                self.assertEqual(center.call_count, 1)

                path.write_text(
                    path.read_text(encoding="utf-8") + "2,0,3,4,5\n",
                    encoding="utf-8",
                )
                discover_drr_sources(root, cache=cache)
                self.assertEqual(gate.call_count, 2)
                self.assertEqual(center.call_count, 2)

    def test_discovers_root_and_nested_initial_data_without_processed_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data" / "session-a"
            processed = root / "Processed Data" / "DRR"
            initial.mkdir(parents=True)
            processed.mkdir(parents=True)
            (root / "working.csv").write_text("root", encoding="utf-8")
            (initial / "sample_rep1_1.csv").write_text("raw", encoding="utf-8")
            (processed / "result.csv").write_text("output", encoding="utf-8")

            sources = discover_drr_sources(root)

            self.assertEqual(
                {source.source for source in sources},
                {"working.csv", "Initial Data/session-a/sample_rep1_1.csv"},
            )

    def test_groups_repeats_by_condition_and_acquisition_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            first = initial / "sample_5K_rep1_1.csv"
            second = initial / "sample_5K_rep1_2.csv"
            first.write_text("a", encoding="utf-8")
            second.write_text("b", encoding="utf-8")
            timestamp = 1_700_000_000
            os.utime(first, (timestamp, timestamp))
            os.utime(second, (timestamp + 5, timestamp + 5))

            groups = group_drr_sources(discover_drr_sources(root))

            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0].title, "sample_5K")
            self.assertEqual(len(groups[0].files), 2)

    def test_background_detection_does_not_hide_previous_measurements(self) -> None:
        self.assertTrue(is_background_name("sample_back_run1.csv"))
        self.assertTrue(is_background_name("sample_BG.csv"))
        self.assertFalse(is_background_name("sample_run1.csv"))

    def test_extracts_wavelength_center_from_measurement_filename(self) -> None:
        self.assertEqual(
            extract_wavelength_center_nm("YZ365_p2_1.67KREF_760nmc_0p05sx20.csv"),
            760.0,
        )
        self.assertEqual(extract_wavelength_center_nm("sample_632p8nm_center_back.csv"), 632.8)
        self.assertIsNone(extract_wavelength_center_nm("sample_632.8nm_laser.csv"))
        self.assertIsNone(extract_wavelength_center_nm("sample_back.csv"))

    def test_spectral_axis_supplies_center_when_filename_only_has_laser_nm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample_632.8nm_laser.csv"
            path.write_text(
                "Vbg,Vtg,740,760,780\n0,0,1,2,3\n1,0,2,3,4\n",
                encoding="utf-8",
            )

            self.assertEqual(inspect_csv_wavelength_center(path), 760.0)

    def test_named_background_center_must_match_measurement(self) -> None:
        self.assertEqual(
            validate_named_wavelength_centers(
                ["sample_760nmc_rep1.csv"], ["old_group_760nmc_back.csv"]
            ),
            760.0,
        )
        with self.assertRaisesRegex(ValueError, "must match"):
            validate_named_wavelength_centers(
                ["sample_760nmc_rep1.csv"], ["old_group_700nmc_back.csv"]
            )

    def test_gate_inspection_distinguishes_sweep_from_constant_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            sweep = folder / "sweep.csv"
            constant = folder / "constant.csv"
            sweep.write_text(
                "Vbg,Vtg,700,701\n0,0,1,2\n1,0,2,3\n2,0,3,4\n",
                encoding="utf-8",
            )
            constant.write_text(
                "Vbg,Vtg,700,701\n0,0,1,2\n0,0,2,3\n",
                encoding="utf-8",
            )

            self.assertEqual(inspect_csv_gate(sweep), (True, 3))
            self.assertEqual(inspect_csv_gate(constant), (False, 2))

    def test_gate_inspection_ignores_unused_empty_gate_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tgonly.csv"
            path.write_text(
                "Vbg_set,Vbg_meas,Vtg_set,Vtg_meas,Vbias_set,Vbias_meas,Ibg,Itg,700,701\n"
                "0,0,-5,-5,,,0,0,1,2\n"
                "0,0,-4.9,-4.9,,,0,0,2,3\n"
                "0,0,-4.8,-4.8,,,0,0,3,4\n",
                encoding="utf-8",
            )

            profile = inspect_csv_gate_profile(path, max_rows=None)

            self.assertEqual(
                profile.gate_labels,
                ("Vbg_set", "Vbg_meas", "Vtg_set", "Vtg_meas"),
            )
            self.assertEqual(len(profile.gate_grid), 3)
            self.assertTrue(profile.grid_complete)
            self.assertIn("Vtg_set increasing", profile.gate_direction)

    def test_gate_inspection_keeps_nonempty_invalid_gate_columns_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid_gate.csv"
            path.write_text(
                "Vbg_set,Vtg_set,700,701\n"
                "0,oops,1,2\n"
                "0,oops,2,3\n",
                encoding="utf-8",
            )

            profile = inspect_csv_gate_profile(path, max_rows=None)

            self.assertEqual(profile.gate_labels, ("Vbg_set", "Vtg_set"))
            self.assertFalse(profile.grid_complete)

    def test_groups_split_known_gate_sweep_directions_but_keep_same_direction_repeats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            header = "Vbg_set,Vbg_meas,Vtg_set,Vtg_meas,Vbias_set,Vbias_meas,700,701\n"
            rows = {
                "forward_rep1_1.csv": ["0,0,-5,-5,,,1,2", "0,0,-4,-4,,,2,3"],
                "forward_rep1_2.csv": ["0,0,-5,-5,,,3,4", "0,0,-4,-4,,,4,5"],
                "forward_rep1_3.csv": ["0,0,10,10,,,5,6", "0,0,9,9,,,6,7"],
            }
            for name, data in rows.items():
                (initial / name).write_text(header + "\n".join(data) + "\n", encoding="utf-8")

            groups = [
                group for group in group_drr_sources(discover_drr_sources(root))
                if not group.is_background
            ]

            self.assertEqual(len(groups), 2)
            self.assertEqual(sorted(len(group.files) for group in groups), [1, 2])
            self.assertTrue(any(group.gate_direction.endswith("increasing") for group in groups))
            self.assertTrue(any(group.gate_direction.endswith("decreasing") for group in groups))

    def test_groups_split_known_gate_ranges_and_fixed_multigate_values_stably(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            header = "Vbg_set,Vtg_set,700,701\n"
            rows = {
                "sample_rep1_1.csv": ["0,-5,1,2", "0,10,2,3"],
                "sample_rep1_2.csv": ["0,-4,3,4", "0,9,4,5"],
                "sample_rep1_3.csv": ["0,-5,5,6", "0,10,6,7"],
                "sample_rep1_4.csv": ["1,-5,7,8", "1,10,8,9"],
            }
            for name, data in rows.items():
                path = initial / name
                path.write_text(header + "\n".join(data) + "\n", encoding="utf-8")
                os.utime(path, (1_700_000_000, 1_700_000_000))

            catalog = discover_drr_sources(root)
            groups = [group for group in group_drr_sources(catalog) if not group.is_background]
            reversed_groups = [
                group for group in group_drr_sources(list(reversed(catalog)))
                if not group.is_background
            ]

            self.assertEqual(len(groups), 3)
            self.assertEqual(len({group.key for group in groups}), 3)
            self.assertEqual(
                [tuple(source.filename for source in group.files) for group in groups],
                [tuple(source.filename for source in group.files) for group in reversed_groups],
            )
            self.assertEqual(
                sorted(len(group.files) for group in groups),
                [1, 1, 2],
            )

    def test_groups_split_ranges_when_grid_incomplete_but_range_metadata_is_known(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            (initial / "sample_rep1_1.csv").write_text(
                "Vbg_set,Vtg_set,700,701\n"
                "0,-5,1,2\n0,0,2,3\n0,10,,\n",
                encoding="utf-8",
            )
            (initial / "sample_rep1_2.csv").write_text(
                "Vbg_set,Vtg_set,700,701\n"
                "0,-4,1,2\n0,0,2,3\n0,9,,\n",
                encoding="utf-8",
            )

            groups = [group for group in group_drr_sources(discover_drr_sources(root)) if not group.is_background]

            self.assertEqual(len(groups), 2)
            self.assertFalse(all(group.grid_complete for group in groups))

    def test_constant_gate_backgrounds_recommend_all_frames_only_when_gates_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            same_a = root / "back_a.csv"
            same_b = root / "back_b.csv"
            different = root / "back_different.csv"
            for path, gate in ((same_a, 0.0), (same_b, 0.0), (different, 1.0)):
                path.write_text(
                    f"Vbg,Vtg,740,760,780\n{gate},0,1,2,3\n{gate},0,2,3,4\n",
                    encoding="utf-8",
                )

            matching = assess_background_gate_files(
                root, [same_a.name, same_b.name]
            )
            mixed = assess_background_gate_files(
                root, [same_a.name, different.name]
            )

            self.assertTrue(matching.all_constant)
            self.assertTrue(matching.same_constant_values)
            self.assertTrue(mixed.all_constant)
            self.assertFalse(mixed.same_constant_values)

    def test_finds_newest_exact_saved_drr_recipe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            processed = root / "Processed Data" / "DRR"
            initial.mkdir()
            processed.mkdir(parents=True)
            measurement = initial / "measurement.csv"
            background = initial / "background.csv"
            measurement.write_text("measurement", encoding="utf-8")
            background.write_text("background", encoding="utf-8")
            metadata = processed / "measurement.metadata.json"
            metadata.write_text(
                json.dumps(
                    {
                        "operation": "DR/R",
                        "sources": [
                            {"role": "measurement", "source_path": str(measurement)},
                            {"role": "background", "source_path": str(background)},
                        ],
                        "processing": {
                            "baseline_selection": "External",
                            "baseline_which": "all",
                        },
                    }
                ),
                encoding="utf-8",
            )

            recipe = find_saved_drr_recipe(
                root, ["Initial Data/measurement.csv"]
            )

            self.assertIsNotNone(recipe)
            self.assertEqual(recipe.baseline_files, ("Initial Data/background.csv",))
            self.assertEqual(recipe.baseline_selection, "External")
            self.assertEqual(recipe.baseline_which, "all")
            self.assertIsNone(
                find_saved_drr_recipe(root, ["Initial Data/unprocessed.csv"])
            )

    def test_guesses_best_exact_grid_raw_overlap_background_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            background_names = [
                "sample_760nmc_back_rep1_1.csv",
                "sample_760nmc_back_rep1_2.csv",
            ]
            measurement_name = "sample_760nmc_data_rep1_1.csv"
            content = "Vbg,Vtg,740,760,780\n0,0,1,2,3\n0,0,2,3,4\n"
            for index, name in enumerate(background_names):
                path = initial / name
                path.write_text(content, encoding="utf-8")
                os.utime(path, (1_700_000_000 + index, 1_700_000_000 + index))
            measurement = initial / measurement_name
            measurement.write_text(
                "Vbg,Vtg,740,760,780\n0,0,1,2,3\n1,0,2,3,4\n",
                encoding="utf-8",
            )
            os.utime(measurement, (1_700_000_100, 1_700_000_100))
            catalog = discover_drr_sources(root)

            guess = guess_drr_background(
                root,
                catalog,
                [f"Initial Data/{measurement_name}"],
            )

            self.assertIsNotNone(guess)
            self.assertEqual(
                set(guess.baseline_files),
                {f"Initial Data/{name}" for name in background_names},
            )
            self.assertEqual(guess.baseline_which, "all")
            self.assertIn("best raw-spectrum overlap", guess.reason)
            self.assertEqual(guess.candidate_group_count, 1)

    def test_raw_overlap_can_choose_older_multi_file_background_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            measurement = initial / "sample_760nmc_data_rep1_1.csv"
            measurement.write_text(
                "Vbg,Vtg,740,760,780\n0,0,100,200,300\n1,0,102,202,302\n",
                encoding="utf-8",
            )
            os.utime(measurement, (1_700_001_000, 1_700_001_000))

            older_names = [
                "older_760nmc_back_rep1_1.csv",
                "older_760nmc_back_rep1_2.csv",
            ]
            for index, name in enumerate(older_names):
                path = initial / name
                path.write_text(
                    "Vbg,Vtg,740,760,780\n0,0,100,200,300\n0,0,102,202,302\n",
                    encoding="utf-8",
                )
                os.utime(path, (1_699_900_000 + index, 1_699_900_000 + index))

            recent = initial / "recent_760nmc_back_rep1_1.csv"
            recent.write_text(
                "Vbg,Vtg,740,760,780\n0,0,150,250,350\n0,0,150,250,350\n",
                encoding="utf-8",
            )
            os.utime(recent, (1_700_000_990, 1_700_000_990))

            guess = guess_drr_background(
                root,
                discover_drr_sources(root),
                [f"Initial Data/{measurement.name}"],
            )

            self.assertIsNotNone(guess)
            self.assertEqual(
                set(guess.baseline_files),
                {f"Initial Data/{name}" for name in older_names},
            )
            self.assertEqual(guess.baseline_which, "all")
            self.assertEqual(guess.candidate_group_count, 2)
            self.assertLess(guess.intensity_difference_percent, 1.0)

    def test_auto_guess_skips_background_group_with_different_spectral_grid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            measurement = initial / "sample_760nmc_data_rep1_1.csv"
            measurement.write_text(
                "Vbg,Vtg,740,760,780\n0,0,10,20,30\n1,0,11,21,31\n",
                encoding="utf-8",
            )
            exact = initial / "exact_760nmc_back_rep1_1.csv"
            exact.write_text(
                "Vbg,Vtg,740,760,780\n0,0,10,20,30\n0,0,11,21,31\n",
                encoding="utf-8",
            )
            mismatched = initial / "mismatch_760nmc_back_rep1_1.csv"
            mismatched.write_text(
                "Vbg,Vtg,740,760,781\n0,0,10,20,30\n0,0,11,21,31\n",
                encoding="utf-8",
            )
            os.utime(exact, (1_700_000_000, 1_700_000_000))
            os.utime(mismatched, (1_700_000_100, 1_700_000_100))
            os.utime(measurement, (1_700_000_200, 1_700_000_200))

            guess = guess_drr_background(
                root,
                discover_drr_sources(root),
                [f"Initial Data/{measurement.name}"],
            )

            self.assertIsNotNone(guess)
            self.assertEqual(
                guess.baseline_files,
                (f"Initial Data/{exact.name}",),
            )
            self.assertEqual(guess.candidate_group_count, 1)

    def test_small_constant_gate_file_is_likely_background(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            measurement_rows = [
                f"{gate},0," + ",".join(str(gate + index) for index in range(30))
                for gate in range(20)
            ]
            (initial / "measurement.csv").write_text(
                "Vbg,Vtg," + ",".join(str(700 + index) for index in range(30))
                + "\n" + "\n".join(measurement_rows) + "\n",
                encoding="utf-8",
            )
            (initial / "reference.csv").write_text(
                "Vbg,Vtg,700,701\n0,0,1,2\n0,0,2,3\n",
                encoding="utf-8",
            )

            sources = {source.filename: source for source in discover_drr_sources(root)}

            self.assertEqual(sources["measurement.csv"].classification, "measurement")
            # The filename is deliberately neutral enough for the content
            # classifier to be responsible for this result.
            self.assertEqual(sources["reference.csv"].classification, "background")
            self.assertTrue(sources["reference.csv"].is_background)

    def test_small_constant_gate_without_keyword_is_likely_background(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            rows = [f"{gate},0," + ",".join(["1"] * 40) for gate in range(24)]
            (initial / "measurement.csv").write_text(
                "Vbg,Vtg," + ",".join(str(700 + index) for index in range(40))
                + "\n" + "\n".join(rows) + "\n",
                encoding="utf-8",
            )
            (initial / "zero.csv").write_text(
                "Vbg,Vtg,700,701\n0,0,1,2\n0,0,2,3\n",
                encoding="utf-8",
            )

            sources = {source.filename: source for source in discover_drr_sources(root)}

            self.assertEqual(sources["zero.csv"].classification, "likely_background")
            self.assertTrue(sources["zero.csv"].is_background)

    def test_run_suffixes_are_grouped_together(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            initial.mkdir()
            for name in ("sample_5K_run1.csv", "sample_5K_run2.csv"):
                (initial / name).write_text(name, encoding="utf-8")

            groups = group_drr_sources(discover_drr_sources(root))

            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0].title, "sample_5K")
            self.assertEqual(len(groups[0].files), 2)

    def test_newest_group_prefers_unprocessed_measurement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = root / "Initial Data"
            output = root / "Processed Data" / "DRR"
            initial.mkdir(parents=True)
            output.mkdir(parents=True)
            older = initial / "older_rep1.csv"
            newer = initial / "newer_rep1.csv"
            older.write_text("old", encoding="utf-8")
            newer.write_text("new", encoding="utf-8")
            os.utime(older, (1_700_000_000, 1_700_000_000))
            os.utime(newer, (1_700_100_000, 1_700_100_000))
            (output / "newer.metadata.json").write_text(
                json.dumps({"sources": [{"role": "measurement", "source_path": str(newer)}]}),
                encoding="utf-8",
            )

            newest = newest_measurement_group(group_drr_sources(discover_drr_sources(root)))

            self.assertIsNotNone(newest)
            self.assertEqual(newest.title, "older")

    def test_direct_initial_data_source_is_never_temporary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "Initial Data" / "old session" / "background.csv"
            source.parent.mkdir(parents=True)
            source.write_text("baseline", encoding="utf-8")

            record = verify_initial_data_working_file(
                portable_source_name(root, source), root, workflow="DRR", role="background"
            )

            self.assertFalse(record.provenance_verified)
            self.assertFalse(record.temporary_working_copy)
            self.assertEqual(record.verification_method, "direct_initial_data")
            self.assertEqual(Path(record.canonical_source_path), source.resolve())


if __name__ == "__main__":
    unittest.main()
