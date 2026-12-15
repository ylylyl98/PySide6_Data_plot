"""Compare chooses coherent measurement groups in the shared source picker."""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import json
import unittest
from unittest.mock import patch

from PySide6.QtCore import QSettings
from PySide6.QtGui import QGuiApplication

import ui_qt.quick.source_catalog as source_catalog
from ui_qt.quick.source_catalog import SourceCatalogBridge, scan_catalog


CHANNELS = ("KK", "KKp", "KpK", "KpKp")
OPTIONS = dict(grouping=dict(power_tolerance_fraction=.05, in_k_angle=0., in_kp_angle=45., out_k_angle=0.,
    out_kp_angle=45., tolerance=15., rot1_is_output=False), vp=False, wanted=["KK", "KKp"], sourceFilter="pl")


class ComparePickerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="quick-compare-picker-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.folder = self.root / "experiment"
        self.folder.mkdir()
        self.samples = {}
        for sample in ("alpha", "beta"):
            self.samples[sample] = []
            for channel in CHANNELS:
                path = self.folder / f"{sample}_PL_{channel}.csv"
                path.write_text("Vbg,Vtg,Vbias,700\n0,0,0,1\n", encoding="utf-8")
                self.samples[sample].append(str(path))
        (self.folder / "alpha_REF_KK.csv").write_text("Vbg,Vtg,Vbias,700\n0,0,0,1\n", encoding="utf-8")
        self.cache = self.root / "cache" / "catalog.json"

    def wait(self, predicate, timeout=20):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                self.app.processEvents()
                return
            sleep(.005)
        raise AssertionError("Timed out waiting for the Compare picker")

    def group_for(self, catalog, sample):
        return next(group for group in catalog["groups"] if set(group["members"]) == set(self.samples[sample]))

    def test_scan_groups_channels_and_reuses_the_pl_inventory(self):
        scan_catalog(self.folder, "pl", cache_path=self.cache)
        with patch.object(source_catalog, "scan_catalog", wraps=source_catalog.scan_catalog) as scans:
            catalog = scan_catalog(self.folder, "cmp", cache_path=self.cache, compare_options=OPTIONS)
        # The Compare scan must read the inventory PL already cached.
        self.assertFalse(any(call.kwargs.get("_uncached") for call in scans.call_args_list))
        self.assertEqual(len(catalog["groups"]), 2)
        for sample in self.samples:
            group = self.group_for(catalog, sample)
            self.assertEqual(group["status"], "new")
            self.assertEqual(group["count"], 4)
            self.assertIn("KK, KKp, KpK, KpKp", group["name"])
            self.assertTrue(group["complete"])
        rows = {row["id"]: row for row in catalog["files"]}
        self.assertEqual({rows[path]["channel"] for path in self.samples["alpha"]}, set(CHANNELS))
        self.assertEqual(rows[str(self.folder / "alpha_REF_KK.csv")]["channel"], "")

    def test_saved_combination_marks_its_group_processed(self):
        saved = self.folder / "Processed Data" / "Compare"
        saved.mkdir(parents=True)
        mapping = dict(zip(CHANNELS, self.samples["alpha"]))
        (saved / "alpha.metadata.json").write_text(json.dumps(dict(operation="compare/KK",
            processing=dict(compare_source_mapping={key: mapping[key] for key in ("KK", "KKp")}))), encoding="utf-8")
        catalog = scan_catalog(self.folder, "cmp", cache_path=self.cache, compare_options=OPTIONS)
        self.assertEqual(self.group_for(catalog, "alpha")["status"], "processed")
        self.assertEqual(self.group_for(catalog, "beta")["status"], "new")

    def test_choosing_a_group_selects_exactly_its_files_and_accepts_them(self):
        bridge = SourceCatalogBridge(settings=QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat))
        self.addCleanup(bridge.close)
        accepted = []
        bridge.selectionAccepted.connect(lambda workflow, files: accepted.append((workflow, list(files))))
        bridge.openCompare(str(self.folder), [], OPTIONS)
        self.wait(lambda: bridge.snapshot["canAddGroup"])
        self.assertEqual(bridge.snapshot["workflow"], "cmp")
        self.assertEqual(len(bridge.groupsModel.rows), 2)
        # REF files stay out of the list while Compare filters to PL sources.
        self.assertNotIn("alpha_REF_KK.csv", {row["name"] for row in bridge.filesModel.rows})
        beta = self.group_for(bridge._catalog, "beta")
        with patch.object(bridge.groupsModel, "replace", wraps=bridge.groupsModel.replace) as rebuild:
            bridge.setParameter("selectedGroup", self.group_for(bridge._catalog, "alpha")["id"])
            bridge.setParameter("selectedGroup", beta["id"])
            rebuild.assert_not_called()
        self.assertEqual(sorted(bridge.snapshot["selected"]), sorted(self.samples["beta"]))
        self.assertEqual({row["id"] for row in bridge.filesModel.rows}, set(self.samples["beta"]))
        bridge.invoke("accept")
        self.assertEqual([(workflow, sorted(files)) for workflow, files in accepted], [("cmp", sorted(self.samples["beta"]))])

    def test_history_filter_narrows_groups_and_files(self):
        saved = self.folder / "Processed Data" / "Compare"
        saved.mkdir(parents=True)
        mapping = dict(zip(CHANNELS, self.samples["alpha"]))
        (saved / "alpha.metadata.json").write_text(json.dumps(dict(operation="compare/KK",
            processing=dict(compare_source_mapping={key: mapping[key] for key in ("KK", "KKp")}))), encoding="utf-8")
        bridge = SourceCatalogBridge(settings=QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat))
        self.addCleanup(bridge.close)
        bridge.openCompare(str(self.folder), [], OPTIONS)
        self.wait(lambda: bridge.snapshot["canAddGroup"])
        self.assertEqual(len(bridge.groupsModel.rows), 2)
        bridge.setParameter("compareStatus", "new")
        self.assertEqual([set(group["members"]) for group in bridge.groupsModel.rows], [set(self.samples["beta"])])
        self.assertEqual({row["id"] for row in bridge.filesModel.rows}, set(self.samples["beta"]))
        bridge.setParameter("compareStatus", "processed")
        self.assertEqual([set(group["members"]) for group in bridge.groupsModel.rows], [set(self.samples["alpha"])])
        bridge.setParameter("compareStatus", "all")
        self.assertEqual(len(bridge.groupsModel.rows), 2)

    def test_changed_angle_settings_regroup_without_reopening_the_folder(self):
        bridge = SourceCatalogBridge(settings=QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat))
        self.addCleanup(bridge.close)
        bridge.openCompare(str(self.folder), [], OPTIONS)
        self.wait(lambda: bridge.snapshot["canAddGroup"])
        generation = bridge._generation
        bridge.openCompare(str(self.folder), [], OPTIONS)
        self.app.processEvents()
        self.assertEqual(bridge._generation, generation)
        bridge.openCompare(str(self.folder), [], dict(OPTIONS, sourceFilter="all"))
        self.wait(lambda: bridge.snapshot["canAddGroup"])
        self.assertGreater(bridge._generation, generation)
        self.assertIn("alpha_REF_KK.csv", {row["name"] for row in bridge.filesModel.rows})


if __name__ == "__main__":
    unittest.main()
