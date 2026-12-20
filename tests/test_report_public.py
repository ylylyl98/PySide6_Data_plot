"""Synthetic public-report fixtures, without exports or network access."""

from copy import deepcopy
import json
import tempfile
import unittest

from core.report.project import Report
from core.report.public import public_report


def image(letter):
    return "images/" + letter*64 + ".png"


class PublicReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.report = Report(tmp.name, "YZ98001")
        self.row = dict(id="one", workflow="DRR", position="pa", product="DR/R", editable=True,
                        date_source="modified_utc",
                        title="Shown", view_group="private", source=r"C:\private\sample.csv",
                        dat_sha256="a"*64, versions=[dict(src=image("a"), full_src=image("b"), when="1"),
                                                   dict(src=image("c"), when="2")])
        self.report.data.update(figures=[self.row], port=12345, map=image("d"))

    def test_shared_arrangement_and_privacy(self):
        self.report.data["figures"].extend([
            dict(self.row, id="two", product="d²(DR/R)/dE² · 2×", date_source="private"),
            dict(self.row, id="hidden", title="Hidden", versions=[dict(src="../private")]),
        ])
        self.report.layout.update(figures=dict(hidden=dict(hidden=True, section="Secret"), one=dict(section="A")),
                                  sections=[dict(title="Secret", note="private"), dict(title="A")],
                                  zh={"Secret": "秘密", "Hidden": "隐藏", "Shown": "可见"})
        self.report.data.update(description="<script>private()</script>", points=[
            dict(name="a", aliases=["pa"], layers=["BN"], x=.5, y=.6, config="private")])
        before = deepcopy((self.report.data, self.report.layout))
        result = public_report(self.report)
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
        for forbidden in ("Secret", "Hidden", "秘密", "隐藏", "private", "token", "port\": 12345", "link_seed", "<script"):
            self.assertNotIn(forbidden, encoded)
        self.assertEqual(result["zh"], {"Shown": "可见"})
        self.assertEqual(result["map"], image("d"))
        one, two = result["figures"]
        self.assertEqual((one["device"], one["date_source"]), ("YZ98001", "modified_utc"))
        self.assertNotIn("date_source", two)
        self.assertEqual(one["card"], two["card"])
        self.assertEqual((two["kind"], two["width"], two["point"]), ("d²(DR/R)/dE²", 2, "a"))
        self.assertEqual(one["source"], "sample.csv")
        self.assertEqual([v["dat_sha256"] for v in one["versions"]], ["a"*64]*2)
        self.assertEqual(one["versions"][0]["full_src"], image("b"))
        result["points"][0]["layers"].clear()
        one["versions"].clear()
        self.assertEqual((self.report.data, self.report.layout), before)
        self.assertIn(one["card"], self.report.render().decode())

    def test_domain_like_device_id_remains_an_identifier(self):
        self.report.data["device"] = "sample.dev"
        self.report.data["sample_id"] = "sample.dev"
        self.assertEqual(public_report(self.report)["device"], "sample.dev")

    def test_private_lines_do_not_leak_through_sections_or_translation_keys(self):
        details = "Keep DR/R\n\nInitial Data/REF/example.csv\nProcessed Data/results.png"
        translation = "保留 DR/R\nInitial Data/REF/example.csv\napi_key=private"
        self.report.layout.update(sections=[dict(title="A", details=details)],
                                  figures={"one": dict(section="A", note="See www.example.com")},
                                  zh={details: translation})
        self.report.data["description"] = "Good\n token=private\npath=/home/lab\nOther/note.csv"
        model = public_report(self.report)
        self.assertEqual(model["description"], "Good")
        self.assertEqual(model["sections"][0]["details"], "Keep DR/R")
        self.assertEqual(model["zh"], {"Keep DR/R": "保留 DR/R"})
        self.assertEqual(model["figures"][0]["note"], "")
        self.assertEqual(model["figures"][0]["versions"][0]["src"], image("a"))
        self.assertEqual(self.report.layout["sections"][0]["details"], details)
        self.assertNotIn("private", json.dumps(model))

    def test_no_guessing_across_exports_or_averages(self):
        self.row["versions"][0].update(dat_sha256="b"*64, source="/private/old.csv")
        for fields in (dict(exports=["one", "two"]), dict(average_count=3, average_id="two")):
            self.report.data["figures"] = [dict(self.row, **fields)]
            first, second = public_report(self.report)["figures"][0]["versions"]
            self.assertEqual(first["dat_sha256"], "b"*64)
            self.assertEqual(first["source"], "old.csv")
            self.assertNotIn("dat_sha256", second)

    def test_images_are_relative_and_content_addressed(self):
        for obj, key in [(self.report.data, "map"), (self.row["versions"][0], "src"),
                         (self.row["versions"][0], "full_src")]:
            old = obj[key]
            for bad in ("../" + image("a"), "http://private/", image("g"), image("a")+"?x"):
                obj[key] = bad
                with self.assertRaises(ValueError):
                    public_report(self.report)
            obj[key] = old

    def test_old_export_list_only_binds_the_matching_latest_png(self):
        self.row.update(exports=["old", "one"], png_sha256="c"*64)
        first, last = public_report(self.report)["figures"][0]["versions"]
        self.assertNotIn("dat_sha256", first)
        self.assertEqual(last["dat_sha256"], self.row["dat_sha256"])
