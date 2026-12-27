"""Automatic reports of new samples, with a temporary folder in place of the NAS."""
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from PIL import Image

from core.measurement_activity import is_recent, measured_recently
from core.report import acquisition, automatic, fixed_gate, nas, watch as watcher
from core.report.__main__ import main
from core.report.automatic import NotCreated, create, sample_key
from core.report.library import ReportLibrary
from core.report.project import Report, encode, read_json

PIXIS = "{}_p1_1.67KREF_760nmc_0.08sx25_{}_PIXIS"
ANDOR = "{}_p1_1.67KREF_1100nmc_0.5sx4_{}_Andor_InGaAs"
SCANS = ("TGonly", "BGonly", "TG−1BG=0")


class AutomaticReportTests(unittest.TestCase):
    session = "a" * 32

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.data = self.base / "instrument_control"
        self.share = self.base / "NAS" / "_dptk_reports"
        self.share.mkdir(parents=True)
        self.library = self.computer("PC1")
        self.now = 0
        self.color = 0

    def computer(self, name):
        library = ReportLibrary(self.base / name / "DPTK" / "report-links.json")
        automatic.set_folders(library, nas=self.share, data=[self.data])
        return library

    def sample(self, name="YZ900", *, days=0, data=None):
        root = (data or self.data) / name
        ref = root / "Initial Data" / "REF"
        ref.mkdir(parents=True)
        self.touch(root, days)
        return root

    def touch(self, root, days=0):
        path = root / "Initial Data" / "REF" / f"{root.name}_p1_raw.csv"
        path.write_text("run_id\n", encoding="utf-8")
        self.acquired(root, days)

    @staticmethod
    def acquired(root, days=0, *, name="run", status="completed"):
        """The record of an experiment that ended ``days`` ago, as the acquisition writes it."""
        ended = time.time() - days * 86400
        stamp = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        path = root / "Initial Data" / f"{name}.experiment.metadata.json"
        path.write_text(json.dumps(dict(run_id=name, experiment_id=name, status=status, files=[],
            started_utc=stamp(ended - 600), completed_utc=stamp(ended) if status == "completed" else None,
            summary=dict(completed_points=21))), encoding="utf-8")
        os.utime(path, (ended,) * 2)

    def save(self, root, stem, mode="self-last", kind="self", product=0):
        """One complete DR/R export: DAT, PNG and metadata, as DPTK writes them."""
        folder = root / "Processed Data" / "DRR"
        folder.mkdir(parents=True, exist_ok=True)
        dat = folder / f"{stem}_{mode}_{product}.dat"
        png = dat.with_suffix(".png")
        self.color += 1
        Image.new("RGB", (3, 4), (self.color, 0, 0)).save(png)
        dat.write_text(f"Energy\t1\t2\n1\t3\t4\n2\t5\t{self.color}\n", encoding="utf-8")
        plot = dict(xlim=[1, 2], ylim=[1, 2], title=stem, xlabel="Energy", ylabel="Gate", vmin=3, vmax=6,
                    cmap="viridis", cbar_label="Signal")
        dat.with_suffix(".metadata.json").write_text(json.dumps(dict(
            operation="DR/R", created_utc="2026-12-20T00:00:00Z", outputs=[dat.name, png.name],
            processing=dict(derivative_order=product, background_mode=mode, background_kind=kind),
            figures={png.name: dict(data_file=dat.name, plot=plot)},
            sources=[dict(role="measurement", name=f"Initial Data/REF/{stem}.csv",
                          modified_utc="2026-12-20T00:00:00Z")])), encoding="utf-8")
        return [dat, png]

    def six(self, root):
        for scan in SCANS:
            for pattern in (PIXIS, ANDOR):
                self.save(root, pattern.format(root.name, scan))

    def publish(self, library=None, seconds=240, events=None):
        """Run the real background publisher on a simulated clock, with its uploads inline."""
        library = library or self.library
        marker = library.path.with_name(watcher.MARKER_NAME)
        marker.write_text(self.session, encoding="utf-8")
        end = self.now + seconds

        def immediate(function):
            result = Future()
            try:
                result.set_result(function())
            except Exception as exc:
                result.set_exception(exc)
            return result

        def sleep(duration):
            self.now += duration
            if events and self.now in events:
                events[self.now]()
            if self.now >= end:
                marker.unlink(missing_ok=True)
        with patch.object(watcher, "time") as clock, patch.object(watcher, "_background", immediate):
            clock.monotonic.side_effect = lambda: self.now
            clock.sleep.side_effect = sleep
            self.assertEqual(watcher.watch(library.path, self.session), 0)
        status = library.path.with_name(watcher.STATUS_NAME)
        return read_json(status).get("reports", {}) if status.exists() else {}  # Without reports there is none.

    def refused(self, code, folder, **kwargs):
        with self.assertRaises(NotCreated) as caught:
            create(kwargs.pop("library", self.library), folder, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertTrue(str(caught.exception))

    def record(self, root, library=None):
        return automatic.record((library or self.library).config(), root)

    def index(self, name="YZ900"):
        return read_json(self.share / name / "report.json")

    def test_first_results_become_a_published_report(self):
        root = self.sample()
        self.refused("no-results", root)
        self.assertFalse((root / "Reports").exists())
        self.six(root)
        before = {p: p.read_bytes() for d in ("Initial Data", "Processed Data") for p in (root / d).rglob("*.*")}
        report, info, _ = create(self.library, root)
        self.assertEqual((info["auto"], len(report.data["figures"])), (True, 6))
        self.assertEqual(report.folder, root / "Reports" / "YZ900")
        self.assertEqual([p.name for p in (root / "Reports").iterdir()], ["YZ900"])
        status = self.publish()
        self.assertEqual(status[report.id]["nas"]["error"], "")
        self.assertEqual(self.record(root)["nas"], "enrolled")
        index = self.index()
        self.assertEqual((index["format"], index["schema"], index["device"]), ("dptk-report", 1, "YZ900"))
        self.assertEqual(len(index["figures"]), 6)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        # A later result joins, and nothing is repeated by further starts.
        self.save(root, PIXIS.format("YZ900", "TG+1BG=0"))
        self.publish()
        self.assertEqual(len(self.index()["figures"]), 7)
        online = (self.share / "YZ900" / "report.json").read_bytes()
        for _ in range(2):
            self.refused("linked", root)
            self.publish()
        self.assertEqual((self.share / "YZ900" / "report.json").read_bytes(), online)
        self.assertEqual(len(self.library.reports()), 1)

    def test_two_detectors_are_listed_with_their_own_conditions(self):
        root = self.sample()
        self.six(root)
        self.save(root, PIXIS.format("YZ900", "TGonly"), mode="self-first")
        create(self.library, root)
        self.publish()
        index = self.index()
        found = {}
        for figure in index["figures"]:
            key = tuple(figure[k] for k in ("detector", "center_wavelength_nm", "integration_seconds", "accumulations"))
            found.setdefault(key, []).append(figure)
        self.assertEqual({key: len(rows) for key, rows in found.items()},
                         {("PIXIS", 760, .08, 25): 4, ("Andor InGaAs", 1100, .5, 4): 3})
        for figure in index["figures"]:
            self.assertEqual((figure["position"], figure["temperature"]), ("p1", "1.67 K"))
            self.assertEqual((figure["field"], figure["angle"]), ("", ""))  # Not recorded, so not stated.
            self.assertIn(figure["scan"], ("TG", "BG", "TG+BG"))
            self.assertNotIn("earlier_for", figure)
            self.assertRegex(figure["versions"][0]["dat_sha256"], "^[0-9a-f]{64}$")
        self.assertEqual({f["title"] for f in index["figures"] if f.get("gate") == 0},
                         {"p1 · TG−BG = 0 V · PIXIS 760 nm", "p1 · TG−BG = 0 V · Andor InGaAs 1100 nm"})
        self.assertEqual({f["drr_background"] for f in index["figures"]}, {"First", "Last"})
        same = [f["drr_group"] for f in index["figures"] if f["detector"] == "PIXIS" and f["scan"] == "TG"]
        self.assertEqual((len(same), len(set(same))), (2, 1))
        self.assertEqual((index["points"], index["sections"], index["map_placeholder"]), ([], [], True))
        # A real map replaces the placeholder and its mark.
        report = Report(root / "Reports" / "YZ900", "YZ900")
        Image.new("RGB", (8, 8), "green").save(self.base / "map.png")
        report.set_map(self.base / "map.png")
        report.publish()
        self.publish()
        self.assertNotIn("map_placeholder", self.index())

    def test_a_report_of_another_computer_is_never_replaced(self):
        for folder in ("YZ301", "YZD301", "D301"):
            with self.subTest(folder=folder), TemporaryDirectory(dir=self.base) as place:
                share = Path(place).resolve() / "_dptk_reports"
                (share / folder).mkdir(parents=True)
                index = share / folder / "report.json"
                index.write_bytes(encode(dict(format="dptk-report", schema=1, device=folder,
                                              report_id="b" * 32, revision=41, figures=[])))
                library = self.computer("PC-" + folder)
                root = self.sample("YZ301", data=self.base / ("data-" + folder))
                self.six(root)
                automatic.set_folders(library, nas=share, data=[root.parent])
                create(library, root)
                before = {p: p.read_bytes() for p in share.rglob("*") if p.is_file()}
                self.publish(library)
                item = self.record(root, library)
                self.assertEqual(item["nas"], "held")
                self.assertIn("NAS already has a report", item["reason"])
                self.assertEqual({p: p.read_bytes() for p in share.rglob("*") if p.is_file()}, before)
                self.assertEqual([p.name for p in share.iterdir()], [folder])
                # Even if the other report vanishes, only the user starts another check.
                index.unlink()
                self.publish(library)
                self.assertFalse(index.exists())
                automatic.retry(library, root)
                self.publish(library)
                self.assertTrue((share / "YZ301" / "report.json").is_file())

    def test_unreadable_or_foreign_files_on_the_nas_also_stop_publishing(self):
        root = self.sample()
        self.six(root)
        create(self.library, root)
        (self.share / "YZ900").mkdir()
        (self.share / "YZ900" / "report.json").write_text("{", encoding="utf-8")
        self.publish()
        self.assertIn("cannot be read", self.record(root)["reason"])
        (self.share / "YZ900" / "report.json").rename(self.share / "YZ900" / "index.html")
        automatic.retry(self.library, root)
        self.publish()
        self.assertIn("already holds files", self.record(root)["reason"])

    def test_two_computers_that_publish_at_the_same_time(self):
        """Both saw a free folder. The first index stays."""
        other, name = self.computer("PC2"), "YZ900"
        self.six(self.sample())
        second = self.sample(data=self.base / "copy")
        self.six(second)
        automatic.set_folders(other, data=[self.base / "copy"])
        rids = []
        for library, root in ((self.library, self.data / name), (other, second)):
            report, *_ = create(library, root)
            rids.append(report.id)
            self.assertEqual(automatic.enroll(library, automatic.folder_key(root), report.id), "enrolled")
        self.publish()
        online = (self.share / name / "report.json").read_bytes()
        status = self.publish(other)
        self.assertEqual(status[rids[1]]["nas"]["error"], "ForeignReport")
        self.assertEqual((self.share / name / "report.json").read_bytes(), online)

    def test_an_offline_nas_is_tried_again_and_gives_one_report(self):
        root = self.sample()
        self.six(root)
        hidden = self.share.with_name("offline")
        self.share.rename(hidden)
        report, *_ = create(self.library, root)
        self.publish(seconds=180)
        self.assertEqual(self.record(root)["nas"], "pending")
        self.assertFalse(self.share.exists())  # Never created by DPTK.
        self.publish(seconds=300, events={self.now + 100: lambda: hidden.rename(self.share)})
        self.assertEqual(self.index()["report_id"], report.id)
        # It also goes away between enrollment and the next upload.
        self.share.rename(hidden)
        self.save(root, PIXIS.format("YZ900", "TG+1BG=0"))
        status = self.publish(seconds=180)
        self.assertTrue(status[report.id]["nas"]["error"])
        self.publish(seconds=1200, events={self.now + 100: lambda: hidden.rename(self.share)})
        self.assertEqual(len(self.index()["figures"]), 7)
        self.assertEqual([p.name for p in self.share.iterdir()], ["YZ900"])

    def test_the_report_waits_for_an_unset_nas_folder(self):
        root = self.sample()
        self.six(root)
        # An enrolled report of another sample, such as YZ301, is no hint where to publish.
        other = self.sample("YZ301")
        self.six(other)
        rid = create(self.library, other)[0].id
        self.publish()
        published = (self.share / "YZ301" / "report.json").read_bytes()
        nas.configure(self.library.path, rid, self.share / "YZ301")  # Enrolled by hand, like the real one.
        automatic.set_folders(self.library, nas="")
        self.assertTrue(self.library.config()["reports"][rid]["nas"]["directory"])
        report = create(self.library, root)[0]
        self.publish()
        self.assertEqual(self.record(root)["nas"], "pending")
        self.assertNotIn("nas", self.library.config()["reports"][report.id])
        self.assertEqual([p.name for p in self.share.iterdir()], ["YZ301"])
        self.assertEqual(len(read_json(report.catalog)["figures"]), 6)
        with patch("core.report.__main__.configuration_path", return_value=self.library.path), patch("builtins.print"):
            self.assertEqual(main(["--nas-folder", str(self.share)]), 0)
            self.assertEqual(main(["--nas-folder", str(self.share / "YZ900")]), 1)
        self.publish()
        self.assertEqual(len(self.index()["figures"]), 6)
        self.assertEqual((self.share / "YZ301" / "report.json").read_bytes(), published)

    def test_windows_that_look_at_once_create_one_report(self):
        root = self.sample()
        self.six(root)

        def attempt(_):
            try:
                return create(ReportLibrary(self.library.path), root)[0].id
            except NotCreated as exc:
                return exc.code
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(attempt, range(4)))
        self.assertEqual(results.count("linked"), 3)
        self.assertEqual(len(self.library.reports()), 1)

    def test_only_clear_and_recent_sample_folders(self):
        for name in ("YZ900", "YZD900", "D900", "yz900"):
            self.assertEqual(sample_key(name), "900")
        for name in ("YZ900 test", "YZ900_old", "D4", "900", "YZ", "", None, "Demo"):
            self.assertEqual(sample_key(name), "")
        root = self.sample()
        self.six(root)
        self.refused("not-sample", self.data)
        copy = self.sample("YZ900 - Copy")
        self.refused("not-sample", copy)
        empty = self.data / "YZ901"
        empty.mkdir()
        self.refused("not-sample", empty)
        nested = self.sample("YZ902", data=root)
        self.refused("outside", nested)
        automatic.set_folders(self.library, data=[])
        with patch.object(automatic.tempfile, "gettempdir", return_value=str(self.base)):
            self.refused("outside", root)
        automatic.set_folders(self.library, data=[self.data])
        self.assertFalse(self.library.reports())
        # A selection inside Initial Data stands for its sample.
        self.assertEqual(automatic.sample_root(root / "Initial Data" / "REF"), root)

    def test_results_of_another_sample_are_refused(self):
        root = self.sample()
        self.save(root, PIXIS.format("YZ999", "TGonly"))
        self.refused("other-sample", root)
        self.save(root, PIXIS.format("YZD900", "TGonly"))  # Another spelling of this sample.
        report, *_ = create(self.library, root)
        self.assertEqual([f["device"] for f in report.data["figures"]], ["YZ900"])
        self.publish()
        self.assertEqual(len(self.index()["figures"]), 1)

    def test_old_samples_wait_for_one_click(self):
        root = self.sample(days=8)
        self.six(root)
        self.refused("old", root)
        self.assertFalse(self.library.reports())
        create(self.library, root, manual=True)
        self.publish()
        self.assertEqual(len(self.index()["figures"]), 6)
        now = time.time()
        self.assertFalse(is_recent([now - 7.1 * 86400, now + 5 * 86400], now))
        self.assertTrue(is_recent([now - 6.9 * 86400], now))
        self.assertFalse(measured_recently(self.base / "missing"))

    def test_only_confirmed_finish_times_make_a_sample_recent(self):
        """A copied or touched CSV is no new measurement."""
        root = self.sample(days=10)
        self.six(root)
        for path in (root / "Initial Data").rglob("*"):
            os.utime(path)
        self.assertFalse(measured_recently(root))
        self.refused("old", root)
        # Neither is an unfinished, failed or unreadable record.
        for status in ("running", "failed"):
            self.acquired(root, status=status, name=status)
        (root / "Initial Data" / "torn.experiment.metadata.json").write_text("{", encoding="utf-8")
        self.assertFalse(measured_recently(root))
        # Data without any record waits for the user.
        legacy = self.sample("YZ300")
        (legacy / "Initial Data" / "run.experiment.metadata.json").unlink()
        self.assertFalse(measured_recently(legacy))
        # An event log that lists its files confirms them too.
        stamp = lambda ago: datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat()
        name = "REF/YZ300_p1_raw.csv"
        events = [dict(event="file_started", file_id="a", utc=stamp(900), output=dict(file=name)),
                  dict(event="file_completed", file_id="a", utc=stamp(60), output=dict(file=name), csv_rows=21)]
        log = legacy / "Initial Data" / "a.experiment.events.jsonl"
        log.write_text(json.dumps(events[0]) + "\n", encoding="utf-8")
        self.assertFalse(measured_recently(legacy))
        log.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        self.assertTrue(measured_recently(legacy))
        info = log.stat()
        self.assertTrue(measured_recently(legacy, records=((log, info.st_size, info.st_mtime_ns),)))
        self.assertFalse(measured_recently(legacy, records=()))
        self.acquired(root)
        self.assertTrue(measured_recently(root))

    def test_an_unlinked_sample_stays_unlinked(self):
        root = self.sample()
        self.six(root)
        report, *_ = create(self.library, root)
        self.publish()
        online = (self.share / "YZ900" / "report.json").read_bytes()
        automatic.unlink(self.library, root)
        self.assertFalse(self.library.reports() or self.library.config()["figures"])
        self.save(root, PIXIS.format("YZ900", "TG+1BG=0"))
        self.refused("unlinked", root)
        self.publish()
        self.assertEqual((self.share / "YZ900" / "report.json").read_bytes(), online)
        # A click reconnects the same report instead of starting a second one.
        again, *_ = create(self.library, root, manual=True)
        self.assertEqual(again.id, report.id)
        self.publish()
        self.assertEqual(len(self.index()["figures"]), 7)
        # Stopping only the NAS publication is also kept.
        nas.configure(self.library.path, report.id, None)
        self.publish()
        self.assertNotIn("nas", self.library.reports()[report.id])

    def test_a_removed_registration_counts_as_unlinked(self):
        root = self.sample()
        self.six(root)
        create(self.library, root)
        cfg = self.library.config()
        cfg["reports"] = {}
        self.library.path.write_bytes(encode(cfg))
        self.refused("unlinked", root)

    def test_a_sample_linked_elsewhere_and_foreign_report_folders(self):
        root = self.sample()
        self.six(root)
        other = root / "Reports" / "YZ900"
        other.mkdir(parents=True)
        (other / "notes.txt").write_text("mine", encoding="utf-8")
        self.refused("blocked", root)
        self.assertEqual([p.name for p in other.iterdir()], ["notes.txt"])
        (other / "notes.txt").unlink()
        create(self.library, root)
        copy = self.sample(data=self.base / "second")
        self.six(copy)
        automatic.set_folders(self.library, data=[self.data, self.base / "second"])
        self.refused("elsewhere", copy, manual=True)

    def test_a_failed_creation_leaves_nothing_behind(self):
        root = self.sample()
        self.six(root)
        with patch.object(Report, "publish", side_effect=OSError("disk full")), self.assertRaises(OSError):
            create(self.library, root)
        self.assertEqual(list((root / "Reports").iterdir()), [])
        self.assertFalse(self.library.reports() or self.record(root))
        # A crash after the folder was completed: the next look connects that report.
        with patch.object(ReportLibrary, "_register", side_effect=OSError("crash")), self.assertRaises(OSError):
            create(self.library, root)
        report, *_ = create(self.library, root)
        self.assertEqual(len(report.data["figures"]), 6)
        self.publish()
        self.assertEqual(self.index()["report_id"], report.id)

    def test_an_existing_report_on_disk_is_only_linked_by_hand(self):
        """A report from another PC or an earlier installation is never touched, nor by the button."""
        for number, place in enumerate((("YZ301",), ("Shared page",), ())):
            with self.subTest(place=place):
                root = self.sample("YZ301", data=self.base / f"data{number}")
                self.save(root, PIXIS.format("YZ301", "TGonly"))
                first = self.computer(f"first{number}")
                output = root / "Reports" / Path(*place)
                report, *_ = first.run("save", "", dict(root=str(root), output=str(output), device="YZ301", auto=False))
                self.save(root, PIXIS.format("YZ301", "BGonly"))
                files = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (root / "Reports").rglob("*") if p.is_file()}
                library = self.computer(f"second{number}")
                automatic.set_folders(library, data=[root.parent])
                before = library.path.read_bytes()
                for manual in (False, True):
                    self.refused("existing", root, library=library, manual=manual)
                self.publish(library)
                self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns)
                                  for p in (root / "Reports").rglob("*") if p.is_file()}, files)
                self.assertEqual(library.path.read_bytes(), before)
                self.assertFalse((self.share / "YZ301").exists())
        # Linking by hand still works, and publishes nothing on the NAS.
        linked, *_ = library.run("link", "", dict(root=str(root), output=str(output)))
        self.assertEqual((linked.id, len(linked.data["figures"])), (report.id, 2))
        self.publish(library)
        self.assertFalse((self.share / "YZ301").exists())

    def test_an_interrupted_creation_continues_only_with_its_own_files(self):
        def crash(library, root):
            with patch.object(ReportLibrary, "_register", side_effect=OSError("crash")), self.assertRaises(OSError):
                create(library, root)
            return root / "Reports" / "YZ900" / "YZ900 Report.assets" / "catalog.json"
        root = self.sample()
        self.six(root)
        catalog = crash(self.library, root)
        # Another PC sees the synced folder but did not start it.
        self.refused("existing", root, library=self.computer("PC2"))
        # Changed since: no longer certain to be only ours.
        original = catalog.read_bytes()
        catalog.write_bytes(original.replace(b"YZ900 Report", b"My own title"))
        self.refused("existing", root)
        catalog.write_bytes(original)
        report, *_ = create(self.library, root)
        self.assertEqual(report.id, json.loads(original)["report_id"])
        self.assertNotIn("creating", automatic.settings(self.library.config()))
        # The proof is used once. A lost registration does not come back by itself.
        cfg = self.library.config()
        cfg["reports"], cfg["automatic"]["samples"] = {}, {}
        self.library.path.write_bytes(encode(cfg))
        self.refused("existing", root)

    def test_clearing_or_changing_the_nas_folder_stops_automatic_publication(self):
        root, manual = self.sample(), self.sample("YZ301")
        self.six(root)
        self.six(manual)
        chosen, *_ = self.library.run("save", "", dict(root=str(manual), device="YZ301"))
        Image.new("RGB", (8, 8), "green").save(self.base / "map.png")
        chosen.set_map(self.base / "map.png")
        chosen.publish()
        nas.configure(self.library.path, chosen.id, self.share / "YZ301")
        report, *_ = create(self.library, root)
        key = automatic.folder_key(root)
        self.assertEqual(automatic.enroll(self.library, key, report.id), "enrolled")
        nas.set_publish_html(self.library.path, report.id, False)
        # Enrolled, but not uploaded yet.
        automatic.set_folders(self.library, nas="")
        with self.assertRaises(ValueError):
            nas.sync_report(self.library.path, report.id)
        self.publish()
        self.assertEqual([p.name for p in self.share.iterdir()], ["YZ301"])
        self.assertEqual(self.record(root)["nas"], "pending")
        # A binding that no longer matches the setting is refused as well, however it came about.
        automatic.set_folders(self.library, nas=self.share)
        automatic.enroll(self.library, key, report.id)
        cfg = self.library.config()
        cfg["automatic"]["nas_folder"] = str(self.base / "elsewhere")
        self.library.path.write_bytes(encode(cfg))
        with self.assertRaisesRegex(ValueError, "NAS reports folder"):
            nas.sync_report(self.library.path, report.id)
        self.assertEqual([p.name for p in self.share.iterdir()], ["YZ301"])
        self.assertTrue(nas.sync_report(self.library.path, chosen.id))
        # The next folder receives the report, with the choices made for it.
        second = self.base / "NAS" / "second"
        second.mkdir()
        automatic.set_folders(self.library, nas=second)
        self.publish()
        self.assertEqual(sorted(p.name for p in (second / "YZ900").iterdir() if not p.name.startswith(".")),
                         ["images", "report.json"])
        self.assertEqual([p.name for p in self.share.iterdir()], ["YZ301"])
        self.assertEqual(self.library.reports()[chosen.id]["nas"]["directory"], str(self.share / "YZ301"))

    def test_clearing_the_nas_folder_stops_a_running_upload(self):
        from core.report import project
        root = self.sample()
        self.six(root)
        report, *_ = create(self.library, root)
        automatic.enroll(self.library, automatic.folder_key(root), report.id)
        real = project.NamedTemporaryFile
        target = self.share / "YZ900"
        for place, images in ((target / "images", 0), (target, 7)):
            # Cleared while this file is being copied, after every earlier check.
            def copying(*args, **kwargs):
                if kwargs["dir"] == place:
                    automatic.set_folders(self.library, nas="")
                return real(*args, **kwargs)
            with self.subTest(during=place.name), patch.object(project, "NamedTemporaryFile", copying), \
                    self.assertRaises(ValueError):
                nas.sync_report(self.library.path, report.id, alive=lambda: True)
            self.assertFalse((target / "report.json").exists())
            self.assertEqual(len(list((target / "images").iterdir())), images)
            automatic.set_folders(self.library, nas=self.share)
            automatic.enroll(self.library, automatic.folder_key(root), report.id)
        self.assertTrue(nas.sync_report(self.library.path, report.id)["updated"])
        self.assertEqual(len(self.index()["figures"]), 6)

    def test_a_manual_report_keeps_its_content(self):
        """An existing report such as YZ301 gets no new fields, revision or NAS folder."""
        root = self.sample("YZ301")
        self.six(root)
        report, *_ = self.library.run("save", "", dict(root=str(root), device="YZ301"))
        names = {"detector", "center_wavelength_nm", "integration_seconds", "accumulations", "acquisition", "_acquisition"}
        self.assertFalse(any(names & row.keys() for row in report.data["figures"]))
        saved = report.catalog.read_bytes()
        self.refused("linked", root)
        self.publish()
        self.assertEqual(report.catalog.read_bytes(), saved)
        self.assertNotIn("nas", self.library.reports()[report.id])
        from core.report.public import public_report
        model = public_report(Report(report.folder, "YZ301"))
        self.assertFalse("map_placeholder" in model or any(names & f.keys() for f in model["figures"]))

    def raw(self, root, stem, rows, header="Vbg_set,Vbg_meas,Vtg_set,Vtg_meas,Ibg,759.9,760.1"):
        path = root / "Initial Data" / "REF" / f"{stem}.csv"
        path.write_text("\n".join([header, *(",".join(map(str, row)) for row in rows)]) + "\n", encoding="utf-8")
        return path

    def test_an_existing_report_learns_the_fixed_gate_without_a_new_version(self):
        root = self.sample()
        self.six(root)
        names = [PIXIS.format("YZ900", scan) for scan in SCANS]
        tg = self.raw(root, names[0], [(1.5, 1.49 + i / 100, i, i, 1e-9, 10, 11) for i in range(3)])
        self.raw(root, names[1], [(i, i, -.0, .01 * i, 1e-9, 10, 11) for i in range(3)])
        self.raw(root, names[2], [(i, i, i, i, 1e-9, 10, 11) for i in range(3)])
        copy = self.base / "NAS" / "YZ900"
        copy.mkdir()
        online = self.share / "YZ900"
        files = lambda: {p: (p.read_bytes(), p.stat().st_mtime_ns) for folder in (online / "images", copy, root / "Processed Data")
                         for p in folder.rglob("*") if p.is_file()}
        plain = lambda index: [{k: v for k, v in f.items() if not k.startswith("fixed_")} for f in index["figures"]]
        with patch.object(acquisition, "WEBSITE_READY", False):  # As published by the earlier DPTK.
            report, *_ = create(self.library, root)
            self.publish()
            nas.set_data_directory(self.library.path, report.id, copy)
            self.save(root, PIXIS.format("YZ900", "TGonly"), mode="self-first")
            self.publish()
        before, kept = self.index(), files()
        self.assertTrue(any(p.suffix == ".dat" and p.is_relative_to(copy) for p in kept))
        self.assertFalse([k for f in before["figures"] for k in f if k.startswith("fixed_")])
        self.publish()
        after = self.index()
        self.assertEqual(after["revision"], before["revision"] + 1)
        self.assertEqual(Counter((f["detector"], f["scan"], f.get("fixed_bg_v"), f.get("fixed_tg_v")) for f in after["figures"]), {
            ("PIXIS", "TG", 1.5, None): 2, ("PIXIS", "BG", None, 0.): 1, ("PIXIS", "TG+BG", None, None): 1,
            ("Andor InGaAs", "TG", None, None): 1, ("Andor InGaAs", "BG", None, None): 1, ("Andor InGaAs", "TG+BG", None, None): 1})
        self.assertEqual(plain(after), plain(before))
        self.assertEqual(files(), kept)
        # Further starts change nothing, even after the original CSV was moved away.
        for _ in range(2):
            tg.unlink(missing_ok=True)
            self.publish()
            self.assertEqual((self.index(), files()), (after, kept))

    def test_an_shg_analysis_states_its_light_points_and_angle(self):
        from core.shg_settings import ShgFitSettings, ShgSettings
        from tests.measurement_record_helpers import motion_run
        from ui_qt.quick.shg_workflow import ShgRequest, export_shg, load_shg
        root = self.sample()
        self.six(root)
        settings = ShgSettings(automatic_window=True, automatic_multiplier=True, protect_peak=True)
        good = motion_run(root, "YZ900_297K_9mW900nm_p1_hwpIN_450nmc_0.2sx1_a", pattern=8, planned=73)
        flat = motion_run(root, "YZ900_297K_9mW900nm_p2_450nmc_0.2sx1_b", amplitude=0.)
        found = [load_shg(ShgRequest(str(root), "single", (("single", str(path)),), settings, ShgFitSettings()))
                 for path in (good, flat)]
        outputs = [export_shg(x) for x in found]
        export_shg(found[0])  # The same images again are the same figures.
        with patch.object(acquisition, "WEBSITE_READY", False):
            create(self.library, root)
            self.publish()
        before = self.index()
        plain = [f for f in before["figures"] if f["workflow"] == "SHG"]
        self.assertEqual(len({f["card"] for f in plain}), 2)
        self.assertFalse([k for f in plain for k in (*f, *f["versions"][0]) if k.startswith(("shg_", "excitation"))])
        self.publish()
        self.assertEqual(self.index()["revision"], before["revision"] + 1)
        self.assertEqual([(f["id"], [v["src"] for v in f["versions"]]) for f in self.index()["figures"]],
                         [(f["id"], [v["src"] for v in f["versions"]]) for f in before["figures"]])
        cards = {}
        for figure in self.index()["figures"]:
            if figure["workflow"] == "SHG":
                cards.setdefault(figure["card"], []).append(figure)
        self.assertEqual(sorted(sorted(f["kind"] for f in rows) for rows in cards.values()), [["Angular", "Polar"]] * 2)
        for rows in cards.values():
            a, b = rows
            self.assertEqual((a["excitation_nm"], a["excitation_power_uw"], a["center_wavelength_nm"]), (900, 9000, 450))
            results = [{k: v for k, v in f["versions"][-1].items() if k.startswith("shg_")} for f in rows]
            self.assertEqual(results[0], results[1])
            if a["position"] == "p2":
                self.assertEqual(results[0], dict(shg_fit_status="no_peak"))
                self.assertEqual((a["shg_planned_points"], a["shg_missing_points"]), (72, 0))
                continue
            self.assertEqual((a["shg_planned_points"], a["shg_missing_points"]), (73, 1))
            fit = found[0].fits[0]
            self.assertEqual((results[0]["shg_fit_status"], results[0]["shg_angle_multiplier"]), ("ok", 2))
            self.assertAlmostEqual(results[0]["shg_xc_deg"], fit.x_center_deg)
            self.assertAlmostEqual(results[0]["shg_xc_error_deg"], fit.x_center_uncertainty_deg)
            self.assertGreater(results[0]["shg_r_squared"], .9)
            self.assertLess(results[0]["shg_window_nm"][0], 450.6)

    def test_light_and_shg_results_say_nothing_that_is_unknown(self):
        from core.report.measured_light import excitation, power_uw, shg_results
        self.assertEqual([power_uw(x + ".csv") for x in ("a_730nm0.02uW_x", "a_1.947uw930nm", "a_900_18mWnm_450nmc", "a_40uWx0.5s", "a_p5_1.5nW")],
                         [.02, 1.947, 18000, 40, .0015])
        self.assertEqual([power_uw(x + ".csv") for x in ("a_730nm", "a_1uW_2uW", "a_0uW", "a_5uwater")], [None] * 4)
        self.assertEqual(excitation(["a_730nm1uW.csv", "b_730nm2uW.csv"]), dict(excitation_nm=730))
        self.assertEqual(excitation(["a_730nm_900nm.csv"]), {})
        self.assertEqual(excitation(["a_730nm1uW_900nmc.csv"], 660.), dict(excitation_nm=660, excitation_power_uw=1))
        fit = dict(x_center_deg=12., x_center_uncertainty_deg=float("nan"))
        analysis = dict(fit_status="poor_fit", r_squared=.4, multiplier_method="manual", angle_multiplier=1., window_nm=[448, 452])
        rows = [dict(role="reference", analysis={}), dict(role="sample", analysis=analysis, angular_fit=fit)]
        twist = dict(possible_twist_angles_deg=[10., -50.], twist_uncertainty_deg=.5)
        self.assertEqual(shg_results(dict(datasets=rows, twist_fit=twist)), dict(
            shg_fit_status="poor_fit", shg_xc_deg=12, shg_r_squared=.4, shg_angle_multiplier=1, shg_window_nm=[448, 452],
            shg_twist_candidates_deg=[10, -50], shg_twist_error_deg=.5))
        self.assertEqual(shg_results(dict(datasets=[dict(role="single", angular_fit=fit)])), {})

    def test_a_fixed_gate_needs_set_voltages_that_agree(self):
        root = self.sample()
        scan = [(1.5, 1.5, i, i, 0, 1, 1) for i in range(3)]
        source = lambda path, **more: dict(role="measurement", name=path.relative_to(root).as_posix(), **more)
        a, b = self.raw(root, "a", scan), self.raw(root, "b", scan)
        self.assertEqual(fixed_gate.read(root, fixed_gate.places(root, [source(a), source(b, size_bytes=b.stat().st_size)])), dict(fixed_bg_v=1.5))
        other = self.raw(root, "c", [(2, *row[1:]) for row in scan])
        measured = self.raw(root, "d", scan, "Vbg_meas,Vbg,Vtg_meas,Vtg,Ibg,759.9,760.1")
        still = self.raw(root, "e", scan[:1] * 3)
        broken = self.raw(root, "f", [*scan, (1.5,)])
        for sources in ([source(a), source(other)], [source(measured)], [source(still)], [source(broken)],
                        [source(a, size_bytes=1)], [dict(role="measurement", name="Initial Data/REF/TGonly.csv")],
                        [dict(role="measurement", name="../a.csv")], []):
            self.assertEqual(fixed_gate.read(root, fixed_gate.places(root, sources)), {}, sources)

    def test_names_state_only_what_all_sources_agree_on(self):
        name = PIXIS.format("YZ900", "TGonly") + ".csv"
        self.assertEqual(acquisition.shared([name, name.replace("0.08sx25", "0.1sx25")]),
                         dict(detector="PIXIS", center_wavelength_nm=760., accumulations=25))
        self.assertEqual(acquisition.shared(["YZ900_p1_TGonly.csv"]), {})
        self.assertEqual(acquisition.shared([name, ""]), {})
        self.assertEqual(acquisition.shared(["a_PIXIS_InGaAs.csv"]), {})


if __name__ == "__main__":
    unittest.main()
