"""Which plots share a card, from the rule alone and from real DR/R and PL exports."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from core.export import export_drr_png_and_dat, export_pl_pngs_and_dat
from core.loader import DataCube
from core.plotting import HeatmapParams
from core.report.catalog import collect
from core.report.project import Report, _cards, _fixed_gate, _series, _titles, read_json


VIEWS = ("DR/R", "DR/R · 2×", "d²(DR/R)/dE²", "d²(DR/R)/dE² · 2×")
SOURCE = "YZ354_pan1_9T_1.67KREF_730nmc_0p1sx20_RotIn49deg_TG−1BG=0_PIXIS.csv"
OTHER = SOURCE.replace("RotIn49deg", "RotIn75deg")
REFERENCE = "YZ354_BNbackground_PIXIS.csv"


def row(key, group="g", product="DR/R", **fields):
    return dict(dict(id=key, view_group=group, product=product, section="", exported_utc="2026-12-17"), **fields)


def cards(rows, written=None):
    """Return the plots of each card, in the order of the first plot of each."""
    _cards(rows, written or {})
    found = {}
    for item in rows:
        found.setdefault(item.get("card") or item["id"], []).append(item["id"])
    return list(found.values())


class FixedGateTests(unittest.TestCase):
    def test_fixed_gate_voltage_comes_from_the_source_name(self):
        name = "YZ301_pan1_9T_3.6KREF_700nmc_0.4sx10_RotIn30deg_{}_PIXIS.csv"
        for token, expected in (("TG−1BG=-10", -10), ("TG−1BG=5", 5), ("TG−1BG=0", 0), ("TG-1BG=2p5", 2.5),
                                ("TG+0.5BG=-1.5V", -1.5), ("TG−BG", 0), ("TGonly", None), ("BGonly", None),
                                ("TG−1.12BG=5", 5), ("0.8TG−BG=-2.5", -2.5), ("0p8TG+1p12BG=3", 3),
                                ("TG−1BG=5x", None), ("700nmc", None)):
            with self.subTest(token):
                self.assertEqual(_fixed_gate(name.format(token)), expected)
        self.assertEqual(_fixed_gate(name.format("TG−1BG=0") .replace(".csv", "_rep01.csv")), 0)
        self.assertIsNone(_fixed_gate(None))

    def test_report_page_carries_the_fixed_gate_voltage(self):
        with TemporaryDirectory() as folder:
            report = Report(folder, "YZ301")
            report.data["figures"] = [
                dict(id=key, position="pan1", source=f"YZ301_pan1_{token}_PIXIS.csv", editable=False, versions=[])
                for key, token in (("a", "TG−1BG=-5"), ("b", "TGonly"))]
            self.assertEqual([f.get("gate") for f in report.arranged()], [-5, None])


class SeriesTests(unittest.TestCase):
    @staticmethod
    def plots(*items):
        return [dict(dict(id=str(i), device="YZ301", point="a", position="pan1", temperature="3.6 K", field="9 T",
                          workflow="DRR", scan="TG+BG", product="DR/R", section="", priority=None), **changes)
                for i, changes in enumerate(items)]

    def placed(self, *items):
        rows = self.plots(*items)
        _series(rows)
        return [(row["section"], row["priority"]) for row in rows]

    def test_new_voltage_joins_the_section_and_position_of_its_series(self):
        # 0 V was measured first and listed in the layout. -5 V and 5 V arrived later.
        self.assertEqual(self.placed(dict(gate=0, section="Field", priority=6, angle="In 30°"),
                                     dict(gate=0, section="Field", priority=7, angle="In 75°"),
                                     dict(gate=-5), dict(gate=5, product="d²(DR/R)/dE²")),
                         [("Field", 6)]*4)

    def test_series_in_two_sections_or_of_another_kind_stays_where_it_is(self):
        self.assertEqual(self.placed(dict(gate=0, section="One", priority=1), dict(gate=5, section="Two"), dict(gate=-5)),
                         [("One", 1), ("Two", None), ("", None)])
        for other in (dict(gate=None), dict(gate=5, position="px"), dict(gate=5, scan="TG-BG"),
                      dict(gate=5, field=""), dict(gate=5, workflow="PL")):
            with self.subTest(other):
                self.assertEqual(self.placed(dict(gate=0, section="Field", priority=6), other),
                                 [("Field", 6), ("", None)])

    def test_series_shares_a_listed_position_only_inside_a_section(self):
        self.assertEqual(self.placed(dict(gate=0, section="Field", priority=6), dict(gate=5, section="Field")),
                         [("Field", 6), ("Field", 6)])
        self.assertEqual(self.placed(dict(gate=0), dict(gate=5)), [("", None), ("", None)])

    def test_report_page_places_a_later_voltage_with_its_series(self):
        with TemporaryDirectory() as folder:
            report = Report(folder, "YZ301")
            name = "YZ301_pan1_9T_3.6KREF_700nmc_RotIn30deg_TG−1BG={}_PIXIS.csv"
            report.data["figures"] = [
                dict(id=key, device="YZ301", position="pan1", temperature="3.6 K", field="9 T", angle="In 30°",
                     workflow="DRR", scan="TG+BG", product="DR/R", source=name.format(volts), editable=False,
                     versions=[dict(src="images/" + "a"*64 + ".png", when="2026-12-18")])
                for key, volts in (("zero", 0), ("plus", 5), ("minus", -5))]
            report.layout.update(sections=[dict(title="Field")], order=["zero"],
                                 figures=dict(zero=dict(section="Field", title="0 V")))
            html = report.render().decode("utf-8")
            figures = json.loads(html.split('id="model">')[1].split("</script>")[0])["figures"]
            self.assertEqual([(f["id"], f["section"], f["priority"], f["gate"]) for f in figures],
                             [("zero", "Field", 0, 0), ("plus", "Field", 0, 5), ("minus", "Field", 0, -5)])
            self.assertEqual([f["title"] for f in figures],
                             ["0 V", "pan1 · In 30° · TG−BG = 5 V", "pan1 · In 30° · TG−BG = −5 V"])
            # The Report page of DPTK edits what layout.json holds, never the generated title.
            self.assertEqual([f.get("title") for f in report.arranged()], ["0 V", None, None])


class TitleTests(unittest.TestCase):
    NAME = "YZ301_pan1_9T_3.6KREF_700nmc_0.4sx10_RotIn30deg_{}_PIXIS.csv"
    EXPORTED = "YZ301 pan1 9T 3.6KREF 700nmc RotIn30deg {} · BN"

    def titled(self, token, written=None, **changes):
        plot = dict(dict(id="a", point="a", position="pan1", angle="In 30°", source=self.NAME.format(token),
                         title=self.EXPORTED.format(token.replace("−", "-"))), **changes)
        _titles([plot], {"a": written} if written else {})
        return plot["title"]

    def test_plot_at_a_fixed_gate_voltage_is_named_by_position_angle_and_voltage(self):
        for token, held in (("TG−1BG=-10", "TG−BG = −10 V"), ("TG−1BG=5", "TG−BG = 5 V"), ("TG−BG", "TG−BG = 0 V"),
                            ("TG−1BG=-0", "TG−BG = 0 V"), ("TG+1BG=2p5", "TG+BG = 2.5 V"),
                            ("TG−1.12BG=5", "TG−1.12BG = 5 V"), ("0p8TG+1p12BG=-2.5V", "0.8TG+1.12BG = −2.5 V")):
            with self.subTest(token):
                self.assertEqual(self.titled(token), "pan1 · In 30° · " + held)
        self.assertEqual(self.titled("TG−1BG=5", position="", angle=""), "a · TG−BG = 5 V")
        self.assertEqual(self.titled("TG−1BG=5", title=""), "pan1 · In 30° · TG−BG = 5 V")
        # DPTK saves an empty title for a plot whose note alone was edited.
        self.assertEqual(self.titled("TG−1BG=5", dict(title="", note="Kept"), title=""), "pan1 · In 30° · TG−BG = 5 V")

    def test_title_someone_wrote_and_plots_of_other_sweeps_stay(self):
        self.assertEqual(self.titled("TG−1BG=5", dict(title="pan1 at 30°"), title="pan1 at 30°"), "pan1 at 30°")
        # Typed in DPTK before the export: it no longer repeats the file name.
        for typed in ("Displacement field sweep", "TG-BG sweep at 5 V", "TG-1BG=-5 by mistake"):
            with self.subTest(typed):
                self.assertEqual(self.titled("TG−1BG=5", title=typed), typed)
        for token in ("TGonly", "BGonly"):
            with self.subTest(token):
                self.assertEqual(self.titled(token), self.EXPORTED.format(token))

    def test_title_written_for_one_view_names_the_whole_card(self):
        def card(written):
            rows = [row(key, product=product, position="pan1", angle="In 30°", source=self.NAME.format("TG−1BG=5"),
                        title=written.get(key, {}).get("title") or self.EXPORTED.format("TG-1BG=5"))
                    for key, product in zip("abcd", VIEWS)]
            _titles(rows, written)
            _cards(rows, written)
            self.assertEqual(len({item["card"] for item in rows}), 1)
            return [item["title"] for item in rows]

        self.assertEqual(card({}), ["pan1 · In 30° · TG−BG = 5 V"]*4)
        self.assertEqual(card(dict(c=dict(title="pan1 at 30°"))), ["pan1 at 30°"]*4)


class CardRuleTests(unittest.TestCase):
    def test_the_views_of_one_measurement_share_a_card(self):
        rows = [row(f"{group}{i}", group, product) for group in "ab" for i, product in enumerate(VIEWS)]
        self.assertEqual(cards(rows), [["a0", "a1", "a2", "a3"], ["b0", "b1", "b2", "b3"]])
        self.assertNotEqual(rows[0]["card"], rows[4]["card"])

    def test_a_report_shaped_like_yz301_makes_16_cards_from_43_plots(self):
        rows = [row(f"{group}-{i}", f"measurement {group}", product)
                for group in range(9) for i, product in enumerate(VIEWS)]
        # Hand-named detail views could not be matched to a local export, or have no second view.
        rows += [row(f"alone-{i}", "" if i < 3 else f"single {i}", "d²(DR/R)/dE²") for i in range(7)]
        result = cards(rows)
        self.assertEqual(len(rows), 43)
        self.assertEqual(sorted(len(members) for members in result), [1]*7 + [4]*9)

    def test_plots_without_evidence_or_a_second_view_stay_alone(self):
        rows = [row("old", None), row("unknown", ""), row("single", "a"), row("other", "b", "Log"),
                row("peak", "a", ""), row("wide", "c", "Log · 2×"), row("same", "c", "Log · 2×")]
        del rows[0]["view_group"]
        self.assertEqual(cards(rows), [[item["id"]] for item in rows])
        self.assertFalse(any("card" in item for item in rows))

    def test_text_written_for_one_view_applies_to_the_whole_card(self):
        rows = [row("raw", title="Export title"), row("d2e", product="d²(DR/R)/dE²", section="Gates", title="Top gate")]
        written = {"d2e": dict(section="Gates", title="Top gate"),
                   # DPTK saves the fields a user left blank as empty strings.
                   "raw": dict(section="", title="", note="", hidden=False)}
        self.assertEqual(cards(rows, written), [["raw", "d2e"]])
        self.assertEqual([(item["section"], item["title"]) for item in rows], [("Gates", "Top gate")]*2)
        self.assertNotIn("hidden", {key for item in rows for key in item} - {"hidden"})

    def test_views_in_different_sections_are_not_merged(self):
        rows = [row("raw", section="Overview"), row("d2e", product="d²(DR/R)/dE²", section="Gates", title="Top gate"),
                row("wide", product="DR/R · 2×"), row("d2e wide", product="d²(DR/R)/dE² · 2×")]
        written = {"raw": dict(section="Overview"), "d2e": dict(section="Gates", title="Top gate")}
        self.assertEqual(cards(rows, written), [["raw"], ["d2e"], ["wide", "d2e wide"]])
        # A title is not a place. Only one view names it, so every view uses it.
        self.assertEqual({item["title"] for item in rows}, {"Top gate"})

    def test_views_with_different_labels_are_not_merged(self):
        for label in ("device", "point", "position", "temperature", "field", "angle", "scan", "date"):
            with self.subTest(label=label):
                rows = [row("raw", **{label: "one"}), row("d2e", product="d²(DR/R)/dE²", **{label: "two"})]
                self.assertEqual(cards(rows), [["raw"], ["d2e"]])

    def test_a_view_saved_again_takes_its_place_on_the_card(self):
        rows = [row("raw"), row("early", product="d²(DR/R)/dE²", exported_utc="2026-12-17T10:00"),
                row("late", product="d²(DR/R)/dE²", exported_utc="2026-12-18T09:00")]
        self.assertEqual(cards(rows), [["raw", "late"], ["early"]])

    def test_a_card_keeps_its_identity_when_another_view_arrives(self):
        rows = [row("b"), row("c", product="d²(DR/R)/dE²")]
        cards(rows)
        more = [row("b"), row("c", product="d²(DR/R)/dE²"), row("a", product="DR/R · 2×")]
        cards(more)
        self.assertEqual({item["card"] for item in more}, {rows[0]["card"]})
        self.assertRegex(rows[0]["card"], "^[a-f0-9]{24}$")


class ExportedCardTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "experiment"
        self.root.mkdir()
        for name in (SOURCE, OTHER, REFERENCE):
            (self.root / name).write_text(name, encoding="utf-8")
        self.cube = DataCube(np.array([1., 2., 3.]), np.array([0., 1.]),
                             np.array([[1., 2., 3.], [2., 3., 4.]]), "TG+BG (V)", "A", "Signal")
        self.params = HeatmapParams("A", "Energy", "Gate", "Signal", 1., 4., (1., 3.), (0., 1.),
                                    png_width_scale=2.)
        self.report = Report(self.root.parent / "shared", "YZ354")

    def drr(self, base, order, *, sources=(SOURCE,), params=None, reference=REFERENCE):
        files = [("measurement", name) for name in sources] + [("background", reference)]
        paths = export_drr_png_and_dat(
            str(self.root), cube=self.cube, params=params or self.params, export_base=base,
            processed_name="Processed Data/DRR", metadata_input_files=files,
            metadata_processing={"derivative_order": order}, include_original_png=True)
        return [paths[key] for key in ("png", "png_wide") if key in paths]

    def groups(self, paths):
        return {item["product"]: item["view_group"] for item in collect(self.root, paths)}

    def model(self):
        html = self.report.html.read_text(encoding="utf-8")
        return json.loads(html.split('id="model">')[1].split("</script>")[0])["figures"]

    def publish(self):
        self.report.ingest(self.root, collect(self.root))
        self.report.publish()
        return self.model()

    def test_products_and_widths_of_one_drr_measurement_share_a_card(self):
        raw = self.drr("scan", None)
        d2e = self.drr("scan_d2E", 2, params=replace(self.params, vmin=-2., cmap="RdBu_r", title="Other title"))
        views = self.groups(raw + d2e)
        self.assertEqual(sorted(views), sorted(VIEWS))
        self.assertEqual(len(set(views.values())), 1)
        self.assertRegex(views["DR/R"], "^[a-f0-9]{24}$")
        figures = self.publish()
        self.assertEqual(len(figures), 4)
        self.assertEqual(len({f["card"] for f in figures}), 1)
        self.assertNotIn("view_group", figures[0])
        before = self.report.html.read_bytes()
        self.publish()
        self.assertEqual(self.report.html.read_bytes(), before)

    def test_another_range_reference_or_repeat_set_is_another_measurement(self):
        group = self.groups(self.drr("scan", None))["DR/R"]
        cases = dict(
            zoom=dict(params=replace(self.params, ylim=(0., .5))),
            energy=dict(params=replace(self.params, xlim=(1., 2.))),
            angle=dict(sources=(OTHER,)),
            average=dict(sources=(SOURCE, OTHER)),
        )
        for name, change in cases.items():
            with self.subTest(name=name):
                self.assertNotEqual(self.groups(self.drr(name, 2, **change))["d²(DR/R)/dE²"], group)
        # The reference was measured again. Its name and place are unchanged.
        (self.root / REFERENCE).write_text("measured again", encoding="utf-8")
        self.assertNotEqual(self.groups(self.drr("again", 2))["d²(DR/R)/dE²"], group)
        figures = self.publish()
        self.assertEqual(len(figures), 12)
        # Each export keeps its own two widths together and joins nothing else.
        kinds = {}
        for f in figures:
            kinds.setdefault(f["card"], []).append(f["product"].split(" · ")[0])
        self.assertEqual(sorted(kinds.values()), [["DR/R"]*2] + [["d²(DR/R)/dE²"]*2]*5)

    def test_sources_that_cannot_be_verified_do_not_merge(self):
        (self.root / SOURCE).unlink()
        views = self.groups(self.drr("scan", None) + self.drr("scan_d2E", 2))
        self.assertEqual(set(views.values()), {""})
        self.assertFalse(any("card" in f for f in self.publish()))

    def test_pl_log_and_linear_share_a_card(self):
        paths = export_pl_pngs_and_dat(
            str(self.root), SOURCE, cube_linear=self.cube, cube_log=self.cube, params_linear=self.params,
            params_log=replace(self.params, log_scale=True), processed_name="Processed Data/PL",
            include_original_png=True, metadata_input_files=[("measurement", SOURCE)])
        views = self.groups(paths.values())
        self.assertEqual(sorted(views), ["Linear", "Linear · 2×", "Log", "Log · 2×"])
        self.assertEqual(len(set(views.values())), 1)
        self.assertNotEqual(views["Log"], self.groups(self.drr("scan", None))["DR/R"])

    def test_layout_text_and_hidden_views(self):
        self.drr("scan", None)
        self.drr("scan_d2E", 2)
        figures = {f["product"]: f for f in self.publish()}
        d2e, raw = figures["d²(DR/R)/dE²"]["id"], figures["DR/R"]["id"]

        def arrange(**overrides):
            layout = read_json(self.report.layout_path)
            layout["figures"] = overrides
            self.report.layout_path.write_text(json.dumps(layout), encoding="utf-8")
            self.report = Report(self.report.folder, "YZ354")
            self.report.publish(force=True)
            return self.model()

        figures = arrange(**{d2e: dict(section="Gates", title="Top gate", note="Peak at 1.82 eV")})
        self.assertEqual({(f["section"], f["title"], f["note"]) for f in figures},
                         {("Gates", "Top gate", "Peak at 1.82 eV")})
        self.assertEqual(len({f["card"] for f in figures}), 1)
        figures = arrange(**{d2e: dict(section="Gates", title="Top gate", hidden=True)})
        # A hidden view leaves its card and takes its text with it.
        self.assertEqual(sorted(f["product"] for f in figures), ["DR/R", "DR/R · 2×", "d²(DR/R)/dE² · 2×"])
        self.assertEqual({(f["section"], f["title"]) for f in figures}, {("", "A")})
        self.assertEqual(len({f["card"] for f in figures}), 1)
        figures = arrange(**{d2e: dict(section="Gates"), raw: dict(section="Overview")})
        self.assertEqual(sorted((f["product"], f["section"], f.get("card") == figures[-1]["card"]) for f in figures),
                         [("DR/R", "Overview", False), ("DR/R · 2×", "", True),
                          ("d²(DR/R)/dE²", "Gates", False), ("d²(DR/R)/dE² · 2×", "", True)])

    def test_a_report_from_an_earlier_dptk_learns_its_cards_from_local_exports(self):
        self.drr("scan", None)
        self.drr("scan_d2E", 2)
        self.publish()
        catalog = read_json(self.report.catalog)
        for figure in catalog["figures"]:
            del figure["view_group"]
        self.report.catalog.write_text(json.dumps(catalog), encoding="utf-8")
        missing = self.root / "Processed Data" / "DRR" / "scan_d2E.metadata.json"
        missing.unlink()
        self.report = Report(self.report.folder, "YZ354")
        self.report.publish(force=True)
        self.assertFalse(any("card" in f for f in self.model()))
        figures = self.publish()
        # Only the plots found on this PC are verified. The others wait for a PC that has them.
        self.assertEqual(sorted((f["product"], "card" in f) for f in figures),
                         [("DR/R", True), ("DR/R · 2×", True), ("d²(DR/R)/dE²", False), ("d²(DR/R)/dE² · 2×", False)])


if __name__ == "__main__":
    unittest.main()
