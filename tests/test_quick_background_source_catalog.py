"""Background reference catalogs edit isolated drafts without inspecting spectra."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class QuickBackgroundSourceCatalogProcessTests(unittest.TestCase):
    def test_background_catalog_in_isolated_gui_process(self):
        self.run_isolated("--catalog-only")

    def test_background_dialog_in_fresh_qml_process(self):
        # On Windows, creating the first QML engine after the other tests'
        # background workers and file watchers can crash Qt during rendering.
        self.run_isolated("--qml-only")

    def run_isolated(self, group):
        with TemporaryDirectory(prefix="quick-background-catalog-process-") as temporary:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                QT_SCALE_FACTOR="1", MPLBACKEND="agg", MPLCONFIGDIR=temporary, LOCALAPPDATA=temporary,
                XDG_CONFIG_HOME=temporary, XDG_CACHE_HOME=temporary, QML_DISK_CACHE_PATH=temporary,
                PYTHONIOENCODING="utf-8", PYTHONFAULTHANDLER="1")
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--isolated", group],
                cwd=Path(__file__).resolve().parents[1], env=environment, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("BACKGROUND_CATALOG_TESTS=", result.stdout)
        print(result.stdout.strip())


def _isolated():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from threading import Event
    from dataclasses import replace
    from time import monotonic, sleep
    from types import SimpleNamespace
    from unittest.mock import patch

    from PySide6.QtCore import QEvent, QMetaObject, QObject, QPointF, QSettings, Qt, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle
    from PySide6.QtTest import QTest

    from tests.quick_selection_checks import assert_text_selection_palette
    from ui_qt.quick.appearance import quick_colors
    from ui_qt.quick.background_source_catalog import BackgroundSourceCatalogBridge
    from ui_qt.quick.drr_background_bridge import DrrBackgroundBridge
    from ui_qt.quick.drr_background_workflow import BackgroundContext, BackgroundDraft
    from ui_qt.typography import install_application_font

    QQuickStyle.setStyle("Basic")
    app = QGuiApplication([])
    install_application_font(app)

    class Cases(unittest.TestCase):
        def setUp(self):
            self.temporary = TemporaryDirectory(prefix="quick-background-catalog-")
            self.addCleanup(self.temporary.cleanup)
            self.base = Path(self.temporary.name).resolve()
            self.root = self.base / "experiment"
            self.raw = self.root / "Initial Data" / "REF"
            self.raw.mkdir(parents=True)
            self.bn = [self.csv(f"sample_730nmc_BNbackground_repeat{index:02}.csv") for index in (1, 2)]
            self.p = self.csv("sample_730nmc_Pbackground.csv")
            self.n = self.csv("sample_730nmc_Nbackground.csv")
            self.measurement = self.csv("sample_730nmc_TG_measurement.csv")
            self.external = self.csv("outside_BNbackground.csv", folder=self.base / "external")
            self.settings = QSettings(str(self.base / "settings.ini"), QSettings.IniFormat)
            self.background = DrrBackgroundBridge(settings=self.settings)
            self.addCleanup(self.background.close)
            self.context = BackgroundContext(str(self.root), (self.portable(self.measurement),))
            self.background.open(self.context, BackgroundDraft(kind="bn", files=(self.portable(self.bn[0]),), which="all"))
            self.catalog = self.background.fileSelectionBridge
            self.applied, self.requested, self.opened = [], [], []
            self.background.applyRequested.connect(self.applied.append)
            self.background.requestFiles.connect(lambda role, multiple: self.requested.append((role, multiple)))
            self.background.fileSelectionRequested.connect(lambda: self.opened.append(True))

        def csv(self, name, folder=None):
            path = (folder or self.raw) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Vbg,Vtg,730,731\n0,0,10,20\n1,2,11,21\n", encoding="utf-8")
            return path.resolve()

        def portable(self, path):
            return path.relative_to(self.root).as_posix()

        def wait(self, predicate, timeout=8):
            deadline = monotonic() + timeout
            while monotonic() < deadline:
                app.processEvents()
                if predicate():
                    app.processEvents()
                    return
                sleep(.003)
            self.fail("Background catalog did not reach the requested state")

        def open_catalog(self, action="choose-files"):
            previous = len(self.opened)
            self.background.invoke(action)
            self.assertEqual(len(self.opened), previous + 1)
            self.assertTrue(self.catalog.snapshot["selectionOpen"])
            self.wait(lambda: not self.catalog.snapshot["busy"])
            self.assertFalse(self.catalog.snapshot["error"], self.catalog.snapshot["error"])

        def visible_paths(self):
            return {row["id"] for row in self.catalog.filesModel.rows}

        def test_cold_bn_rows_are_checked_before_unrelated_headers(self):
            alias = self.raw / "copied_BNbackground.csv"
            alias.write_text("Vbg,BNCalibrationVersion,730\n0,bn_generated,123\n", encoding="utf-8")
            entered, release = Event(), Event()
            original = self.catalog._is_generated_bn

            def delayed(path, **kwargs):
                if Path(path) == self.measurement:
                    entered.set()
                    if not release.wait(8):
                        raise AssertionError("Reference test was not released")
                return original(path, **kwargs)

            with patch.object(self.catalog, "_is_generated_bn", side_effect=delayed), \
                    patch.object(self.catalog, "_source_paths", wraps=self.catalog._source_paths) as walk:
                try:
                    self.catalog.open_selection(str(self.root), "bn", [])
                    self.wait(lambda: entered.is_set() and bool(self.visible_paths()))
                    self.assertTrue(self.catalog.snapshot["busy"])
                    self.assertEqual(self.visible_paths(), {str(path) for path in self.bn})
                    self.catalog.selectFile(str(self.bn[0]), True)
                    self.assertTrue(self.catalog.snapshot["canAccept"])
                finally:
                    release.set()
                self.wait(lambda: not self.catalog.snapshot["busy"])
                self.assertEqual(walk.call_count, 1)
            self.assertEqual(self.catalog.snapshot["error"], "")
            self.assertEqual(self.catalog.snapshot["selected"], [str(self.bn[0])])
            self.assertNotIn(str(alias), self.visible_paths())

        def test_generated_bn_is_hidden_and_cannot_be_browsed_as_measured(self):
            alias = self.raw / 'copied_BNbackground.csv'
            alias.write_text('Vbg,Vtg,BNCalibrationVersion,730\n0,0,bn_generated,123\n', encoding='utf-8')
            managed = self.root / '.drr_bn_calibration' / 'bn_generated.csv'
            managed.parent.mkdir(parents=True)
            managed.write_text('Vbg,Vtg,BNCalibrationVersion,730\n0,0,bn_generated,123\n', encoding='utf-8')
            self.open_catalog()
            self.assertNotIn(str(alias), self.visible_paths())
            self.catalog.setParameter('showAllFiles', True)
            self.assertNotIn(str(alias), self.visible_paths())
            self.assertIn(str(self.bn[0]), self.visible_paths())
            before = list(self.catalog.snapshot['selected'])
            self.catalog.selectFile(str(alias), True)
            self.assertEqual(before, self.catalog.snapshot['selected'])
            self.assertIn('original measured BN', self.catalog.snapshot['error'])
            self.assertFalse(self.catalog.accept_external(self.catalog.snapshot['selectionToken'], [str(managed)]))
            self.assertEqual(before, self.catalog.snapshot['selected'])
            # Optimistic snapshots produced by older builds lack this field.
            self.catalog._catalog['files'].append(dict(id=str(alias), source=self.portable(alias),
                name=alias.name, kind='BN', detail='old cache', saved=False))
            self.catalog._refresh_models()
            self.assertNotIn(str(alias), self.visible_paths())
            # A pre-existing selected calibration is hidden and cannot be
            # accepted as raw BN, but it is not silently removed from the draft.
            self.catalog.rebind_inline_selection([str(managed)])
            self.assertEqual(self.background.draft.files, (self.portable(self.bn[0]),))

        def test_inline_generated_bn_and_non_bn_roles(self):
            alias = self.raw / 'renamed_BNbackground.csv'
            alias.write_text('Vbg,Vtg,BNCalibrationVersion,730\n0,0,bn_generated,123\n', encoding='utf-8')
            chooser = BackgroundSourceCatalogBridge(settings=self.settings, inline=True)
            self.addCleanup(chooser.close)
            chooser.open_inline_selection(str(self.root), 'bn', [str(alias)])
            self.wait(lambda: not chooser.snapshot['busy'])
            chooser.setParameter('showAllFiles', True)
            self.assertNotIn(str(alias), {row['id'] for row in chooser.filesModel.rows})
            self.assertFalse(chooser.snapshot['canAccept'])
            self.assertEqual(chooser.snapshot['selected'], [str(alias)])
            self.assertNotIn(str(alias), {row['id'] for row in chooser.chosenModel.rows})
            chooser.rebind_inline_selection([str(self.bn[0])])
            self.assertFalse(chooser.accept_external(chooser.snapshot['selectionToken'], [str(alias)]))
            self.assertEqual(chooser.snapshot['selected'], [str(self.bn[0])])
            chooser.invoke('cancel')
            chooser.open_inline_selection(str(self.root), 'custom', [])
            self.wait(lambda: not chooser.snapshot['busy'])
            chooser.setParameter('showAllFiles', True)
            self.assertIn(str(alias), {row['id'] for row in chooser.filesModel.rows})

        def test_legacy_cached_rows_are_rescanned_before_reuse(self):
            chooser = BackgroundSourceCatalogBridge(settings=self.settings, inline=True)
            self.addCleanup(chooser.close)
            chooser.open_inline_selection(str(self.root), 'bn', [str(self.bn[0])])
            self.wait(lambda: not chooser.snapshot['busy'])
            for row in chooser._catalog['files']:
                row.pop('generatedBN', None)
            chooser.invoke('cancel')
            with patch.object(chooser, '_scan_catalog', wraps=chooser._scan_catalog) as scan:
                chooser.open_inline_selection(str(self.root), 'bn', [str(self.bn[0])])
                self.wait(lambda: not chooser.snapshot['busy'])
                self.assertEqual(scan.call_count, 1)
                self.assertEqual({row['id'] for row in chooser.filesModel.rows}, {str(path) for path in self.bn})

        def test_accept_rechecks_bn_replaced_after_selection(self):
            self.open_catalog()
            self.assertTrue(self.catalog.snapshot["canAccept"])
            self.bn[0].write_text("Vbg,Vtg,BNCalibrationVersion,730\n0,0,bn_new,1\n", encoding="utf-8")
            self.catalog.invoke("accept")
            self.assertTrue(self.catalog.snapshot["selectionOpen"])
            self.assertFalse(self.catalog.snapshot["canAccept"])
            self.assertIn("original measured BN", self.catalog.snapshot["error"])
            self.assertEqual(self.catalog.chosenModel.rowCount(), 0)

        def test_unchecking_a_pinned_other_kind_removes_it_from_filtered_list(self):
            self.open_catalog()
            self.catalog.setParameter("showAllFiles", True)
            self.catalog.selectFile(str(self.p), True)
            self.catalog.setParameter("showAllFiles", False)
            self.assertIn(str(self.p), self.visible_paths())
            self.catalog.selectFile(str(self.p), False)
            self.assertEqual(self.visible_paths(), {str(path) for path in self.bn})

        def test_bn_header_cache_rechecks_changed_file(self):
            path = self.raw / 'candidate_BNbackground.csv'
            path.write_text('Vbg,Vtg,730\n0,0,1\n', encoding='utf-8')
            original_open = Path.open
            with patch.object(Path, 'open', autospec=True, side_effect=original_open) as opened:
                self.assertFalse(self.catalog._is_generated_bn(path))
                self.assertFalse(self.catalog._is_generated_bn(path))
                self.assertEqual(opened.call_count, 1)
                path.write_text('Vbg,Vtg,BNCalibrationVersion,730\n0,0,bn_new,1\n', encoding='utf-8')
                self.assertTrue(self.catalog._is_generated_bn(path))
                # write_text also opens the path; the second read is the last call.
                self.assertEqual(opened.call_count, 3)

        def test_metadata_inventory_search_and_multiple_selection_never_scan_spectra(self):
            with patch("core.drr_sources.discover_drr_sources", side_effect=AssertionError("Full experiment inspected")) as discover, \
                 patch("core.drr_sources.inspect_csv_gate", side_effect=AssertionError("CSV grid inspected")) as inspect, \
                 patch("core.drr_sources.inspect_csv_wavelength_center", side_effect=AssertionError("CSV axis inspected")) as axis, \
                 patch("core.drr_composite_background.is_composite_background", side_effect=AssertionError("CSV header inspected")) as header:
                self.open_catalog()
                self.assertEqual(self.visible_paths(), {str(path) for path in self.bn})
                self.assertEqual(self.catalog.groupsModel.rowCount(), 0)
                self.assertTrue(self.catalog.snapshot["backgroundSelection"])
                self.assertEqual(self.catalog.snapshot["acceptLabel"], "Use selected")
                self.catalog.setParameter("query", "repeat02")
                self.assertEqual(self.visible_paths(), {str(self.bn[1])})
                self.catalog.selectFile(str(self.bn[1]), True)
                self.assertEqual(set(self.catalog.snapshot["selected"]), {str(path) for path in self.bn})
                self.catalog.setParameter("query", "")
                self.catalog.setParameter("showAllFiles", True)
                self.assertTrue({str(self.p), str(self.n), str(self.measurement)} <= self.visible_paths())
                self.catalog.invoke("refresh")
                self.wait(lambda: not self.catalog.snapshot["busy"])
                discover.assert_not_called()
                inspect.assert_not_called()
                axis.assert_not_called()
                header.assert_not_called()
            self.assertEqual(self.background.draft.files, (self.portable(self.bn[0]),))
            self.assertEqual(self.applied, [])

        def test_reference_inventory_ignores_saved_history_and_non_csv_files(self):
            saved = self.root / "Processed Data" / "DRR"
            saved.mkdir(parents=True)
            (saved / "unrelated.metadata.json").write_text("{}", encoding="utf-8")
            (saved / "unrelated.dat").write_text("saved result", encoding="utf-8")
            (self.raw / "unrelated.dat").write_text("saved matrix", encoding="utf-8")
            with patch("ui_qt.quick.source_catalog._saved_drr_inventory",
                       side_effect=AssertionError("Reference picker inspected saved processing history")):
                inventory = self.catalog._source_inventory(str(self.root), "drr")
                self.open_catalog()
            self.assertEqual({row[0] for row in inventory},
                {self.portable(path) for path in (*self.bn, self.p, self.n, self.measurement)})
            self.assertTrue(all(row[0].endswith(".csv") for row in inventory))

        def test_reference_scan_resolves_each_regular_file_directory_once(self):
            paths = [*self.bn, self.p, self.n, self.measurement]
            original = Path.resolve
            resolved = []

            def track(path, *args, **kwargs):
                resolved.append(path)
                return original(path, *args, **kwargs)

            with patch.object(Path, "resolve", track):
                result = self.catalog._scan_catalog(str(self.root), "drr")
            self.assertEqual(set(resolved).intersection(paths), set())
            self.assertEqual(resolved.count(self.raw), 1)
            self.assertEqual({row["id"] for row in result["files"]}, {str(path) for path in paths})

        def test_reference_scan_resolves_leaf_aliases(self):
            target = self.csv("outside_Pbackground.csv", folder=self.base / "alternate")
            alias = self.raw / "linked_Pbackground.csv"
            try:
                alias.symlink_to(target)
            except (NotImplementedError, OSError) as error:
                self.skipTest(f"Filesystem symlinks unavailable: {error}")
            rows = self.catalog._scan_catalog(str(self.root), "drr")["files"]
            linked = next(row for row in rows if row["name"] == alias.name)
            self.assertEqual(linked["id"], str(target))

        def test_reopening_standalone_and_inline_reuses_catalog_without_rescanning(self):
            for inline in (False, True):
                with self.subTest(inline=inline):
                    chooser = BackgroundSourceCatalogBridge(settings=self.settings, inline=inline)
                    self.addCleanup(chooser.close)
                    open_selection = chooser.open_inline_selection if inline else chooser.open_selection
                    with patch.object(chooser, "_scan_catalog", wraps=chooser._scan_catalog) as scan:
                        # Normalize the experiment root before constructing
                        # canonical identities or comparing a retained scope.
                        open_selection(str(self.root / "Initial Data" / ".."), "bn", [str(self.bn[0])])
                        self.wait(lambda: not chooser.snapshot["busy"])
                        self.assertFalse(chooser.snapshot["error"])
                        self.assertEqual(scan.call_count, 1)
                        self.assertEqual({row["id"] for row in chooser.filesModel.rows},
                                         {str(path) for path in self.bn})
                        chooser.selectFile(str(self.bn[1]), True)
                        chooser.invoke("cancel")
                        with patch.object(chooser, "_source_inventory", wraps=chooser._source_inventory) as probe:
                            open_selection(str(self.root), "p", [str(self.p)])
                            self.assertFalse(chooser.snapshot["busy"])
                            self.assertEqual(chooser.snapshot["selected"], [str(self.p)])
                            self.assertEqual({row["id"] for row in chooser.filesModel.rows}, {str(self.p)})
                            self.wait(lambda: probe.call_count > 0 and not chooser._watch_probe_running)
                        self.assertEqual(scan.call_count, 1)
                        self.assertEqual(chooser.snapshot["folder"], str(self.root.resolve()))
                    chooser.invoke("cancel")

        def test_include_all_catalog_is_not_reused_for_default_reference_scope(self):
            outside = self.csv("outside_Pbackground.csv", folder=self.root / "Initial Data" / "PL")
            chooser = BackgroundSourceCatalogBridge(settings=self.settings, inline=True)
            self.addCleanup(chooser.close)
            chooser.open_inline_selection(str(self.root), "p", [])
            self.wait(lambda: not chooser.snapshot["busy"])
            self.assertNotIn(str(outside), {row["id"] for row in chooser.filesModel.rows})
            chooser.setParameter("includeAll", True)
            self.wait(lambda: not chooser.snapshot["busy"])
            self.assertIn(str(outside), {row["id"] for row in chooser.filesModel.rows})
            with patch.object(chooser, "_scan_catalog", wraps=chooser._scan_catalog) as scan:
                chooser.open_inline_selection(str(self.root), "p", [])
                self.wait(lambda: not chooser.snapshot["busy"])
                self.assertEqual(scan.call_count, 1)
            self.assertNotIn(str(outside), {row["id"] for row in chooser.filesModel.rows})

        def test_reopen_discovers_added_and_removed_references_without_writer_delay(self):
            for inline in (False, True):
                with self.subTest(inline=inline):
                    folder = self.raw / str(inline)
                    removed = self.csv("removed_BNbackground.csv", folder=folder)
                    chooser = BackgroundSourceCatalogBridge(settings=self.settings, inline=inline)
                    self.addCleanup(chooser.close)
                    edit = chooser.open_inline_selection if inline else chooser.open_selection
                    edit(str(self.root), "bn", [])
                    self.wait(lambda: not chooser.snapshot["busy"])
                    self.assertIn(str(removed), {row["id"] for row in chooser.filesModel.rows})
                    chooser.invoke("cancel")
                    removed.unlink()
                    added = self.csv("added_BNbackground.csv", folder=folder)
                    chooser._watch_settle_ms = 60_000
                    edit(str(self.root), "bn", [])
                    self.wait(lambda: not chooser.snapshot["busy"] and
                              str(added) in {row["id"] for row in chooser.filesModel.rows})
                    self.assertNotIn(str(removed), {row["id"] for row in chooser.filesModel.rows})

        def test_reopen_rechecks_a_replaced_bn_header_without_writer_delay(self):
            self.open_catalog()
            self.assertIn(str(self.bn[1]), self.visible_paths())
            self.catalog.invoke("cancel")
            self.bn[1].write_text("Vbg,Vtg,BNCalibrationVersion,730\n0,0,bn_new,1\n", encoding="utf-8")
            self.catalog._watch_settle_ms = 60_000
            self.open_catalog()
            self.wait(lambda: not self.catalog.snapshot["busy"] and str(self.bn[1]) not in self.visible_paths())
            self.assertIn(str(self.bn[0]), self.visible_paths())

        def test_cancel_discards_edits_and_accept_replaces_only_current_kind_draft(self):
            self.open_catalog()
            self.catalog.selectFile(str(self.bn[0]), False)
            self.catalog.selectFile(str(self.bn[1]), True)
            self.catalog.invoke("cancel")
            self.assertEqual(self.background.draft.files, (self.portable(self.bn[0]),))
            self.open_catalog()
            self.assertEqual(self.catalog.snapshot["selected"], [str(self.bn[0])])
            self.catalog.selectFile(str(self.bn[0]), False)
            self.catalog.selectFile(str(self.bn[1]), True)
            self.catalog.invoke("accept")
            self.assertFalse(self.catalog.snapshot["selectionOpen"])
            self.assertEqual(self.background.draft.files, (self.portable(self.bn[1]),))
            self.background.setChoice("kind", 1)
            self.open_catalog()
            self.assertEqual(self.visible_paths(), {str(self.p)})
            self.catalog.selectFile(str(self.p), True)
            self.catalog.invoke("accept")
            self.assertEqual(self.background.draft.kind, "p")
            self.assertEqual(self.background.draft.files, (self.portable(self.p),))
            self.background.setChoice("kind", 0)
            self.assertEqual(self.background.draft.files, (self.portable(self.bn[1]),))
            self.open_catalog()
            self.assertEqual(self.catalog.snapshot["selected"], [str(self.bn[1])])
            self.assertEqual(self.applied, [])

        def test_external_fallback_deduplicates_and_empty_clear_is_explicitly_accepted(self):
            self.open_catalog()
            self.catalog.invoke("browse")
            role, multiple = self.requested[-1]
            self.assertTrue(role.startswith("catalog:"))
            self.assertTrue(multiple)
            self.background.selectFiles(role, [QUrl.fromLocalFile(str(self.external)), str(self.bn[0]), str(self.external)])
            self.assertEqual(self.catalog.snapshot["selected"], [str(self.bn[0]), str(self.external)])
            self.assertEqual(self.background.draft.files, (self.portable(self.bn[0]),))
            self.catalog.invoke("accept")
            self.assertEqual(self.background.draft.files, (self.portable(self.bn[0]), str(self.external)))
            self.open_catalog()
            self.assertEqual(self.catalog.chosenModel.rowCount(), 2)
            self.catalog.invoke("clear")
            self.assertEqual(self.catalog.snapshot["selected"], [])
            self.assertTrue(self.catalog.snapshot["canAccept"])
            self.catalog.invoke("accept")
            self.assertEqual(self.background.draft.files, ())
            self.assertTrue(self.external.is_file())
            self.assertTrue(all(path.is_file() for path in self.bn))
            self.assertEqual(self.applied, [])

        def test_old_native_dialog_responses_cannot_edit_a_new_kind_or_closed_owner(self):
            self.open_catalog()
            self.catalog.invoke("browse")
            stale_role = self.requested[-1][0]
            self.background.setChoice("kind", 1)
            self.background.selectFiles(stale_role, [str(self.external)])
            self.assertEqual(self.background.draft.files, ())
            self.open_catalog()
            self.catalog.invoke("browse")
            current_role = self.requested[-1][0]
            self.assertNotEqual(stale_role, current_role)
            self.background.selectFiles(stale_role, [str(self.external)])
            self.assertEqual(self.catalog.snapshot["selected"], [])
            self.background.selectFiles(current_role, [QUrl.fromLocalFile(str(self.p))])
            self.assertEqual(self.catalog.snapshot["selected"], [str(self.p)])
            self.background.invoke("cancel")
            self.background.selectFiles(current_role, [str(self.n)])
            self.catalog.invoke("accept")
            self.assertEqual(self.background.draft.files, ())
            self.assertEqual(self.applied, [])

        def test_matched_pool_selection_invalidates_mapping_without_applying(self):
            self.background.setChoice("method", 1)
            self.background.selectFiles("background", [str(self.bn[0])])
            self.open_catalog()
            self.catalog.selectFile(str(self.bn[1]), True)
            self.catalog.invoke("accept")
            self.assertEqual(self.background.draft.bn_candidates, tuple(self.portable(path) for path in self.bn))
            self.assertIsNone(self.background.draft.bn_plan)
            self.assertFalse(self.background.draft.bn_warnings_acknowledged)
            self.background.setChoice("kind", 1)
            self.background.setChoice("kind", 0)
            self.assertEqual(self.background.snapshot["method"], "matched")
            self.assertEqual(self.background.snapshot["selectedCandidates"], [self.portable(path) for path in self.bn])
            self.open_catalog()
            self.assertEqual(set(self.catalog.snapshot["selected"]), {str(path) for path in self.bn})
            self.assertEqual(self.applied, [])

        def test_accepting_unchanged_selection_preserves_calibration_and_match_certificate(self):
            plan = SimpleNamespace(ready=True, rows=(), warnings=(), resolution=SimpleNamespace(assignments=()))
            calibration = {"certificate": "synthetic-current"}
            payload = {"eligible": True, "candidates": ()}
            self.background._draft = replace(self.background.draft, bn_candidates=(self.portable(self.bn[0]),),
                bn_plan=plan, calibration=calibration, bn_warnings_acknowledged=True)
            self.background._method = "matched"
            self.background._bn_payload = payload
            self.background._refresh()
            before = self.background.draft
            self.open_catalog()
            self.catalog.invoke("accept")
            self.assertIs(self.background.draft, before)
            self.assertIs(self.background.draft.bn_plan, plan)
            self.assertIs(self.background.draft.calibration, calibration)
            self.assertIs(self.background._bn_payload, payload)
            self.assertEqual(self.applied, [])

        def test_p_role_multiple_choices_are_validated_independently_of_n(self):
            self.background.setChoice("kind", 3)
            self.background.selectFiles("P", [str(self.p)])
            self.background.selectFiles("N", [str(self.n)])
            version = SimpleNamespace(version_id="current", number=1, created_at="2026-10-24T12:00:00Z",
                status="ready", status_reasons=())
            document = SimpleNamespace(sources=(), regions=())
            self.background._version, self.background._document = version, document
            self.background._refresh()
            self.open_catalog("choose-files:P")
            self.assertEqual(self.catalog.snapshot["selected"], [str(self.p)])
            self.assertEqual(self.visible_paths(), {str(self.p)})
            self.catalog.invoke("accept")
            self.assertIs(self.background._version, version)
            self.assertIs(self.background._document, document)
            self.open_catalog("choose-files:P")
            self.catalog.setParameter("showAllFiles", True)
            self.catalog.selectFile(str(self.n), True)
            self.assertEqual(self.catalog.snapshot["selected"], [str(self.p), str(self.n)])
            self.catalog.invoke("accept")
            self.assertEqual(self.background.snapshot["pFiles"], [self.portable(self.p)])
            self.assertEqual(self.background.snapshot["nFiles"], [self.portable(self.n)])
            self.assertIn("cannot be relabelled", self.background.snapshot["error"])
            self.open_catalog("choose-files:P")
            self.catalog.invoke("clear")
            self.assertTrue(self.catalog.snapshot["canAccept"])
            self.catalog.invoke("accept")
            self.assertEqual(self.background.snapshot["pFiles"], [])
            self.assertEqual(self.background.snapshot["nFiles"], [self.portable(self.n)])
            self.assertIsNone(self.background._version)
            self.assertIsNone(self.background._document)
            self.assertEqual(self.applied, [])

        def test_cancelled_inventory_cannot_replace_a_new_folder_session(self):
            from core.drr_inventory import drr_source_paths
            entered, release = Event(), Event()
            self.addCleanup(release.set)
            alternate = self.base / "second-experiment"
            alternate_file = self.csv("second_Pbackground.csv", folder=alternate / "Initial Data" / "REF")

            def delayed(folder, **kwargs):
                if Path(folder).resolve() == self.root.resolve():
                    entered.set()
                    if not release.wait(8):
                        raise AssertionError("Inventory test was not released")
                return drr_source_paths(folder, **kwargs)

            chooser = BackgroundSourceCatalogBridge(settings=self.settings)
            self.addCleanup(chooser.close)
            with patch("core.drr_inventory.drr_source_paths", side_effect=delayed):
                try:
                    chooser.open_selection(str(self.root), "bn", [str(self.bn[0])])
                    self.assertTrue(entered.wait(3))
                    chooser.invoke("cancel")
                    chooser.open_selection(str(alternate), "p", [str(alternate_file)])
                    release.set()
                    self.wait(lambda: not chooser.snapshot["busy"])
                finally:
                    release.set()
            self.assertEqual(chooser.snapshot["folder"], str(alternate.resolve()))
            self.assertEqual(chooser.snapshot["selected"], [str(alternate_file)])
            self.assertEqual({row["id"] for row in chooser.filesModel.rows}, {str(alternate_file)})

        def test_real_qml_selection_search_remove_clear_cancel_and_themes(self):
            self.open_catalog()
            engine = QQmlApplicationEngine()
            warnings = []
            engine.warnings.connect(lambda messages: warnings.extend(message.toString() for message in messages))
            engine.setInitialProperties(dict(bridge=self.catalog, paletteColors=quick_colors("light")))
            qml = Path(__file__).resolve().parents[1] / "ui_qt" / "quick" / "qml"
            engine.loadData(b'''import QtQuick
import QtQuick.Controls.Basic as Basic
Basic.ApplicationWindow {
    id: window
    required property var bridge
    required property var paletteColors
    readonly property var colors: paletteColors
    width: 1100; height: 780; visible: true
    color: colors.inset
    palette.window: colors.inset
    palette.windowText: colors.text
    palette.base: colors.control
    palette.text: colors.text
    palette.button: colors.control
    palette.buttonText: colors.text
    palette.highlight: colors.accent
    palette.highlightedText: colors.selectedText
    palette.placeholderText: colors.muted
    SourceCatalog {
        bridge: window.bridge; colors: window.colors
        parent: Basic.Overlay.overlay
        Component.onCompleted: open()
    }
}''', QUrl.fromLocalFile(str(qml / "background-source-catalog-test.qml")))
            self.assertTrue(engine.rootObjects(), "\n".join(warnings))
            window = engine.rootObjects()[0]
            wrappers = []

            def dispose():
                window.setVisible(False)
                engine.deleteLater()
                app.sendPostedEvents(None, QEvent.DeferredDelete)
                app.processEvents()
                wrappers.clear()
                self.assertFalse(warnings, "\n".join(warnings))

            self.addCleanup(dispose)

            def visual_items(parent):
                yield parent
                for child in parent.childItems():
                    yield from visual_items(child)

            def find(name):
                item = window.findChild(QObject, name)
                if item is None:
                    item = next((child for child in visual_items(window.contentItem()) if child.objectName() == name), None)
                self.assertIsNotNone(item, name)
                wrappers.append(item)
                return item

            def click(item):
                point = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
                QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, point)
                QTest.qWait(30)

            dialog = find("quick_source_catalog")
            self.wait(lambda: dialog.property("visible"))
            QTest.qWait(40)
            self.assertIn("BN", dialog.property("title"))
            self.assertEqual(find("source_catalog_load").property("text"), "Use selected")
            self.assertFalse(find("source_catalog_selection_actions").property("visible"))
            hidden_filters = {"Saved DAT results", "Unprocessed only", "Include backgrounds", "All experiment folders"}
            self.assertFalse([item for item in visual_items(window.contentItem())
                if item.property("text") in hidden_filters and item.isVisible()])
            click(find("source_catalog_show_all"))
            self.assertIn(str(self.measurement), self.visible_paths())
            click(find("source_catalog_show_all"))
            self.assertNotIn(str(self.measurement), self.visible_paths())
            search = find("source_catalog_search")
            search.forceActiveFocus()
            for character in "repeat02":
                QTest.keyClick(window, ord(character), Qt.NoModifier)
            self.wait(lambda: self.catalog.filesModel.rowCount() == 1)
            click(find("source_catalog_file_" + self.bn[1].name))
            self.assertEqual(set(self.catalog.snapshot["selected"]), {str(path) for path in self.bn})
            click(find("source_catalog_remove_" + self.bn[0].name))
            self.assertEqual(self.catalog.snapshot["selected"], [str(self.bn[1])])
            self.catalog.setParameter("query", "")
            QTest.mouseMove(window, QPointF(500, 700).toPoint())
            QTest.qWait(30)
            for mode in ("light", "dark", "high-contrast"):
                window.setProperty("paletteColors", quick_colors(mode))
                QTest.qWait(30)
                assert_text_selection_palette(self, window, quick_colors(mode))
                for name in ("source_catalog_files", "source_catalog_chosen", "source_catalog_load"):
                    item = find(name)
                    self.assertGreater(item.width(), 30, name)
                    self.assertGreater(item.height(), 20, name)
                image = window.grabWindow()
                self.assertFalse(image.isNull())
                capture = os.environ.get("DPTK_BACKGROUND_CATALOG_CAPTURE")
                if capture:
                    destination = Path(capture) / f"background-source-catalog-{mode}.png"
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    self.assertTrue(image.save(str(destination)))
            click(find("source_catalog_clear"))
            self.assertEqual(self.catalog.snapshot["selected"], [])
            self.assertTrue(find("source_catalog_load").property("enabled"))
            click(find("source_catalog_footer_close"))
            self.wait(lambda: not dialog.property("visible"))
            self.assertEqual(self.background.draft.files, (self.portable(self.bn[0]),))
            self.open_catalog()
            QMetaObject.invokeMethod(dialog, "open")
            self.wait(lambda: dialog.property("visible"))
            click(find("source_catalog_file_" + self.bn[1].name))
            click(find("source_catalog_load"))
            self.wait(lambda: not dialog.property("visible"))
            self.assertEqual(set(self.background.draft.files), {self.portable(path) for path in self.bn})
            self.assertEqual(self.applied, [])

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Cases)
    if "--qml-only" in sys.argv or "--catalog-only" in sys.argv:
        qml_only = "--qml-only" in sys.argv
        suite = unittest.TestSuite(case for case in suite
                                   if case._testMethodName.startswith("test_real_qml_") == qml_only)
        if not suite.countTestCases():
            raise AssertionError("Empty background catalog test group")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(f"BACKGROUND_CATALOG_TESTS={result.testsRun}")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    if "--isolated" in sys.argv:
        raise SystemExit(_isolated())
    unittest.main()
