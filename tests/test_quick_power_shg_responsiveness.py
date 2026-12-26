"""Large catalogs and SHG tables should not be rebuilt on every cursor update."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QCoreApplication, QSettings

from core.power_workflow import PowerMeasurementGroup
from ui_qt.quick.power_bridge import PowerBridge
from ui_qt.quick.shg_bridge import ShgBridge
from ui_qt.quick.compare_bridge import CompareBridge


class ResponsivenessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = QSettings(str(Path(self.directory.name)/"settings.ini"), QSettings.IniFormat)

    def test_power_serializes_visible_groups_and_selected_hidden_group(self):
        bridge = PowerBridge(settings=self.settings)
        self.addCleanup(bridge.close)
        groups = [PowerMeasurementGroup(str(i), f"group {i}", ("a.csv",), {}, {}) for i in range(100)]
        bridge._catalog = dict(groups=groups, sources={}, combined=set(), processed=set(), warnings=[])
        bridge._selected_group = "80"
        from dataclasses import asdict
        with patch("ui_qt.quick.power_bridge.asdict", wraps=asdict) as convert:
            state = bridge._selection_snapshot()
        self.assertEqual(convert.call_count, 21)
        self.assertEqual(state["totalGroups"], 100)
        self.assertEqual(state["olderCount"], 80)
        self.assertEqual(state["selectedMeasurement"]["key"], "80")
        state["measurementGroups"][0]["sources"].append("mutated")
        self.assertEqual(bridge._selection_snapshot()["measurementGroups"][0]["sources"], ["a.csv"])
        bridge._values["query"] = "group 80"
        self.assertEqual(bridge._selection_snapshot()["totalGroups"], 1)

    def test_power_selection_marks_only_affected_catalog_rows(self):
        bridge = PowerBridge(settings=self.settings)
        self.addCleanup(bridge.close)
        sources = {f"sample {i}.csv": SimpleNamespace(file_name=f"sample {i}.csv", source_format="csv") for i in range(100)}
        groups = [PowerMeasurementGroup(str(i), f"group {i}", (key,), {}, {}) for i, key in enumerate(sources)]
        bridge._adopt_catalog(dict(groups=groups, sources=sources, combined=set(), processed={"sample 80.csv"},
                                   warnings=[], saved={}))
        bridge._publish()
        self.app.processEvents()
        groups_model, sweeps_model = bridge.measurementGroupsModel, bridge.availableSweepsModel
        self.assertEqual(groups_model.rowCount(), 20)
        self.assertEqual(sweeps_model.rowCount(), 100)
        resets, group_changes, sweep_changes = [], [], []
        for model in (groups_model, sweeps_model):
            model.modelReset.connect(lambda: resets.append(True))
        groups_model.dataChanged.connect(lambda first, last, _: group_changes.append((first.row(), last.row())))
        sweeps_model.dataChanged.connect(lambda first, last, _: sweep_changes.append((first.row(), last.row())))
        with patch.object(groups_model, "replace", wraps=groups_model.replace) as replace_groups, \
                patch.object(sweeps_model, "replace", wraps=sweeps_model.replace) as replace_sweeps:
            bridge.setParameter("selectedGroup", "1")
            bridge.setParameter("draft.KK", "sample 80.csv")
            bridge.invoke("toggle-combine:sample 80.csv")
            self.app.processEvents()
            replace_groups.assert_not_called()
            replace_sweeps.assert_not_called()
        self.assertEqual(resets, [])
        self.assertEqual(group_changes, [(0, 0), (1, 1)])
        self.assertEqual(sweep_changes, [(80, 80)])
        self.assertEqual(bridge.chosenSweepsModel.rowCount(), 1)
        self.assertEqual(bridge.viewState["sourceLabels"]["sample 80.csv"], "sample 80.csv")
        self.assertNotIn("availableSweeps", bridge.viewState)
        self.assertNotIn("measurementGroups", bridge.viewState)
        self.assertTrue(bridge.snapshot["availableSweeps"][80]["chosen"])

        bridge.setParameter("query", "sample 81")
        self.app.processEvents()
        self.assertEqual(groups_model.rowCount(), 1)
        self.assertEqual(sweeps_model.rowCount(), 1)
        self.assertEqual(bridge.viewState["selectedGroup"], "1")
        self.assertEqual(bridge.chosenSweepsModel.rowCount(), 1)
        bridge.setParameter("query", "")
        bridge.setParameter("historyFilter", "processed")
        self.app.processEvents()
        self.assertEqual(sweeps_model.rowCount(), 1)
        self.assertTrue(sweeps_model.rows[0]["selected"])
        bridge.invoke("clear-combination")
        self.app.processEvents()
        self.assertEqual(bridge.chosenSweepsModel.rowCount(), 0)
        self.assertFalse(sweeps_model.rows[0]["selected"])

    def test_power_cold_catalog_reads_each_power_column_once(self):
        import pandas as pd
        from core.data_io import load_power_sweep_csv
        from ui_qt.quick.power_workflow import catalog

        root = Path(self.directory.name)
        (root / "sweep.csv").write_text(
            '\n" Power_uW ";"550";"551"\n1;20;30\n2;30;40\n', encoding="utf-8-sig")
        (root / "malformed.csv").write_text(
            "Power_uW,550,551\n1,20,30\ninvalid,30,40\n", encoding="utf-8")
        with patch.object(pd, "read_csv", wraps=pd.read_csv) as read:
            result = catalog(str(root))
        self.assertEqual(len(result["sources"]), 2)
        self.assertEqual(read.call_count, 2)
        self.assertCountEqual([call.kwargs.get("usecols") for call in read.call_args_list],
                              [["Power_uW"], [" Power_uW "]])
        groups = {group.key: group for group in result["groups"]}
        self.assertEqual((groups["sweep"].power_min, groups["sweep"].power_max), (1., 2.))
        self.assertEqual(groups["malformed"].power_count, 0)
        self.assertEqual(result["sources"]["csv::malformed.csv"].power_values, (1.,))
        cube, _ = load_power_sweep_csv(str(root), "sweep.csv")
        self.assertEqual(cube.gate.tolist(), [1., 2.])

    def test_shg_opening_picker_reuses_inflight_folder_scan(self):
        bridge = ShgBridge(settings=self.settings)
        self.addCleanup(bridge.close)
        with patch.object(bridge, "_start") as start:
            bridge.setExperimentFolder(self.directory.name)
            first = bridge._catalog_cancel
            self.assertTrue(bridge.openSourcePicker("single"))
            self.assertIs(bridge._catalog_cancel, first)
            start.assert_called_once()
            bridge.sourcePicker.invoke("refresh")
            self.assertTrue(first.cancelled)
            self.assertEqual(start.call_count, 2)

    def test_shg_new_motion_sweep_supersedes_pending_folder_scan(self):
        bridge = ShgBridge(settings=self.settings)
        self.addCleanup(bridge.close)
        with patch.object(bridge, "_start") as start:
            bridge.setExperimentFolder(self.directory.name)
            first = bridge._catalog_cancel
            directory = Path(self.directory.name) / "motion_sweep"
            directory.mkdir()
            (directory / "sample.csv").touch()
            self.assertTrue(bridge.openSourcePicker("single"))
            self.assertTrue(first.cancelled)
            self.assertEqual(start.call_count, 2)

    def test_compare_group_snapshot_is_independent(self):
        bridge = CompareBridge(settings=self.settings)
        self.addCleanup(bridge.close)
        bridge._groups = [dict(key="g", label="group", sources=["a", "b"], mapping={"KK": "a"},
                               duplicates={"KK": ["a", "b"]}, status="new", modifiedText="date unavailable")]
        group = bridge.snapshot["sourceGroups"][0]
        group["sources"].append("c")
        group["mapping"]["KK"] = "changed"
        group["duplicates"]["KK"].clear()
        self.assertEqual(bridge._groups[0]["sources"], ["a", "b"])
        self.assertEqual(bridge._groups[0]["mapping"]["KK"], "a")
        self.assertEqual(bridge._groups[0]["duplicates"]["KK"], ["a", "b"])

    def test_shg_rows_cache_tracks_new_products_and_is_independent(self):
        bridge = ShgBridge(settings=self.settings)
        self.addCleanup(bridge.close)
        array = np.array([1., 2.])
        result = SimpleNamespace(integrated_area=array, measured_angle_deg=array, area_uncertainty=array,
            included=np.ones(2, dtype=bool), cosmic_pixels_removed=np.zeros(2), quality_flags=["ok", "ok"],
            data=SimpleNamespace(source_file="source.csv", source_rows=array))
        products = SimpleNamespace(results=(result,), fits=(None,))
        first = bridge._rows(products)
        first[0]["area"] = -1
        self.assertEqual(bridge._rows(products)[0]["area"], 1.)
        changed = SimpleNamespace(results=(result,), fits=(SimpleNamespace(fit_mask=(False, True)),))
        self.assertFalse(bridge._rows(changed)[0]["fitIncluded"])
        self.assertTrue(bridge._rows(changed)[1]["fitIncluded"])
        self.assertEqual(bridge._rows(None), [])
        self.assertIsNone(bridge._rows_products)

    def test_shg_closed_results_table_skips_rows_and_reuses_summary(self):
        from core.shg_auto import Analysis
        from core.shg_source import SourceNote
        bridge = ShgBridge(settings=self.settings)
        self.addCleanup(bridge.close)
        values = np.array([1., 2.])
        result = SimpleNamespace(integrated_area=values, measured_angle_deg=values, area_uncertainty=values,
            included=np.ones(2, dtype=bool), cosmic_pixels_removed=np.zeros(2), quality_flags=["ok", "ok"],
            data=SimpleNamespace(source_file="source.csv", source_rows=values, wavelength_nm=values, detected_columns={}),
            settings=SimpleNamespace(peak_center_nm=1.5, gate_min_nm=1., gate_max_nm=2., angle_scale=1.),
            center_description=lambda: "Center description", sideband_usage=None)
        bridge._requested = object()
        bridge._products = SimpleNamespace(request=bridge._requested, results=(result,), fits=(None,),
                                           twist=None, fit_message="", analyses=(Analysis(result),), notes=(SourceNote(),))
        with patch.object(bridge, "_rows", wraps=bridge._rows) as rows, \
                patch.object(bridge, "_summary", wraps=bridge._summary) as summary:
            for angle in (10., 20., 30.):
                bridge._values["angleCursor"] = angle
                state = bridge.viewState
                self.assertEqual(state["angleCursor"], angle)
                self.assertEqual(state["rows"], [])
                self.assertIn("2 included", state["summary"])
            summary.assert_called_once()
            rows.assert_not_called()
            self.assertEqual(len(bridge.snapshot["rows"]), 2)
            bridge.setParameter("showTable", True)
            self.assertEqual(len(bridge.viewState["rows"]), 2)
            bridge._products = SimpleNamespace(request=bridge._requested, results=(), fits=(None,),
                                               twist=None, fit_message="", analyses=(), notes=())
            self.assertEqual(bridge.viewState["summary"], "")
            self.assertEqual(bridge.viewState["rows"], [])
            self.assertEqual(summary.call_count, 2)

    def test_power_view_skips_hidden_analysis_and_duplicate_results(self):
        bridge = PowerBridge(settings=self.settings)
        self.addCleanup(bridge.close)
        bridge._stage = "plot"
        bridge._queue = ["first", "second"]
        bridge._review = dict(details=[dict(key=key, excluded=[], acquisition=[]) for key in bridge._queue],
                              inputs=[], preview=SimpleNamespace(records=[]), accepted=True, existing=[])
        bridge._refit_state = {"status": "refit"}
        bridge._law_state = {"rows": [dict(selected=False)]}
        bridge._analysis_result_rows = [{"status": "issue"}]
        bridge._analysis_values["showResults"] = True
        with patch.object(bridge, "_analysis_ready", return_value=True), \
                patch.object(bridge, "_review_pairs", return_value=([], 0, 0)) as pairs, \
                patch.object(bridge, "_analysis_visible_rows", wraps=bridge._analysis_visible_rows) as result_rows:
            state = bridge.viewState
            self.assertEqual(state["analysisIssueCount"], 1)
            for key in ("refit", "law"):
                self.assertEqual(state[key], {})
            self.assertEqual(state["peakResults"], [])
            self.assertEqual(state["review"]["details"], [])
            result_rows.assert_not_called()
            pairs.assert_not_called()
            snapshot = bridge.snapshot
            self.assertEqual(len(snapshot["review"]["details"]), 2)
            self.assertEqual(len(snapshot["peakResults"]), 1)
            self.assertEqual(snapshot["refit"]["status"], "refit")
            self.assertTrue(snapshot["law"]["rows"])
            result_rows.assert_called_once()
            pairs.assert_called_once()
            bridge._stage = "review"
            self.assertEqual(len(bridge.viewState["review"]["details"]), 2)
            bridge._queue.clear()
            self.assertEqual(bridge.snapshot["review"]["pairs"], [])


if __name__ == "__main__":
    unittest.main()
