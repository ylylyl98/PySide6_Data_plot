"""Integration coverage for folder linking, durable layouts and portable edits."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from core.report import project
from core.report.project import Report, SyncConflict, read_json
from ui_qt.quick.report_library import ReportLibrary
from ui_qt.quick.report_links import load_link, save_report_view


def model(report):
    return json.loads(report.html.read_text(encoding="utf-8").split('id="model">')[1].split("</script>")[0])


class ReportProjectTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name)
        self.root = self.parent / "YZ301"
        self.output = self.parent / "Dropbox #1" / "D301 WSe2"
        self.output.mkdir(parents=True)
        self.config = self.parent / "config.json"
        self.legacy = {"a"*64: dict(png="existing.png", preview="legacy.assets/old.png")}
        self.config.write_text(json.dumps(dict(port=54321, figures=self.legacy)), encoding="utf-8")
        self.lib = ReportLibrary(self.config)
        self.subdir = self.root / "Processed Data" / "PL"
        self.subdir.mkdir(parents=True)
        self.dat = self.subdir / "test_linear.dat"
        self.dat.write_text("X\t-1\t0\t1\n1\t1\t2\t3\n2\t2\t3\t4\n3\t3\t4\t5\n4\t4\t5\t6\n", encoding="utf-8")
        self.png = self.subdir / "test_log.png"
        Image.new("RGB", (60, 36), "teal").save(self.png)
        self.meta = self.dat.with_suffix(".metadata.json")
        plot = dict(title="A", xlabel="Energy", ylabel="TG (V)", cbar_label="Counts",
                    vmin=1., vmax=7., xlim=[1., 4.], ylim=[-1., 1.], cmap="plasma", log_scale=True)
        self.payload = dict(operation="PL", outputs=[self.dat.name, self.png.name],
                            sources=[dict(role="measurement", filename="YZ301_pan1_9T_3.6KREF_RotIn30deg.csv")],
                            figures={self.png.name: dict(plot=plot, data_file=self.dat.name)})
        self.meta.write_text(json.dumps(self.payload), encoding="utf-8")

    def link(self):
        return self.lib.run("link", "", dict(root=str(self.root), output=str(self.output)))[0]

    def test_setup_handoff_preserves_custom_html_layout_and_both_histories(self):
        import os
        report = Report(self.output, "YZ301", filename="YZ301 DRR Report.html")
        report.layout.update(zh={"YZ301 Report": "YZ301 实验报告"})
        report.publish()
        first = self.link()
        self.assertEqual(first.html, report.html)
        first_token = model(first)["figures"][0]["token"]
        pc2dir = self.parent / "Setup B"
        experiment = pc2dir / "sample on different magnet"
        new_plot = experiment / "Processed Data" / "SHG" / "shg_polar.png"
        new_plot.parent.mkdir(parents=True)
        other = ReportLibrary(pc2dir / "DPTK" / "report-links.json")
        second, info, _ = other.run("link", "", dict(root=str(experiment), output=str(self.output)))
        self.assertEqual(info["legacy_html"], report.html.name)
        self.assertEqual(second.id, first.id)
        self.assertNotIn(first_token, other.config()["figures"])
        Image.new("RGB", (10, 8), "green").save(new_plot)
        subprocess.run([sys.executable, "-B", "-m", "core.report", "--sync"],
                       env=dict(os.environ, LOCALAPPDATA=str(pc2dir)), check=True, capture_output=True)
        updated = model(second)
        self.assertEqual(len(updated["figures"]), 2)
        self.assertEqual(updated["zh"]["YZ301 Report"], "YZ301 实验报告")
        before = report.html.read_bytes()
        self.lib.run("startup", first.id, {})
        self.assertEqual(report.html.read_bytes(), before)
        self.assertEqual(list(self.output.glob("*.html")), [report.html])
        self.assertEqual(load_link(self.config, first_token)[0].png_path, self.png)

    def test_no_overwrites_and_layout_retained_after_automatic_additions(self):
        old = self.output / "YZ301 DRR Report.html"
        old.write_bytes(b"original")
        report = self.link()
        self.assertEqual(old.read_bytes(), b"original")
        self.assertEqual(len(report.data["figures"]), 1)
        f = model(report)["figures"][0]
        self.assertEqual(f["field"], "9 T")
        self.assertEqual(f["position"], "pan1")
        self.assertNotIn(str(self.root), report.html.read_text(encoding="utf-8"))
        self.assertEqual(self.lib.config()["figures"]["a"*64], self.legacy["a"*64])
        html = report.html.read_bytes()
        self.lib.run("auto", report.id, dict(workflow="pl"), paths=[self.dat, self.png])
        self.assertEqual(html, report.html.read_bytes())
        self.lib.run("map", report.id, {"url": str(self.png)})
        self.lib.run("point", report.id, dict(name="a", x=.4, y=.3, aliases="pa, pan1", layers="BN, WSe2"))
        layout = read_json(report.layout_path)
        layout.update(order=[f["id"]], figures={f["id"]: {"section":"Gates", "note":"Inspect manually."}})
        report.layout_path.write_text(json.dumps(layout), encoding="utf-8")
        extra = self.root / "Processed Data" / "SHG" / "shg_polar.png"
        extra.parent.mkdir()
        Image.new("RGB", (10, 10), "blue").save(extra)
        self.lib.run("auto", report.id, dict(workflow="shg"), paths=[extra])
        visible = model(report)["figures"]
        self.assertEqual(len(visible), 2)
        self.assertEqual((visible[0]["point"], visible[0]["note"]), ("a", "Inspect manually."))
        self.assertNotIn("token", visible[1])
        self.assertEqual(read_json(report.layout_path), layout)
        before = report.html.read_bytes()
        report.layout_path.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.lib.run("import", report.id, {})
        self.assertEqual(before, report.html.read_bytes())

    def test_immutable_history_and_second_computer(self):
        from dataclasses import replace
        original = {p: p.read_bytes() for p in self.subdir.iterdir()}
        report = self.link()
        f = model(report)["figures"][0]
        token = f["token"]
        record, cube, params, _, _, view = load_link(self.config, token)
        self.assertEqual(record.metadata_path, self.meta)
        save_report_view(self.config, token, record, cube, view, replace(params, cmap="viridis"))
        with self.assertRaisesRegex(ValueError, "changed"):
            save_report_view(self.config, token, record, cube, view, params)
        self.assertEqual(original, {p: p.read_bytes() for p in self.subdir.iterdir()})
        copy = self.parent / "Other PC" / "Folder with spaces"
        shutil.copytree(self.output, copy)
        self.output.rename(self.output.with_name("First computer offline"))
        moved = Report(copy, report.device)
        latest = model(moved)["figures"][0]
        self.assertEqual(len(latest["versions"]), 2)
        for v in latest["versions"]:
            self.assertTrue(moved.image(v["src"]).is_file())
        self.assertEqual(latest["versions"][0], f["versions"][0])
        share = moved.snapshot().read_text("utf-8")
        self.assertIn("data:image/png;base64,", share)
        self.assertNotIn(token, share)
        self.assertNotIn("127.0.0.1", share)
        other = ReportLibrary(self.parent / "local2.json")
        self.root.rename(self.parent / "other data")
        other.run("link", "", dict(root=str(self.parent / "other data"), output=str(copy)))
        self.assertEqual(load_link(other.path, token)[2].cmap, "viridis")
        saved_layout = read_json(moved.layout_path)
        saved_layout["figures"][f["id"]] = {"title": "New title"}
        moved.layout_path.write_text(json.dumps(saved_layout), encoding="utf-8")
        # Keep the writer lock and publishing notes of this run out of the user's profile.
        subprocess.run([sys.executable, "-B", "-m", "core.report", str(copy)], check=True, capture_output=True,
                       env=dict(os.environ, LOCALAPPDATA=str(self.parent)))
        self.assertEqual(model(moved)["figures"][0]["title"], "New title")

    def test_conflicting_sample_and_preexisting_html_are_preserved(self):
        html = self.output / "YZ301 Report.html"
        html.write_text("user HTML", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "already contains"):
            self.link()
        self.assertEqual(html.read_text(encoding="utf-8"), "user HTML")
        self.output = self.parent / "other"
        self.output.mkdir()
        report = self.link()
        before = report.html.read_bytes()
        self.payload["sources"][0]["filename"] = "YZ302_pa.csv"
        self.meta.write_text(json.dumps(self.payload), encoding="utf-8")
        self.lib.run("auto", report.id, dict(workflow="pl"), paths=[self.dat, self.png])
        self.assertEqual(before, report.html.read_bytes())
        with self.assertRaisesRegex(ValueError, "different sample"):
            self.link()

    def test_edit_of_reopened_shg_plot_keeps_id_versions_and_latest_local_link(self):
        def export(package, color):
            folder = self.root / "Processed Data" / "SHG" / package
            folder.mkdir(parents=True)
            png = folder / "shg_polar.png"
            Image.new("RGB", (30, 20), color).save(png)
            (folder / "analysis_settings.json").write_text(json.dumps(dict(
                workflow="SHG", outputs=[png.name], inputs=[dict(role="measurement", name="YZ301_pa.csv")])), encoding="utf-8")
            return png

        original = export("set1", "blue")
        report = self.link()
        f = next(f for f in model(report)["figures"] if f["workflow"] == "SHG")
        self.assertEqual(self.lib.config()["figures"][f["token"]]["artifact"], str(original))
        new = export("set2", "red")
        self.lib.run("auto", report.id, dict(workflow="shg", editing=f["id"]), paths=[new])
        self.lib.run("import", report.id, {})
        updated, = [row for row in model(report)["figures"] if row["workflow"] == "SHG"]
        self.assertEqual(updated["id"], f["id"])
        self.assertEqual(len(updated["versions"]), 2)
        self.assertEqual(self.lib.config()["figures"][f["token"]]["artifact"], str(new))
        self.assertEqual(report.image(updated["versions"][0]["src"]).read_bytes(), original.read_bytes())
        self.assertEqual(report.image(updated["versions"][1]["src"]).read_bytes(), new.read_bytes())

    def test_peak_csv_and_png_are_one_report_plot_across_repeated_saves(self):
        from core.mcd_peak_save import export_peak_shift_analysis
        from tests.test_mcd_peak_save import snapshot
        peak = snapshot(self.root)
        peak["result_curves"] = [dict(method="Raw spectrum", branch="B increasing", x=[0, 1], y=[0., 1.])]
        first = export_peak_shift_analysis(peak, self.root)
        report = self.link()
        row, = [f for f in model(report)["figures"] if f["workflow"] == "MCD Peak Shift"]
        self.assertEqual(len(row["versions"]), 1)
        previous = Path(first["png_path"]).read_bytes()
        old_files = {Path(first[k]): Path(first[k]).read_bytes() for k in ("png_path", "sidecar_path", "csv_path")}
        self.assertEqual(report.image(row["versions"][0]["src"]).read_bytes(), previous)
        peak["result_curves"][0]["y"][1] = 2.
        again = export_peak_shift_analysis(peak, self.root)
        paths = [Path(again[key]) for key in ("csv_path", "sidecar_path", "png_path")]
        for _ in range(2):
            self.lib.run("auto", report.id, dict(workflow="mcd_peak_shift"), paths=paths)
        changed, = [f for f in model(report)["figures"] if f["workflow"] == "MCD Peak Shift"]
        self.assertEqual(len(changed["versions"]), 2)
        self.assertEqual(report.image(changed["versions"][0]["src"]).read_bytes(), previous)
        self.assertEqual(report.image(changed["versions"][1]["src"]).read_bytes(), paths[2].read_bytes())
        self.assertEqual(changed["token"], row["token"])
        # The old measurement PC reopens after the updated HTML has synced.
        current = report.html.read_bytes()
        for path, data in old_files.items():
            path.write_bytes(data)
        self.lib.run("startup", report.id, {})
        self.assertEqual(report.html.read_bytes(), current)
        self.assertNotIn(changed["token"], self.lib.config()["figures"])

    def test_empty_experiment_matches_first_save_and_tracks_its_device_only(self):
        sample = self.parent / "A sample without an ID"
        sample.mkdir()
        report, _, _ = self.lib.run("link", "", dict(root=str(sample), output=str(self.output)))
        batch = sample / "Processed Data" / "PL"
        shutil.copytree(self.subdir, batch)
        paths = [batch / self.dat.name, batch / self.png.name]
        self.lib.run("auto", report.id, {"workflow":"pl"}, paths=paths)
        self.assertEqual(model(report)["device"], "YZ301")
        self.assertEqual(len(model(report)["figures"]), 1)
        self.payload["sources"][0]["filename"] = "YZ302_pa.csv"
        (batch / self.meta.name).write_text(json.dumps(self.payload), encoding="utf-8")
        self.lib.run("auto", report.id, {"workflow":"pl"}, paths=paths)
        self.assertEqual(len(model(report)["figures"]), 1)

    def test_unrelated_html_edits_and_failed_publication_preserve_existing_state(self):
        from unittest.mock import patch
        from core.report.project import write
        report = self.link()
        row, = report.data["figures"]
        override = dict(id=row["id"], title="Edited", hidden=False, note="", section="Test")
        before = {p:p.read_bytes() for p in (report.catalog, report.layout_path, report.html)}

        def fail_html(path, data, **kwargs):
            if path == report.html:
                raise PermissionError("Simulated file in use")
            write(path, data, **kwargs)

        with patch("core.report.project.write", side_effect=fail_html):
            with self.assertRaises(PermissionError):
                self.lib.run("figure", report.id, override)
        self.assertEqual({p:p.read_bytes() for p in before}, before)
        report.html.write_text("A manual update", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "HTML changed"):
            self.lib.run("figure", report.id, override)
        self.assertEqual(report.html.read_text(encoding="utf-8"), "A manual update")

    def test_interrupted_publication_resumes_only_on_the_pc_that_started_it(self):
        report = self.link()
        row, = report.data["figures"]
        override = dict(id=row["id"], title="Edited", hidden=False, note="", section="Test")
        stale = report.html.read_bytes()
        write = project.write

        class Crash(Exception):
            pass

        def crash(path, data, **kwargs):
            if path == report.html:
                raise Crash
            write(path, data, **kwargs)

        with patch("core.report.project.write", side_effect=crash), self.assertRaises(Crash):
            self.lib.run("figure", report.id, override)
        catalog = report.catalog.read_bytes()
        self.assertEqual(report.html.read_bytes(), stale)
        self.assertNotEqual(read_json(report.catalog)["html_sha256"], sha256(stale).hexdigest())
        # Another PC can see the same pair of files while the page is still syncing.
        with self.assertRaisesRegex(ValueError, "HTML changed"):
            Report(self.output, report.device).publish(force=True)
        report.html.write_text("A manual update", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "HTML changed"):
            self.lib.run("refresh", report.id, {})
        self.assertEqual((report.html.read_text(encoding="utf-8"), report.catalog.read_bytes()), ("A manual update", catalog))
        report.html.write_bytes(stale)
        self.lib.run("startup", report.id, {})
        self.assertEqual(model(report)["figures"][0]["title"], "Edited")
        self.assertEqual(read_json(report.catalog)["html_sha256"], sha256(report.html.read_bytes()).hexdigest())
        self.assertEqual(read_json(self.config.with_name(project.JOURNAL_NAME)), {})
        current = report.html.read_bytes()
        self.lib.run("startup", report.id, {})
        self.assertEqual(report.html.read_bytes(), current)

    def test_sync_conflict_copies_pause_publication_until_moved_away(self):
        report = self.link()
        report.snapshot()
        self.assertEqual(report.conflicts(), [])
        before = {p: p.read_bytes() for p in (report.catalog, report.layout_path, report.html)}
        copies = [report.catalog.with_name("catalog (Lab PC 的冲突副本 2026-12-18).json"),
                  report.html.with_name(report.html.stem + " (Lab PC's conflicted copy 2026-12-18).html")]
        for copy in copies:
            copy.write_bytes(b"{}")
        self.assertEqual(Report(self.output, report.device).conflicts(), [copies[1].name, copies[0].name])
        for action in ("refresh", "startup", "import"):
            with self.subTest(action=action), self.assertRaisesRegex(SyncConflict, "conflicted copy.*1 more"):
                self.lib.run(action, report.id, {})
        self.assertIn("Sync conflict", self.lib.run("select", report.id, {})[2])
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        for copy in copies:
            copy.unlink()
        self.assertEqual(self.lib.run("select", report.id, {})[2], "")
        self.lib.run("refresh", report.id, {})
        self.assertEqual(model(report)["revision"], read_json(report.catalog)["revision"])

    def test_busy_destination_is_retried_briefly(self):
        target = self.parent / "busy.json"
        target.write_bytes(b"old")
        replace, attempts = Path.replace, []

        def busy(source, destination):
            attempts.append(destination)
            if len(attempts) < 3:
                raise PermissionError(13, "In use")
            return replace(source, destination)

        with patch.object(Path, "replace", busy), patch.object(project, "time") as clock:
            project.write(target, b"new")
        self.assertEqual((target.read_bytes(), clock.sleep.call_count), (b"new", 2))
        with patch.object(Path, "replace", side_effect=PermissionError(13, "In use")) as locked, \
                patch.object(project, "time"), self.assertRaises(PermissionError):
            project.write(target, b"newer")
        self.assertEqual(locked.call_count, len(project._BUSY_DELAYS) + 1)
        self.assertEqual((target.read_bytes(), list(self.parent.glob(".dptk-*"))), (b"new", []))
