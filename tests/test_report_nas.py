"""Exercise the actual publication protocol against an isolated local share."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from core.report import nas
from core.report.__main__ import main
from core.report.library import ReportLibrary
from core.report.project import Report, encode, read_json


def png(color):
    data = BytesIO()
    Image.new("RGB", (4, 3), color).save(data, "PNG")
    return data.getvalue()


class NasTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.config = self.base / "config.json"
        self.target = self.base / "NAS" / "YZ98001"
        self.index = self.target / "report.json"
        self.root = self.base / "experiment"
        self.root.mkdir()
        self.report = Report(self.base / "Dropbox", "YZ98001")
        self.rid = self.report.id
        self.focus, self.full, self.hidden = [self.report.store(png(c)) for c in ("red", "blue", "gray")]
        self.report.data["map"] = self.report.store(png("green"))
        row = dict(id="visible", position="pan1", workflow="DRR", editable=True, product="DR/R",
                   dat="local-only.dat", dat_sha256="b"*64, versions=[
                       dict(src=self.focus, full_src=self.full, when="1"),
                       dict(src=self.focus, full_src=self.full, when="2")])
        self.report.data["figures"] = [row, dict(row, id="hidden", versions=[dict(src=self.hidden, when="3")])]
        self.report.layout["figures"]["hidden"] = dict(hidden=True, note="private note")
        self.report.publish()
        self.binding = dict(root=str(self.root), output=str(self.report.folder), device="YZ98001", title="Test", auto=True)
        self.config.write_bytes(encode(dict(port=43120, figures={}, reports={self.rid: self.binding})))

    def sync(self, **kwargs):
        return nas.sync_report(self.config, self.rid, **kwargs)

    def enroll(self):
        nas.configure(self.config, self.rid, self.target)

    def test_only_verified_visible_assets_and_no_warm_reads_or_rewrites(self):
        with self.assertRaises(ValueError):
            self.sync()
        self.assertFalse(self.target.exists())
        self.enroll()
        self.assertEqual(self.sync()["copied"], 3)
        self.assertEqual(len(list(self.target.rglob("*.png"))), 3)
        self.assertFalse((self.target / self.hidden).exists())
        self.assertFalse(list(self.target.rglob("*.dat")))
        data = self.index.read_text(encoding="utf-8")
        page = (self.target / "index.html").read_text(encoding="utf-8")
        self.assertIn("Full X", page)
        self.assertIn(self.full, page)
        for word in ("127.0.0.1", "fetch(", "iframe", "dat_sha256", "token", "link_seed", "base64,"):
            self.assertNotIn(word, page)
        for forbidden in ("local-only", "private note", "Dropbox", "token", "link_seed", "43120"):
            self.assertNotIn(forbidden, data)
        with patch.object(nas, "_validate", side_effect=AssertionError("redundant image read")), \
                patch.object(nas, "write", side_effect=AssertionError("redundant write")):
            self.assertEqual(self.sync()["bytes"], 0)
        (self.target / self.full).unlink()
        result = self.sync()
        self.assertEqual(result["copied"], 1)
        self.assertFalse(result["updated"])

    def test_optional_html_survives_relink_and_preserves_old_page(self):
        self.enroll()
        self.assertEqual(self.sync()["html_status"], "updated")
        page = self.target / "index.html"
        old = page.read_bytes()
        nas.set_publish_html(self.config, self.rid, False)
        self.enroll()
        self.report.figure("visible")["versions"].append(dict(src=self.full, when="3"))
        self.report.publish()
        with patch.object(nas, "_publish_html") as publish:
            result = self.sync()
            publish.assert_not_called()
        self.assertEqual(result["html_status"], "disabled")
        self.assertTrue(result["updated"])
        self.assertEqual(page.read_bytes(), old)
        nas.set_publish_html(self.config, self.rid, True)
        self.assertEqual(self.sync()["html_status"], "updated")
        self.assertNotEqual(page.read_bytes(), old)

    def test_foreign_page_does_not_block_json(self):
        self.enroll()
        self.target.mkdir(parents=True)
        page = self.target / "index.html"
        page.write_bytes(b"foreign")
        self.assertEqual(self.sync()["html_status"], "skipped")
        self.assertEqual(page.read_bytes(), b"foreign")
        self.assertEqual(read_json(self.index)["report_id"], self.rid)

    def test_html_errors_do_not_fail_json(self):
        self.enroll()
        page = self.target / "index.html"
        with patch.object(nas, "render_html", side_effect=RuntimeError("render failed")):
            self.assertEqual(self.sync()["html_status"], "failed")
        committed = self.index.read_bytes()
        page.mkdir()
        self.assertEqual(self.sync()["html_status"], "failed")
        page.rmdir()
        with patch.object(nas, "write", side_effect=PermissionError()) as writer:
            self.assertEqual(self.sync()["html_status"], "failed")
            self.assertEqual(writer.call_args.args[0], page)
        self.assertEqual(self.index.read_bytes(), committed)
        self.assertEqual(self.sync()["html_status"], "updated")

    def test_new_image_then_index_and_failed_transfer_leaves_prior_page(self):
        self.enroll()
        self.sync()
        old = self.index.read_bytes()
        old_page = (self.target / "index.html").read_bytes()
        src = self.report.store(png("orange"))
        self.report.figure("visible")["versions"].append(dict(src=src, full_src=self.full, when="3"))
        self.report.publish()
        output = self.target / src
        write = nas.write

        def offline(path, data, **kwargs):
            if path == output:
                raise OSError("network is down")
            write(path, data, **kwargs)

        with patch.object(nas, "write", side_effect=offline), self.assertRaises(OSError):
            self.sync()
        self.assertEqual(self.index.read_bytes(), old)
        self.assertEqual((self.target / "index.html").read_bytes(), old_page)
        self.assertFalse(output.exists())
        result = self.sync()
        self.assertEqual(result["copied"], 1)
        self.assertEqual(result["revision"], read_json(self.index)["revision"])
        self.assertEqual(output.read_bytes(), png("orange"))

    def test_reject_changed_local_input_or_inconsistent_layout(self):
        self.enroll()
        path = self.report.image(self.focus)
        path.write_bytes(png("navy"))
        with self.assertRaises(ValueError):
            self.sync()
        self.assertFalse(self.index.exists())
        path.write_bytes(png("red"))
        self.report.layout_path.write_bytes(self.report.layout_path.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.sync()
        self.assertFalse(self.index.exists())

    def test_equal_revision_conflict_newer_or_foreign_destination_is_preserved(self):
        self.enroll()
        self.sync()
        original = read_json(self.index)
        for fields in [dict(title="another editor"), dict(revision=999), dict(report_id="c"*32)]:
            data = encode(dict(original, **fields))
            self.index.write_bytes(data)
            with self.assertRaises(ValueError):
                self.sync()
            self.assertEqual(self.index.read_bytes(), data)

    def test_cancel_unlink_and_local_path_validation(self):
        for path in (self.target.parent / "YZ98006", self.report.folder / "YZ98001", self.root / "YZ98001"):
            with self.assertRaises(ValueError):
                nas.configure(self.config, self.rid, path)
        self.enroll()
        with self.assertRaises(RuntimeError):
            self.sync(alive=lambda: False)
        self.assertFalse(self.target.exists())
        self.sync()
        nas.configure(self.config, self.rid, None)
        with self.assertRaises(ValueError):
            self.sync()
        self.assertTrue(self.index.exists())

    def test_change_during_transfer_cannot_advance_the_index(self):
        self.enroll()
        write = nas.write

        def unlinked(path, data, **kwargs):
            write(path, data, **kwargs)
            if path.name.startswith("nas-verified-"):
                nas.configure(self.config, self.rid, None)

        with patch.object(nas, "write", side_effect=unlinked), self.assertRaises(ValueError):
            self.sync()
        self.assertFalse(self.index.exists())

    def test_cli_and_relink_preserve_local_enrollment_only_for_same_source(self):
        with patch("core.report.__main__.configuration_path", return_value=self.config), patch("builtins.print"):
            self.assertEqual(main(["--nas-link", "YZ98001", str(self.target)]), 0)
            self.assertTrue(self.index.is_file())
            lib = ReportLibrary(self.config)
            lib.run("save", self.rid, dict(self.binding, title="Changed", nas={"directory": "not trusted"}))
            self.assertEqual(lib.reports()[self.rid]["nas"]["directory"], str(self.target))
            self.assertEqual(main(["--nas-sync", "YZ98001"]), 0)
            self.assertEqual(read_json(self.index)["title"], "Changed")
            self.assertEqual(main(["--nas-unlink", "YZ98001"]), 0)
            self.assertNotIn("nas", lib.reports()[self.rid])
            self.assertTrue(self.index.is_file())


if __name__ == "__main__":
    unittest.main()
