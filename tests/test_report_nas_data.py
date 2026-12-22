"""A report may only refer to results whose DAT, metadata and PNG are complete on the NAS."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from core.report import nas, nas_data
from core.report.__main__ import main
from core.report.project import Report, encode, read_json
from tests.test_report_nas import png


def digest(data):
    return sha256(data).hexdigest()


class NasDataTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.config = self.base / "config.json"
        self.root = self.base / "experiment" / "YZ98001"
        self.folder = self.root / "Processed Data" / "DRR"
        self.folder.mkdir(parents=True)
        (self.root / "Initial Data").mkdir()
        (self.root / "Initial Data" / "raw.csv").write_text("acquiring", encoding="utf-8")
        self.share = self.base / "NAS"
        self.data = self.share / "measurements" / "YZ98001"
        self.data.mkdir(parents=True)
        self.index = self.share / "reports" / "YZ98001" / "report.json"
        report = Report(self.base / "Dropbox", "YZ98001")
        self.rid = report.id
        report.data["map"] = report.store(png("green"))
        report.data["figures"] = []
        self.save(report, "old", "red")
        report.publish()
        info = dict(root=str(self.root), output=str(report.folder), device="YZ98001", title="Test", auto=True)
        self.config.write_bytes(encode(dict(port=43120, figures={}, reports={self.rid: info})))
        nas.configure(self.config, self.rid, self.index.parent)
        self.sync()  # Published before the check was enabled.
        nas.set_data_directory(self.config, self.rid, self.data)

    def export(self, stem, color, values="1 2 3", picture=None):
        """What DPTK saves for one result. Returns the digests of the PNG and the DAT."""
        dat, image = self.folder / f"{stem}.dat", self.folder / (picture or f"{stem}.png")
        dat.write_text(values + stem, encoding="utf-8")
        image.write_bytes(png(color))
        sidecar = self.folder / f"{stem}.metadata.json"
        figures = read_json(sidecar)["figures"] if sidecar.exists() else {}
        sidecar.write_bytes(encode(dict(figures={**figures, image.name: {"plot": {}}})))
        return digest(image.read_bytes()), digest(dat.read_bytes())

    def save(self, report, key, color, **kwargs):
        image, dat = self.export(key, color, **kwargs)
        version = dict(src=report.store(png(color)), when="1", dat_sha256=dat)
        row = next((r for r in report.data["figures"] if r["id"] == key), None)
        if row is None:
            report.data["figures"].append(dict(
                id=key, position="p1", workflow="DRR", editable=True, product="DR/R", title=key, png_sha256=image,
                dat=f"Processed Data/DRR/{key}.dat", metadata=f"Processed Data/DRR/{key}.metadata.json",
                dat_sha256=dat, versions=[version]))
        else:
            row["versions"].append(version)
            row.update(dat_sha256=dat, png_sha256=image)

    def add(self, key, color, **kwargs):
        report = Report(self.base / "Dropbox", "YZ98001")
        self.save(report, key, color, **kwargs)
        report.publish()

    def sync(self, **kwargs):
        return nas.sync_report(self.config, self.rid, **kwargs)

    def ids(self):
        return [f["id"] for f in read_json(self.index)["figures"]]

    def handoff(self):
        return read_json(nas_data.handoff_path(self.config, self.rid))

    def on_nas(self, name):
        return self.data / "Processed Data" / "DRR" / name

    def test_files_arrive_before_the_report_and_are_sent_once(self):
        self.add("new", "blue")
        order, write = [], nas.write
        with patch.object(nas_data, "_upload", side_effect=lambda p, i, c, f=nas_data._upload: (
                order.append(p.name), f(p, i, c))), \
                patch.object(nas, "write", side_effect=lambda p, *a, **k: (order.append(p.name), write(p, *a, **k))):
            result = self.sync()
        self.assertEqual(result["data_files"], 3)
        self.assertLess(max(order.index(f"new{x}") for x in (".dat", ".metadata.json", ".png")),
                        order.index("report.json"))
        for suffix in (".dat", ".metadata.json", ".png"):
            local = self.folder / f"new{suffix}"
            copy = self.on_nas(local.name)
            self.assertEqual(copy.read_bytes(), local.read_bytes())
            # The backup recognises its own files by size and content, and keeps the time.
            self.assertAlmostEqual(copy.stat().st_mtime, local.stat().st_mtime, delta=1)
        self.assertEqual(self.ids(), ["old", "new"])
        handoff = self.handoff()
        self.assertEqual(handoff["state"], "ready")
        self.assertEqual({(f["path"], f["state"]) for f in handoff["files"]}, {
            (f"YZ98001/Processed Data/DRR/new{x}", "ready") for x in (".dat", ".metadata.json", ".png")})
        with patch.object(nas_data, "_upload", side_effect=AssertionError("sent twice")):
            self.assertEqual(self.sync()["data_files"], 0)
        # Neither raw files nor results published earlier are touched.
        self.assertFalse((self.data / "Initial Data").exists())
        self.assertFalse(self.on_nas("old.dat").exists())
        self.assertFalse(list(self.share.rglob("*.partial")))

    def test_a_copy_from_the_backup_is_not_sent_again(self):
        self.add("new", "blue")
        target = self.on_nas("new.dat")
        target.parent.mkdir(parents=True)
        target.write_bytes((self.folder / "new.dat").read_bytes())
        before = target.stat().st_mtime_ns
        self.assertEqual(self.sync()["data_files"], 2)
        self.assertEqual(target.stat().st_mtime_ns, before)

    def test_waiting_for_the_backup(self):
        nas.set_data_directory(self.config, self.rid, self.data, upload=False)
        self.add("new", "blue")
        before = self.index.read_bytes()
        with self.assertRaises(nas_data.DataNotReady):
            self.sync()
        self.assertEqual(self.index.read_bytes(), before)
        self.assertFalse(self.on_nas("new.dat").exists())
        handoff = self.handoff()
        self.assertEqual((handoff["state"], handoff["uploader"], len(handoff["files"])), ("pending", "backup", 3))
        for item in handoff["files"]:  # What the backup does with the list.
            target = Path(handoff["target"]) / item["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            data = (self.root.parent / item["path"]).read_bytes()
            self.assertEqual(digest(data), item["sha256"])
            target.write_bytes(data)
        self.assertEqual(self.sync()["data_files"], 0)
        self.assertEqual(self.ids(), ["old", "new"])
        self.assertEqual(self.handoff()["state"], "ready")

    def test_a_failed_transfer_keeps_the_report_and_resumes(self):
        self.add("new", "blue")
        before, real, calls = self.index.read_bytes(), nas_data._upload, []

        def flaky(path, item, check):
            calls.append(path.name)
            if path.name.endswith(".metadata.json"):
                raise OSError(64, "network name deleted")
            return real(path, item, check)

        with patch.object(nas_data, "_upload", side_effect=flaky), self.assertRaises(OSError):
            self.sync()
        self.assertEqual(self.index.read_bytes(), before)
        self.assertEqual(self.handoff()["state"], "pending")
        # A new process has no memory of the attempt and sends only the missing file.
        self.assertEqual(self.sync()["data_files"], 1)
        self.assertEqual(self.ids(), ["old", "new"])

    def test_an_interrupted_or_damaged_copy_never_gets_the_final_name(self):
        self.add("new", "blue")
        real = nas_data._digest_of
        with patch.object(nas_data, "_digest_of", side_effect=lambda p: "0"*64 if p.suffix == ".partial" else real(p)), \
                self.assertRaises(OSError):
            self.sync()
        self.assertFalse([p for p in self.data.rglob("*") if p.is_file()])
        self.assertEqual(self.ids(), ["old"])

    def test_files_of_another_version_hold_the_report(self):
        self.add("new", "blue")
        dat = self.folder / "new.dat"
        good = dat.read_bytes()
        for change in (lambda: dat.write_text("half", encoding="utf-8"),
                       lambda: dat.unlink(),
                       lambda: (dat.write_bytes(good), (self.folder / "new.png").write_bytes(png("pink"))),
                       lambda: (self.folder / "new.metadata.json").write_text('{"figures": {', encoding="utf-8")):
            change()
            with self.assertRaises(nas_data.DataNotReady):
                self.sync()
            self.assertEqual(self.ids(), ["old"])
            self.assertEqual(self.handoff()["problems"][0]["figure"], "new")
        self.assertFalse([p for p in self.data.rglob("*") if p.is_file()])

    def test_explicit_metadata_binding_to_another_dat_holds_the_report(self):
        self.add("new", "blue")
        before = self.index.read_bytes()
        sidecar = self.folder / "new.metadata.json"
        payload = read_json(sidecar)
        for wrong in ("old.dat", "../new.dat", None, ""):
            with self.subTest(wrong=wrong):
                payload["figures"]["new.png"]["data_file"] = wrong
                sidecar.write_bytes(encode(payload))
                with self.assertRaises(nas_data.DataNotReady):
                    self.sync()
                self.assertEqual(self.index.read_bytes(), before)
                self.assertEqual(self.handoff()["state"], "pending")
                self.assertFalse(self.on_nas("new.dat").exists())
        payload["figures"]["new.png"]["data_file"] = "new.dat"
        sidecar.write_bytes(encode(payload))
        self.assertEqual(self.sync()["data_files"], 3)
        self.assertEqual(self.ids(), ["old", "new"])
        self.assertEqual(self.sync()["data_files"], 0)

    def test_invalid_or_unrelated_metadata_does_not_publish(self):
        self.add("new", "blue")
        sidecar = self.folder / "new.metadata.json"
        for figures in (["new.png"], {"new.png": None}, {"other.png": {"data_file": "new.dat"}}):
            with self.subTest(figures=figures):
                sidecar.write_bytes(encode(dict(figures=figures)))
                with self.assertRaises(nas_data.DataNotReady):
                    self.sync()
                self.assertEqual(self.ids(), ["old"])

    def test_changed_results_go_beside_the_old_ones(self):
        self.add("new", "blue")
        self.sync()
        first = {p: p.read_bytes() for p in self.data.rglob("*") if p.is_file()}
        # Same DAT, another picture: only the PNG and the grown metadata are new.
        self.add("new", "yellow", picture="new_view_001.png")
        self.assertEqual(self.sync()["data_files"], 2)
        # Other values under the same names.
        self.add("new", "purple", values="4 5 6")
        self.sync()
        for path, data in first.items():
            self.assertEqual(path.read_bytes(), data)
        dat = (self.folder / "new.dat").read_bytes()
        version = self.data.parent / "_versions" / digest(dat) / "YZ98001/Processed Data/DRR/new.dat"
        self.assertEqual(version.read_bytes(), dat)
        self.assertEqual(len(read_json(self.index)["figures"][1]["versions"]), 3)
        with patch.object(nas_data, "_upload", side_effect=AssertionError("sent twice")):
            self.sync()

    def test_two_writers_leave_one_complete_copy(self):
        self.add("new", "blue")
        start, real, errors = threading.Barrier(2), nas_data._upload, []

        def together(path, item, check):
            if path.suffix == ".dat":
                start.wait(10)
            return real(path, item, check)

        def run():
            try:
                self.sync()
            except Exception as error:
                errors.append(error)

        with patch.object(nas_data, "_upload", side_effect=together):
            threads = [threading.Thread(target=run) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(60)
        # Whoever loses a race may have to try again. The result is never mixed.
        self.assertLess(len(errors), 2, errors)
        self.sync()
        self.assertEqual(self.on_nas("new.dat").read_bytes(), (self.folder / "new.dat").read_bytes())
        self.assertFalse(list(self.share.rglob("*.partial")))
        self.assertFalse((self.data.parent / "_versions").exists())
        self.assertEqual(self.ids(), ["old", "new"])

    def test_a_file_that_changes_on_the_nas_stops_the_index(self):
        self.add("new", "blue")
        prepare = nas_data.Gate.prepare

        def then_change(gate, *args):
            prepare(gate, *args)
            self.on_nas("new.dat").write_text("changed", encoding="utf-8")

        with patch.object(nas_data.Gate, "prepare", then_change), self.assertRaises(nas_data.DataNotReady):
            self.sync()
        self.assertEqual(self.ids(), ["old"])

    def test_a_stopped_session_sends_nothing_more(self):
        self.add("new", "blue")
        with self.assertRaises(RuntimeError):
            self.sync(alive=lambda: False)
        self.assertFalse([p for p in self.data.rglob("*") if p.is_file()])

    def test_settings(self):
        with patch("core.report.__main__.configuration_path", return_value=self.config), patch("builtins.print"):
            for bad in (self.root, self.index.parent, self.share, self.data / "missing"):
                self.assertEqual(main(["--nas-data", "YZ98001", str(bad)]), 1)
            self.assertEqual(main(["--nas-data", "YZ98001", str(self.data), "--wait-for-backup"]), 0)
            self.assertFalse(read_json(self.config)["reports"][self.rid]["nas"]["data_upload"])
            self.assertEqual(main(["--nas-data", "YZ98001", "-"]), 0)
        self.assertEqual(read_json(self.config)["reports"][self.rid]["nas"], dict(directory=str(self.index.parent)))
        self.add("new", "blue")  # Without the check, publishing is as before.
        self.sync()
        self.assertEqual(self.ids(), ["old", "new"])
        self.assertFalse(list(self.data.iterdir()))


if __name__ == "__main__":
    unittest.main()
