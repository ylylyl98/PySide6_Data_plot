"""Scientific/native DRR core checks using synthetic, isolated sources only.

This covers loading, differentiation, verified background recipes and exports.
The native advanced background UI has separate isolated-process coverage.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("MPLBACKEND", "agg")

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QSettings, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from ui_qt.quick.drr_workflow import DrrRequest, export_drr, load_drr, process_drr
from tests.quick_drr_helpers import apply_self_background


class QuickDrrWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="quick-drr-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        environment = dict(MPLCONFIGDIR=str(self.root / "matplotlib"),
                           XDG_CACHE_HOME=str(self.root / "cache"),
                           XDG_CONFIG_HOME=str(self.root / "config"),
                           LOCALAPPDATA=str(self.root / "local"))
        self.environment = patch.dict(os.environ, environment)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        from core import processing_run
        from core.raw_spectrum_cache import RawSpectrumCache
        cache = patch.object(processing_run, "_RAW_SPECTRUM_CACHE", RawSpectrumCache(max_bytes=0))
        cache.start()
        self.addCleanup(cache.stop)

    def csv(self, name="sample_TG_rep01.csv", *, offset=0., wavelengths=None):
        wavelengths = np.linspace(630., 690., 41) if wavelengths is None else np.asarray(wavelengths)
        gate = np.linspace(-2., 2., 9)
        energy_term = np.linspace(-1., 1., len(wavelengths))
        intensity = 130 + offset + 15 * gate[:, None] + 4 * energy_term[None, :] ** 2 + 3 * gate[:, None] * energy_term[None, :]
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        header = "Vbg,Vtg,Vbias," + ",".join(format(value, ".17g") for value in wavelengths)
        rows = [header]
        rows.extend(",".join(format(value, ".17g") for value in [gate_value * .5, gate_value, .1 + gate_value * .02, *values])
                    for gate_value, values in zip(gate, intensity))
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return path

    def dat(self, name="imported.dat", *, points=41):
        energy, gate = np.linspace(1.7, 2.1, points), np.linspace(-2., 2., 9)
        values = 3 * gate[:, None] * energy[None, :] + energy[None, :] ** 2 + .2 * gate[:, None] ** 2
        path = self.root / name
        lines = ["Photon energy\t" + "\t".join(format(value, ".17g") for value in gate)]
        lines.extend("\t".join(format(value, ".17g") for value in [x, *values[:, index]]) for index, x in enumerate(energy))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        path.with_suffix(".metadata.json").write_text(json.dumps({"operation": "DR/R", "plot": {
            "title": "Imported synthetic map", "ylabel": "Bias", "cbar_label": "DR/R", "y_unit": "V"}}), encoding="utf-8")
        return path

    def request(self, files, **kwargs):
        return DrrRequest(tuple(str(path) for path in files), y_axis="tg", window=9, polyorder=2, **kwargs)

    def params(self, cube):
        from core.plotting import HeatmapParams
        finite = cube.Z[np.isfinite(cube.Z)]
        lower, upper = float(finite.min()), float(finite.max())
        if lower == upper:
            upper = lower + 1
        return HeatmapParams(cube.title, "Energy", cube.gate_label, cube.cbar_label, lower, upper,
                             (float(min(cube.energy)), float(max(cube.energy))),
                             (float(min(cube.gate)), float(max(cube.gate))), cmap="RdBu_r")

    def export(self, products, view="pair", **kwargs):
        return export_drr(products, folder=str(self.root), raw_params=self.params(products.raw),
                          second_params=self.params(products.second) if products.second is not None else None,
                          view=view, **kwargs)

    def wait(self, predicate, *, timeout=30):
        # Real PNG writes and font rendering can exceed five seconds on CI.
        # Wait for completion, with a wall-clock bound for a stuck operation.
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            QTest.qWait(5)
        self.fail("Native DRR operation did not finish")

    def bridge(self):
        from ui_qt.quick.application_bridge import QuickApplicationBridge
        settings = QSettings(str(self.root / "settings.ini"), QSettings.IniFormat)
        if not settings.contains("drr/auto_save"):
            settings.setValue("drr/auto_save", False)  # Unattended saving has its own tests.
        bridge = QuickApplicationBridge(settings=settings)
        def close():
            bridge.close()
            bridge._executor.shutdown(wait=True)
            self.app.processEvents()
        self.addCleanup(close)
        bridge.selectWorkflow("drr")
        return bridge

    def load_native(self, source, *, bridge=None):
        bridge = bridge or self.bridge()
        bridge.selectFiles([QUrl.fromLocalFile(str(source))])
        self.wait(lambda: not bridge.snapshot["busy"] and not bridge._pending)
        if bridge.snapshot["backgroundRequired"]:
            apply_self_background(bridge, self.wait)
        self.wait_plot(bridge)
        self.assertTrue(bridge.snapshot["canExport"], bridge.snapshot["status"])
        return bridge

    def wait_plot(self, bridge):
        self.wait(lambda: bridge._canvas is not None and bridge._maps
                  and bridge._canvas.frame_generation > 0 and not bridge._plot_timer.isActive()
                  and not bridge._canvas.backend._timer.isActive())

    def review_csv(self, suffix, minute, *, run="A", reference=False, complete=True, accumulations=20):
        path = self.root / (f"YZ396_202611_p1_3.6KREF_690nmc_0p14sx{accumulations}_" + suffix + ".csv")
        x = np.arange(161)
        grid = np.linspace(650, 730, len(x))
        rows = ["Vbg,Vtg," + ",".join(map(str, grid))]
        for i in range(9):
            signal = (np.full(len(x), 110. + .01 * minute) if reference else
                      115 + i + 7 * np.exp(-((x - 55) / 8) ** 2) + np.exp(-((x - 105) / 8) ** 2))
            rows.append(f"0,{0 if reference else i}," + ",".join(map(str, signal)))
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        common = dict(file_id=path.name, run_id=run, experiment_id="exp", planned_points=9,
                      context=dict(exposure_ms=140, accumulations=accumulations),
                      output={"file": path.name}, utc=f"2026-01-01T00:{minute:02d}:00Z")
        with (self.root / "sample.experiment.events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(common, event="file_started")) + "\n")
            if complete:
                stream.write(json.dumps(dict(common, event="file_completed", csv_rows=9, csv_closed=True)) + "\n")
        return path

    def review_wait(self, bridge):
        self.wait(lambda: not bridge._busy and not bridge._pending and bridge._review_job is None
                  and not bridge._review_switching())

    def live_bridge(self):
        bridge = self.bridge()
        bridge.setParameter("autoPreview", True)
        bridge.setSourcePath(str(self.root))
        self.review_wait(bridge)
        return bridge

    def test_an_average_of_different_conditions_is_announced_and_marked(self):
        name = "YZ900_p1_1.67KREF_660nmc_0p14sx20_{}uW_TG_rep01.csv"
        files = [self.csv(name.format(power)) for power in (5, 10)]
        bridge = self.bridge()
        bridge.selectFiles([QUrl.fromLocalFile(str(p)) for p in files])
        text = "Mixed conditions in this average: power 5 µW / 10 µW."
        self.assertIsNone(bridge._cube)  # Told before anything is drawn.
        self.assertEqual(bridge.snapshot["conditionWarning"], text)
        self.wait(lambda: not bridge.snapshot["busy"] and not bridge._pending)
        self.assertIn(text, bridge.snapshot["workspaceMessage"])
        apply_self_background(bridge, self.wait)
        self.wait_plot(bridge)
        self.assertTrue(bridge.snapshot["canExport"])
        self.assertEqual(bridge.snapshot["conditionWarning"], text)
        bridge.selectFiles([QUrl.fromLocalFile(str(files[0]))])
        self.assertEqual(bridge.snapshot["conditionWarning"], "")

        products = load_drr(self.request(files, experiment_folder=str(self.root)))
        self.assertEqual(products.condition_warning, text)
        saved = json.loads(self.export(products, view="raw")["raw_dat"].with_suffix(".metadata.json").read_text(encoding="utf-8"))
        self.assertTrue(saved["average_conditions"]["mixed"])
        self.assertTrue(saved["display_title"].endswith("mixed conditions"))
        same = [files[0], self.csv(files[0].name.replace("rep01", "rep02"))]
        saved = json.loads(self.export(load_drr(self.request(same, experiment_folder=str(self.root))), view="raw")
                           ["raw_dat"].with_suffix(".metadata.json").read_text(encoding="utf-8"))
        self.assertFalse(saved["average_conditions"]["mixed"])
        self.assertNotIn("mixed", saved["display_title"])

    def test_quick_review_log_append_wakes_live_without_periodic_poll(self):
        path = self.review_csv("TGonly", 15, complete=False)
        bridge = self.live_bridge()
        bridge._review_timer.setInterval(60000)
        frames = []
        def observe_canvas():
            canvas = bridge._canvas
            if canvas is not None:
                canvas.frameReady.connect(lambda image, _: frames.append((canvas.backend.previewActive, image.size())))
        bridge.plotBackendChanged.connect(observe_canvas)
        self.assertFalse(bridge._sources)
        log = self.root / "sample.experiment.events.jsonl"
        self.assertIn(log.as_posix(), bridge._review_watcher.files())
        event = json.loads(log.read_text(encoding="utf-8"))
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(event, event="file_completed", csv_rows=9, csv_closed=True)) + "\n")
        self.wait(lambda: bridge._review_current is not None)
        self.assertEqual(bridge._sources, (str(path),))
        self.wait_plot(bridge)
        self.assertGreaterEqual(len(frames), 2)
        self.assertTrue(frames[0][0])
        self.assertFalse(frames[-1][0])
        self.assertEqual(frames[0][1], frames[-1][1])
        bridge.close()
        self.assertFalse(bridge._review_watcher.files() or bridge._review_watcher.directories())

    def test_quick_review_live_replaces_only_preview_then_restores_saved_background(self):
        path = self.review_csv("TGonly", 15)
        old = self.review_csv("BNbackground_001", 1, reference=True, run="old")
        self.review_csv("BNbackground_002", 17, reference=True, complete=False)
        bridge = self.live_bridge()
        self.assertTrue(bridge.snapshot["canExport"], bridge.snapshot["status"])
        self.assertEqual(bridge._drr_backgrounds, (old.name,))
        self.assertEqual(bridge.snapshot["drrView"], "second")
        self.assertIn("in progress", bridge.snapshot["drrReview"]["message"])
        self.assertTrue(bridge.snapshot["drrReview"]["following"])
        self.assertFalse(list(self.root.rglob("*.dat")))
        self.assertTrue(bridge.snapshot["drrReview"]["warning"])
        current = self.review_csv("BNbackground_002", 17, reference=True)
        bridge._review_poll()
        self.review_wait(bridge)
        self.assertEqual(bridge._drr_backgrounds, (current.name,), bridge.snapshot["status"])
        self.assertFalse(bridge._review_pending)
        self.assertFalse(list(self.root.rglob("*.png")))
        self.wait_plot(bridge)
        bridge.invoke("export")
        self.review_wait(bridge)
        self.assertTrue(bridge._review_saved, bridge.snapshot["status"])
        self.assertTrue(list(self.root.rglob("*.dat")))
        self.assertTrue(list(self.root.rglob("*.png")))
        self.review_csv("BNbackground_003", 16, reference=True)
        bridge._review_poll()
        self.review_wait(bridge)
        self.assertEqual(bridge._drr_backgrounds, (current.name,))
        bridge.selectFiles([QUrl.fromLocalFile(str(path))])
        self.review_wait(bridge)
        self.assertTrue(bridge._review_saved, bridge.snapshot["status"])
        self.assertEqual(bridge._drr_backgrounds, (current.name,))

    def test_quick_review_mixed_types_and_explicit_choice_stop_automatic_switch(self):
        self.review_csv("TGonly", 14)
        bn = self.review_csv("BNbackground", 10, reference=True)
        n = self.review_csv("n_background", 11, reference=True)
        bridge = self.live_bridge()
        # Mixed types are compared by D2E instead of stopping for a choice.
        self.assertFalse(bridge.snapshot["backgroundRequired"])
        self.assertEqual(len(bridge.snapshot["drrReview"]["choices"]), 2)
        bridge.setParameter("reviewReference", bn.name)
        self.review_wait(bridge)
        self.assertEqual(bridge._drr_backgrounds, (bn.name,), bridge.snapshot["status"])
        self.assertTrue(bridge._review_locked)
        self.assertTrue(bridge._review_follow)
        before = dict(bridge._drr_display._numbers)
        bridge.setParameter("reviewReference", n.name)
        self.review_wait(bridge)
        self.assertEqual(bridge._drr_backgrounds, (n.name,))
        self.assertEqual(before, bridge._drr_display._numbers)
        self.review_csv("n_background_2", 13, reference=True)
        self.review_csv("different", 28)
        bridge._review_poll()
        self.review_wait(bridge)
        self.assertEqual(bridge._drr_backgrounds, (n.name,))
        self.assertTrue(bridge._review_locked)

    def test_quick_review_self_fallback_live_navigation_and_folder_change(self):
        first = self.review_csv("TGonly", 10)
        bridge = self.live_bridge()
        self.assertTrue(bridge.snapshot["canExport"], bridge.snapshot["status"])
        self.assertEqual(bridge._drr_products.request.background_mode, "self-last")
        self.assertIn("temporary", bridge.snapshot["drrReview"]["message"])
        self.assertTrue(bridge.snapshot["drrReview"]["warning"])
        ref = self.review_csv("Pbackground", 13, reference=True)
        bridge._review_poll()
        self.review_wait(bridge)
        self.assertEqual(bridge._drr_backgrounds, (ref.name,))
        next_group = self.review_csv("BGonly", 24)
        bridge._review_poll()
        self.review_wait(bridge)
        self.assertEqual(bridge._sources, (str(next_group),), bridge.snapshot["status"])
        bridge.invoke("drr-previous")
        self.review_wait(bridge)
        self.assertEqual(bridge._sources, (str(first),))
        self.assertFalse(bridge._review_follow)
        bridge.invoke("drr-next")
        self.review_wait(bridge)
        self.assertEqual(bridge._sources, (str(next_group),))
        folder = self.root / "new"
        folder.mkdir()
        bridge.setSourcePath(str(folder))
        self.review_wait(bridge)
        self.assertFalse(bridge._sources)
        self.assertFalse(bridge.snapshot["canExport"])
        self.assertTrue(bridge._review_follow)

    def test_quick_review_next_uses_bn_then_prefers_matching_accumulations_unless_pinned(self):
        first = self.review_csv("TGonly", 10, accumulations=10)
        bn10 = self.review_csv("BNbackground", 11, reference=True, accumulations=10)
        second = self.review_csv("BGonly", 12, accumulations=5)
        bridge = self.live_bridge()
        bridge.invoke("drr-previous")
        self.review_wait(bridge)
        self.assertEqual(bridge._sources, (str(first),))
        self.assertEqual(bridge._drr_backgrounds, (bn10.name,))
        bridge.invoke("drr-next")
        self.review_wait(bridge)
        self.assertEqual(bridge._sources, (str(second),))
        self.assertEqual(bridge._drr_backgrounds, (bn10.name,))
        self.assertIn("BN ×10, sample ×5", bridge.snapshot["drrReview"]["message"])
        self.assertIsNotNone(bridge._drr_products.second)
        self.assertTrue(bridge.snapshot["drrReview"]["warning"])
        bn5 = self.review_csv("BNbackground", 15, reference=True, accumulations=5)
        bridge._review_poll()
        self.review_wait(bridge)
        self.assertEqual(bridge._drr_backgrounds, (bn5.name,))
        bridge.setParameter("reviewReference", bn10.name)
        self.review_wait(bridge)
        self.review_csv("BNbackground_2", 13, reference=True, accumulations=5)
        bridge._review_poll()
        self.review_wait(bridge)
        self.assertTrue(bridge._review_locked)
        self.assertEqual(bridge._drr_backgrounds, (bn10.name,))
        self.assertFalse(list(self.root.rglob("*.dat")))

    def test_quick_review_navigation_retains_plot_until_ready_and_reuses_checked_result(self):
        from ui_qt.quick import drr_review
        first = self.review_csv("TGonly", 10)
        latest = self.review_csv("BGonly", 18)
        bn = self.review_csv("BNbackground", 11, reference=True)
        bridge = self.live_bridge()
        self.wait_plot(bridge)
        original = bridge._drr_products
        canvas = bridge._canvas
        generation = canvas.frame_generation
        entered, resume = Event(), Event()
        prepare = drr_review._preview_product
        def delayed(*args):
            entered.set()
            if not resume.wait(15):
                raise TimeoutError("Navigation test did not release the worker")
            return prepare(*args)
        with patch.object(bridge, "_clear_plot", wraps=bridge._clear_plot) as clear:
            with patch.object(drr_review, "_preview_product", delayed):
                bridge.invoke("drr-previous")
                try:
                    self.wait(entered.is_set)
                    self.assertTrue(bridge.snapshot["drrSwitching"])
                    self.assertTrue(bridge.snapshot["inspectionVisible"])
                    self.assertFalse(bridge.snapshot["workspaceMessage"])
                    self.assertFalse(bridge.snapshot["canExport"])
                    self.assertEqual(bridge._sources, (str(latest),))
                    self.assertIs(bridge._drr_products, original)
                    self.assertEqual(canvas.frame_generation, generation)
                    gate = bridge._values["gate"]
                    bridge.invoke("export")
                    bridge.invoke("next-gate")
                    bridge.invoke("drr-next")
                    self.assertEqual(bridge._values["gate"], gate)
                    self.assertEqual(len(bridge._pending), 1)
                finally:
                    resume.set()
                self.review_wait(bridge)
            self.wait_plot(bridge)
            self.assertFalse(bridge.snapshot["drrSwitching"])
            self.assertEqual(bridge._sources, (str(first),))
            self.assertEqual(bridge._drr_backgrounds, (bn.name,))
            with patch("ui_qt.quick.drr_workflow.load_drr", side_effect=AssertionError("Unexpected reload")), \
                    patch("core.display_recommendations.recommend_x_range", side_effect=AssertionError("Recomputed trim")):
                bridge.invoke("drr-next")
                self.review_wait(bridge)
                self.wait_plot(bridge)
            self.assertIs(bridge._canvas, canvas)
            self.assertIs(bridge._drr_products.second, original.second)
            self.assertEqual(bridge._sources, (str(latest),))
            self.assertTrue(bridge.snapshot["canExport"])
            clear.assert_not_called()
        self.assertFalse(list(self.root.rglob("*.dat")))

    def test_quick_review_navigation_failure_retains_current_group_and_folder_change_cancels(self):
        self.review_csv("TGonly", 10)
        latest = self.review_csv("BGonly", 18)
        bridge = self.live_bridge()
        self.wait_plot(bridge)
        original = bridge._drr_products
        with patch("ui_qt.quick.drr_review._preview_product", side_effect=ValueError("Input changed")):
            bridge.invoke("drr-previous")
            self.review_wait(bridge)
        self.assertIn("Input changed", bridge.snapshot["status"])
        self.assertFalse(bridge.snapshot["drrSwitching"])
        self.assertTrue(bridge.snapshot["canExport"])
        self.assertIs(bridge._drr_products, original)
        self.assertEqual(bridge._sources, (str(latest),))
        other = self.root / "other"
        other.mkdir()
        bridge.invoke("drr-previous")
        bridge.setSourcePath(str(other))
        self.review_wait(bridge)
        self.assertFalse(bridge.snapshot["drrSwitching"])
        self.assertIsNone(bridge._drr_products)
        self.assertFalse(bridge.snapshot["canExport"])

    def test_quick_review_manual_mode_and_single_click_self_save(self):
        self.review_csv("TGonly", 12)
        bridge = self.bridge()
        bridge.setSourcePath(str(self.root))
        self.assertFalse(bridge._review_auto)
        bridge.invoke("drr-latest")
        self.review_wait(bridge)
        self.assertTrue(bridge.snapshot["backgroundRequired"])
        self.assertFalse(bridge._background_open)
        self.assertTrue(bridge._review_items)
        bridge.invoke("drr-use-best")
        self.review_wait(bridge)
        self.wait_plot(bridge)
        self.assertTrue(bridge.snapshot["drrReview"]["warning"])
        bridge.invoke("export")
        self.assertTrue(bridge._busy)
        self.review_wait(bridge)
        self.assertTrue(bridge._review_saved, bridge.snapshot["status"])
        self.assertTrue(list(self.root.rglob("*.png")))
        self.assertTrue(list(self.root.rglob("*.dat")))

    def test_quick_review_single_click_saves_older_bn_but_rejects_changed_input(self):
        self.review_csv("TGonly", 25, accumulations=5)
        bn = self.review_csv("BNbackground", 3, run="older", reference=True, accumulations=10)
        self.review_csv("BNbackground_2", 27, reference=True, complete=False, accumulations=5)
        bridge = self.live_bridge()
        self.wait_plot(bridge)
        self.assertTrue(bridge.snapshot["drrReview"]["warning"])
        self.assertTrue(bridge._review_pending)
        self.assertEqual(bridge._drr_backgrounds, (bn.name,))
        bridge.invoke("export")
        self.review_wait(bridge)
        # Receipt verification and live navigation can replace the transient
        # status before this assertion. The log retains the export event.
        self.assertIn("Export completed", bridge.snapshot["logText"])
        self.assertTrue(bridge._review_saved)
        self.assertTrue(list(self.root.rglob("*_d2E.png")))
        self.assertTrue(list(self.root.rglob("*_d2E.dat")))
        bn.write_bytes(bn.read_bytes() + b"\n")
        before = bridge.snapshot["logText"]
        bridge.invoke("export")
        self.review_wait(bridge)
        self.assertIn("changed", bridge.snapshot["logText"][len(before):])

    def tweak_saved_display(self, bridge):
        state = bridge.drrDisplayBridge
        for key, text in (("axis.xmin", "1.82"), ("axis.xmax", "1.94"),
                          ("raw.vmin", "-0.4"), ("raw.vmax", "0.3")):
            self.assertTrue(state.setNumber(key, text), state.error)
        for key in ("fix.axis.xmin", "fix.axis.xmax", "fix.raw.vmin", "fix.raw.vmax", "memory.global"):
            self.assertTrue(state.setFlag(key, True), state.error)
        plasma = next(index for index, (key, _label) in enumerate(state._cmaps) if key == "plasma")
        self.assertTrue(state.setChoice("raw.cmap", plasma))
        self.wait_plot(bridge)
        return state

    def test_self_first_and_last_match_existing_core_bit_for_bit(self):
        from core.data_io import load_drr_self_cube
        files = self.csv(), self.csv("sample_TG_rep02.csv", offset=7)
        before = [path.read_bytes() for path in files]
        for mode, first in (("self-first", True), ("self-last", False)):
            with self.subTest(mode=mode):
                products = load_drr(self.request(files, background_mode=mode))
                expected = load_drr_self_cube(str(self.root), tuple(map(str, files)), use_first_frame=first, y_axis="tg")
                np.testing.assert_array_equal(products.raw.energy, expected.energy)
                np.testing.assert_array_equal(products.raw.gate, expected.gate)
                np.testing.assert_array_equal(products.raw.Z, expected.Z)
                np.testing.assert_array_equal(products.raw.Z[0 if first else -1], np.zeros(41))
                self.assertEqual(products.raw.gate_coordinates.keys(), expected.gate_coordinates.keys())
                for key in expected.gate_coordinates:
                    np.testing.assert_array_equal(products.raw.gate_coordinates[key], expected.gate_coordinates[key])
        self.assertEqual([path.read_bytes() for path in files], before)

    def test_external_baseline_frames_match_existing_core_bit_for_bit(self):
        from core.data_io import load_drr_external_cube
        files = self.csv(), self.csv("sample_TG_rep02.csv", offset=7)
        backgrounds = self.csv("background01.csv", offset=40), self.csv("background02.csv", offset=55)
        for frame in ("first", "last", "all"):
            with self.subTest(frame=frame):
                request = self.request(files, backgrounds=tuple(map(str, backgrounds)), background_mode="external", background_frame=frame)
                result = load_drr(request)
                expected = load_drr_external_cube(str(self.root), tuple(map(str, files)), tuple(map(str, backgrounds)), baseline_which=frame, y_axis="tg")
                np.testing.assert_array_equal(result.raw.Z, expected.Z)
                np.testing.assert_array_equal(result.raw.energy, expected.energy)
                np.testing.assert_array_equal(result.raw.gate, expected.gate)

    def test_external_grid_identity_and_managed_bn_guards_cannot_be_bypassed(self):
        source = self.csv()
        for axis in (np.linspace(630., 690., 40), np.linspace(630., 690., 41)[::-1], np.linspace(630., 690., 41) + .25):
            with self.subTest(points=len(axis), first=float(axis[0])):
                background = self.csv("wrong_grid.csv", offset=40, wavelengths=axis)
                with self.assertRaisesRegex(ValueError, "exact spectral grid"):
                    load_drr(self.request([source], backgrounds=(str(background),), background_mode="external"))
        background = self.csv("background.csv", offset=40)
        with patch("core.drr_bn_store.validate_bn_background_usage", side_effect=ValueError("BN exact group protection")) as guard:
            with self.assertRaisesRegex(ValueError, "BN exact group protection"):
                load_drr(self.request([source], backgrounds=(str(background),), background_mode="external"))
        guard.assert_called_once_with(str(self.root), (str(source),), (str(background),), y_axis="tg")
        managed = self.csv(".drr_bn_calibration/unverified.csv", offset=40)
        with self.assertRaisesRegex(ValueError, "verified|version|calibration"):
            load_drr(self.request([source], backgrounds=(str(managed),), background_mode="external"))

    def test_raw_first_energy_second_and_mixed_derivatives_are_exact_core_outputs(self):
        from core.processing import apply_sg_derivative_energy
        source = self.csv()
        for derivative in (2, ("mixed", 7)):
            with self.subTest(derivative=derivative):
                request = self.request([source], raw_derivative=1, second_derivative=derivative)
                products = load_drr(request)
                expected_raw, raw_window = apply_sg_derivative_energy(products.source, derivative=1, window_length=9, polyorder=2)
                expected_second, second_window = apply_sg_derivative_energy(products.source, derivative=derivative, window_length=9, polyorder=2)
                np.testing.assert_array_equal(products.raw.Z, expected_raw.Z)
                np.testing.assert_array_equal(products.second.Z, expected_second.Z)
                self.assertEqual((products.raw_window, products.second_window), (raw_window, second_window))
                self.assertEqual(products.second.cbar_label, expected_second.cbar_label)

    def test_dat_and_xlsx_are_imported_without_ratio_processing(self):
        from core.data_io import load_drr_map_cube
        from core.loader import load_dat
        from openpyxl import Workbook
        dat = self.dat()
        background = self.csv("unrelated_background.csv", offset=99)
        result = load_drr(self.request([dat], backgrounds=(str(background),), background_mode="external"))
        expected = load_dat(dat)
        np.testing.assert_array_equal(result.raw.Z, expected.Z)
        self.assertEqual(result.raw.gate_label, "Bias")
        self.assertEqual(result.raw.gate_unit, "V")
        self.assertEqual(result.request.background_mode, "imported")
        self.assertEqual(result.request.backgrounds, ())
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "dR_R"
        sheet.append(["0", *expected.gate])
        for index, energy in enumerate(expected.energy):
            sheet.append([energy, *expected.Z[:, index]])
        xlsx = self.root / "precomputed.xlsx"
        workbook.save(xlsx)
        result = load_drr(self.request([xlsx], background_mode="self-first"))
        expected = load_drr_map_cube(str(self.root), xlsx.name, y_axis="tg")
        np.testing.assert_array_equal(result.raw.Z, expected.Z)
        self.assertEqual(result.request.background_mode, "imported")
        with self.assertRaisesRegex(ValueError, "one precomputed"):
            load_drr(self.request([dat, self.csv()]))

    def test_export_dat_values_legacy_recipe_and_mixed_metadata(self):
        source, background = self.csv(), self.csv("background.csv", offset=40)
        request = self.request([source], backgrounds=(str(background),), background_mode="external", background_frame="all", raw_derivative=1, second_derivative=("mixed", 7))
        products = load_drr(request)
        with patch("core.export._save_heatmap_png", side_effect=lambda path, *_args, **_kwargs: Path(path).write_bytes(b"test png")):
            outputs = self.export(products)
        self.assertEqual(set(outputs), {"raw_png", "raw_dat", "second_png", "second_dat"})
        for name, cube, derivative in (("raw", products.raw, 1), ("second", products.second, 2)):
            dat = outputs[name + "_dat"]
            np.testing.assert_allclose(np.loadtxt(dat, skiprows=1)[:, 1:].T, cube.Z, rtol=1e-10, atol=1e-10)
            metadata = json.loads(dat.with_suffix(".metadata.json").read_text(encoding="utf-8"))
            processing = metadata["processing"]
            self.assertEqual(processing["baseline_selection"], "External")
            self.assertEqual(processing["baseline_which"], "all")
            self.assertEqual(processing["derivative_order"], derivative)
            self.assertEqual(processing["savgol_window"], 9)
            self.assertEqual(processing["savgol_polyorder"], 2)
            self.assertEqual({row["role"] for row in metadata["sources"]}, {"measurement", "background"})
            by_role = {row["role"]: row for row in metadata["sources"]}
            self.assertEqual(by_role["measurement"]["sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
            if name == "second":
                self.assertEqual(processing["derivative_axes"], "XY")
                self.assertEqual(processing["savgol_window_y"], 7)
                self.assertEqual(processing["y_derivative_coordinate"], cube.gate_label)

    def test_second_only_export_includes_raw_with_derivative_ranges_and_own_colors(self):
        products = load_drr(self.request([self.csv()]))
        raw_params = replace(self.params(products.raw), cmap="plasma", vmin=-.4, vmax=.3)
        second_params = replace(self.params(products.second), xlim=(1.835, 1.925),
                                ylim=(-1., 1.2), cmap="viridis", vmin=-10., vmax=10.)
        original_raw_ranges = raw_params.xlim, raw_params.ylim
        with patch("core.export._save_heatmap_png", side_effect=lambda path, *_args, **_kwargs: Path(path).write_bytes(b"test png")):
            outputs = export_drr(products, folder=str(self.root), raw_params=raw_params,
                                 second_params=second_params, view="second")
        self.assertEqual(set(outputs), {"raw_png", "raw_dat", "second_png", "second_dat"})
        for name, params in (("raw", raw_params), ("second", second_params)):
            metadata = json.loads(outputs[name + "_dat"].with_suffix(".metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["plot"]["xlim"], list(second_params.xlim))
            self.assertEqual(metadata["plot"]["ylim"], list(second_params.ylim))
            self.assertEqual(metadata["plot"]["cmap"], params.cmap)
            self.assertEqual(metadata["plot"]["vmin"], params.vmin)
            self.assertEqual(metadata["plot"]["vmax"], params.vmax)
        self.assertEqual((raw_params.xlim, raw_params.ylim), original_raw_ranges)

    def test_transient_unknown_gate_profile_is_rechecked_for_next_fixed_group(self):
        from core import drr_sources
        from ui_qt.quick import drr_background_workflow as background
        source, next_source = self.csv(), self.csv("next_measurement.csv", offset=7.)
        references = self.csv("unknown_reference_a.csv", offset=40.), self.csv("unknown_reference_b.csv", offset=50.)
        for gate, reference in enumerate(references):
            lines = reference.read_text(encoding="utf-8").splitlines()
            rows = [line.split(",") for line in lines[1:]]
            reference.write_text(lines[0] + "\n" + "\n".join(
                ",".join([str(gate), str(gate), "0", *row[3:]]) for row in rows) + "\n", encoding="utf-8")
        context = background.BackgroundContext(str(self.root), (str(source),), "tg", 9, 2)
        next_context = replace(context, measurements=(str(next_source),))
        draft = background.BackgroundDraft(kind="custom", files=tuple(map(str, references)), which="all", fixed=True)
        actual_profile = drr_sources.inspect_csv_gate_profile
        def transient_unknown(path, **kwargs):
            if Path(path) == references[0]:
                # The gate reader returns this profile after a transient
                # OSError; surrounding content hashes can still succeed.
                return drr_sources.DrrGateProfile(None, None)
            return actual_profile(path, **kwargs)
        with patch.object(drr_sources, "assess_background_gate_files",
                          wraps=drr_sources.assess_background_gate_files) as assess:
            with patch.object(drr_sources, "inspect_csv_gate_profile", side_effect=transient_unknown):
                prepared = background.prepare_application(context, draft)
            self.assertTrue(prepared.recipe.fixed)
            with self.assertRaisesRegex(ValueError, "Different constant background gates"):
                background.prepare_fixed_application(prepared.recipe, next_context)
            self.assertEqual(assess.call_count, 2)

    def test_fixed_background_gate_checks_follow_content_across_measurement_groups(self):
        from core import drr_sources
        from ui_qt.quick import drr_background_workflow as background
        source, next_source = self.csv(), self.csv("next_measurement.csv", offset=7.)
        references = self.csv("reference_a.csv", offset=40.), self.csv("reference_b.csv", offset=50.)
        for reference in references:
            lines = reference.read_text(encoding="utf-8").splitlines()
            rows = [line.split(",") for line in lines[1:]]
            reference.write_text(lines[0] + "\n" + "\n".join(
                ",".join(["0", "0", "0", *row[3:]]) for row in rows) + "\n", encoding="utf-8")
        context = background.BackgroundContext(str(self.root), (str(source),), "tg", 9, 2)
        next_context = replace(context, measurements=(str(next_source),))
        draft = background.BackgroundDraft(kind="custom", files=tuple(map(str, references)), which="all", fixed=True)
        with patch.object(drr_sources, "assess_background_gate_files",
                          wraps=drr_sources.assess_background_gate_files) as assess:
            prepared = background.prepare_application(context, draft)
            following = background.prepare_fixed_application(prepared.recipe, next_context)
            self.assertTrue(following.recipe.fixed)
            self.assertEqual(assess.call_count, 1)
            # A changed constant gate must be rejected even if size/mtime are
            # unchanged; the reusable summary is keyed by actual file bytes.
            changed = references[1]
            stamp = changed.stat()
            changed.write_bytes(changed.read_bytes().replace(b"\n0,0,0,", b"\n1,1,0,"))
            self.assertEqual(changed.stat().st_size, stamp.st_size)
            os.utime(changed, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            with self.assertRaisesRegex(ValueError, "Different constant background gates"):
                background.prepare_fixed_application(prepared.recipe, next_context)
            self.assertEqual(assess.call_count, 2)
            changed.unlink()
            with self.assertRaises(OSError):
                background.prepare_fixed_application(prepared.recipe, next_context)

    def test_recipe_load_shares_content_checks_and_still_rejects_changed_exports(self):
        from ui_qt.quick import drr_background_workflow as background
        source, reference = self.csv(), self.csv("background.csv", offset=40.)
        context = background.BackgroundContext(str(self.root), (str(source),), "tg", 9, 2)
        prepared = background.prepare_application(context,
            background.BackgroundDraft(kind="custom", files=(str(reference),), which="all"))
        request = self.request([source], background_mode="external", backgrounds=prepared.recipe.files,
            experiment_folder=str(self.root), background_recipe=prepared.recipe)
        with patch.object(background, "background_input_signatures",
                          wraps=background.background_input_signatures) as fingerprints:
            products = load_drr(request, prepared_background=prepared)
        self.assertEqual(fingerprints.call_count, 2)
        self.assertEqual(products.input_signatures, background.background_input_signatures(context, prepared.recipe))
        stamp = reference.stat()
        contents = reference.read_bytes()
        reference.write_bytes(contents.replace(b"170", b"171", 1))
        self.assertNotEqual(reference.read_bytes(), contents)
        self.assertEqual(reference.stat().st_size, stamp.st_size)
        os.utime(reference, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, "changed since loading"):
            self.export(products)

    def test_recipe_load_checks_changes_during_validation_and_data_read(self):
        from core import data_io
        from ui_qt.quick import drr_background_workflow as background
        source, reference = self.csv(), self.csv("background.csv", offset=40.)
        context = background.BackgroundContext(str(self.root), (str(source),), "tg", 9, 2)
        prepared = background.prepare_application(context,
            background.BackgroundDraft(kind="custom", files=(str(reference),), which="all"))
        request = self.request([source], background_mode="external", backgrounds=prepared.recipe.files,
            experiment_folder=str(self.root), background_recipe=prepared.recipe)
        original = reference.read_bytes()
        stamp = reference.stat()
        def change_bytes(*_args, **_kwargs):
            reference.write_bytes(original.replace(b"170", b"171", 1))
            os.utime(reference, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertNotEqual(reference.read_bytes(), original)
            self.assertEqual(reference.stat().st_size, stamp.st_size)
        actual_load = data_io.load_drr_resolved_cube
        def changed_during_read(*args, **kwargs):
            result = actual_load(*args, **kwargs)
            change_bytes()
            return result
        for target, effect in (("ui_qt.quick.drr_workflow._validate_managed_settings", change_bytes),
                               ("core.data_io.load_drr_resolved_cube", changed_during_read)):
            with self.subTest(stage=target):
                reference.write_bytes(original)
                os.utime(reference, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                with patch(target, side_effect=effect), self.assertRaisesRegex(ValueError, "changed during loading"):
                    load_drr(request, prepared_background=prepared)

    def test_advanced_heterogeneous_recipe_preserves_exact_products_and_portable_export(self):
        from core.drr_sources import DrrMeasurementAssignment
        from core.drr_background_regions import DrrBackgroundRegion
        from core.data_io import load_drr_resolved_cube
        from ui_qt.quick.drr_background_workflow import BackgroundContext, BackgroundDraft, prepare_application
        files = self.csv(), self.csv("sample_TG_rep02.csv", offset=7.)
        backgrounds = self.csv("background01.csv", offset=40.), self.csv("background02.csv", offset=55.)
        regional = self.csv("regional.csv", offset=60.)
        context = BackgroundContext(str(self.root), tuple(map(str, files)), "tg", 9, 2)
        assignments = tuple(DrrMeasurementAssignment(source.name, "External", (background.name,), which)
            for source, background, which in zip(files, backgrounds, ("first", "all")))
        assignments = (replace(assignments[0], regions=(DrrBackgroundRegion(1.83, 1.9, (regional.name,), "all"),)), assignments[1])
        prepared = prepare_application(context, BackgroundDraft(kind="pn", saved_assignments=assignments))
        request = self.request(files, background_mode="external", backgrounds=prepared.recipe.files,
            experiment_folder=str(self.root), background_recipe=prepared.recipe)
        products = load_drr(request, prepared_background=prepared)
        expected = load_drr_resolved_cube(str(self.root), context.measurements, assignments, y_axis="tg")
        np.testing.assert_array_equal(products.source.Z, expected.Z)
        self.assertEqual(products.raw_snapshot.assignments, assignments)
        reprocessed = process_drr(products.source, replace(request, raw_derivative=1),
            input_signatures=products.input_signatures, background_references=products.background_references,
            raw_snapshot=products.raw_snapshot)
        self.assertIs(reprocessed.raw_snapshot, products.raw_snapshot)
        with patch("core.export._save_heatmap_png", side_effect=lambda path, *_args, **_kwargs: Path(path).write_bytes(b"test png")):
            outputs = self.export(reprocessed)
        for key in ("raw_dat", "second_dat"):
            metadata = json.loads(outputs[key].with_suffix(".metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["processing"]["numerical_path"], "heterogeneous")
            self.assertEqual(metadata["processing"]["selection_method"], "explicit_per_measurement")
            self.assertEqual(metadata["processing"]["drr_background_assignments"], [item.to_dict() for item in assignments])
            self.assertTrue(all(not Path(row["name"]).is_absolute() for row in metadata["sources"]))
            self.assertEqual({row["name"] for row in metadata["sources"] if row["role"] == "background"},
                {path.name for path in (*backgrounds, regional)})
        backgrounds[1].write_text(backgrounds[1].read_text(encoding="utf-8") + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "changed since loading"):
            self.export(products)

    def test_fitted_export_saves_actual_denominator_and_reprocess_retains_reference(self):
        from core.drr_fitted_background import load_fitted_group
        from ui_qt.quick.drr_background_workflow import BackgroundContext, BackgroundDraft, prepare_application
        files = self.csv(), self.csv("sample_TG_rep02.csv", offset=7.)
        context = BackgroundContext(str(self.root), tuple(map(str, files)), "tg", 9, 2)
        settings = dict(automatic_protection=True, shared_texture=False, method="polynomial", polynomial_degree=2)
        prepared = prepare_application(context, BackgroundDraft(kind="fitted", fitted_result=settings))
        request = self.request(files, background_mode="fitted", experiment_folder=str(self.root), background_recipe=prepared.recipe)
        products = load_drr(request, prepared_background=prepared)
        expected, refs = load_fitted_group(str(self.root), context.measurements, settings, y_axis="tg")
        np.testing.assert_array_equal(products.source.Z, expected.Z)
        np.testing.assert_array_equal(products.background_references[0].background(), refs[0].background())
        reprocessed = process_drr(products.source, replace(request, raw_derivative=1),
            input_signatures=products.input_signatures, background_references=products.background_references,
            raw_snapshot=products.raw_snapshot)
        self.assertIs(reprocessed.background_references[0], products.background_references[0])
        with patch("core.export._save_heatmap_png", side_effect=lambda path, *_args, **_kwargs: Path(path).write_bytes(b"test png")):
            outputs = self.export(reprocessed)
        denominator = outputs["background_0"]
        self.assertTrue(denominator.is_relative_to(self.root))
        np.testing.assert_allclose(np.loadtxt(denominator, skiprows=1)[:, 1:].T, refs[0].background(), rtol=1e-10)
        metadata = json.loads(outputs["raw_dat"].with_suffix(".metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["processing"]["numerical_path"], "fitted_raw_average")
        self.assertEqual(metadata["processing"]["selection_method"], "fitted_sample")
        self.assertEqual(metadata["processing"]["fitted_background_files"], [str(denominator.relative_to(self.root))])
        self.assertEqual(json.loads(denominator.with_suffix(".metadata.json").read_text(encoding="utf-8"))["operation"], "Fitted background")

    def test_self_first_and_imported_exports_keep_distinct_recipe_provenance(self):
        for file, mode, expected in ((self.csv(), "self-first", "Self (first frame)"), (self.dat(), "external", "Imported map")):
            with self.subTest(mode=mode):
                products = load_drr(self.request([file], background_mode=mode))
                with patch("core.export._save_heatmap_png", side_effect=lambda path, *_args, **_kwargs: Path(path).write_bytes(b"test png")):
                    outputs = self.export(products, "raw")
                metadata = json.loads(outputs["raw_dat"].with_suffix(".metadata.json").read_text(encoding="utf-8"))
                self.assertEqual(metadata["processing"]["baseline_selection"], expected)
                self.assertEqual(metadata["processing"]["background_mode"], products.request.background_mode)

    def test_changed_or_missing_measurement_and_background_block_export_before_writing(self):
        for role, missing in (("measurement", False), ("background", False), ("measurement", True)):
            with self.subTest(role=role, missing=missing):
                source = self.csv()
                background = self.csv("background.csv", offset=40)
                products = load_drr(self.request([source], backgrounds=(str(background),), background_mode="external"))
                path = source if role == "measurement" else background
                if missing:
                    path.unlink()
                else:
                    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
                with patch("core.export.export_drr_png_and_dat") as writer:
                    with self.assertRaisesRegex(ValueError, "changed|disappeared|Reload"):
                        self.export(products)
                writer.assert_not_called()

    def test_missing_derivative_pair_and_invalid_view_do_not_partially_export(self):
        source = self.dat(points=3)
        products = load_drr(self.request([source]))
        self.assertIsNone(products.second)
        self.assertIn("at least 5", products.second_error)
        for view in ("pair", "second", "not-a-view"):
            with self.subTest(view=view), patch("core.export.export_drr_png_and_dat") as writer:
                with self.assertRaises(ValueError):
                    self.export(products, view)
                writer.assert_not_called()
        self.assertFalse((self.root / "Processed Data").exists())

    def test_clamped_mixed_y_export_metadata_records_actual_and_requested_windows(self):
        products = load_drr(self.request([self.csv()], second_derivative=("mixed", 21)))
        with patch("core.export._save_heatmap_png", side_effect=lambda path, *_args, **_kwargs: Path(path).write_bytes(b"test png")):
            outputs = self.export(products, "second")
        dat = outputs["second_dat"]
        metadata = json.loads(dat.with_suffix(".metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["processing"]["savgol_window_y"], 9)
        self.assertEqual(metadata["processing"]["savgol_window_y_requested"], 21)
        self.assertTrue(dat.stem.endswith("_dXdY"))
        self.assertNotIn("_Y9_", dat.name)

    def test_dat_metadata_changes_removal_or_appearance_invalidate_loaded_products(self):
        for change in ("changed", "deleted", "appeared"):
            with self.subTest(change=change):
                source = self.dat()
                sidecar = source.with_suffix(".metadata.json")
                if change == "appeared":
                    sidecar.unlink()
                products = load_drr(self.request([source]))
                if change == "deleted":
                    sidecar.unlink()
                else:
                    sidecar.write_text(json.dumps({"plot": {"ylabel": "Different Y coordinate"}}), encoding="utf-8")
                with patch("core.export.export_drr_png_and_dat") as writer:
                    with self.assertRaisesRegex(ValueError, "changed|disappeared|Reload"):
                        self.export(products, "raw")
                writer.assert_not_called()

    def test_missing_raw_plot_parameters_fail_before_any_pair_output(self):
        products = load_drr(self.request([self.csv()]))
        for view in ("pair", "second"):
            with self.subTest(view=view), patch("core.export.export_drr_png_and_dat") as writer:
                with self.assertRaisesRegex(ValueError, "raw|parameters"):
                    export_drr(products, folder=str(self.root), raw_params=None,
                               second_params=self.params(products.second), view=view)
                writer.assert_not_called()

    def test_native_bridge_failed_new_source_clears_exportable_old_data(self):
        source = self.csv()
        bridge = self.load_native(source)
        self.assertTrue(bridge.snapshot["canExport"])
        invalid = self.root / "invalid.csv"
        invalid.write_text("malformed\n", encoding="utf-8")
        bridge.selectFiles([QUrl.fromLocalFile(str(invalid))])
        self.assertFalse(bridge.snapshot["canExport"])
        self.wait(lambda: not bridge.snapshot["busy"] and not bridge._pending)
        self.assertTrue(bridge.snapshot["backgroundRequired"])
        background = bridge.drrBackgroundBridge
        background.invoke("apply")
        self.wait(lambda: not background.snapshot["busy"] and not bridge._pending)
        self.assertTrue(background.snapshot["error"])
        self.assertFalse(bridge.snapshot["canExport"])
        self.assertIsNone(bridge._drr_products)
        with patch("ui_qt.quick.drr_workflow.export_drr") as writer:
            bridge.invoke("export")
        writer.assert_not_called()

    def test_native_bridge_busy_export_does_not_cancel_loading_or_publish_stale_result(self):
        bridge = self.bridge()
        source = self.csv()
        entered, release = Event(), Event()
        original = load_drr
        def delayed(request, **kwargs):
            entered.set()
            release.wait(5)
            return original(request, **kwargs)
        bridge.selectFiles([QUrl.fromLocalFile(str(source))])
        self.wait(lambda: not bridge.snapshot["busy"] and not bridge._pending)
        self.assertTrue(bridge.snapshot["backgroundRequired"])
        with patch("ui_qt.quick.drr_workflow.load_drr", side_effect=delayed):
            bridge.drrBackgroundBridge.invoke("apply")
            self.wait(entered.is_set)
            sequence = bridge._sequence
            bridge.invoke("export")
            self.assertEqual(bridge._sequence, sequence)
            self.assertTrue(bridge.snapshot["busy"])
            release.set()
            self.wait(lambda: not bridge.snapshot["busy"] and not bridge._pending)
        self.assertEqual(bridge._source, source)
        self.assertTrue(bridge.snapshot["canExport"])

    def test_auto_d2e_and_manual_controls_export_the_displayed_computation(self):
        from core.loader import load_dat
        from core.processing import apply_sg_derivative_energy
        from ui_qt.quick.peak_source_adapters import capture_peak_sources

        self.review_csv("TGonly", 15)
        self.review_csv("BNbackground", 10, reference=True)
        bridge = self.live_bridge()
        self.wait_plot(bridge)
        def field(key):
            return next(entry for group in bridge.snapshot["processingGroups"]
                        for entry in group["fields"] if entry["key"] == key)
        def set_value(key, value):
            bridge.setParameter(key, value)
            self.review_wait(bridge)
            self.wait_plot(bridge)
            self.assertTrue(bridge.snapshot["canExport"], bridge.snapshot["status"])
            return bridge._drr_products

        auto = bridge._drr_products
        self.assertTrue(field("d2eAuto")["value"])
        self.assertFalse(field("d2eMode")["visible"])
        self.assertFalse(field("sgWindow")["visible"])
        self.assertFalse(field("gaussianSigma")["visible"])
        self.assertEqual(auto.d2e.method, "gaussian")
        self.assertIn("Gaussian", field("d2eApplied")["value"])
        self.assertIn("meV", field("d2eApplied")["value"])
        self.assertIn("pts", field("d2eApplied")["value"])
        self.assertEqual(auto.request.d2e_mode, "auto")
        self.assertIs(bridge._plot_cubes[0], auto.second)
        info = capture_peak_sources(bridge)[0]["source_processing"]
        self.assertEqual((info["method"], info["sigma_mev"], info["sigma_points"]),
                         ("Gaussian", auto.d2e.sigma_mev, auto.d2e.sigma_points))
        self.assertNotIn("window_samples", info)
        with patch("core.export._save_heatmap_png", side_effect=lambda path, *a, **k: Path(path).write_bytes(b"test png")):
            saved = self.export(auto)
        dat = saved["second_dat"]
        np.testing.assert_allclose(load_dat(dat).Z, auto.second.Z, rtol=1e-9, atol=1e-10)
        metadata = json.loads(dat.with_suffix(".metadata.json").read_text(encoding="utf-8"))["processing"]
        self.assertEqual((metadata["d2e_method"], metadata["d2e_mode"]), ("gaussian", "auto"))
        self.assertEqual((metadata["gaussian_sigma_mev"], metadata["gaussian_sigma_points"]),
                         (auto.d2e.sigma_mev, auto.d2e.sigma_points))
        self.assertNotIn("sg_window", metadata)
        self.assertNotIn("savgol_polyorder", metadata)
        self.assertIn("Gaussian", metadata["derivative_grid"])
        manual = set_value("d2eAuto", False)
        np.testing.assert_array_equal(manual.second.Z, auto.second.Z)
        self.assertTrue(field("d2eMode")["visible"])
        self.assertFalse(field("sgWindow")["visible"])
        self.assertTrue(field("gaussianSigma")["visible"])
        self.assertEqual(field("gaussianSigma")["value"], auto.d2e.sigma_mev)
        changed = set_value("gaussianSigma", 2.35)
        self.assertEqual(changed.d2e.sigma_mev, 2.35)
        self.assertFalse(np.allclose(changed.second.Z, auto.second.Z, equal_nan=True))
        set_value("d2eMode", "sg")
        self.assertTrue(field("sgWindow")["visible"])
        self.assertFalse(field("gaussianSigma")["visible"])
        set_value("sgPolyorder", 3)
        standard = set_value("sgWindow", 13)
        self.assertFalse(field("d2eAuto")["value"])
        expected, _ = apply_sg_derivative_energy(auto.source, derivative=2, window_length=13, polyorder=3)
        np.testing.assert_array_equal(standard.second.Z, expected.Z)
        weighted = set_value("d2eMode", "weighted")
        self.assertEqual((weighted.d2e.method, weighted.second_window, weighted.d2e.polyorder), ("weighted", 13, 3))
        restored = set_value("d2eAuto", True)
        np.testing.assert_array_equal(restored.second.Z, auto.second.Z)
        np.testing.assert_array_equal(restored.source.Z, auto.source.Z)
        replay = set_value("d2eAuto", False)
        np.testing.assert_array_equal(replay.second.Z, weighted.second.Z)
        gaussian = set_value("d2eMode", "gaussian")
        np.testing.assert_array_equal(gaussian.second.Z, changed.second.Z)

    def test_native_import_reprocessing_preserves_import_mode_and_exact_derivative(self):
        from core.processing import apply_sg_derivative_energy
        bridge = self.bridge()
        source = self.dat()
        bridge.selectFiles([QUrl.fromLocalFile(str(source))])
        self.wait(lambda: not bridge.snapshot["busy"] and not bridge._pending)
        bridge.setParameter("rawDerivative", "first")
        self.wait(lambda: not bridge.snapshot["busy"] and not bridge._pending)
        products = bridge._drr_products
        self.assertEqual(products.request.background_mode, "imported")
        expected, _ = apply_sg_derivative_energy(products.source, derivative=1,
                                                window_length=products.request.window,
                                                polyorder=products.request.polyorder)
        np.testing.assert_array_equal(products.raw.Z, expected.Z)
        self.assertTrue(products.input_signatures)
        self.assertTrue(bridge.snapshot["canExport"])

    def test_plot_product_switch_selects_corresponding_display_tab(self):
        from PySide6.QtCore import QEvent, QObject
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        bridge = self.load_native(self.csv())
        state = bridge._drr_display
        engine = QQmlEngine()
        component = QQmlComponent(engine, QUrl.fromLocalFile(str(
            Path(__file__).resolve().parents[1] / "ui_qt/quick/qml/Display.qml")))
        panel = component.createWithInitialProperties(dict(bridge=state))
        self.assertIsNotNone(panel, str(component.errors()))
        panel.setParent(engine)
        def dispose_display(component=component):
            # Keep both the component context and engine alive through cleanup.
            from shiboken6 import isValid
            if isValid(panel):
                panel.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)
            engine.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.addCleanup(dispose_display)
        tabs = panel.findChild(QObject, "drr_color_tabs")
        self.assertIsNotNone(tabs)
        for view, expected in (("second", 1), ("pair", 1), ("raw", 0), ("pair", 0), ("second", 1)):
            with self.subTest(view=view, tab=expected):
                bridge.setParameter("drrView", view)
                self.wait_plot(bridge)
                self.assertEqual(bridge.snapshot["drrView"], view)
                self.assertEqual(state.snapshot["colorProduct"], expected)
                self.assertEqual(tabs.property("currentIndex"), expected)
        # Editing the other color bank remains independent of the plotted view.
        state.setChoice("colorProduct", 0)
        self.assertEqual(bridge.snapshot["drrView"], "second")
        bridge.setParameter("drrView", "second")
        self.assertEqual(state.snapshot["colorProduct"], 1)
        # An unavailable product cannot change either the plot or its tab.
        bridge.setParameter("drrView", "raw")
        self.wait_plot(bridge)
        bridge._drr_products = replace(bridge._drr_products, second=None, second_error="Unavailable derivative")
        bridge.setParameter("drrView", "second")
        self.assertEqual(bridge.snapshot["drrView"], "raw")
        self.assertEqual(state.snapshot["colorProduct"], 0)

    def test_native_pair_plot_and_gate_linecuts_use_each_exact_scientific_product(self):
        from core.processing import nearest_gate_spectrum
        bridge = self.load_native(self.csv())
        bridge.setParameter("drrView", "pair")
        self.wait(lambda: bridge._canvas is not None and len(bridge._maps) == 2
                  and bridge._canvas.frame_generation > 0 and not bridge._plot_timer.isActive()
                  and not bridge._canvas.backend._timer.isActive())
        self.assertFalse(bridge.snapshot["railVisible"])
        self.assertTrue(bridge.snapshot["controlsVisible"])
        self.assertIs(bridge._plot_cubes[0], bridge._drr_products.raw)
        self.assertIs(bridge._plot_cubes[1], bridge._drr_products.second)
        axes = tuple(axis for axis, _line in bridge._maps)
        bridge.setParameter("gate", 1.7)
        self.app.processEvents()
        for cube, (_axis, line), (_map, gate_line) in zip(bridge._plot_cubes, bridge._spectra, bridge._maps):
            gate, values = nearest_gate_spectrum(cube, 1.7)
            np.testing.assert_array_equal(line.get_xdata(), cube.energy)
            np.testing.assert_array_equal(line.get_ydata(), values)
            np.testing.assert_array_equal(gate_line.get_ydata(), [gate, gate])
        self.assertEqual(tuple(axis for axis, _line in bridge._maps), axes)
        bridge.setParameter("drrView", "second")
        self.wait(lambda: len(bridge._maps) == 1 and not bridge._plot_timer.isActive())
        self.assertIs(bridge._plot_cubes[0], bridge._drr_products.second)

    def test_native_second_only_background_export_saves_both_products_at_visible_ranges(self):
        from core import export as export_core
        from core.loader import load_dat
        from PIL import Image

        bridge = self.load_native(self.csv())
        bridge.setParameter("drrView", "second")
        self.tweak_saved_display(bridge)
        self.wait_plot(bridge)
        products = bridge._drr_products
        self.assertEqual(len(bridge._maps), 1)
        self.assertIs(bridge._plot_cubes[0], products.second)
        axis = bridge._maps[0][0]
        viewport = dict(xlim=[1.835, 1.925], ylim=[-1., 1.2])
        axis.set_xlim(*viewport["xlim"])
        axis.set_ylim(*viewport["ylim"])
        bridge.setParameter("export.pngLayout", "wide")
        bridge.setParameter("export.pngWidth", 1.5)

        entered, release = Event(), Event()
        original_writer = export_core._save_heatmap_png
        def paused_writer(*args, **kwargs):
            entered.set()
            release.wait(10)
            return original_writer(*args, **kwargs)
        with patch.object(export_core, "_save_heatmap_png", side_effect=paused_writer):
            bridge.invoke("export")
            try:
                self.wait(entered.is_set)
                self.assertTrue(bridge.snapshot["busy"])
                self.assertEqual(bridge.snapshot["drrView"], "second")
                self.assertEqual(len(bridge._maps), 1)
            finally:
                release.set()
            # This writes four full-resolution PNGs (both products, original
            # and wide), twice the work of the single-product export below.
            # Hosted Windows runners can exceed the usual 30-second bound.
            self.wait(lambda: not bridge.snapshot["busy"] and not bridge._pending, timeout=90)
        # The independent receipt check may have already updated the status.
        self.assertIn("Export completed", bridge.snapshot["logText"])
        directory = self.root / "Processed Data" / "DRR"
        pngs, dats = list(directory.glob("*.png")), list(directory.glob("*.dat"))
        self.assertEqual(len(pngs), 4)
        self.assertEqual(len(dats), 2)
        for path in pngs:
            with Image.open(path) as png:
                self.assertEqual(png.size, (1800, 930) if path.stem.endswith("_1.5x") else (1200, 930))
        for path in dats:
            metadata = json.loads(path.with_suffix(".metadata.json").read_text(encoding="utf-8"))
            expected = products.second if metadata["processing"].get("derivative_order") == 2 else products.raw
            restored = load_dat(path)
            np.testing.assert_allclose(restored.energy, expected.energy)
            np.testing.assert_allclose(restored.gate, expected.gate)
            np.testing.assert_allclose(restored.Z, expected.Z, rtol=1e-9, atol=1e-10)
            self.assertEqual(metadata["plot"]["xlim"], viewport["xlim"])
            self.assertEqual(metadata["plot"]["ylim"], viewport["ylim"])
            self.assertEqual(metadata["ui_state"]["viewport"], viewport)
            self.assertNotIn("display_save_pending", metadata)
            for figure in metadata["figures"].values():
                self.assertEqual(figure["plot"]["xlim"], viewport["xlim"])
                self.assertEqual(figure["plot"]["ylim"], viewport["ylim"])
            if expected is products.raw:
                self.assertEqual(metadata["plot"]["cmap"], "plasma")
                self.assertEqual(metadata["plot"]["vmin"], -.4)
                self.assertEqual(metadata["plot"]["vmax"], .3)
        self.assertEqual(bridge.snapshot["drrView"], "second")
        self.assertEqual(len(bridge._maps), 1)
        self.assertIs(bridge._plot_cubes[0], products.second)
        np.testing.assert_allclose(axis.get_xlim(), viewport["xlim"])
        np.testing.assert_allclose(axis.get_ylim(), viewport["ylim"])

    def test_native_saved_display_roundtrip_restores_file_fixes_colors_and_exported_viewport(self):
        from core.drr_display_settings import INDEX_NAME, find_candidates, source_key
        from core import export as export_core
        from PIL import Image

        source = self.csv("sample_660nmc_TG_rep01.csv")
        bridge = self.load_native(source)
        state = self.tweak_saved_display(bridge)
        self.assertEqual(state.snapshot["flags"]["fix.axis.xmin"]["text"], "Fix M")
        viewport = dict(xlim=[1.835, 1.925], ylim=[-1.0, 1.2])
        bridge._maps[0][0].set_xlim(*viewport["xlim"])
        bridge._maps[0][0].set_ylim(*viewport["ylim"])
        directory = self.root / "Processed Data" / "DRR"
        index_path = directory / INDEX_NAME
        self.assertFalse(index_path.exists())
        self.assertFalse(bridge.settings.contains("drr/display_center_templates"))

        entered, release = Event(), Event()
        original_writer = export_core._save_heatmap_png
        def paused_writer(*args, **kwargs):
            entered.set()
            release.wait(10)
            return original_writer(*args, **kwargs)
        with patch.object(export_core, "_save_heatmap_png", side_effect=paused_writer):
            bridge.invoke("export")
            self.wait(entered.is_set)
            self.assertTrue(bridge.snapshot["busy"])
            self.assertFalse(index_path.exists())
            self.assertFalse(bridge.settings.contains("drr/display_center_templates"))
            release.set()
            self.wait(lambda: not bridge.snapshot["busy"] and not bridge._pending)
        self.assertIn("Export completed", bridge.snapshot["logText"])
        self.assertTrue(index_path.exists())
        index = json.loads(index_path.read_text(encoding="utf-8"))
        saved = index["files"][source_key(str(self.root), [source.name])]
        self.assertEqual(saved["ranges"]["xmin"], 1.82)
        self.assertEqual(saved["ranges"]["xmax"], 1.94)
        self.assertEqual(saved["raw"]["cmap"], "plasma")
        self.assertEqual(saved["viewport"], viewport)
        self.assertTrue(saved["fixes"]["xmin"])
        self.assertTrue(bridge.settings.contains("drr/display_center_templates"))
        metadata_path = next(directory.glob("*.metadata.json"))
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        self.assertEqual(metadata["ui_state"], saved)
        self.assertNotIn("display_save_pending", metadata)
        self.assertEqual(metadata["plot"]["xlim"], viewport["xlim"])
        self.assertEqual(metadata["plot"]["ylim"], viewport["ylim"])
        with Image.open(next(directory.glob("*.png"))) as png:
            self.assertGreater(png.width, 300)
            self.assertGreater(png.height, 200)
        bridge.close()

        restored = self.load_native(source)
        restored_state = restored.drrDisplayBridge
        self.assertIsNotNone(restored._drr_products.history_candidates["exact"])
        self.assertEqual(restored_state.snapshot["numbers"]["axis.xmin"]["value"], 1.82)
        self.assertEqual(restored_state.snapshot["numbers"]["axis.xmax"]["value"], 1.94)
        self.assertEqual(restored_state.snapshot["numbers"]["raw.vmin"]["value"], -.4)
        self.assertEqual(restored_state.snapshot["numbers"]["raw.vmax"]["value"], .3)
        self.assertEqual(restored_state.snapshot["flags"]["fix.axis.xmin"]["text"], "Fix F")
        # Explicit color locks now survive restart as manual preferences; they
        # retain priority over the same file's portable display snapshot.
        self.assertEqual(restored_state.snapshot["flags"]["fix.raw.vmin"]["text"], "Fix M")
        params = restored_state.heatmap_params(restored._drr_products.raw)
        self.assertEqual(params.cmap, "plasma")
        np.testing.assert_array_equal(restored._maps[0][0].get_xlim(), viewport["xlim"])
        np.testing.assert_array_equal(restored._maps[0][0].get_ylim(), viewport["ylim"])
        self.assertIn("Restored this file", restored_state.snapshot["texts"]["memoryStatus"]["text"])
        self.assertIsNotNone(find_candidates(str(self.root), [source.name])["exact"])

        restored.close()
        restored.settings.remove("drr/display_memory/manual_ranges")
        restored.settings.sync()
        file_only = self.load_native(source)
        self.assertEqual(file_only.drrDisplayBridge.snapshot["flags"]["fix.raw.vmin"]["text"], "Fix F")
        self.assertEqual(file_only.drrDisplayBridge.snapshot["numbers"]["raw.vmin"]["value"], -.4)

    def test_last_file_regions_survive_reopen_and_derivative_reprocessing(self):
        source = self.dat("last_730nmc.dat")
        bridge = self.load_native(source)
        state = bridge.drrDisplayBridge
        self.assertTrue(state.setChoice("regionCount", 2))
        self.assertTrue(state.setNumber("boundary.x0", "1.81"))
        self.assertTrue(state.setNumber("boundary.x1", "1.91"))
        bridge.close()
        reopened = self.load_native(source)
        state = reopened.drrDisplayBridge
        self.assertEqual(state.snapshot["regionCount"], 3)
        reopened.setParameter("rawDerivative", "first")
        self.wait(lambda: not reopened.snapshot["busy"] and not reopened._pending)
        self.wait_plot(reopened)
        self.assertEqual(reopened._drr_products.request.raw_derivative, 1)
        self.assertEqual(state.snapshot["regionCount"], 3)
        split = state.heatmap_params(reopened._drr_products.raw).split_scale
        self.assertEqual((split.split_x, split.split_x2), (1.81, 1.91))

    def test_native_region_edits_follow_center_without_export_and_can_be_cleared(self):
        source = self.csv("first_660nmc_TG_rep01.csv")
        other = self.csv("next_660nmc_TG_rep01.csv", offset=5.)
        bridge = self.load_native(source)
        state = bridge.drrDisplayBridge
        self.assertTrue(state.setChoice("regionCount", 2))
        self.assertTrue(state.setNumber("boundary.x0", "1.84"), state.error)
        self.assertTrue(state.setNumber("boundary.x1", "1.925"), state.error)
        self.assertTrue(state.setFlag("boundary.show", False))
        self.wait_plot(bridge)
        bridge.close()

        reopened = self.load_native(other)
        state = reopened.drrDisplayBridge
        self.assertEqual(state.snapshot["regionCount"], 3)
        split = state.heatmap_params(reopened._drr_products.raw).split_scale
        self.assertEqual((split.split_x, split.split_x2), (1.84, 1.925))
        self.assertFalse(split.show_boundary)
        state.invoke("memory.clear")
        reopened.close()
        cleared = self.load_native(source)
        self.assertEqual(cleared.drrDisplayBridge.snapshot["regionCount"], 1)

    def test_reloaded_dat_axis_controls_replace_saved_zoom_in_rendered_frame(self):
        source = self.dat()
        bridge = self.load_native(source)
        state = bridge.drrDisplayBridge
        for key, value in (("axis.xmin", "1.8"), ("axis.xmax", "2"),
                           ("axis.ymin", "-1"), ("axis.ymax", "1")):
            self.assertTrue(state.setNumber(key, value), state.error)
        for key in ("fix.axis.ymin", "fix.axis.ymax"):
            self.assertTrue(state.setFlag(key, True))
        self.wait_plot(bridge)
        bridge._maps[0][0].set_xlim(1.85, 1.95)
        bridge._maps[0][0].set_ylim(-.7, .7)
        bridge.invoke("export")
        self.wait(lambda: not bridge.snapshot["busy"] and not bridge._pending)
        self.assertIn("Export completed", bridge.snapshot["logText"])
        bridge.close()
        # Exercise file-restored Fix flags without this machine's manual
        # preferences taking precedence over the saved view.
        bridge.settings.remove("drr/display_memory/manual_ranges")
        bridge.settings.sync()
        restored = self.load_native(source)
        state = restored.drrDisplayBridge
        self.assertEqual(state.snapshot["flags"]["fix.axis.ymin"]["text"], "Fix F")
        np.testing.assert_allclose(restored._maps[0][0].get_ylim(), (-.7, .7))

        def assert_frame_changed(operation, xlim, ylim):
            before = restored._canvas.image
            generation = restored._canvas.frame_generation
            self.assertTrue(operation(), state.error)
            self.wait_plot(restored)
            self.assertGreater(restored._canvas.frame_generation, generation)
            self.assertNotEqual(restored._canvas.image, before)
            np.testing.assert_allclose(restored._maps[0][0].get_xlim(), xlim)
            np.testing.assert_allclose(restored._maps[0][0].get_ylim(), ylim)

        # Both Y endpoints remain fixed; Auto must display their actual values.
        assert_frame_changed(lambda: state.invoke("auto.y"), (1.85, 1.95), (-1., 1.))
        self.assertTrue(state.snapshot["flags"]["fix.axis.ymin"]["checked"])
        self.assertTrue(state.snapshot["flags"]["fix.axis.ymax"]["checked"])
        # Retyping the displayed X maximum is still an explicit request to
        # replace the file's zoom, even though the control number is unchanged.
        state.setEditing("axis.xmax", True)
        assert_frame_changed(lambda: state.setNumber("axis.xmax", "2"), (1.8, 2.), (-1., 1.))
        for key, value, xlim, ylim in (
            ("axis.xmin", "1.82", (1.82, 2.), (-1., 1.)),
            ("axis.xmax", "1.98", (1.82, 1.98), (-1., 1.)),
            ("axis.ymin", "-.5", (1.82, 1.98), (-.5, 1.)),
            ("axis.ymax", ".5", (1.82, 1.98), (-.5, .5)),
        ):
            with self.subTest(key=key):
                assert_frame_changed(lambda: state.setNumber(key, value), xlim, ylim)

    def test_failed_paired_native_export_does_not_publish_pending_display_history(self):
        from core.drr_display_settings import INDEX_NAME, find_candidates
        from core import export as export_core

        source = self.csv("failed_660nmc_TG_rep01.csv")
        bridge = self.load_native(source)
        state = self.tweak_saved_display(bridge)
        bridge.setParameter("drrView", "pair")
        self.wait_plot(bridge)
        original_writer = export_core.export_drr_png_and_dat
        calls = []
        def fail_second(*args, **kwargs):
            calls.append(kwargs["cube"])
            if len(calls) == 2:
                raise RuntimeError("Synthetic derivative export failure")
            return original_writer(*args, **kwargs)
        with (patch.object(export_core, "export_drr_png_and_dat", side_effect=fail_second),
              patch.object(state, "record_saved_state", wraps=state.record_saved_state) as record_saved):
            bridge.invoke("export")
            self.wait(lambda: not bridge.snapshot["busy"] and not bridge._pending)
        self.assertEqual(len(calls), 2)
        self.assertIn("Synthetic derivative export failure", bridge.snapshot["status"])
        record_saved.assert_not_called()
        directory = self.root / "Processed Data" / "DRR"
        self.assertFalse((directory / INDEX_NAME).exists())
        self.assertFalse(bridge.settings.contains("drr/display_center_templates"))
        partial_metadata = json.loads(next(directory.glob("*.metadata.json")).read_text(encoding="utf-8"))
        self.assertTrue(partial_metadata["display_save_pending"])
        self.assertEqual(partial_metadata["ui_state"]["raw"]["cmap"], "plasma")
        self.assertIsNone(find_candidates(str(self.root), [source.name])["exact"])
        bridge.close()
        restored = self.load_native(source)
        self.assertIsNone(restored._drr_products.history_candidates["exact"])
        self.assertFalse(restored.drrDisplayBridge.snapshot["flags"]["fix.axis.xmin"]["checked"])
        self.assertNotEqual(restored.drrDisplayBridge.heatmap_params(restored._drr_products.raw).cmap, "plasma")


if __name__ == "__main__":
    unittest.main()
