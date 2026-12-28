"""Run-level status, revision recovery and local-only NAS integration."""
from concurrent.futures import Future
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from core.report import nas, project, watch
from core.report.__main__ import main
from core.report.library import ReportLibrary
from core.report.measurement import measurement_status
from core.report.project import Report, encode, read_json
from core.report.public import public_report


class MeasurementTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "sample"
        self.initial = self.root / "Initial Data"
        self.initial.mkdir(parents=True)
        self.output = self.base / "local"
        self.output.mkdir()
        self.cfg = self.base / "report-links.json"
        self.lib = ReportLibrary(self.cfg)
        self.target = self.base / "mock-share" / "YZ98001"
        self.index = self.target / "report.json"

    def write_run(self, state="running", name="a", **extra):
        path = self.initial / f"{name}.experiment.metadata.json"
        data = dict(device_id="YZ98001", experiment_id="private-experiment", run_id=name,
                    started_utc="2025-05-12T12:00:00Z", status=state, result={})
        if state != "running":
            data.update(completed_utc="2025-05-12T18:01:00Z", result={"status": state})
        path.write_bytes(encode(dict(data, **extra)))
        return path

    def link(self):
        report, _, _ = self.lib.run("link", "", dict(device="YZ98001", root=str(self.root), output=str(self.output)))
        self.rid = report.id
        # The website rejects a report without a map, so NAS publishing needs one.
        picture = self.base / "map.png"
        Image.new("RGB", (4, 3), "green").save(picture)
        report, _, _ = self.lib.run("map", report.id, dict(url=str(picture)))
        return report

    def test_explicit_run_identity_and_chronology(self):
        self.write_run("completed", "old", started_utc="2025-05-11T09:00:00+00:00",
                       completed_utc="2025-05-11T12:00:00+00:00")
        self.write_run()
        self.write_run("completed", "other", device_id="YZ98006", started_utc="2025-05-12T16:00:00Z")
        (self.initial / "old.experiment.metadata.json").touch()
        self.assertEqual(measurement_status(self.root, "yz98001"), "running")
        self.write_run("completed")
        self.assertEqual(measurement_status(self.root, "YZ98001"), "finished")
        self.write_run("failed")
        self.assertIsNone(measurement_status(self.root, "YZ98001"))
        self.write_run("cancelled")
        self.assertIsNone(measurement_status(self.root, "YZ98001"))
        self.write_run("running")
        self.write_run("running", "parallel", started_utc="2025-05-12T16:00:00Z")
        self.assertIsNone(measurement_status(self.root, "YZ98001"))

    def test_unverified_or_ambiguous_run_is_omitted(self):
        for fields in (dict(run_id=""), dict(experiment_id=None), dict(started_utc="bad"),
                       dict(device={"device_id": "OTHER"}), dict(status="paused"),
                       dict(status="completed"), dict(result={"status": "failed"}),
                       dict(completed_utc="2025-05-12T12:01:00Z")):
            with self.subTest(fields=fields):
                self.write_run(**fields)
                self.assertIsNone(measurement_status(self.root, "YZ98001"))
        self.write_run("completed", completed_utc="2025-05-10T12:00:00Z")
        self.assertIsNone(measurement_status(self.root, "YZ98001"))
        self.write_run("completed")
        self.write_run("completed", "tie")
        self.assertIsNone(measurement_status(self.root, "YZ98001"))
        self.write_run("running", "tie", run_id="a")
        self.assertIsNone(measurement_status(self.root, "YZ98001"))
        self.write_run("completed", "tie").write_bytes(b'{"partial"')
        self.assertIsNone(measurement_status(self.root, "YZ98001"))

    def test_new_data_and_status_coalesce_and_do_not_move_data_time_on_end(self):
        report = self.link()
        png = self.root / "Processed Data" / "SHG" / "shg_polar.png"
        png.parent.mkdir(parents=True)
        Image.new("RGB", (4, 3), "red").save(png)
        self.write_run()
        current, _, _ = self.lib.run("startup", self.rid, {})
        self.assertEqual(current.data["revision"], report.data["revision"] + 1)
        self.assertTrue(current.data["synced_utc"].endswith("+00:00"))
        self.assertEqual(current.data["status"], "running")
        current.data["synced_utc"] = "2025-01-01T00:00:00+00:00"
        current.publish()
        before = current.data["revision"]
        self.write_run("completed")
        for action in ("startup", "refresh", "import", "measurement", "startup"):
            updated, _, _ = self.lib.run(action, self.rid, {})
            model = public_report(updated)
            self.assertEqual((model["report_id"], model["revision"], model["status"]),
                             (self.rid, before + 1, "finished"))
            self.assertEqual(model["synced_utc"], "2025-01-01T00:00:00+00:00")
            self.assertNotIn("private-experiment", json.dumps(model))
        self.write_run("cancelled")
        updated, _, _ = self.lib.run("measurement", self.rid, {})
        self.assertNotIn("status", public_report(updated))
        self.assertEqual(updated.data["revision"], before + 2)

    def test_legacy_public_text_upgrade_advances_once_and_preserves_local_notes(self):
        report = self.link()
        report.data["description"] = "Retain this line\nInitial Data/REF/private.csv"
        report.publish()
        before = report.data["revision"]
        legacy = read_json(report.catalog)
        legacy.pop("public_text_version")
        report.catalog.write_bytes(encode(legacy))
        nas.configure(self.cfg, self.rid, self.target)
        for _ in range(2):
            updated, _, _ = self.lib.run("measurement", self.rid, {})
            self.assertEqual(updated.data["revision"], before + 1)
            self.assertIn("private.csv", updated.data["description"])
            self.assertEqual(public_report(updated)["description"], "Retain this line")
            self.assertNotIn("public_text_version", public_report(updated))

    def test_cli_and_disabled_auto_with_no_plots(self):
        report = self.link()
        self.write_run()
        cfg = self.lib.config()
        cfg["reports"][self.rid]["auto"] = False
        self.cfg.write_bytes(encode(cfg))
        self.lib.run("measurement", self.rid, {})
        self.assertNotIn("status", read_json(report.catalog))
        with patch("core.report.__main__.configuration_path", return_value=self.cfg), patch("builtins.print"):
            self.assertEqual(main(["--nas-link", "YZ98001", str(self.target)]), 0)
            self.assertEqual(read_json(self.index)["status"], "running")
            self.write_run("completed")
            self.assertEqual(main(["--nas-sync", "YZ98001"]), 0)
            self.assertEqual(read_json(self.index)["status"], "finished")
            self.assertNotIn("synced_utc", read_json(self.index))

    def test_watcher_publishes_start_finish_and_removal_without_exports(self):
        report = self.link()
        nas.configure(self.cfg, self.rid, self.target)
        nas.set_publish_html(self.cfg, self.rid, False)
        marker = self.base / watch.MARKER_NAME
        session = "a" * 32
        marker.write_text(session, encoding="utf-8")
        checks = []
        now = 0

        def tick(seconds):
            nonlocal now
            now += seconds
            if now == 1:
                self.write_run()
            if now == 241:
                checks.append(read_json(self.index))
                self.write_run("completed")
            if now == 481:
                checks.append(read_json(self.index))
                (self.initial / "a.experiment.metadata.json").unlink()
            if now == 721:
                checks.append(read_json(self.index))
                marker.unlink()
            self.assertLessEqual(now, 721)

        def immediate(fn):
            result = Future()
            result.set_result(fn())
            return result

        with (patch.object(watch, "time") as clock,
              patch.object(watch, "_background", side_effect=immediate),
              patch("core.report.catalog.collect", side_effect=AssertionError("unexpected import"))):
            clock.sleep.side_effect = tick
            clock.monotonic.side_effect = lambda: now
            self.assertEqual(watch.watch(self.cfg, session), 0)
        self.assertEqual([v.get("status") for v in checks], ["running", "finished", None])
        self.assertEqual([v["revision"] for v in checks],
                         [report.data["revision"] + n for n in (1, 2, 3)])
        self.assertEqual({v["report_id"] for v in checks}, {self.rid})
        self.assertFalse((self.target / "index.html").exists())
        background = read_json(self.base / watch.STATUS_NAME)["reports"][self.rid]["nas"]
        self.assertEqual(background["html_status"], "disabled")

    def test_failed_write_force_and_missing_page_do_not_consume_revisions(self):
        report = self.link()
        rev = report.data["revision"]
        report.publish(force=True)
        self.assertEqual(report.data["revision"], rev)
        report.html.unlink()
        report.publish()
        self.assertTrue(report.html.is_file())
        self.assertEqual(report.data["revision"], rev)
        report.data["title"] = "Changed"
        with patch.object(report, "render", side_effect=OSError("busy")), self.assertRaises(OSError):
            report.publish()
        self.assertEqual(report.data["revision"], rev)
        report.publish()
        self.assertEqual(report.data["revision"], rev + 1)
        report.publish(force=True)
        self.assertEqual(report.data["revision"], rev + 1)

    def test_restart_without_remaining_metadata_clears_last_running(self):
        path = self.write_run()
        report = self.link()
        path.unlink()
        state = watch._State(self.root, self.output)
        for _ in range(2):
            state.check(None, (), self.lib, self.rid, lambda: True, False)
        self.assertNotIn("status", read_json(report.catalog))

    def test_broken_export_does_not_block_status_only_update(self):
        self.write_run()
        report = self.link()
        self.write_run("completed")
        state = watch._State(self.root, self.output)
        files = watch.inventory(self.root)
        with patch.object(watch, "_import_exports", side_effect=ValueError("bad export")):
            state.check(b"export", files, self.lib, self.rid, lambda: True, False)
            with self.assertRaisesRegex(ValueError, "bad export"):
                state.check(b"export", files, self.lib, self.rid, lambda: True, False)
        self.assertEqual(read_json(report.catalog)["status"], "finished")
        self.assertIsNone(state.completed)
        self.assertEqual(state.completed_metadata, files)

    def test_locked_metadata_is_retried_with_same_stamp(self):
        report = self.link()
        path = self.write_run()
        state = watch._State(self.root, self.output)
        files = watch.inventory(self.root)
        state.check(None, files, self.lib, self.rid, lambda: True, False)
        read = Path.read_text

        def busy(p, *args, **kwargs):
            if p == path:
                raise PermissionError("locked")
            return read(p, *args, **kwargs)

        with patch.object(Path, "read_text", busy), self.assertRaises(PermissionError):
            state.check(None, files, self.lib, self.rid, lambda: True, False)
        state.check(None, files, self.lib, self.rid, lambda: True, False)
        self.assertEqual(read_json(report.catalog)["status"], "running")

    def test_interrupted_page_repair_keeps_catalog_revision(self):
        report = self.link()
        write = project.write

        def crash(path, data, **kwargs):
            if path == report.html:
                raise RuntimeError("interrupted")
            write(path, data, **kwargs)

        self.write_run()
        with patch.object(project, "write", side_effect=crash), self.assertRaises(RuntimeError):
            self.lib.run("measurement", self.rid, {})
        before = report.catalog.read_bytes()
        self.lib.run("measurement", self.rid, {})
        self.assertEqual(report.catalog.read_bytes(), before)
        self.assertIn('"status":"running"', report.html.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
