"""PL, SHG and Megasweep figures name the exact file behind each version, also in earlier reports."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from core.report import data_files, nas, nas_data
from core.report.library import ReportLibrary
from core.report.project import Report, read_json

SOURCE = "YZ900_p1_1.67KPL_660nm5uW_760nmc_8sx1_TGonly_PIXIS"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


class DataFileTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "data" / "YZ900"
        self.processed = self.root / "Processed Data"
        (self.root / "Initial Data").mkdir(parents=True)
        self.share, self.copy = self.base / "NAS" / "reports" / "YZ900", self.base / "NAS" / "YZ900"
        self.share.parent.mkdir(parents=True)
        self.copy.mkdir()
        self.color = 0

    def image(self, path):
        self.color += 1
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (4, 3), (self.color, 0, 0)).save(path)

    def pl(self, stem=SOURCE, **changes):
        folder = self.processed / "PL"
        dat = folder / f"{stem}_PL_linear.dat"
        names = [f"{stem}_PL_{x}.png" for x in ("linear", "log")]
        for name in names:
            self.image(folder / name)
        dat.write_text("Energy\t1\t2\n1\t3\t4\n2\t5\t6\n" + stem, encoding="utf-8")
        plot = dict(xlim=[1, 2], ylim=[1, 2], title=stem, xlabel="Energy", ylabel="TG (V)", vmin=3, vmax=6, cmap="viridis", cbar_label="PL")
        payload = dict(operation="PL", outputs=[*names, dat.name], sources=[dict(role="measurement", name=f"Initial Data/PL/{stem}.csv",
                       modified_utc="2026-12-20T00:00:00Z")], processing={},
                       figures={n: dict(data_file=dat.name, plot=dict(plot, log_scale=n.endswith("log.png"))) for n in names},
                       pl_display_output=dict(filename=dat.name, sha256=digest(dat)))
        payload.update(changes)
        dat.with_suffix(".metadata.json").write_text(json.dumps(payload), encoding="utf-8")
        return dat

    def shg(self):
        folder = self.processed / "SHG" / "single_YZ900_p1_a"
        names = ["shg_angular.png", "shg_polar.png"]
        for name in names:
            self.image(folder / name)
        (folder / "shg.xlsx").write_bytes(b"workbook")
        (folder / "analysis_settings.json").write_text(json.dumps(dict(
            workflow="SHG", created_utc="2026-12-20T00:00:00Z", outputs=[*names, "shg.xlsx"],
            inputs=[dict(role="measurement", filename="YZ900_p1_7mW900nm_450nmc.csv", modified_utc="2026-12-20T00:00:00Z")])), encoding="utf-8")
        return folder / "shg.xlsx"

    def megasweep(self, stem="rc_at_1.65eV"):
        table = self.processed / "Megasweep" / "YZ900_pa_scan" / f"{stem}.csv"
        self.image(table.with_suffix(".png"))
        table.write_text("Vbg_set,Vtg_set,RC\n0,0,1\n", encoding="utf-8")
        table.with_suffix(".json").write_text(json.dumps(dict(source_path="YZ900_pa_scan.csv", mode="Reflection", kind="map", parameters={})), encoding="utf-8")
        return table

    def link(self, automatic=False):
        self.library = ReportLibrary(self.base / "PC" / "report-links.json")
        report, *_ = self.library.run("save", "", dict(root=str(self.root), device="YZ900"))
        report.data["map"] = report.store((next(self.processed.rglob("*.png"))).read_bytes())
        if automatic:
            report.data["automatic"] = True
        report.publish()
        nas.configure(self.library.path, report.id, self.share)
        self.library.run("startup", report.id, {})
        self.rid, self.folder = report.id, report.folder

    def start(self):
        self.library.run("startup", self.rid, {})
        return nas.sync_report(self.library.path, self.rid)

    def index(self):
        return read_json(self.share / "report.json")

    def rows(self):
        return {f["kind"]: f for f in self.index()["figures"]}

    def earlier(self):
        """Forget the bindings, as in a report made and published by an earlier DPTK."""
        report = Report(self.folder, "YZ900")
        for row in report.data["figures"]:
            for version in row["versions"]:
                version.pop("dat_sha256", None), version.pop("data_file", None)
        report.publish()

    def files(self, *folders):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for f in folders for p in f.rglob("*") if p.is_file()}

    def test_each_kind_names_its_own_file(self):
        dat, book, table = self.pl(), self.shg(), self.megasweep()
        self.link()
        self.start()
        rows = self.rows()
        self.assertEqual(len(self.index()["figures"]), 5)
        for kind in ("Linear", "Log"):
            self.assertEqual([v.get("dat_sha256") for v in rows[kind]["versions"]], [digest(dat)])
            self.assertNotIn("data_file", rows[kind]["versions"][0])
        for kind, path, content in (("Angular", book, "shg_workbook"), ("Polar", book, "shg_workbook"), ("Map", table, "megasweep_map")):
            version, = rows[kind]["versions"]
            self.assertNotIn("dat_sha256", version)
            self.assertEqual(version["data_file"], dict(format=path.suffix[1:], content=content, name=path.name, sha256=digest(path),
                                                        size_bytes=path.stat().st_size))
        self.assertNotIn("Processed Data", json.dumps(self.index()))

    def test_an_earlier_report_gets_them_in_one_revision_and_nothing_else(self):
        for automatic in (True, False):
            with self.subTest(automatic=automatic):
                self.setUp()
                dat, book, table = self.pl(), self.shg(), self.megasweep()
                self.link(automatic)
                self.earlier()
                nas.sync_report(self.library.path, self.rid)
                before = self.index()
                self.assertFalse([v for f in before["figures"] for v in f["versions"] if v.keys() & {"dat_sha256", "data_file"}])
                kept = self.files(self.share / "images", self.processed)
                result = self.start()
                after = self.index()
                self.assertEqual((result["copied"], after["revision"]), (0, before["revision"] + 1))
                self.assertEqual(self.files(self.share / "images", self.processed), kept)
                bare = lambda index: [dict(f, versions=[{k: v for k, v in x.items() if k not in ("dat_sha256", "data_file")}
                                                        for x in f["versions"]]) for f in index["figures"]]
                self.assertEqual(bare(after), bare(before))
                self.assertEqual({x.get("dat_sha256") or x["data_file"]["sha256"] for f in after["figures"] for x in f["versions"]},
                                 {digest(p) for p in (dat, book, table)})
                self.assertFalse(self.start()["updated"])
                self.assertEqual(self.index(), after)

    def test_files_reach_the_nas_before_the_report_names_them(self):
        paths = self.pl(), self.shg(), self.megasweep()
        self.link()
        self.earlier()
        nas.sync_report(self.library.path, self.rid)
        nas.set_data_directory(self.library.path, self.rid, self.copy)
        self.assertEqual(self.start()["data_files"], 4 + 4 + 3)
        for path in paths:
            self.assertEqual((self.copy / path.relative_to(self.root)).read_bytes(), path.read_bytes())
        self.assertEqual(self.start()["data_files"], 0)

    def test_a_dat_that_differs_from_its_metadata_is_not_named(self):
        self.pl(pl_display_output=dict(filename=f"{SOURCE}_PL_linear.dat", sha256="0" * 64))
        old = self.pl(SOURCE + "_older")
        payload = read_json(old.with_suffix(".metadata.json"))
        del payload["pl_display_output"]  # Before DPTK recorded it, the image still named its DAT.
        old.with_suffix(".metadata.json").write_text(json.dumps(payload), encoding="utf-8")
        self.link()
        self.start()
        found = {f["title"]: {v.get("dat_sha256") for v in f["versions"]} for f in self.index()["figures"]}
        self.assertEqual(found, {SOURCE: {None}, SOURCE + "_older": {digest(old)}})

    def test_a_file_removed_after_the_import_does_not_hold_the_report(self):
        for prepare, gone in ((self.pl, ".dat"), (self.megasweep, ".csv"), (self.shg, ".xlsx"), (self.megasweep, ".png")):
            with self.subTest(gone=gone):
                self.setUp()
                path = prepare()
                self.link()
                nas.set_data_directory(self.library.path, self.rid, self.copy)
                path.with_suffix(gone).unlink()
                self.assertTrue(nas.sync_report(self.library.path, self.rid)["updated"])
                self.assertTrue(self.index()["figures"])
        # A file that is only busy is waited for.
        self.setUp()
        self.megasweep()
        self.link()
        nas.set_data_directory(self.library.path, self.rid, self.copy)
        with patch.object(nas_data, "_read", side_effect=nas_data.DataNotReady("busy")), self.assertRaises(nas_data.DataNotReady):
            nas.sync_report(self.library.path, self.rid)

    def test_a_view_edited_in_the_report_keeps_its_dat(self):
        dat = self.pl()
        self.link()
        nas.set_data_directory(self.library.path, self.rid, self.copy)
        self.start()
        self.image(self.base / "edited.png")
        report = Report(self.folder, "YZ900")
        row = report.data["figures"][0]
        report.append(row["id"], report.image(row["versions"][-1]["src"]), (self.base / "edited.png").read_bytes())
        report.publish()
        nas.sync_report(self.library.path, self.rid)
        shown = next(f for f in self.index()["figures"] if f["id"] == row["id"])
        self.assertEqual([v["dat_sha256"] for v in shown["versions"]], [digest(dat)] * 2)
        self.assertNotIn("edited", json.dumps(shown))
        # The same edit in a report of an earlier DPTK.
        self.earlier()
        self.start()
        self.assertEqual([v["dat_sha256"] for v in next(f for f in self.index()["figures"] if f["id"] == row["id"])["versions"]],
                         [digest(dat)] * 2)

    def test_a_known_binding_never_changes(self):
        table = self.megasweep()
        self.link()
        self.start()
        before = self.index()
        table.write_text("Vbg_set,Vtg_set,RC\n0,0,2\n", encoding="utf-8")
        self.start()
        self.assertEqual(self.index(), before)
        self.assertIsNone(data_files.public(dict(format="dat", content="megasweep_map")))


if __name__ == "__main__":
    unittest.main()
