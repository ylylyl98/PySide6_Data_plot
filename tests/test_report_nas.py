"""Exercise the actual publication protocol against an isolated local share."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from core.report import nas, publication
from core.report.__main__ import main
from core.report.library import ReportLibrary
from core.report.project import Report, encode, read_json
from core.report.public import continuation_links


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

    def test_hiding_a_published_figure_keeps_it_online(self):
        self.enroll()
        self.sync()
        before = read_json(self.index)["figures"]
        report = Report(self.report.folder, "YZ98001")
        report.layout["figures"] = dict(visible=dict(hidden=True), hidden=dict(hidden=False))
        report.publish(edit_layout=True)
        self.assertEqual([f["id"] for f in report._page_model()["figures"]], ["hidden"])
        self.sync()
        after = read_json(self.index)["figures"]
        self.assertEqual([f["id"] for f in after], ["visible", "hidden"])
        self.assertEqual(after[0]["versions"], before[0]["versions"])
        self.assertEqual(self.sync()["bytes"], 0)

    def ledger(self):
        return read_json(publication.ledger_path(self.config, self.rid))

    def layout(self, **hidden):
        report = Report(self.report.folder, "YZ98001")
        report.layout["figures"] = {key: dict(hidden=value) for key, value in hidden.items()}
        report.publish(edit_layout=True)

    def test_published_unpublished_and_unknown_figures(self):
        self.enroll()
        self.sync()
        ledger = self.ledger()
        self.assertEqual([publication.status(ledger, k) for k in ("visible", "hidden")], ["published", "unpublished"])
        self.assertEqual(ledger["review"], {})
        # The same NAS folder without a record: absence proves nothing.
        publication.ledger_path(self.config, self.rid).unlink()
        self.assertEqual(self.sync()["review"], 1)
        ledger = self.ledger()
        self.assertEqual([publication.status(ledger, k) for k in ("visible", "hidden")], ["published", "unknown"])
        self.assertIn("not known", ledger["review"]["hidden"])
        # Other figures are still published while one waits for a check.
        self.report = Report(self.report.folder, "YZ98001")
        self.report.data["figures"].append(dict(self.report.data["figures"][0], id="later"))
        self.report.publish()
        self.sync()
        self.assertEqual([f["id"] for f in read_json(self.index)["figures"]], ["visible", "later"])
        ledger = self.ledger()
        self.assertEqual(publication.status(ledger, "hidden"), "unknown")
        # An accepted snapshot settles it for good.
        snapshot = dict(read_json(self.index), revision=1, figures=[
            dict(id="hidden", versions=[dict(src=self.hidden, when="3", dat_sha256="b"*64)])])
        path = self.base / "snapshot.json"
        path.write_bytes(encode(snapshot))
        with patch("core.report.__main__.configuration_path", return_value=self.config), patch("builtins.print"):
            self.assertEqual(main(["--nas-history", "YZ98001", str(path)]), 0)
            path.write_bytes(encode(dict(snapshot, report_id="0"*32)))
            self.assertEqual(main(["--nas-history", "YZ98001", str(path)]), 1)
        online = self.index.read_bytes()
        self.sync()
        self.assertEqual(self.index.read_bytes(), online)
        ledger = self.ledger()
        self.assertEqual(publication.status(ledger, "hidden"), "published")
        self.assertIn("versions match", ledger["review"]["hidden"])

    def test_vanished_figure_is_checked_instead_of_restored(self):
        self.enroll()
        self.layout(hidden=False)
        self.sync()
        index = read_json(self.index)
        self.assertEqual(len(index["figures"]), 2)
        # An older program removed it from the index.
        self.index.write_bytes(encode(dict(index, figures=index["figures"][:1])))
        self.report = Report(self.report.folder, "YZ98001")
        self.report.data["title"] = "Changed"
        self.report.publish()
        for _ in range(2):
            self.assertEqual(self.sync()["review"], 1)
            self.assertEqual([f["id"] for f in read_json(self.index)["figures"]], ["visible"])
        self.assertEqual(read_json(self.index)["title"], "Changed")
        self.assertEqual(len(self.ledger()["figures"]["hidden"]), 1)
        self.assertIn("versions match", self.ledger()["review"]["hidden"])

    def test_unknown_predecessor_has_no_link_and_is_marked(self):
        first, second = self.report.data["figures"]
        third = dict(first, id="third", continues="hidden")
        second["continues"] = "visible"
        self.report.data["figures"].append(third)
        self.report.publish()
        self.enroll()
        (self.target / "images").mkdir(parents=True)
        self.sync()
        model = read_json(self.index)
        self.assertEqual([f["id"] for f in model["figures"]], ["visible", "third"])
        self.assertEqual(continuation_links(self.report, model), {})
        self.assertNotIn("continue", self.index.read_text(encoding="utf-8"))
        self.assertEqual(set(self.ledger()["review"]), {"hidden", "third"})

    def evidence(self, *snapshots, moved=(), **changes):
        """Server evidence. Each snapshot is (revision, [(figure, position, content)])."""
        versions, listed = [], []
        for revision, items in snapshots:
            places = []
            for figure, i, name in items:
                row = dict(figureId=figure, versionIndex=i, dat_sha256="b"*64, src=name, full_src=self.full)
                if row not in versions:
                    versions.append(row)
                places.append(versions.index(row))
            listed.append(dict(revision=revision, members=[[i, i + 1] for i in places], version_count=len(places),
                               figure_count=len({versions[i]["figureId"] for i in places}),
                               not_unique_in_manifest=places))
        data = dict(schema=1, device="YZ98001", report_id=self.rid, snapshots=listed, versions=versions,
                    comparison=dict(committed_history=dict(removed_keys_with_matching_dat_and_both_pngs=[
                        dict(previous_key=a, same_content_keys=[b], last_seen_revision=1, next_observed_revision=2)
                        for a, b in moved])))
        path = self.base / "accepted.json"
        path.write_bytes(encode({**data, **changes}))
        return path, sha256(path.read_bytes()).hexdigest()

    def register(self, *args, **kwargs):
        return publication.add_registrations(self.config, self.rid, "YZ98001", *self.evidence(*args, **kwargs))

    def test_written_and_registered_are_separate_evidence(self):
        self.enroll()
        self.sync()
        online = self.index.read_bytes()
        self.assertEqual(publication.awaiting_registration(self.ledger(), read_json(self.index)),
                         [("visible", 0), ("visible", 1)])
        # An unmatched DAT in the manifest does not deny the registration.
        self.register((1, [("visible", 0, self.focus)]))
        ledger = self.ledger()
        self.assertEqual(publication.awaiting_registration(ledger, read_json(self.index)), [("visible", 1)])
        self.assertEqual((len(ledger["figures"]["visible"]), len(ledger["registered"]["visible"])), (2, 1))
        before = publication.ledger_path(self.config, self.rid).read_bytes()
        self.register((1, [("visible", 0, self.focus)]))
        self.assertEqual(publication.ledger_path(self.config, self.rid).read_bytes(), before)
        self.assertEqual(self.sync()["review"], 0)
        self.assertEqual(self.index.read_bytes(), online)

    def test_registration_before_the_first_check_leaves_the_rest_unknown(self):
        self.enroll()
        self.register((1, [("visible", 0, self.focus)]))
        self.sync()
        self.assertEqual([publication.status(self.ledger(), k) for k in ("visible", "hidden")], ["published", "unknown"])

    def test_moved_versions_are_linked_both_ways_and_not_restored(self):
        self.enroll()
        self.register((1, [("old", 0, self.focus)]), (2, [("visible", 0, self.focus)]),
                      moved=[(["old", 0], ["visible", 0])])
        self.sync()
        ledger = self.ledger()
        self.assertEqual(publication.counterparts(ledger, "old", 0), [["visible", 0]])
        self.assertEqual(publication.counterparts(ledger, "visible", 0), [["old", 0]])
        self.assertIn("another ID (visible)", ledger["review"]["old"])
        self.assertEqual([f["id"] for f in read_json(self.index)["figures"]], ["visible"])

    def test_registered_figure_that_vanished_needs_its_original_record(self):
        self.enroll()
        self.register((1, [("hidden", 0, self.hidden), ("lost", 0, "images/" + "c"*64 + ".png")]), (2, [("visible", 0, self.focus)]))
        self.layout(hidden=False)
        (self.target / "images").mkdir(parents=True)
        self.report = Report(self.report.folder, "YZ98001")
        self.sync()
        self.sync()
        self.assertNotIn("lost", self.index.read_text(encoding="utf-8"))
        self.assertIn("complete original record", self.ledger()["review"]["lost"])

    def test_reused_registered_position_is_marked(self):
        self.enroll()
        self.register((1, [("visible", 0, self.focus), ("visible", 1, self.hidden)]))
        self.sync()
        self.assertIn("another result", self.ledger()["review"]["visible"])

    def test_bad_registration_evidence_changes_nothing(self):
        self.enroll()
        self.sync()
        path = publication.ledger_path(self.config, self.rid)
        before = path.read_bytes()
        good = (1, [("visible", 0, self.focus)])
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            publication.add_registrations(self.config, self.rid, "YZ98001", self.evidence(good)[0], "0"*64)
        for args, options in (((good,), dict(report_id="0"*32)), ((good,), dict(device="YZ1")),
                              (((1, [("visible", 1, self.focus)]),), {}),
                              (((1, [("visible", 0, "../x.png")]),), {}),
                              (((1, [("visible", 0, self.focus), ("other", 0, self.hidden)]),),
                               dict(moved=[(["visible", 0], ["other", 0])])),
                              ((good,), dict(snapshots=[dict(revision=1, members=[[0, 9]], version_count=9, figure_count=1)]))):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.register(*args, **options)
        self.assertEqual(path.read_bytes(), before)

    def test_damaged_ledger_is_set_aside_and_does_not_block(self):
        self.enroll()
        self.sync()
        path = publication.ledger_path(self.config, self.rid)
        path.write_text("{broken", encoding="utf-8")
        self.sync()
        self.assertEqual(path.with_suffix(".damaged").read_text(encoding="utf-8"), "{broken")
        self.assertEqual(publication.status(self.ledger(), "hidden"), "unknown")

    def test_changed_published_history_is_not_published(self):
        self.enroll()
        self.sync()
        old = self.index.read_bytes()
        saved = self.report.data["figures"][0]["versions"]
        extra = dict(src=self.hidden, when="0")
        for versions in ([extra, *saved], saved[::-1], saved[:1]):
            report = Report(self.report.folder, "YZ98001")
            report.data["figures"][0]["versions"] = versions
            report.publish()
            with self.assertRaisesRegex(ValueError, "published history"):
                self.sync()
            self.assertEqual(self.index.read_bytes(), old)
        report = Report(self.report.folder, "YZ98001")
        report.data["figures"][0]["versions"] = [*saved, extra]
        report.publish()
        self.sync()
        self.assertEqual(len(read_json(self.index)["figures"][0]["versions"]), 3)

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
