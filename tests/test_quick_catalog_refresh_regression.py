"""Source picker refresh stability in a separate Qt process and temp folder."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class QuickCatalogRefreshRegressionTests(unittest.TestCase):
    def test_isolated_catalog_refresh_regressions(self):
        with TemporaryDirectory(prefix="catalog-refresh-process-") as directory:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                MPLBACKEND="agg", MPLCONFIGDIR=directory, XDG_CONFIG_HOME=directory,
                XDG_CACHE_HOME=directory, LOCALAPPDATA=directory, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--isolated"],
                cwd=Path(__file__).resolve().parents[1], env=environment,
                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("QUICK_CATALOG_REFRESH_TESTS=", result.stdout)
        print(result.stdout.strip())


def _run_isolated():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import json
    import time
    from threading import Event
    from unittest.mock import patch
    from PySide6.QtCore import QCoreApplication, QEvent, QSettings
    from ui_qt.quick import source_catalog
    import core.drr_sources as sources
    import core.drr_catalog as layers

    app = QCoreApplication([])

    def wait(predicate, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return
            time.sleep(.003)
        raise AssertionError("Catalog state did not settle")

    def settle(seconds=.85):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.003)

    class Cases(unittest.TestCase):
        def setUp(self):
            self.temporary = TemporaryDirectory(prefix="catalog-refresh-case-")
            self.addCleanup(self.temporary.cleanup)
            self.base = Path(self.temporary.name).resolve()
            self.root = self.base / "experiment"
            self.raw = self.root / "Initial Data" / "REF"
            self.history = self.root / "Processed Data" / "DRR"
            self.raw.mkdir(parents=True)
            self.history.mkdir(parents=True)
            self.measurement = self.write_measurement("measurement_700nmc_rep01.csv")
            self.bridge = self.create_bridge()

        def create_bridge(self):
            bridge = source_catalog.SourceCatalogBridge(settings=QSettings(
                str(self.base / "settings.ini"), QSettings.IniFormat))
            # Dispose the watcher on its Qt thread before removing the fixture.
            self.addCleanup(app.sendPostedEvents, bridge, QEvent.DeferredDelete)
            self.addCleanup(bridge.deleteLater)
            self.addCleanup(bridge.close)
            return bridge

        def write_measurement(self, name):
            path = self.raw / name
            path.write_text("Vbg,700,701\n0,1,2\n1,2,3\n", encoding="utf-8")
            return path

        def open(self):
            self.bridge.open("drr", str(self.root), [], False)
            wait(lambda: not self.bridge.snapshot["busy"])
            self.assertEqual(self.bridge.snapshot["error"], "")

        def test_first_list_is_selectable_before_history_or_header_checks(self):
            for workflow, target in (
                ("drr", "ui_qt.quick.source_catalog._saved_drr_inventory"),
                ("pl", "core.pl_sources.discover_pl_processing_status"),
                ("cmp", "core.pl_sources.discover_pl_processing_status"),
                ("megasweep", "core.megasweep_catalog.scan"),
            ):
                with self.subTest(workflow=workflow):
                    root = self.base / workflow
                    root.mkdir()
                    path = root / "sample_PL_730nmc_01.csv"
                    path.write_text("Vbg,730,731\n0,1,2\n1,2,3\n", encoding="utf-8")
                    entered, release = Event(), Event()
                    from importlib import import_module
                    module, name = target.rsplit(".", 1)
                    original = getattr(import_module(module), name)

                    def delayed(*args, **kwargs):
                        entered.set()
                        if not release.wait(10):
                            raise AssertionError("First-load test was not released")
                        return original(*args, **kwargs)

                    with patch(target, side_effect=delayed):
                        try:
                            self.bridge.open(workflow, str(root), [], False)
                            wait(lambda: entered.is_set() and self.bridge.filesModel.rowCount() == 1)
                            row = self.bridge.filesModel.rows[0]
                            self.assertEqual(row["id"], str(path))
                            self.assertEqual(row["status"], "checking")
                            self.assertTrue(self.bridge.snapshot["busy"])
                            self.assertFalse(self.bridge.snapshot["canAddGroup"])
                            self.bridge.selectFile(row["id"], True)
                            self.assertTrue(self.bridge.snapshot["canAccept"])
                        finally:
                            release.set()
                        wait(lambda: not self.bridge.snapshot["busy"])
                    self.assertEqual(self.bridge.snapshot["error"], "")
                    self.assertEqual(self.bridge.snapshot["selected"], [str(path)])
                    self.assertTrue(self.bridge.filesModel.rows[0]["selected"])
                    self.assertNotEqual(self.bridge.filesModel.rows[0]["status"], "checking")

        def test_cache_writes_and_generated_outputs_do_not_invalidate_raw_sources(self):
            # Deliberately put caches within the experiment so their atomic
            # writes cannot accidentally be treated as acquisition changes.
            cache_path = self.root / "cache" / "inspection.json"
            before = source_catalog._catalog_inventory(self.root, "drr")
            with patch.object(sources, "inspect_csv_gate", wraps=sources.inspect_csv_gate) as inspect, \
                    patch.object(layers, "discover_drr_sources", wraps=layers.discover_drr_sources) as discover:
                original = source_catalog.scan_catalog(self.root, "drr", cache_path=cache_path)
                self.assertEqual(inspect.call_count, 1)
                self.assertEqual(discover.call_count, 1)
                (self.history / "preview.png").write_bytes(b"generated PNG")
                (self.history / "unlinked.dat").write_text("export without metadata", encoding="utf-8")
                refreshed = source_catalog.scan_catalog(self.root, "drr", cache_path=cache_path)
                self.assertEqual(refreshed, original)
                self.assertEqual(inspect.call_count, 1)
                self.assertEqual(discover.call_count, 1)
            self.assertEqual(source_catalog._catalog_inventory(self.root, "drr"), before)

        def test_idle_picker_and_generated_png_event_do_not_restart_validation(self):
            self.open()
            generation = self.bridge._generation
            (self.history / "preview.png").write_bytes(b"generated PNG")
            self.bridge._directory_changed(str(self.history))
            settle()
            self.assertEqual(self.bridge._generation, generation)
            self.assertFalse(self.bridge.snapshot["busy"])
            self.assertTrue(self.bridge._catalog_validated)

        def test_failed_watch_inventory_keeps_last_validated_catalog(self):
            self.open()
            self.bridge._watch_timer.stop()
            generation = self.bridge._generation
            rows = list(self.bridge.filesModel.rows)
            with patch.object(self.bridge, "_source_inventory", side_effect=PermissionError("transient watch read")):
                self.bridge._watch_refresh()
                wait(lambda: not self.bridge._watch_probe_running)
                self.assertEqual(self.bridge._generation, generation,
                    "An unreadable watch probe must not start another visible refresh")
                self.assertFalse(self.bridge.snapshot["busy"])
                self.assertTrue(self.bridge._catalog_validated)
                self.assertEqual(self.bridge.filesModel.rows, rows)

        def test_new_measurement_refreshes_once_and_then_settles(self):
            self.open()
            generation = self.bridge._generation
            path = self.write_measurement("measurement_700nmc_rep02.csv")
            self.bridge._directory_changed(str(self.raw))
            wait(lambda: any(row["id"] == str(path) for row in self.bridge._catalog["files"])
                and not self.bridge.snapshot["busy"])
            self.assertEqual(self.bridge._generation, generation + 1)
            settle()
            self.assertEqual(self.bridge._generation, generation + 1)

        def test_files_that_come_and_go_leave_the_open_list_alone(self):
            for workflow in ("pl", "drr", "cmp"):
                with self.subTest(workflow=workflow):
                    root = self.base / ("calm_" + workflow)
                    folder = root / "Initial Data" / "REF" if workflow == "drr" else root
                    folder.mkdir(parents=True)
                    def write(name, age=0.):
                        path = folder / (name + "_730nmc.csv")
                        path.write_text("Vbg,730,731\n0,1,2\n1,2,3\n", encoding="utf-8")
                        os.utime(path, (time.time() - age,) * 2)
                        return path
                    old = [write(f"sample_PL_p{index}", 100. * (index + 1)) for index in range(6)]
                    bridge = self.create_bridge()
                    bridge.setParameter("onlyNew", False)
                    bridge.open(workflow, str(root), [], False)
                    wait(lambda: not bridge._busy)
                    settle()
                    model = bridge.filesModel
                    self.assertEqual([row["id"] for row in model.rows], [str(path) for path in old])
                    bridge.selectFile(str(old[2]), True)
                    calls = []
                    bridge.snapshotChanged.connect(lambda: calls.append("busy") if bridge.snapshot["busy"] else None)
                    bridge.statusMessage.connect(lambda text: calls.append(text))
                    for each in (model, bridge.groupsModel):
                        each.modelAboutToBeReset.connect(lambda: calls.append("reset"))
                    model.rowsInserted.connect(lambda *_: calls.append("added"))
                    model.rowsRemoved.connect(lambda *_: calls.append("removed"))
                    new = write("sample_PL_p8")
                    bridge._directory_changed(str(folder))
                    wait(lambda: len(model.rows) == 7 and not bridge._busy)
                    self.assertEqual([row["id"] for row in model.rows], [str(path) for path in (new, *old)])
                    settle()
                    old[4].unlink()
                    bridge._directory_changed(str(folder))
                    wait(lambda: len(model.rows) == 6 and not bridge._busy)
                    settle()
                    self.assertEqual(calls, ["added", "removed"])
                    # The oldest file is written again: it moves up when the picker is opened the next time.
                    # A new file that is a little older than it does not follow it to the end of the list.
                    write("sample_PL_p5")
                    late = write("sample_PL_p9", .5)
                    bridge._directory_changed(str(folder))
                    wait(lambda: len(model.rows) == 7 and not bridge._busy)
                    self.assertEqual((model.rows[0]["id"], model.rows[-1]["id"]), (str(late), str(old[5])))
                    self.assertEqual(bridge.snapshot["selected"], [str(old[2])])
                    self.assertEqual(calls, ["added", "removed", "added"])
                    settle()
                    bridge.open(workflow, str(root), [str(old[2])], False)
                    wait(lambda: not bridge._busy and str(old[5]) in [row["id"] for row in bridge._catalog["files"][:2]])

        def test_acquisition_appends_wait_for_settling_without_losing_selection(self):
            self.open()
            self.bridge._watch_timer.stop()
            self.bridge._watch_settle_ms = 600
            self.bridge.selectFile(str(self.measurement), True)
            generation = self.bridge._generation
            busy_transitions = []
            self.bridge.snapshotChanged.connect(lambda: busy_transitions.append(self.bridge.snapshot["busy"]))
            with patch.object(self.bridge, "_scan_catalog", wraps=self.bridge._scan_catalog) as scan:
                # Each acquisition burst is farther apart than the original
                # 350ms directory debounce. The picker must remain usable.
                for index in range(7):
                    with self.measurement.open("a", encoding="utf-8") as handle:
                        handle.write(f"{index + 2},2,3\n")
                    self.bridge._directory_changed(str(self.raw))
                    settle(.4)
                    self.assertEqual(self.bridge._generation, generation,
                        "An active acquisition must not restart full catalog inspection")
                    self.assertFalse(self.bridge.snapshot["busy"])
                    self.assertTrue(self.bridge._catalog_validated)
                    self.assertTrue(self.bridge.snapshot["canAccept"])
                    self.assertEqual(scan.call_count, 0)
                self.assertNotIn(True, busy_transitions)
                # The settled recheck runs behind the validated list.
                wait(lambda: self.bridge._generation == generation + 1 and not self.bridge._busy)
                self.assertNotIn(True, busy_transitions)
                self.assertEqual(scan.call_count, 1)
                self.assertEqual(self.bridge.snapshot["selected"], [str(self.measurement)])
                self.assertTrue(self.bridge.snapshot["canAccept"])
                settle()
                self.assertEqual(self.bridge._generation, generation + 1)
                self.assertEqual(scan.call_count, 1)

        def test_reopen_and_refresh_show_membership_changes_before_grid_inspection(self):
            self.open()
            self.bridge._watch_settle_ms = 60000
            old = self.measurement
            for index, action in enumerate(("reopen", "refresh")):
                with self.subTest(action=action):
                    if action == "reopen":
                        self.bridge.invoke("cancel")
                    old.unlink()
                    new = self.write_measurement(f"new_{index}_700nmc_rep01.csv")
                    entered, release = Event(), Event()
                    original = self.bridge._scan_catalog
                    def inspect(*args, **kwargs):
                        entered.set()
                        if not release.wait(18):
                            raise AssertionError("Refresh test was not released")
                        return original(*args, **kwargs)
                    with patch.object(self.bridge, "_scan_catalog", side_effect=inspect), \
                         patch.object(layers, "preview_drr_sources",
                                      side_effect=AssertionError("Redundant header preview")):
                        try:
                            if action == "reopen":
                                self.bridge._watch_timer.start(60000)
                                self.bridge.open("drr", str(self.root), [], False)
                            else:
                                self.bridge.invoke("refresh")
                            wait(lambda: entered.is_set() and str(new) in self.bridge._lookup)
                            self.assertNotIn(str(old), self.bridge._lookup)
                            self.assertEqual(self.bridge._lookup[str(new)]["status"], "checking")
                            self.assertTrue(self.bridge.snapshot["busy"])
                            self.assertFalse(self.bridge.snapshot["canAddGroup"])
                            self.bridge.selectFile(str(new), True)
                            self.assertTrue(self.bridge.snapshot["canAccept"])
                        finally:
                            release.set()
                        wait(lambda: not self.bridge.snapshot["busy"])
                        self.assertEqual(self.bridge.snapshot["error"], "")
                        self.assertTrue(self.bridge.snapshot["canAddGroup"])
                        self.assertIn(str(new), self.bridge.snapshot["selected"])
                        self.assertNotEqual(self.bridge._lookup[str(new)]["status"], "checking")
                    self.bridge.invoke("clear")
                    old = new

        def test_reopening_bypasses_pending_settle_for_edited_measurement(self):
            self.open()
            self.bridge._watch_settle_ms = 60000
            self.bridge.invoke("cancel")
            generation = self.bridge._generation
            with self.measurement.open("a", encoding="utf-8") as handle:
                handle.write("2,3,4\n")
            self.bridge._watch_refresh()
            wait(lambda: self.bridge._watch_candidate is not None)
            self.assertEqual(self.bridge._generation, generation)
            blocked = []
            self.bridge.snapshotChanged.connect(lambda: blocked.append(
                self.bridge.snapshot["busy"] or not self.bridge.snapshot["canAddGroup"]))
            self.bridge.open("drr", str(self.root), [str(self.measurement)], False)
            wait(lambda: self.bridge._generation > generation and not self.bridge._busy)
            # An edited file keeps its row, so reopening must not block the list.
            self.assertNotIn(True, blocked)
            self.assertEqual(self.bridge._catalog["sources"][0].frame_count, 3)
            self.assertEqual(self.bridge.snapshot["selected"], [str(self.measurement)])

        def test_reopening_warm_picker_does_not_read_measurement_contents(self):
            self.open()
            self.bridge.invoke("cancel")
            with patch.object(sources, "inspect_csv_gate", side_effect=AssertionError("reopened source contents")):
                self.open()
                self.assertEqual(len(self.bridge._catalog["sources"]), 1)

        def test_reopening_loaded_group_reuses_canonical_paths_and_directory_watches(self):
            self.write_measurement("measurement_700nmc_rep02.csv")
            self.open()
            selected = [row["id"] for row in self.bridge.filesModel.rows]
            self.bridge.recordLoaded("drr", str(self.root), selected)
            self.bridge.invoke("cancel")
            original_resolve, original_is_dir = Path.resolve, Path.is_dir
            def resolve(path, *args, **kwargs):
                self.assertNotIn(str(path), selected, "Resolved an already loaded input on reopen")
                return original_resolve(path, *args, **kwargs)
            def is_dir(path, *args, **kwargs):
                self.assertNotEqual(path, self.raw, "Repeated metadata query for a watched folder")
                return original_is_dir(path, *args, **kwargs)
            with patch.object(Path, "resolve", resolve), patch.object(Path, "is_dir", is_dir):
                self.bridge.open("drr", str(self.root), selected, False)
            self.assertEqual(self.bridge.snapshot["selected"], selected)
            self.assertEqual(self.bridge.snapshot["focused"], selected[-1])

        def test_live_acquisition_persists_a_provisional_list_before_inventory_validation(self):
            # A changing acquisition cannot produce a certified raw/history
            # snapshot. Its last display list must still survive restarting.
            inspect = sources.inspect_csv_gate
            def append_during_inspection(*args, **kwargs):
                result = inspect(*args, **kwargs)
                with self.measurement.open("a", encoding="utf-8") as stream:
                    stream.write("2,3,4\n")
                return result
            with patch.object(sources, "inspect_csv_gate", side_effect=append_during_inspection):
                self.open()
            from core.source_catalog_cache import SourceCatalogCache
            inventory_cache = self.base / "quick-source-catalog" / "inventory"
            raw = SourceCatalogCache(str(self.root), "DRR-raw-v3-composite", cache_root=inventory_cache)
            self.assertIsNone(raw.read(), "An acquisition changed while its raw snapshot was being built")
            self.bridge.close()
            self.bridge = self.create_bridge()
            entered, release = Event(), Event()
            self.addCleanup(release.set)
            inventory = self.bridge._source_inventory
            def delayed_inventory(*args, **kwargs):
                entered.set()
                if not release.wait(8):raise AssertionError("Initial inventory was not released")
                return inventory(*args, **kwargs)
            with patch.object(self.bridge, "_source_inventory", side_effect=delayed_inventory):
                self.bridge.open("drr", str(self.root), [], False)
                wait(lambda: entered.is_set() and self.bridge.filesModel.rowCount() > 0)
                self.assertIn(str(self.measurement), {row["id"] for row in self.bridge.filesModel.rows})
                self.assertTrue(self.bridge.snapshot["busy"])
                self.assertFalse(self.bridge._catalog_validated)
                self.assertFalse(self.bridge.snapshot["canAddGroup"])
                self.assertEqual(self.bridge._catalog["sources"], ())
                release.set()
                # The folder still holds the files that list was checked for,
                # so it becomes usable while they are rechecked behind it.
                wait(lambda: self.bridge.snapshot["canAddGroup"])
                self.assertFalse(self.bridge.snapshot["busy"])
                wait(lambda: not self.bridge._busy)
            self.assertTrue(self.bridge._catalog_validated)
            self.assertTrue(self.bridge.snapshot["canAddRepeats"])

        def test_restart_with_changed_membership_does_not_trust_the_stored_list(self):
            self.open()
            self.bridge.close()
            added = self.write_measurement("added_700nmc_rep01.csv")
            self.bridge = self.create_bridge()
            usable = []
            self.bridge.snapshotChanged.connect(lambda: usable.append(
                self.bridge.snapshot["canAddGroup"] and str(added) not in self.bridge._lookup))
            self.bridge.open("drr", str(self.root), [], False)
            wait(lambda: self.bridge._catalog_validated and not self.bridge._busy)
            self.assertNotIn(True, usable, "A list missing a new file was offered as checked")
            self.assertIn(str(added), self.bridge._lookup)

        def test_hidden_folder_preparation_completes_without_changing_selection(self):
            messages = []
            self.bridge.statusMessage.connect(messages.append)
            self.bridge.prepare("drr", str(self.root))
            wait(lambda: self.bridge._catalog_validated and not self.bridge.snapshot["busy"])
            generation = self.bridge._generation
            self.assertFalse(self.bridge._dialog_open)
            self.assertEqual(messages, [])
            self.bridge.selectFile(str(self.measurement), True)
            self.bridge.prepare("drr", str(self.root))
            self.assertEqual(self.bridge.snapshot["selected"], [str(self.measurement)])
            self.bridge.open("drr", str(self.root), [str(self.measurement)], False)
            settle(.5)
            self.assertEqual(self.bridge._generation, generation)
            self.assertTrue(self.bridge._catalog_validated)

        def test_manual_refresh_bypasses_pending_acquisition_settling(self):
            self.open()
            self.bridge._watch_timer.stop()
            self.bridge._watch_settle_ms = 5000
            generation = self.bridge._generation
            with self.measurement.open("a", encoding="utf-8") as handle:
                handle.write("2,3,4\n")
            self.bridge._watch_refresh()
            wait(lambda: self.bridge._watch_candidate is not None and not self.bridge._watch_probe_running)
            self.assertEqual(self.bridge._generation, generation)
            with patch.object(self.bridge, "_scan_catalog", wraps=self.bridge._scan_catalog) as scan:
                self.bridge.invoke("refresh")
                self.assertEqual(self.bridge._generation, generation + 1)
                wait(lambda: not self.bridge.snapshot["busy"])
                self.assertEqual(scan.call_count, 1)
                self.assertIsNone(self.bridge._watch_candidate)
                self.assertEqual(self.bridge._catalog["sources"][0].frame_count, 3)
                settle()
                self.assertEqual(self.bridge._generation, generation + 1)
                self.assertEqual(scan.call_count, 1)

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Cases)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print("QUICK_CATALOG_REFRESH_TESTS=" + json.dumps(dict(tests=result.testsRun,
        failures=len(result.failures), errors=len(result.errors))))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    if "--isolated" in sys.argv:
        raise SystemExit(_run_isolated())
    unittest.main()
