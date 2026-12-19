"""Native DRR manual ranges survive restart without adopting borrowed history."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class QuickDrrRestartRangeTests(unittest.TestCase):
    def test_restart_ranges_in_isolated_process(self):
        with TemporaryDirectory(prefix="quick-drr-restart-process-") as temporary:
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                       MPLBACKEND="agg", MPLCONFIGDIR=temporary, XDG_CONFIG_HOME=temporary,
                       XDG_CACHE_HOME=temporary)
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--isolated"],
                                    cwd=Path(__file__).resolve().parents[1], env=env,
                                    capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


def _isolated():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import json
    from copy import deepcopy
    from dataclasses import replace
    import numpy as np
    from PySide6.QtCore import QCoreApplication, QLocale, QSettings
    from core.loader import DataCube
    from ui_qt.quick.drr_display_state import DrrDisplayState

    app = QCoreApplication([])
    QLocale.setDefault(QLocale.c())

    class Cases(unittest.TestCase):
        def setUp(self):
            self.temporary = TemporaryDirectory(prefix="quick-drr-restart-")
            self.addCleanup(self.temporary.cleanup)
            self.root = Path(self.temporary.name)
            self.ini = self.root / "native.ini"
            self.states = []
            self.addCleanup(self.close_states)
            x, gate = np.linspace(1., 3., 61), np.linspace(-1., 1., 9)
            z = 100 * gate[:, None] + 2 * x[None, :]
            self.raw = DataCube(x, gate, z, "Gate", "Synthetic DRR", "ΔR/R")
            self.second = replace(self.raw, Z=z / 1000, title="Synthetic D2E",
                                  cbar_label="d²(ΔR/R)/dE²")
            self.state = self.new_state()
            self.load(self.state)

        def close_states(self):
            for state in self.states:
                state.close()
            app.processEvents()

        def new_state(self):
            # A fresh QSettings object reads the same disk-backed temporary INI.
            state = DrrDisplayState(settings=QSettings(str(self.ini), QSettings.Format.IniFormat))
            self.states.append(state)
            return state

        def restart(self, state=None):
            (state or self.state).close()
            return self.new_state()

        def load(self, state, *, candidates=None, name="a_720nmc.csv", second=True):
            state.sync_cube(self.raw, self.second if second else None)
            state.restore_candidates(candidates or {}, folder=str(self.root), files=[name])

        def edit(self, key, value, *, fixed=False, state=None):
            state = state or self.state
            self.assertTrue(state.setNumber(key, str(value)), (key, state.error))
            if fixed:
                self.assertTrue(state.setFlag("fix." + key, True), key)

        def assert_manual(self, state, expected):
            for key, value in expected.items():
                with self.subTest(key=key):
                    self.assertEqual(state.snapshot["numbers"][key]["value"], value)
                    flag = state.snapshot["flags"]["fix." + key]
                    self.assertTrue(flag["checked"])
                    self.assertEqual(flag["text"], "Fix M")

        def saved_view(self):
            saved = deepcopy(self.state.capture_state(["a_720nmc.csv"]))
            saved["ranges"].update(xmin=1.2, xmax=2.8, ymin=-.4, ymax=.4,
                                    vmin=-20., vmax=30.)
            saved["fixes"].update(xmin=True, xmax=True, ymin=True, ymax=True,
                                   vmin=True, vmax=True)
            saved["raw"].update(vmin=-20., vmax=30.)
            saved["second"].update(vmin=-.2, vmax=.3)
            return saved

        def test_fixed_y_and_raw_endpoints_survive_restart_and_first_history_restore(self):
            saved = self.saved_view()
            expected = {"axis.ymin": -.7, "axis.ymax": .8,
                        "raw.vmin": -50., "raw.vmax": 60.}
            for key, value in expected.items():
                self.edit(key, value, fixed=True)
            restored = self.restart()
            self.load(restored, candidates={"exact": saved, "center": "720"})
            self.assert_manual(restored, expected)
            self.assertEqual(restored.heatmap_params(self.raw).ylim, (-.7, .8))

        def test_second_manual_scale_survives_raw_only_first_load_and_delayed_product(self):
            saved = self.saved_view()
            self.edit("second.vmin", -.12345678)
            self.edit("second.vmax", .23456789)
            restored = self.restart()
            self.load(restored, candidates={"exact": saved, "center": "720"}, second=False)
            self.assertFalse(restored.second_auto_scale)
            restored.sync_cube(self.raw, self.second)
            params = restored.heatmap_params(self.second, "second")
            self.assertEqual((params.vmin, params.vmax), (-.12345678, .23456789))
            self.assertFalse(restored.second_auto_scale)

        def test_stepping_fixed_range_persists_last_value_without_waiting_for_debounce(self):
            self.edit("raw.vmin", -50., fixed=True)
            self.assertTrue(self.state.stepNumber("raw.vmin", 1))
            value = self.state.snapshot["numbers"]["raw.vmin"]["value"]
            self.assertNotEqual(value, -50.)
            restored = self.restart()
            self.load(restored)
            self.assert_manual(restored, {"raw.vmin": value})

        def test_unexported_regions_follow_center_after_switch_and_restart(self):
            self.assertTrue(self.state.setChoice("regionCount", 2))
            self.edit("boundary.x0", 1.4)
            self.edit("boundary.x1", 2.35)
            self.assertTrue(self.state.setFlag("boundary.show", False))
            self.state.sync_cube(None)
            self.load(self.state, name="b_720nmc.csv")
            self.assertEqual(self.state.heatmap_params(self.raw).split_scale.split_x, 1.4)
            self.load(self.state, name="other_730nmc.csv")
            self.assertEqual(self.state.snapshot["regionCount"], 1)
            self.assertTrue(self.state.setChoice("regionCount", 1))
            self.edit("boundary.x0", 1.85)
            restored = self.restart()
            self.load(restored, name="next_720nmc.csv")
            self.assertEqual(restored.snapshot["regionCount"], 3)
            for cube, product in ((self.raw, "raw"), (self.second, "second")):
                split = restored.heatmap_params(cube, product).split_scale
                self.assertEqual((split.split_x, split.split_x2), (1.4, 2.35))
                self.assertFalse(split.show_boundary)
            self.assertFalse(restored.snapshot["flags"]["fix.boundary.x0"]["checked"])
            self.assertFalse(restored.memory_preferences["lock_x"])
            self.assertFalse((self.root / "Processed Data").exists())
            self.load(restored, name="next_730nmc.csv")
            self.assertEqual(restored.snapshot["regionCount"], 2)
            self.assertEqual(restored.heatmap_params(self.raw).split_scale.split_x, 1.85)

        def test_local_regions_respect_folder_coverage_preferences_and_file_history(self):
            saved = self.saved_view()
            saved["files"] = ["saved_720nmc.csv"]
            self.assertTrue(self.state.setChoice("regionCount", 1))
            self.edit("boundary.x0", 1.4)
            restored = self.restart()
            self.load(restored, name="saved_720nmc.csv", candidates={"exact": saved})
            self.assertEqual(restored.snapshot["regionCount"], 1)
            self.load(restored, name="b_720nmc.csv", candidates={"template": saved})
            self.assertEqual(restored.heatmap_params(self.raw).split_scale.split_x, 1.4)
            restored.sync_cube(self.raw, self.second)
            restored.restore_candidates({}, folder=str(self.root / "another"), files=["b_720nmc.csv"])
            self.assertEqual(restored.snapshot["regionCount"], 1)
            shifted = replace(self.raw, energy=self.raw.energy + 4)
            restored.sync_cube(shifted)
            restored.restore_candidates({}, folder=str(self.root), files=["new_720nmc.csv"])
            self.assertEqual(restored.snapshot["regionCount"], 1)
            restored.set_memory_status("Connected", available=True)
            self.assertTrue(restored.setFlag("memory.centers", False))
            self.load(restored, name="new_720nmc.csv")
            self.assertEqual(restored.snapshot["regionCount"], 1)

        def test_disabled_history_explains_reset_and_enabling_file_memory_saves_current_edits(self):
            self.state.set_memory_status("Connected", available=True)
            for key in ("memory.centers", "memory.files"):
                self.assertTrue(self.state.setFlag(key, False))
            disabled = self.restart()
            self.load(disabled, name="last_730nmc.csv")
            disabled.set_memory_status("Connected", available=True)
            self.assertTrue(disabled.setChoice("regionCount", 2))
            self.edit("boundary.x0", 1.43, state=disabled)
            self.edit("boundary.x1", 2.42, state=disabled)
            self.assertIn("Region memory is off", disabled.snapshot["texts"]["memoryStatus"]["text"])
            self.assertFalse(any("/regions/" in key for key in disabled.settings.allKeys()))
            self.assertTrue(disabled.setFlag("memory.files", True))
            reopened = self.restart(disabled)
            self.load(reopened, name="last_730nmc.csv")
            self.assertEqual(reopened.snapshot["regionCount"], 3)
            split = reopened.heatmap_params(self.raw).split_scale
            self.assertEqual((split.split_x, split.split_x2), (1.43, 2.42))
            self.load(reopened, name="other_730nmc.csv")
            self.assertEqual(reopened.snapshot["regionCount"], 1)

        def test_enable_region_memory_and_reopen_four_files_after_export_without_index(self):
            names = [f"scan_710nmc_rep{i:02d}.csv" for i in range(1, 5)]
            state = self.state
            state.set_memory_status("Connected", available=True)
            for key in ("memory.files", "memory.centers"):
                self.assertTrue(state.setFlag(key, False))
            state.restore_candidates({}, folder=str(self.root), files=names)
            self.assertTrue(state.setChoice("regionCount", 2))
            self.edit("boundary.x0", 1.677)
            self.edit("boundary.x1", 1.77)
            self.assertTrue(state.snapshot["actions"]["memory.enableRegions"]["visible"])
            self.assertTrue(state.invoke("memory.enableRegions"))
            self.assertFalse(state.snapshot["actions"]["memory.enableRegions"]["visible"])
            self.assertTrue(state.memory_preferences["files"])
            self.assertTrue(state.memory_preferences["centers"])
            state.record_saved_state(state.capture_state(names))
            restored = self.restart()
            for group in (list(reversed(names)), ["new_710nmc.csv"]):
                restored.sync_cube(self.raw, self.second)
                restored.restore_candidates({}, folder=str(self.root), files=group)
                self.assertEqual(restored.snapshot["regionCount"], 3)
                split = restored.heatmap_params(self.second, "second").split_scale
                self.assertEqual((split.split_x, split.split_x2), (1.677, 1.77))

        def test_export_keeps_the_current_layout_when_portable_history_is_unavailable(self):
            self.assertTrue(self.state.setChoice("regionCount", 1))
            self.edit("boundary.x0", 1.48)
            self.state.record_saved_state(self.state.capture_state(["a_720nmc.csv"]))
            restored = self.restart()
            self.load(restored)
            self.assertEqual(restored.snapshot["regionCount"], 2)
            self.assertEqual(restored.heatmap_params(self.raw).split_scale.split_x, 1.48)

        def test_same_center_files_keep_independent_edits_and_new_files_use_latest(self):
            self.assertTrue(self.state.setChoice("regionCount", 1))
            self.edit("boundary.x0", 1.42)
            self.load(self.state, name="b_720nmc.csv")
            self.edit("boundary.x0", 1.66)
            restored = self.restart()
            for name, x in (("a_720nmc.csv", 1.42), ("b_720nmc.csv", 1.66), ("c_720nmc.csv", 1.66)):
                self.load(restored, name=name)
                self.assertEqual(restored.heatmap_params(self.raw).split_scale.split_x, x)
            restored.clear_local_regions()
            self.load(restored)
            self.assertEqual(restored.snapshot["regionCount"], 1)

        def test_unknown_center_stays_file_specific_and_one_region_replaces_split(self):
            self.load(self.state, name="unknown.csv")
            self.assertTrue(self.state.setChoice("regionCount", 1))
            self.edit("boundary.x0", 1.6)
            restored = self.restart()
            self.load(restored, name="other.csv")
            self.assertEqual(restored.snapshot["regionCount"], 1)
            self.load(restored, name="unknown.csv")
            self.assertEqual(restored.heatmap_params(self.raw).split_scale.split_x, 1.6)
            self.assertTrue(restored.setChoice("regionCount", 0))
            again = self.restart(restored)
            self.load(again, name="unknown.csv")
            self.assertEqual(again.snapshot["regionCount"], 1)

        def test_edit_during_export_supersedes_only_the_matching_snapshot(self):
            self.assertTrue(self.state.setChoice("regionCount", 1))
            self.edit("boundary.x0", 1.6)
            exported = self.state.capture_state(["a_720nmc.csv"])
            self.edit("boundary.x0", 1.75)
            self.state.record_saved_state(exported)
            restored = self.restart()
            self.load(restored, candidates={"exact": exported})
            self.assertEqual(restored.heatmap_params(self.raw).split_scale.split_x, 1.75)
            self.edit("boundary.x0", 1.8, state=restored)
            again = self.restart(restored)
            self.load(again, candidates={"exact": exported})
            self.assertEqual(again.heatmap_params(self.raw).split_scale.split_x, 1.8)
            exported["regions"]["drr"]["x0"] = 1.9
            self.load(again, candidates={"exact": exported})
            self.assertEqual(again.heatmap_params(self.raw).split_scale.split_x, 1.9)

        def test_full_width_split_follows_measured_edges_but_custom_x_range_is_preserved(self):
            self.assertTrue(self.state.setChoice("regionCount", 1))
            self.edit("boundary.x0", 1.8)
            restored = self.restart()
            cropped = replace(self.raw, energy=self.raw.energy[1:-1], Z=self.raw.Z[:, 1:-1])
            restored.sync_cube(cropped)
            restored.restore_candidates({}, folder=str(self.root), files=["b_720nmc.csv"])
            params = restored.heatmap_params(cropped)
            self.assertEqual(params.xlim, (1.0333, 2.9667))
            self.assertEqual(params.split_scale.split_x, 1.8)
            self.edit("axis.xmin", 1.2, state=restored)
            self.edit("axis.xmax", 2.6, state=restored)
            again = self.restart(restored)
            self.load(again, name="new_720nmc.csv")
            self.assertEqual(again.heatmap_params(self.raw).xlim, (1.2, 2.6))
            self.assertEqual(again.heatmap_params(self.raw).split_scale.split_x, 1.8)
            self.load(again, name="a_720nmc.csv")
            self.assertEqual(again.heatmap_params(self.raw).xlim, (1., 3.))

        def test_region_edits_survive_return_to_exported_y_axis(self):
            saved = self.saved_view()
            self.assertTrue(self.state.setChoice("yaxis.left", 3))
            self.load(self.state, candidates={"exact": saved})
            self.assertTrue(self.state.setChoice("regionCount", 1))
            self.edit("boundary.x0", 1.64)
            restored = self.restart()
            self.load(restored, candidates={"exact": saved})
            params = restored.heatmap_params(self.raw)
            self.assertEqual(params.ylim, (-.4, .4))
            self.assertEqual(params.split_scale.split_x, 1.64)

        def test_small_fixed_footer_range_does_not_erase_other_locks(self):
            from types import SimpleNamespace
            from ui_qt.quick.main_color_adapter import MainColorAdapter
            self.edit("axis.ymin", -.7, fixed=True)
            self.assertTrue(self.state.setChoice("regionCount", 1))
            footer = MainColorAdapter(SimpleNamespace(_workflow="drr", _drr_display=self.state))
            self.assertTrue(footer.set_product("second"))
            self.assertTrue(footer.apply_pair("left", 2e-8, 4e-8))
            for endpoint in ("low", "high"):
                self.assertTrue(footer.set_fixed("left", endpoint, True))
            restored = self.restart()
            self.load(restored)
            self.assert_manual(restored, {"axis.ymin": -.7, "second.left_vmin": 2e-8,
                                          "second.left_vmax": 4e-8})

        def test_incompatible_coverage_and_clear_do_not_leave_previous_split_active(self):
            self.assertTrue(self.state.setChoice("regionCount", 2))
            self.edit("boundary.x0", 1.4, fixed=True)
            self.state.sync_cube(replace(self.raw, energy=self.raw.energy + 4))
            self.state.restore_candidates({}, folder=str(self.root), files=["b_720nmc.csv"])
            self.assertEqual(self.state.snapshot["regionCount"], 1)
            self.load(self.state)
            self.assertEqual(self.state.snapshot["regionCount"], 3)
            self.state.clear_local_regions()
            self.load(self.state, name="c_720nmc.csv")
            self.assertEqual(self.state.snapshot["regionCount"], 1)

        def test_fixed_split_color_bounds_survive_restart_independently(self):
            self.assertTrue(self.state.setChoice("regionCount", 2))
            self.assertTrue(self.state.setFlag("memory.lock_x", True))
            expected = {}
            for product, factor in (("raw", 1.), ("second", .001)):
                for index, side in enumerate(("left", "middle", "right"), 1):
                    for bound, value in (("vmin", -200. - index), ("vmax", 200. + index)):
                        key = product + "." + side + "_" + bound
                        expected[key] = round(value * factor, 6)
                        self.edit(key, expected[key], fixed=True)
            restored = self.restart()
            self.load(restored)
            self.assertEqual(restored.snapshot["regionCount"], 3)
            self.assert_manual(restored, expected)
            raw = restored.heatmap_params(self.raw).split_scale
            second = restored.heatmap_params(self.second, "second").split_scale
            self.assertEqual(raw.middle_vmin, -202.)
            self.assertEqual(second.right_vmax, .203)

        def test_partial_fix_release_and_auto_survive_another_restart(self):
            self.assertTrue(self.state.setChoice("regionCount", 2))
            self.assertTrue(self.state.setFlag("memory.lock_x", True))
            pairs = (("axis.ymin", -.7, "axis.ymax", .8, "auto.y"),
                     ("raw.vmin", -50., "raw.vmax", 60., "auto.raw"),
                     ("second.left_vmin", -.5, "second.left_vmax", .6, "auto.second.left"))
            for low, minimum, high, maximum, _action in pairs:
                self.edit(low, minimum, fixed=True)
                self.edit(high, maximum, fixed=True)
            restored = self.restart()
            self.load(restored)
            for low, _minimum, _high, _maximum, action in pairs:
                self.assertTrue(restored.setFlag("fix." + low, False))
                self.assertTrue(restored.invoke(action))
            again = self.restart(restored)
            self.load(again)
            for low, minimum, high, maximum, _action in pairs:
                with self.subTest(low=low):
                    self.assertFalse(again.snapshot["flags"]["fix." + low]["checked"])
                    self.assertNotEqual(again.snapshot["numbers"][low]["value"], minimum)
                    self.assert_manual(again, {high: maximum})

        def test_derivative_recommendation_is_not_a_manual_lock_on_future_data(self):
            self.assertTrue(self.state.invoke("recommend.overall.second"))
            old = self.state._numbers["second.vmax"]
            self.state.sync_cube(self.raw, replace(self.second, Z=self.second.Z * 10), reprocessed=True)
            self.assertGreater(self.state._numbers["second.vmax"], 9 * old)
            restored = self.restart()
            self.load(restored)
            self.assertTrue(restored.second_auto_scale)

        def test_single_derivative_fix_is_independent_of_auto_and_manual_mode(self):
            self.edit("second.vmin", -.5, fixed=True)
            self.assertTrue(self.state.invoke("auto.second"))
            self.assertTrue(self.state.invoke("recommend.overall.second"))
            self.assert_manual(self.state, {"second.vmin": -.5})
            saved = self.state.capture_state(["a_720nmc.csv"])
            restored = self.restart()
            self.load(restored)
            self.assert_manual(restored, {"second.vmin": -.5})
            self.assertTrue(restored.second_auto_scale)
            self.assertFalse(restored._flags["fix.second.vmax"])
            self.ini = self.root / "new-machine.ini"
            borrowed = self.new_state()
            self.load(borrowed, candidates={"exact": saved})
            self.assertTrue(borrowed._flags["fix.second.vmin"])
            self.assertEqual(borrowed._numbers["second.vmin"], -.5)
            self.assertFalse(borrowed._flags["fix.second.vmax"])

        def test_explicit_second_auto_persists_after_restart(self):
            self.edit("second.vmin", -.5)
            self.edit("second.vmax", .6)
            self.assertTrue(self.state.invoke("auto.second"))
            restored = self.restart()
            self.load(restored)
            self.assertTrue(restored.second_auto_scale)
            params = restored.heatmap_params(self.second, "second")
            self.assertNotEqual((params.vmin, params.vmax), (-.5, .6))

        def test_restore_auto_clears_durable_manual_ranges(self):
            self.edit("axis.ymin", -.7, fixed=True)
            self.edit("raw.vmin", -50., fixed=True)
            self.edit("second.vmin", -.5)
            self.edit("second.vmax", .6)
            self.assertTrue(self.state.invoke("memory.auto"))
            restored = self.restart()
            self.load(restored)
            self.assertEqual(restored.heatmap_params(self.raw).ylim, (-1., 1.))
            self.assertTrue(restored.second_auto_scale)
            for key in ("axis.ymin", "raw.vmin"):
                self.assertFalse(restored.snapshot["flags"]["fix." + key]["checked"])

        def test_fixed_y_restores_its_custom_coordinate_expression_before_loading(self):
            self.assertTrue(self.state.setChoice("yaxis.left", 6))
            for key, value in (("yaxis.a", 2.), ("yaxis.b", -.5), ("yaxis.c", .25)):
                self.edit(key, value)
            self.edit("axis.ymin", -.7, fixed=True)
            self.edit("axis.ymax", .8, fixed=True)
            expected_spec = self.state.y_axis_spec()
            restored = self.restart()
            self.assertEqual(restored.y_axis_spec(), expected_spec)
            self.load(restored)
            self.assertEqual(restored.y_axis_spec(), "linear:2,-0.5,0.25")
            self.assert_manual(restored, {"axis.ymin": -.7, "axis.ymax": .8})

        def test_corrupt_manual_entry_rejects_the_entire_payload_without_partial_fixes(self):
            invalid_entries = ({"limits": [-20., 30.], "fixed": ["yes", True]},
                               {"limits": [float("nan"), 30.], "fixed": [True, True]},
                               {"limits": [30., -20.], "fixed": [True, True]})
            for index, invalid in enumerate(invalid_entries):
                with self.subTest(invalid=invalid):
                    self.ini = self.root / ("corrupt-" + str(index) + ".ini")
                    settings = QSettings(str(self.ini), QSettings.Format.IniFormat)
                    settings.setValue("drr/display_memory/manual_ranges", json.dumps({
                        "version": 1, "yAxis": {"choice": 0, "coefficients": [1., -1., 0.]}, "ranges": {
                            "axis.y": {"limits": [-.7, .8], "fixed": [True, True]},
                            "raw.v": invalid}}))
                    settings.sync()
                    restored = self.new_state()
                    self.load(restored)
                    self.assertEqual(restored.heatmap_params(self.raw).ylim, (-1., 1.))
                    for key in ("axis.ymin", "axis.ymax", "raw.vmin", "raw.vmax"):
                        self.assertFalse(restored.snapshot["flags"]["fix." + key]["checked"])

        def test_borrowed_file_and_center_ranges_do_not_become_global_manual_overrides(self):
            saved = self.saved_view()
            for kind in ("exact", "template"):
                with self.subTest(kind=kind):
                    # Separate temporary settings per history origin.
                    self.ini = self.root / (kind + ".ini")
                    borrowed = self.new_state()
                    borrowed.set_memory_status("Synthetic history", available=True)
                    self.assertTrue(borrowed.setFlag("memory.colors", True))
                    self.load(borrowed, candidates={kind: saved, "center": "720"})
                    self.assertEqual(borrowed.heatmap_params(self.raw).vmin, -20.)
                    self.assertEqual(borrowed.snapshot["flags"]["fix.axis.xmin"]["text"],
                                     "Fix F" if kind == "exact" else "Fix λ")
                    # Saving a genuine manual Y range must not adopt borrowed V.
                    self.edit("axis.ymin", -.7, fixed=True, state=borrowed)
                    restored = self.restart(borrowed)
                    self.load(restored, name="different_730nmc.csv")
                    self.assertEqual(restored.heatmap_params(self.raw).ylim, (-.7, 1.))
                    self.assert_manual(restored, {"axis.ymin": -.7})
                    self.assertNotEqual(restored.heatmap_params(self.raw).vmin, -20.)
                    self.assertTrue(restored.second_auto_scale)
                    for key in ("axis.ymax", "raw.vmin", "raw.vmax"):
                        self.assertFalse(restored.snapshot["flags"]["fix." + key]["checked"])

    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Cases))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(_isolated()) if "--isolated" in sys.argv else unittest.main()
