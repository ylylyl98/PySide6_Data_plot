from concurrent.futures import Future
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from core.report import watch as watcher
from core.report.library import ReportLibrary
from core.report.project import Report


class ReportWatchTests(unittest.TestCase):
    session = "a" * 32

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.root = self.folder / "YZ98001"
        self.root.mkdir()
        self.png = self.root / "Processed Data" / "SHG" / "shg_polar.png"
        self.out = self.root / "Reports"
        self.out.mkdir()
        self.config = self.folder / "report-links.json"
        self.marker = self.folder / watcher.MARKER_NAME
        self.disabled = self.folder / watcher.DISABLED_NAME
        self.status = self.folder / watcher.STATUS_NAME
        self.marker.write_text(self.session + "\n", encoding="utf-8")
        self.now = 0

    def configure(self, **reports):
        self.config.write_text(json.dumps(dict(port=63807, figures={}, reports={
            rid: dict(root=str(self.root), output=str(self.out), device=rid, title=rid, auto=auto)
            for rid, auto in reports.items()})), encoding="utf-8")

    def export(self):
        self.png.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (40, 40), "red").save(self.png)

    def simulate(self, events, end):
        def sleep(duration):
            self.now += duration
            self.assertLessEqual(self.now, end, "Watcher failed to stop")
            if self.now in events:
                events[self.now]()
            if self.now == end:
                self.marker.unlink(missing_ok=True)

        with patch.object(watcher, "time") as clock:
            clock.monotonic.side_effect = lambda: self.now
            clock.sleep.side_effect = sleep
            self.assertEqual(watcher.watch(self.config, self.session), 0)

    def enable_nas(self, *reports):
        config = json.loads(self.config.read_bytes())
        for rid in reports:
            config["reports"][rid]["nas"] = {"directory": str(self.folder / "unused-nas")}
        self.config.write_text(json.dumps(config), encoding="utf-8")

    def catalog(self, rid):
        catalog = self.out / f"{rid} Report.assets" / "catalog.json"
        catalog.parent.mkdir(exist_ok=True)
        catalog.write_text("{}", encoding="utf-8")
        return catalog

    def simulate_nas(self, events, end, sync, background=None):
        def immediate(operation):
            result = Future()
            try:
                result.set_result(operation())
            except Exception as exc:
                result.set_exception(exc)
            return result

        with (patch.dict(sys.modules, {"core.report.nas": SimpleNamespace(sync_report=sync)}),
              patch.object(watcher, "_background", side_effect=background or immediate)):
            self.simulate(events, end)

    def test_session_rotation_disabled_and_missing_marker(self):
        self.configure(one=True)
        self.export()
        with patch.object(ReportLibrary, "run") as run:
            self.simulate({2: lambda: self.marker.write_text("b" * 32, encoding="utf-8")}, 30)
            self.assertEqual(self.now, 2)
            self.marker.write_text(self.session, encoding="utf-8")
            self.simulate({4: self.disabled.touch}, 30)
            self.assertEqual(self.now, 4)
            self.disabled.unlink()
            self.marker.unlink()
            self.simulate({}, 30)
            self.assertEqual(self.now, 4)
            run.assert_not_called()
        self.assertFalse(self.status.exists())

    def test_detached_supervisor_restarts_a_crashed_worker_then_stops_on_clean_exit(self):
        crashed, second_crash, clean = [Mock(exitcode=code) for code in (1, -9, 0)]
        with (patch("multiprocessing.get_context") as context,
              patch.object(watcher.time, "sleep") as sleep):
            create = context.return_value.Process
            create.side_effect = [crashed, second_crash, clean]
            self.assertEqual(watcher.supervise(self.config, self.session), 0)
            context.assert_called_once_with("spawn")
            self.assertEqual(create.call_count, 3)
            create.assert_called_with(target=watcher._watch_worker, args=(self.config, self.session))
            self.assertEqual(sleep.call_count, 15)
        for worker in (crashed, second_crash, clean):
            worker.start.assert_called_once()
            worker.join.assert_called_once()
            worker.close.assert_called_once()

    def test_detached_supervisor_does_not_restart_a_revoked_session(self):
        for revoke in (self.disabled.touch, lambda: self.marker.write_text("b" * 32, encoding="utf-8")):
            with self.subTest(revoke=revoke):
                self.marker.write_text(self.session, encoding="utf-8")
                self.disabled.unlink(missing_ok=True)
                with (patch("multiprocessing.get_context") as context,
                      patch.object(watcher.time, "sleep", side_effect=lambda _: revoke())):
                    create = context.return_value.Process
                    create.return_value.exitcode = 1
                    self.assertEqual(watcher.supervise(self.config, self.session), 0)
                    create.assert_called_once()

    def test_real_library_picks_up_first_export(self):
        report, _, _ = ReportLibrary(self.config).run(
            "link", "", dict(root=str(self.root), output=str(self.out), device="YZ98001"))
        self.assertFalse(report.data["figures"])
        self.simulate({1: self.export}, 61)
        updated = Report(self.out, "YZ98001")
        self.assertEqual(len(updated.data["figures"]), 1)
        self.assertIn("SHG", updated.html.read_text(encoding="utf-8"))
        self.assertTrue(json.loads(self.status.read_bytes())["reports"][report.id]["last_success_utc"])

    def test_stability_shared_scan_and_no_feedback(self):
        self.configure(a=True, b=True, off=False)
        self.export()
        runs = []

        def unrelated():
            (self.out / "layout.json").write_text("{}", encoding="utf-8")
            (self.out / "report.png").touch()
            (self.png.parent / ".staged.png").touch()
            (self.png.parent / "ignored.txt").touch()
            (self.root / "Initial Data").mkdir()
            (self.root / "Initial Data" / "raw.dat").touch()

        with (patch.object(ReportLibrary, "run", side_effect=lambda *args: runs.append((self.now, *args))),
              patch.object(watcher, "_signature", wraps=watcher._signature) as scan,
              patch.object(watcher, "write", wraps=watcher.write) as write):
            self.simulate({21: lambda: self.png.write_bytes(b"partial"),
                           41: lambda: self.png.write_bytes(b"complete"),
                           81: unrelated}, 121)
            self.assertEqual(scan.call_count, 7)
            self.assertEqual(write.call_count, 2)
        self.assertEqual(runs, [(t, "startup", rid, {}) for t in (20, 80) for rid in ("a", "b")])

    def test_auto_switch_and_backoff_are_per_report(self):
        self.export()
        self.configure(a=True, b=False)
        runs = []
        snapshots = []

        def startup(action, rid, payload):
            runs.append((self.now, rid))
            if rid == "a" and self.now < 200:
                raise PermissionError(13, "sensitive name")

        with patch.object(ReportLibrary, "run", side_effect=startup):
            self.simulate({21: lambda: snapshots.append(self.status.read_bytes()),
                           22: lambda: self.configure(a=True, b=True)}, 221)
        self.assertEqual(runs, [(20, "a"), (60, "b"), (80, "a"), (200, "a")])
        self.assertNotIn(b"sensitive", snapshots[0])
        self.assertNotIn(b"YZ98001", snapshots[0])
        self.assertEqual(json.loads(snapshots[0])["reports"]["a"]["error"], "PermissionError (13)")
        self.assertEqual(json.loads(self.status.read_bytes())["reports"]["a"]["error"], "")

    def test_export_links_are_ignored(self):
        self.configure(a=True)
        self.png.parent.mkdir(parents=True)
        (self.out / "outside.png").touch()
        link = self.png.parent / "linked"
        if os.name == "nt":
            # Unlike a Windows symlink, a junction needs no special privilege.
            from _winapi import CreateJunction
            CreateJunction(str(self.out), str(link))
        else:
            link.symlink_to(self.out, target_is_directory=True)
        with patch.object(ReportLibrary, "run") as run:
            self.simulate({}, 61)
            run.assert_not_called()

    def test_missing_report_folder_is_not_recreated(self):
        self.export()
        self.configure(a=True)
        self.out.rmdir()
        snapshots = []

        def restore():
            snapshots.append(json.loads(self.status.read_bytes())["reports"]["a"]["error"])
            self.assertFalse(self.out.exists())
            self.out.mkdir()

        with patch.object(ReportLibrary, "run") as run:
            self.simulate({41: restore}, 101)
            run.assert_called_once_with("startup", "a", {})
        self.assertEqual(snapshots, ["FileNotFoundError"])
        self.assertEqual(json.loads(self.status.read_bytes())["reports"]["a"]["error"], "")

    def test_nas_catches_up_and_follows_catalog_without_export_changes(self):
        self.configure(a=True, off=False, local=True)
        self.enable_nas("a", "off")
        catalog = self.catalog("a")
        self.catalog("off")
        self.catalog("local")
        uploads = []

        def sync(path, rid, *, alive):
            self.assertEqual(path, self.config)
            self.assertTrue(alive())
            uploads.append((self.now, rid))
            return {"revision": len(uploads)}

        with (patch.object(ReportLibrary, "run") as run,
              patch.object(watcher, "_catalog_stamp", wraps=watcher._catalog_stamp) as stamp):
            self.simulate_nas({61: lambda: catalog.write_text('{"revision": 2}', encoding="utf-8")},
                              261, sync)
            run.assert_not_called()
            self.assertEqual(stamp.call_count, 14)
        self.assertEqual(uploads, [(20, "a"), (220, "a")])
        self.assertEqual(set(json.loads(self.status.read_bytes())["reports"]), {"a"})
        status = json.loads(self.status.read_bytes())["reports"]["a"]["nas"]
        self.assertTrue(status["last_attempt_utc"])
        self.assertTrue(status["last_success_utc"])
        self.assertEqual(status["revision"], 2)
        self.assertEqual(status["error"], "")
        self.assertFalse(status["pending"])
        self.assertFalse(status["running"])

    def publications(self, saves, end, *, events=None):
        """Times of the NAS uploads when the report is saved at the given times."""
        self.configure(a=True)
        self.enable_nas("a")
        self.catalog("a")
        uploads = []

        def save(n):
            return lambda: self.catalog("a").write_text(json.dumps({"revision": n}), encoding="utf-8")

        def sync(path, rid, *, alive):
            uploads.append(self.now)
            return {"revision": len(uploads)}

        self.simulate_nas({**{t: save(n) for n, t in enumerate(saves, 2)}, **(events or {})}, end, sync)
        return uploads

    def test_a_burst_of_saves_is_published_once(self):
        self.assertEqual(self.publications(range(205, 320, 10), 700), [20, 340])

    def test_endless_saves_are_published_every_three_minutes(self):
        saves = range(205, 1405, 15)
        uploads = self.publications(saves, 1801)
        gaps = [b - a for a, b in zip(uploads[1:], uploads[2:])]
        self.assertTrue(all(180 <= gap <= 200 for gap in gaps), uploads)
        self.assertLessEqual(uploads[1] - saves[0], 200)
        self.assertGreater(uploads[-1], saves[-1])
        self.assertLessEqual(uploads[-1] - saves[-1], 200)

    def test_closing_dptk_publishes_the_last_save_without_waiting(self):
        closed = self.folder / watcher.CLOSED_NAME
        for session, expected in ((self.session, [20, 100]), ("b" * 32, [20, 220])):
            with self.subTest(session=session):
                self.now = 0
                self.marker.write_text(self.session, encoding="utf-8")
                close = {75: lambda: closed.write_text(session, encoding="utf-8")}
                self.assertEqual(self.publications([61], 301, events=close), expected)

    def test_the_next_session_publishes_what_the_last_one_held_back(self):
        # The PC goes down 9 s after a save. The next session starts later.
        self.assertEqual(self.publications([61], 70), [20])
        self.now = 1000
        self.marker.write_text(self.session, encoding="utf-8")
        uploads = []
        self.simulate_nas({}, 1101, lambda path, rid, *, alive: uploads.append(self.now))
        self.assertEqual(uploads, [1020])

    def test_a_save_during_an_upload_does_not_back_off_longer(self):
        self.configure(a=True)
        self.enable_nas("a")
        catalog = self.catalog("a")
        uploads = []

        def sync(path, rid, *, alive):
            uploads.append(self.now)
            if len(uploads) < 5:
                catalog.write_text(json.dumps({"revision": len(uploads)}), encoding="utf-8")
                raise ValueError("Wait for a complete local report, including its layout and HTML.")
            return {}

        self.simulate_nas({}, 401, sync)
        self.assertEqual(len(uploads), 5)
        self.assertTrue(all(b - a <= 80 for a, b in zip(uploads, uploads[1:])), uploads)

    def test_nas_errors_back_off_independently_and_only_report_error_type(self):
        self.configure(a=True, b=True)
        self.enable_nas("a", "b")
        self.catalog("a")
        self.catalog("b")
        uploads = []
        snapshots = []

        def sync(path, rid, *, alive):
            uploads.append((self.now, rid))
            if rid == "a" and self.now < 120:
                raise PermissionError(13, "private NAS destination")
            return {}

        self.simulate_nas({41: lambda: snapshots.append(self.status.read_bytes())}, 261, sync)
        self.assertEqual(uploads, [(20, "a"), (20, "b"), (100, "a"), (240, "a")])
        self.assertNotIn(b"private NAS destination", snapshots[0])
        reports = json.loads(snapshots[0])["reports"]
        self.assertEqual(reports["a"]["nas"]["error"], "PermissionError (13)")
        self.assertTrue(reports["b"]["nas"]["last_success_utc"])
        self.assertEqual(json.loads(self.status.read_bytes())["reports"]["a"]["nas"]["error"], "")

    def test_results_still_on_their_way_are_tried_every_minute(self):
        from core.report.nas_data import DataNotReady
        self.configure(a=True)
        self.enable_nas("a")
        self.catalog("a")
        uploads = []

        def sync(path, rid, *, alive):
            uploads.append(self.now)
            if len(uploads) < 5:
                raise DataNotReady("The DAT is not on the NAS yet.")
            return {}

        self.simulate_nas({}, 401, sync)
        self.assertEqual(len(uploads), 5)
        self.assertTrue(all(b - a <= 80 for a, b in zip(uploads, uploads[1:])), uploads)
        self.assertEqual(json.loads(self.status.read_bytes())["reports"]["a"]["nas"]["error"], "")

    def test_nas_worker_rechecks_unbinding_before_start(self):
        self.configure(a=True)
        self.enable_nas("a")
        self.catalog("a")
        operations = []

        def defer(operation):
            result = Future()
            operations.append((operation, result))
            return result

        def unbind():
            self.configure(a=True)
            operation, result = operations.pop()
            result.set_result(operation())

        self.simulate_nas({21: unbind}, 81, lambda *a, **kw: self.fail("NAS call after unbinding"), defer)
        self.assertFalse(operations)
        self.assertEqual(json.loads(self.status.read_bytes())["reports"], {})

    def test_nas_upload_does_not_delay_local_export_import(self):
        self.configure(a=True)
        self.enable_nas("a")
        self.catalog("a")
        pending = Future()
        with patch.object(ReportLibrary, "run") as run:
            self.simulate_nas({21: self.export}, 81, lambda *a, **kw: None, lambda _: pending)
            run.assert_called_once_with("startup", "a", {})
        self.assertTrue(json.loads(self.status.read_bytes())["reports"]["a"]["nas"]["running"])

    def test_running_nas_worker_revokes_authorization_on_config_or_session_changes(self):
        self.configure(a=True)
        self.enable_nas("a")
        entered, resume = Event(), Event()
        observed = []

        def sync(path, rid, *, alive):
            observed.append(alive())
            entered.set()
            if resume.wait(5):
                observed.append(alive())
                self.configure(a=True)
                self.enable_nas("a")
                observed.append(alive())
                self.marker.unlink()
                observed.append(alive())
            return {}

        lib = ReportLibrary(self.config)
        nas = watcher._NasPublisher(lib, self.config, lambda: watcher._active(self.marker, self.session))
        nas.configure(lib.reports())
        with patch.dict(sys.modules, {"core.report.nas": SimpleNamespace(sync_report=sync)}):
            result = watcher._background(lambda: nas._upload("a", nas.states["a"]))
            self.assertTrue(entered.wait(5))
            self.config.write_text("{broken config", encoding="utf-8")
            resume.set()
            self.assertTrue(result.result(timeout=5))
        self.assertEqual(observed, [True, False, True, False])
