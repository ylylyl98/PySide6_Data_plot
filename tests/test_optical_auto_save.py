"""PL maps and SHG images that are saved unattended, on synthetic measurements only."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import QSettings, QUrl
from PySide6.QtWidgets import QApplication

from core import measurement_kind as kinds
from core import optical_auto as auto
from core.drr_run_records import IN_PROGRESS
from core.measurement_review import list_folder
from ui_qt.quick.optical_auto_process import load as load_automatic
from tests.measurement_record_helpers import gate_run, motion_run

NAME = "YZ900_p1_3.6KPL_5uW_660nm_730nmc_TGonly"
PLAIN = "YZ900_p1_3.6KPL_730nmc_0.2sx10_{}_PIXIS"


class Case(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "YZ900"
        self.root.mkdir()
        self.out = self.root / "Processed Data" / "PL"

    def survey(self, since=0., **options):
        found = auto.survey(self.root, since={"PL": since}, **options)
        return found.item and found.item.path.name, dict((Path(n).stem, why) for n, why, _ in found.skipped)


class SurveyTests(Case):
    def test_complete_maps_oldest_first_and_only_after_the_switch(self):
        new, = gate_run(self.root, [NAME], laser=660.)
        old, = gate_run(self.root, [NAME + "_old"], laser=660., hours_ago=5.)
        self.assertEqual(self.survey(), (old.name, {}))
        self.assertEqual(self.survey(time() - 4 * 3600), (new.name, {}))
        # A copy or a touch renews only the time of the file, not the end of its measurement.
        os.utime(new)
        os.utime(old)
        self.assertEqual(self.survey(time() - 3600), (None, {}))

    def test_reasons_against_an_image(self):
        gate_run(self.root, [PLAIN.format(x) for x in ("TGonly", "BNbackground")])
        gate_run(self.root, ["YZ900_p2_3.6KREF_730nmc_TGonly"], hours_ago=3.)
        gate_run(self.root, ["YZ900_p3_730nmc_TGonly"], laser=660., hours_ago=4.)
        cut = "YZ900_p4_3.6KPL_660nm_730nmc_TGonly"
        gate_run(self.root, [cut], laser=660., hours_ago=5., status="cancelled", stopped=(cut, 9))
        item, reasons = self.survey()
        self.assertIsNone(item)
        self.assertIn(kinds.LOOKS_REFLECTED, reasons.pop(PLAIN.format("TGonly")))
        self.assertIn("filename does not", reasons.pop("YZ900_p3_730nmc_TGonly"))
        self.assertIn("was stopped after 9 of 21 points", reasons.pop(cut))
        self.assertEqual(reasons, {})   # A name that says REF belongs to DR/R alone.

    def test_a_file_without_laser_waits_until_no_background_can_follow(self):
        first, last = (PLAIN.format(x) for x in ("TGonly", "BGonly"))
        options = dict(stopped=(last, 9), hours_ago=.02)
        gate_run(self.root, [first, last], status="running", **options)
        item, reasons = self.survey()
        self.assertIsNone(item)
        self.assertEqual(reasons[first], kinds.WAITS_FOR_RUN)
        self.assertLessEqual(set(reasons.values()) - {kinds.WAITS_FOR_RUN}, {IN_PROGRESS, *(r for r in reasons.values() if "9 of 21" in r)})
        gate_run(self.root, [first, last], status="cancelled", **options)
        self.assertEqual(self.survey()[0], first + ".csv")

    def test_unattended_and_manual_results_are_known(self):
        path, = gate_run(self.root, [NAME], laser=660.)
        item = auto.survey(self.root, since={"PL": 0.}).item
        self.out.mkdir(parents=True)
        auto._remember(item, [self.out / "a.png"])
        self.assertEqual(self.survey(), (None, {}))   # Its results do not exist: a person deleted them.
        os.utime(path, (time() - 60,) * 2)
        self.assertEqual(self.survey(), (None, {}))
        auto._ledger(self.root).unlink()
        payload = dict(operation="PL", created_utc="2000-01-01T00:00:00+00:00", sources=[dict(name=item.name)])
        saved = self.out / "old_linear.metadata.json"
        saved.write_text(json.dumps(payload), encoding="utf-8")
        self.assertEqual(self.survey()[0], path.name)   # That result belongs to an earlier measurement of this name.
        saved.write_text(json.dumps({**payload, "created_utc": "2100-01-01T00:00:00+00:00"}), encoding="utf-8")
        self.assertEqual(self.survey(), (None, {}))

    def test_a_damaged_record_stops_and_stays(self):
        gate_run(self.root, [NAME], laser=660.)
        path = auto._ledger(self.root)
        path.parent.mkdir()
        path.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Cannot read"):
            self.survey()
        self.assertEqual(path.read_text(encoding="utf-8"), "{")

    def test_nothing_is_opened_without_a_new_file(self):
        gate_run(self.root, [NAME], laser=660.)
        with patch("core.measurement_review.open_folder", side_effect=AssertionError("opened")):
            found = auto.survey(self.root, since={"PL": time()})
        self.assertEqual(found.token, list_folder(self.root))

    def test_the_lock_does_not_make_the_sample_look_like_reflection(self):
        lease, other = auto.Lease(), auto.Lease()
        self.addCleanup(lease.release)
        self.assertTrue(lease.hold(self.root, create=True))
        self.assertFalse(other.hold(self.root, create=True))
        self.assertFalse((self.root / "Processed Data" / "DRR").exists())


class SavingTests(Case):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])   # Other tests in this process need widgets.

    def bridge(self, **values):
        from ui_qt.quick.application_bridge import QuickApplicationBridge
        settings = QSettings(str(self.root.parent / "settings.ini"), QSettings.IniFormat)
        for key, value in {"drr/auto_save": False, "pl/auto_save": True, "pl/auto_save_since": 0., "shg/auto_save": False, **values}.items():
            settings.setValue(key, value)
        bridge = QuickApplicationBridge(settings=settings)
        bridge._optical_timer.stop()

        def close():
            bridge.close()
            self.app.processEvents()
        self.addCleanup(close)
        bridge._folder = str(self.root)
        return bridge

    def wait(self, check, timeout=60):
        end = monotonic() + timeout
        while monotonic() < end:
            self.app.processEvents()
            if check():
                return
            sleep(.01)
        self.fail("It did not finish")

    def settle(self, bridge):
        bridge._optical_tick()
        self.wait(lambda: bridge._optical_job is None)

    def files(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def metadata(self):
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.out.glob("*.metadata.json"))]

    def test_every_csv_gets_its_maps_once_without_touching_a_page(self):
        first, = gate_run(self.root, [NAME], laser=660.)
        gate_run(self.root, [NAME + "_001"], laser=660., hours_ago=1.)
        before = self.files()
        bridge = self.bridge()
        self.app.processEvents()
        refreshed, shown, log = [], [], list(bridge._log)
        bridge.snapshotChanged.connect(lambda: refreshed.append(1))
        bridge.opticalAutoChanged.connect(lambda: shown.append(bridge.plAutoSave["text"]))
        self.settle(bridge)
        after = self.files()
        self.assertEqual({k: v for k, v in after.items() if k in before}, before)
        new = sorted(Path(x).name for x in after if x not in before)
        self.assertEqual([x for x in new if x.endswith(".png")], [f"{NAME}{x}_PL_{y}.png" for x in ("_001", "") for y in ("linear", "log")])
        self.assertEqual(len(new), 2 * 4 + 2, new)   # two PNGs, DAT and metadata each, the record and the lock
        self.assertEqual((refreshed, bridge._log), ([], log))
        self.assertIn(f"Saved PL, Linear and Log: {first.name}", shown)
        for payload in self.metadata():
            self.assertEqual(payload["measured_with"], {"excitation_nm": 660.})
            self.assertEqual(payload["saved_by"], "Auto Save")
            self.assertNotIn("pl_display_save_pending", payload)
            self.assertTrue(all((self.out / name).is_file() for name in payload["outputs"]))
        self.settle(bridge)
        for path in self.out.iterdir():
            path.unlink()
        self.settle(bridge)
        self.assertEqual(list(self.out.iterdir()), [])   # Deleted results stay deleted.

    def test_saving_does_not_list_the_measurements_again(self):
        gate_run(self.root, [NAME], laser=660.)
        motion_run(self.root, "YZ900_ref_7mW900nm_hwpIN_450nmc_a", pattern=8)
        from ui_qt.quick.source_catalog import SourceCatalogBridge, _catalog_inventory
        before = {name: _catalog_inventory(self.root, name, True) for name in ("drr", "megasweep")}
        settings = QSettings(str(self.root.parent / "lists.ini"), QSettings.Format.IniFormat)
        lists, seen = {}, []
        for workflow in ("pl", "cmp", "drr"):
            catalog = lists[workflow] = SourceCatalogBridge(settings=settings)
            self.addCleanup(catalog.close)
            catalog.open(workflow, str(self.root), [], False)
            self.wait(lambda: not catalog._busy)
            catalog.snapshotChanged.connect(lambda c=catalog, w=workflow: seen.append((w, "busy")) if c.snapshot["busy"] else None)
            catalog.statusMessage.connect(lambda text, w=workflow: seen.append((w, text)))
            for signal in ("modelAboutToBeReset", "rowsInserted", "rowsRemoved"):
                getattr(catalog.filesModel, signal).connect(lambda *_, w=workflow, s=signal: seen.append((w, s)))
        scans = lists["drr"]._generation
        self.settle(self.bridge(**{"shg/auto_save": True, "shg/auto_save_since": 0.}))
        self.assertTrue(self.metadata() and self.packages())
        for catalog in lists.values():
            catalog._directory_changed(str(self.root))
        until = monotonic() + 1.5
        self.wait(lambda: monotonic() > until and not any(x._busy or x._watch_probe_running for x in lists.values()))
        # Results change no other list. PL and Compare read them without a busy state or a moved row.
        self.assertEqual({name: _catalog_inventory(self.root, name, True) for name in before}, before)
        self.assertEqual((lists["drr"]._generation, seen), (scans, []))
        row, = (x for x in lists["pl"]._catalog["files"] if x["name"] == NAME + ".csv")
        self.assertEqual(row["status"], "processed")

    def test_display_and_files_equal_a_manual_save(self):
        path, = gate_run(self.root, [NAME], laser=660.)
        bridge = self.bridge()
        self.settle(bridge)
        automatic = {p.name: p.read_bytes() for p in self.out.iterdir()}
        shutil.rmtree(self.out)
        bridge.selectFiles([QUrl.fromLocalFile(str(path))])
        self.wait(lambda: not bridge._busy and bridge._cube is not None)
        manual = bridge._pl_export_request()()
        for output in manual.values():
            self.assertEqual(automatic[output.name], output.read_bytes(), output.name)
        # The saved DAT opens with its own display, like one that was saved by hand.
        payload = json.loads(automatic[manual["dat"].with_suffix(".metadata.json").name])
        self.assertEqual(payload["pl_display"], self.metadata()[0]["pl_display"])
        self.assertEqual(payload["pl_display_output"], self.metadata()[0]["pl_display_output"])

    def test_images_are_turbo_whatever_the_page_remembers(self):
        from core.report.catalog import collect
        path, = gate_run(self.root, [NAME], laser=660.)
        remembered = {"pl/display/preferred_cmap": "RdBu_r"}
        page = self.bridge(**remembered)
        page.selectFiles([QUrl.fromLocalFile(str(path))])
        self.wait(lambda: not page._busy and page._cube is not None)
        page._pl_export_request()()   # By hand it is saved as it is shown.
        by_hand, = self.metadata()
        self.assertEqual({by_hand["plot"][x]["cmap"] for x in ("linear", "log")}, {"RdBu_r"})
        old, reported = self.files(), collect(self.root)
        bridge = self.bridge(**remembered)
        self.settle(bridge)
        self.assertEqual({k: v for k, v in self.files().items() if k in old}, old)
        self.assertEqual(collect(self.root), reported)   # Nothing that was saved before is made again.
        path.write_bytes(path.read_bytes())   # The same file measured again.
        later = time() + 60
        os.utime(path, (later, later))
        from core.optical_auto import Item
        info = path.stat()
        item = Item(self.root, path, info.st_size, info.st_mtime_ns, later, 660., written=later)
        bridge._optical_save(item, load_automatic(self.root, path), "")
        self.wait(lambda: bridge._optical_job is None)
        new = [p for p in self.metadata() if p.get("saved_by") == "Auto Save"]
        self.assertEqual(len(new), 1)
        self.assertEqual({new[0]["plot"][x]["cmap"] for x in ("linear", "log")}, {"turbo"})
        self.assertEqual(new[0]["pl_display"]["values"]["cmap"], "turbo")
        self.assertEqual(bridge.settings.value("pl/display/preferred_cmap"), "RdBu_r")

    def test_a_name_taken_meanwhile_is_never_replaced(self):
        from core import export
        gate_run(self.root, [NAME], laser=660.)
        real, taken = export._promote, []

        def promote(temporary, path, exclusive):
            if not taken and path.name.endswith("_log.png") and path.parent == self.out:
                taken.append(path)
                path.write_bytes(b"by hand")
            return real(temporary, path, exclusive)
        with patch.object(export, "_promote", promote):
            self.settle(self.bridge())
        self.assertEqual(taken[0].read_bytes(), b"by hand")
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), sorted(
            [taken[0].name, *(f"{NAME}_PL_01_{x}" for x in ("linear.dat", "linear.metadata.json", "linear.png", "log.png"))]))
        self.assertEqual(list((self.root / "Processed Data").glob(".pl-export-*")), [])

    def test_failure_is_shown_and_tried_again_later(self):
        path, = gate_run(self.root, [NAME], laser=660.)
        bridge = self.bridge()
        with patch("core.export._save_heatmap_png", side_effect=OSError("disk full")):
            self.settle(bridge)
            self.assertIn("disk full", bridge.plAutoSave["first"])
            self.assertEqual(bridge.plAutoSaveDetails()[0]["file"], f"Initial Data/PL/{path.name}")
        self.settle(bridge)
        self.assertFalse(list(self.out.glob("*")))
        bridge._optical_postponed = {k: (stamp, 0.) for k, (stamp, _) in bridge._optical_postponed.items()}
        bridge._optical_states.clear()
        self.settle(bridge)
        self.assertEqual((len(list(self.out.glob("*.png"))), bridge.plAutoSave["skipped"]), (2, 0))

    def test_another_window_saves(self):
        gate_run(self.root, [NAME], laser=660.)
        other = auto.Lease()
        self.assertTrue(other.hold(self.root, create=True))
        bridge = self.bridge()
        self.settle(bridge)
        self.assertIn("Another DPTK window", bridge.plAutoSave["text"])
        other.release()
        self.settle(bridge)
        self.assertEqual(len(list(self.out.glob("*.png"))), 2)

    def test_switch_is_on_at_first_and_starts_from_now(self):
        gate_run(self.root, [NAME], laser=660.)
        bridge = self.bridge()
        for key in ("pl/auto_save", "pl/auto_save_since"):
            bridge.settings.remove(key)
        bridge._optical_init()
        bridge._optical_timer.stop()
        self.settle(bridge)
        self.assertTrue(bridge.plAutoSave["enabled"])
        self.assertFalse(self.out.exists())
        bridge.settings.setValue("pl/auto_save_since", 0.)
        bridge.setParameter("plAutoSave", False)
        self.assertFalse(bridge.plAutoSave["enabled"])
        self.settle(bridge)
        self.assertFalse(self.out.exists())
        bridge.setParameter("plAutoSave", True)
        self.assertGreater(bridge._optical_since("PL"), time() - 60)
        self.assertFalse(bridge.settings.value("drr/auto_save", type=bool))

    def test_linear_and_log_share_one_card_with_the_recorded_light(self):
        from core.report.catalog import collect
        gate_run(self.root, ["YZ900_p1_3.6KPL_730nmc_TGonly"], laser=660.)
        self.settle(self.bridge())
        entries = collect(self.root)
        self.assertEqual({e["product"] for e in entries}, {"Linear", "Log"})
        self.assertEqual(len({e["view_group"] for e in entries}), 1)
        self.assertTrue(entries[0]["view_group"])

    def shg(self, **values):
        bridge = self.bridge(**{"pl/auto_save": False, "shg/auto_save": True, "shg/auto_save_since": 0., **values})
        self.settle(bridge)
        return bridge

    def packages(self):
        return sorted((self.root / "Processed Data" / "SHG").glob("*"))

    def test_shg_images_equal_a_manual_save_and_touch_no_page(self):
        from ui_qt.quick.shg_bridge import ShgBridge
        path = motion_run(self.root, "YZ900_ref_7mW900nm_hwpIN_450nmc_a", pattern=8)
        raw = self.files()
        bridge = self.bridge(**{"pl/auto_save": False, "shg/auto_save": True, "shg/auto_save_since": 0.})
        self.app.processEvents()
        refreshed, log = [], list(bridge._log)
        bridge.snapshotChanged.connect(lambda: refreshed.append(1))
        self.settle(bridge)
        self.assertEqual((refreshed, bridge._log), ([], log))
        self.assertEqual({k: v for k, v in self.files().items() if k in raw}, raw)
        self.assertEqual(bridge.shgAutoSave["text"], f"Saved SHG images: {path.name}")
        automatic, = self.packages()
        page = ShgBridge(settings=bridge.settings)
        self.addCleanup(page.close)
        page.setExperimentFolder(str(self.root))
        page.openFiles("single", [QUrl.fromLocalFile(str(path))])
        self.wait(lambda: page.snapshot["canExport"])
        page.invoke("export")
        self.wait(lambda: page._result_paths)
        manual, = set(self.packages()) - {automatic}
        for name in ("shg_angular.png", "shg_polar.png"):
            self.assertEqual((automatic / name).read_bytes(), (manual / name).read_bytes(), name)
        a, b = (json.loads((x / "analysis_settings.json").read_text(encoding="utf-8")) for x in (automatic, manual))
        self.assertEqual(a.pop("saved_by"), "Auto Save")
        for payload in (a, b):
            payload.pop("created_utc"), payload.pop("package")
        self.assertEqual(a, b)
        self.settle(bridge)
        self.assertEqual(len(self.packages()), 2)

    def test_saved_images_are_published_with_their_conditions(self):
        from core.report import automatic, nas
        from core.report.library import ReportLibrary
        from tests.test_report_automatic import AutomaticReportTests
        base = self.root.parent
        share = base / "NAS" / "_dptk_reports"
        share.mkdir(parents=True)
        gate_run(self.root, [NAME], laser=660.)
        motion_run(self.root, "YZ900_p1_7mW900nm_hwpIN_450nmc_a", pattern=8)
        self.settle(self.shg(**{"pl/auto_save": True}))
        # A report starts with the first DR/R result. PL and SHG join it.
        AutomaticReportTests.save(SimpleNamespace(color=0), self.root, "YZ900_p1_1.67KREF_760nmc_0.08sx25_TGonly_PIXIS")
        library = ReportLibrary(base / "links" / "report-links.json")
        automatic.set_folders(library, nas=share, data=[base])
        report, *_ = automatic.create(library, self.root)
        nas.configure(library.path, report.id, share / "YZ900")
        nas.sync_report(library.path, report.id)
        figures = json.loads((share / "YZ900" / "report.json").read_text(encoding="utf-8"))["figures"]
        figures = [f for f in figures if f["workflow"] != "DRR"]
        rows = {f["product"]: f for f in figures}
        self.assertEqual((len(figures), sorted(rows)), (4, ["Angular", "Linear", "Log", "Polar"]))
        for a, b in (("Linear", "Log"), ("Angular", "Polar")):
            self.assertEqual(rows[a]["card"], rows[b]["card"])
        self.assertNotEqual(rows["Linear"]["card"], rows["Polar"]["card"])
        for name in ("Linear", "Log"):
            self.assertEqual([rows[name].get(k) for k in ("workflow", "excitation_nm", "excitation_power_uw", "fixed_bg_v", "fixed_tg_v")],
                             ["PL", 660, 5, 0, None])
        for name in ("Angular", "Polar"):
            self.assertEqual([rows[name].get(k) for k in ("workflow", "excitation_nm", "excitation_power_uw", "shg_missing_points")],
                             ["SHG", 900, 7000, 0])
            self.assertGreater(rows[name]["shg_planned_points"], 0)
            version, = rows[name]["versions"]
            self.assertEqual((version["shg_fit_status"], version["shg_angle_multiplier"]), ("ok", 2))
            self.assertTrue(0 <= version["shg_xc_deg"] < 90)
        for figure in figures:
            for version in figure["versions"]:
                self.assertTrue((share / "YZ900" / version["src"]).is_file())

    def test_shg_without_a_reliable_angle_still_gets_its_images(self):
        path = motion_run(self.root, "YZ900_900nm_450nmc_weak", amplitude=0.)
        bridge = self.shg()
        package, = self.packages()
        self.assertTrue((package / "shg_angular.png").is_file() and (package / "shg_polar.png").is_file())
        self.assertIsNone(json.loads((package / "analysis_settings.json").read_text(encoding="utf-8"))["angular_fit"])
        self.assertEqual(bridge.shgAutoSave["text"], f"Saved SHG images without an angle: {path.name}")

    def test_sweeps_are_never_paired_and_a_comparison_replaces_none(self):
        from core.shg_settings import ShgFitSettings, ShgSettings
        from ui_qt.quick.shg_workflow import ShgRequest, export_shg, load_shg
        pair = [motion_run(self.root, f"YZ900_{x}_7mW900nm_450nmc") for x in ("ref", "sample")]
        settings = ShgSettings(automatic_window=True, automatic_multiplier=True, protect_peak=True)
        export_shg(load_shg(ShgRequest(str(self.root), "compare", tuple(zip(("reference", "sample"), map(str, pair))), settings, ShgFitSettings())))
        self.shg()
        modes = sorted(json.loads((p / "analysis_settings.json").read_text(encoding="utf-8"))["mode"] for p in self.packages())
        self.assertEqual(modes, ["SHG Compare / Twist Angle", "SHG Processing", "SHG Processing"])

    def test_shg_and_pl_have_their_own_switches_and_reasons(self):
        gate_run(self.root, [NAME], laser=660.)
        motion_run(self.root, "YZ900_900nm_450nmc_x")
        short = motion_run(self.root, "YZ900_900nm_450nmc_short", angles=[0., 2., 4., 6., 8., 10.])
        bridge = self.shg()
        self.assertFalse(self.out.exists())
        self.assertEqual(len(self.packages()), 1)
        self.assertIn(short.name, bridge.shgAutoSave["first"])
        self.assertIn("turned only 10°", bridge.shgAutoSaveDetails()[0]["reason"])
        self.assertEqual((bridge.plAutoSave["enabled"], bridge.plAutoSaveDetails()), (False, []))
        bridge.setParameter("shgAutoSave", False)
        bridge.setParameter("plAutoSave", True)
        bridge.settings.setValue("pl/auto_save_since", 0.)
        motion_run(self.root, "YZ900_900nm_450nmc_y")
        self.settle(bridge)
        self.assertEqual((len(list(self.out.glob("*.png"))), len(self.packages())), (2, 1))
        bridge.setParameter("shgAutoSave", True)   # Only what is measured from now on.
        self.settle(bridge)
        self.assertEqual(len(self.packages()), 1)

    def test_both_shg_images_share_one_card(self):
        from core.report.other import workflow_figures
        motion_run(self.root, "YZ900_900nm_450nmc_x")
        self.shg()
        package, = self.packages()
        figures = list(workflow_figures(self.root, list(package.glob("*.png")), "shg"))
        self.assertEqual({f["product"] for f in figures}, {"Angular", "Polar"})
        self.assertEqual(len({f["_view_group"] for f in figures}), 1)


if __name__ == "__main__":
    unittest.main()
