"""Unassigned gate scans gain a chapter without changing scientific data or bindings."""

from copy import deepcopy
import json
import tempfile
import unittest
from unittest.mock import patch

from core.report.project import Report
from core.report.public import public_report


def plot(key, **changes):
    row = dict(id=key, device="Device", workflow="DRR", position="p3n2", field="9 T",
               angle="In 30°", scan="TG+BG", temperature="3.6 K", title=key,
               source=f"Device_p3n2_9T_TG−1BG=0_{key}.csv", product="DR/R",
               editable=False, drr_background="N", versions=[
                   {"src": "images/" + c * 64 + ".png", "when": "2026-01-02"} for c in "ab"])
    return dict(row, **changes)


class GateSectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.report = Report(tmp.name, "Device")
        self.report.data.update(status="running", synced_utc="2026-01-02T18:00:00+00:00")

    def test_migration_is_one_revision_and_keeps_card_identity(self):
        r = self.report
        r.data["figures"] = [plot("raw", view_group="pair"),
                             plot("derivative", product="D2E", view_group="pair")]
        with patch.object(Report, "needs_gate_sections", return_value=False):
            r.publish()
        old = public_report(r)
        self.assertEqual([f["section"] for f in old["figures"]], ["", ""])
        layout = r.layout_path.read_bytes()
        original = deepcopy(r.data["figures"])
        r = Report(r.folder, r.device)
        self.assertEqual(public_report(r), old)
        r.publish()
        new = public_report(r)
        self.assertEqual(new["revision"], old["revision"] + 1)
        title = "p3n2 · 9 T 栅压扫描"
        anchor = new["sections"][0]["anchor"]
        self.assertRegex(anchor, r"^gate-sweep-[a-f0-9]{16}$")
        self.assertEqual(new["figures"], [dict(f, section=anchor) for f in old["figures"]])
        self.assertEqual(new["sections"][0]["title"], title)
        self.assertEqual(new["synced_utc"], old["synced_utc"])
        self.assertEqual(r.data["figures"], original)
        self.assertEqual(r.layout_path.read_bytes(), layout)
        html = r.html.read_text("utf-8")
        model = json.loads(html.split('id="model">')[1].split("</script>")[0])
        self.assertEqual(model["sections"], new["sections"])
        self.assertEqual([f["section"] for f in model["figures"]], [anchor, anchor])
        r = Report(r.folder, r.device)
        r.publish(force=True)
        self.assertEqual(public_report(r), new)

    def test_spot_field_and_axis_not_angle_or_background(self):
        r = self.report
        r.data["figures"] = [
            plot("a"), plot("b", angle="In 75°", drr_background="Last"),
            plot("c", position="p4n1"), plot("d", field="3 T"), plot("e", scan="TG-BG"),
            plot("f", field=""), plot("g", scan="Bias"), plot("h", position=""),
        ]
        r.data["points"] = [dict(name="p3", aliases=["p3n2"], layers=[], x=.5, y=.5)]
        r.publish()
        doc = public_report(r)
        titles = {s["anchor"]: s["title"] for s in doc["sections"]}
        self.assertEqual([titles.get(f["section"], f["section"]) for f in doc["figures"]], [
            "p3n2 · 9 T 栅压扫描", "p3n2 · 9 T 栅压扫描", "p4n1 · 9 T 栅压扫描",
            "p3n2 · 3 T 栅压扫描", "p3n2 · 9 T TG-BG 栅压扫描", "", "", ""])
        self.assertEqual(len(doc["sections"]), 4)
        self.assertEqual(doc["figures"][0]["point"], "p3")
        self.assertEqual(doc["points"][0]["layers"], [])

    def test_manual_chapter_and_inherited_series_win(self):
        r = self.report
        r.data["figures"] = [plot("a"), plot("b"), plot("c", position="p5"), plot("d", position="p6")]
        r.layout.update(sections=[dict(title="Existing", note="My notes", anchor="my-anchor")],
                        figures=dict(a=dict(section="Existing"), d=dict(hidden=True)))
        authored = deepcopy(r.layout)
        r.publish()
        doc = public_report(r)
        self.assertEqual(r.layout, authored)
        self.assertEqual(doc["sections"][0], authored["sections"][0])
        self.assertEqual(len(doc["sections"]), 2)
        self.assertEqual(doc["sections"][1]["title"], "p5 · 9 T 栅压扫描")
        self.assertEqual([f["section"] for f in doc["figures"]], ["Existing", "Existing", doc["sections"][1]["anchor"]])

    def test_aliases_keep_existing_card_links_and_upgrade_once(self):
        r = self.report
        r.data.update(figures=[plot("raw", view_group="pair"),
                               plot("d2e", view_group="pair", product="D2E")], gate_sections_version=1)
        with patch.object(Report, "needs_gate_sections", return_value=False):
            r.publish()
        old = public_report(r)
        self.assertEqual(old["figures"][0]["section"], old["sections"][0]["title"])
        r.point(name="p3", aliases="p3n2", x=.25, y=.51, layers="Layer 1,Layer 2")
        r.publish()
        new = public_report(Report(r.folder, r.device))
        self.assertEqual(new["sections"], old["sections"])
        self.assertEqual(new["figures"], [dict(f, point="p3", section=old["sections"][0]["anchor"])
                                          for f in old["figures"]])
        self.assertEqual(new["revision"], old["revision"] + 1)
        self.assertNotIn("card_aliases", new)
        r.publish(force=True)
        self.assertEqual(public_report(r), new)

    def test_no_upgrade_for_a_fully_assigned_or_ambiguous_report(self):
        r = self.report
        r.data["figures"] = [plot("a"), plot("b", field="")]
        r.layout.update(sections=[dict(title="My chapter")], figures=dict(a=dict(section="My chapter")))
        r.publish()
        self.assertNotIn("gate_sections_version", r.data)
        r.publish(force=True)
        self.assertEqual(r.data["revision"], 1)
        self.assertEqual([s["title"] for s in public_report(r)["sections"]], ["My chapter"])

    def test_migration_failure_does_not_relabel_old_revision(self):
        r = self.report
        r.data["figures"] = [plot("a")]
        with patch.object(Report, "needs_gate_sections", return_value=False):
            r.publish()
        saved = public_report(r)
        with patch.object(r, "render", side_effect=OSError("busy")), self.assertRaises(OSError):
            r.publish()
        self.assertEqual(public_report(r), saved)
        self.assertEqual(public_report(Report(r.folder, r.device)), saved)
