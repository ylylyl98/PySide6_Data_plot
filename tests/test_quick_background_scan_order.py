"""Every reference stays listed; the selected scans only decide the order and the notes."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class BackgroundScanOrderProcessTests(unittest.TestCase):
    def test_reference_order_in_isolated_process(self):
        with TemporaryDirectory(prefix="background-scan-order-") as temporary:
            environment = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                               MPLBACKEND="agg", MPLCONFIGDIR=temporary, LOCALAPPDATA=temporary,
                               XDG_CONFIG_HOME=temporary, XDG_CACHE_HOME=temporary, PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--isolated"],
                                    cwd=Path(__file__).resolve().parents[1], env=environment,
                                    capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SCAN_ORDER_TESTS=", result.stdout)


def _isolated():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from threading import Event
    from time import monotonic, sleep
    from unittest.mock import patch

    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QGuiApplication

    import core.drr_reference_match as match
    from tests.test_drr_reference_match import SCAN, name, write
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.background_source_catalog import (BackgroundSourceCatalogBridge,
                                                       MegasweepBackgroundSourceCatalogBridge)
    app = QGuiApplication([])

    class Cases(unittest.TestCase):
        kind = BackgroundSourceCatalogBridge

        def setUp(self):
            temporary = TemporaryDirectory(prefix="scan-order-")
            self.addCleanup(temporary.cleanup)
            self.root = Path(temporary.name).resolve()
            self.scan = write(self.root, SCAN)
            self.long = write(self.root, SCAN.replace("0.25sx4", "0.5sx4"), 100)
            self.far = write(self.root, name("nBackground_1"), -60)
            self.near = write(self.root, name("nBackground_2"), 5)
            self.slow = write(self.root, name("nBackground_3", exposure="0.5sx4"), 101)
            self.spot = write(self.root, name("nBackground_4", point="p5n2"), 1)
            self.unnamed = write(self.root, "YZ900_nBackground_5.csv", 300)
            self.settings = QSettings(str(self.root / "settings.ini"), QSettings.IniFormat)
            self.catalog = self.kind(settings=self.settings, inline=True)
            self.addCleanup(self.catalog.close)

        def wait(self, predicate):
            limit = monotonic() + 15
            while not predicate():
                self.assertLess(monotonic(), limit, "The reference list did not finish")
                app.processEvents()
                sleep(.002)
            app.processEvents()

        def show(self, scans, selected=()):
            self.catalog.open_inline_selection(str(self.root), "n", [str(path) for path in selected],
                                               scans=[str(path) for path in scans])
            self.wait(lambda: not self.catalog.snapshot["busy"])

        def listed(self):
            return [Path(row["id"]) for row in self.catalog.filesModel.rows]

        def notes(self):
            return {Path(row["id"]): row["mismatch"] for row in self.catalog.filesModel.rows if row["mismatch"]}

        def test_all_references_stay_listed_in_the_order_of_the_scan(self):
            self.show([self.scan])
            self.assertEqual(self.listed(), [self.near, self.far, self.unnamed, self.spot, self.slow])
            self.assertEqual(self.notes(), {self.slow: "500 ms ≠ 250 ms", self.spot: "p5n2 ≠ p5"})
            self.assertTrue(next(row for row in self.catalog.filesModel.rows if row["id"] == str(self.unnamed))["missing"])

        def test_another_scan_sorts_again_without_touching_the_selection(self):
            chosen = [self.slow, self.far]
            self.show([self.scan], chosen)
            edits = []
            self.catalog.selectionEdited.connect(edits.append)
            self.show([self.long], chosen)
            self.assertEqual(self.listed()[0], self.slow)
            self.assertEqual(len(self.listed()), 5)
            self.assertEqual(self.notes()[self.near], "250 ms ≠ 500 ms")
            self.assertEqual(self.catalog.snapshot["selected"], [str(path) for path in chosen])
            rows = self.catalog.chosenModel.rows
            self.assertEqual([(row["id"], row["mismatch"]) for row in rows],
                             [(str(self.slow), ""), (str(self.far), "250 ms ≠ 500 ms")])
            self.assertEqual(edits, [])

        def test_several_scans_need_a_reference_that_fits_all(self):
            self.show([self.scan, self.long])
            self.assertEqual(self.listed()[0], self.unnamed)
            self.assertEqual(set(self.notes()), {self.near, self.far, self.spot, self.slow})

        def test_a_file_that_differs_can_still_be_chosen(self):
            self.show([self.scan])
            self.catalog.selectFile(str(self.slow), True)
            self.assertEqual(self.catalog.snapshot["selected"], [str(self.slow)])
            self.assertTrue(self.catalog.snapshot["canAccept"])

        def test_without_a_scan_the_newest_file_is_first_as_before(self):
            self.show([])
            self.assertEqual(self.listed(), [self.unnamed, self.slow, self.near, self.spot, self.far])
            self.assertFalse(any("mismatch" in row for row in self.catalog.filesModel.rows))

        def test_rows_stay_where_they_are_after_a_click(self):
            # Only the header shows that this reference belongs to another axis.
            import numpy as np
            other = write(self.root, name("nBackground_0"), 0, waves=np.linspace(700., 760., 24))
            release, original = Event(), match.rank

            def held(*args, **options):
                if not release.wait(10):
                    raise AssertionError("The comparison was not released")
                yield from original(*args, **options)
            with patch.object(match, "rank", held):
                try:
                    self.catalog.open_inline_selection(str(self.root), "n", [], scans=[str(self.scan)])
                    self.wait(lambda: len(self.listed()) == 6)
                    self.assertTrue(self.catalog.snapshot["busy"])
                    before = self.listed()
                    self.assertEqual(before[0], other)
                    self.catalog.selectFile(str(self.near), True)
                finally:
                    release.set()
                self.wait(lambda: not self.catalog.snapshot["busy"])
            self.assertEqual(self.listed(), before)
            self.assertEqual(self.notes()[other], "700–760 nm ≠ 700–820 nm")
            self.assertEqual(self.catalog.snapshot["selected"], [str(self.near)])

        def test_a_reference_finished_meanwhile_loses_its_note(self):
            path = write(self.root, name("nBackground_6"), 2)
            os.utime(path)  # Written just now, without any record.
            self.show([self.scan])
            self.assertTrue(self.notes()[path].startswith("Still being measured"))
            self.assertTrue(self.catalog._rank_again.isActive())
            later = 1_760_000_000 + 120
            row = self.catalog._lookup[str(path)]
            with patch.object(match, "rank", lambda _folder, files, *_args, **_options: iter(
                    [{p: match.fit(match.File(p, k, later), [match.File(str(self.scan), time=later)]) for p, k in files}])):
                self.catalog._rank_again.setInterval(1)
                self.wait(lambda: path not in self.notes())
            self.assertIs(self.catalog._lookup[str(path)], row)
            self.assertFalse(self.catalog.snapshot["busy"])

        def test_a_scan_that_is_still_being_measured_is_compared_again(self):
            os.utime(self.scan)
            self.show([self.scan])
            self.assertTrue(self.catalog._rank_again.isActive())
            self.show([self.long])
            self.assertFalse(self.catalog._rank_again.isActive())

        def test_a_file_of_another_type_is_compared_in_full(self):
            import numpy as np
            other = write(self.root, name("pBackground"), 0, waves=np.linspace(700., 760., 24))
            self.show([self.scan])
            self.catalog.addExternal([str(other)])
            self.wait(lambda: not self.catalog.snapshot["busy"])
            self.assertEqual(self.notes()[other], "700–760 nm ≠ 700–820 nm")

        def test_reading_references_does_not_hold_up_new_files(self):
            release, original = Event(), match.rank

            def held(*args, **options):
                release.wait(10)
                yield from original(*args, **options)
            with patch.object(match, "rank", held):
                try:
                    self.catalog.open_inline_selection(str(self.root), "n", [], scans=[str(self.scan)])
                    self.wait(lambda: len(self.listed()) == 5)
                    added = write(self.root, name("nBackground_7"), 3)
                    self.catalog.refresh()
                    self.wait(lambda: added in self.listed())
                    self.assertFalse(release.is_set())
                finally:
                    release.set()
                self.wait(lambda: not self.catalog.snapshot["busy"])

        def test_another_type_shows_its_headers_before_the_gates_are_read(self):
            import core.drr_quick_review as review
            import numpy as np
            other = write(self.root, name("pBackground_1"), 0, waves=np.linspace(700., 760., 24))
            write(self.root, name("pBackground_2"), 0)
            swept = write(self.root, name("nBackground_9"), 0, sweep=True)
            self.show([self.scan])
            self.assertEqual(self.notes()[swept], "Gate voltages change")
            release, original = Event(), review.reference_gate_problem

            def held(*args):
                release.wait(10)
                return original(*args)
            with patch.object(review, "reference_gate_problem", held):
                try:
                    self.catalog.open_inline_selection(str(self.root), "pn", [], scans=[str(self.scan)])
                    self.wait(lambda: other in self.notes())
                    self.assertEqual(self.notes()[swept], "Gate voltages change")
                    self.assertTrue(self.catalog.snapshot["busy"])
                finally:
                    release.set()
                self.wait(lambda: not self.catalog.snapshot["busy"])

        def test_the_page_names_what_a_kept_background_contradicts(self):
            shell = QuickApplicationBridge(settings=self.settings)
            self.addCleanup(shell.close)
            shell.selectWorkflow("drr")
            shell._folder = str(self.root)
            shell._drr_processing = {**shell._drr_processing, "backgroundMode": "external"}
            shell._drr_background_required, shell._drr_background_recipe = False, None
            shell._sources, shell._drr_backgrounds = (str(self.scan),), (str(self.slow),)
            self.assertEqual(shell.snapshot["backgroundMismatch"], "500 ms ≠ 250 ms")
            shell._drr_backgrounds = (str(self.near),)
            self.assertEqual(shell.snapshot["backgroundMismatch"], "")
            import numpy as np
            axis = write(self.root, name("nBackground_8"), 0, waves=np.linspace(690., 830., 24))
            shell._drr_backgrounds = (axis.name,)
            self.assertEqual(shell.snapshot["backgroundMismatch"], "")
            self.wait(lambda: shell.snapshot["backgroundMismatch"] == "690–830 nm ≠ 700–820 nm")
            write(self.root, axis.name, 1)  # Replaced under the same name.
            shell._reference_check._checked = 0.
            self.wait(lambda: shell.snapshot["backgroundMismatch"] == "")

    class MegasweepCases(Cases):
        """The same order for the reference spectra of a Megasweep map."""
        kind = MegasweepBackgroundSourceCatalogBridge

        def test_several_scans_need_a_reference_that_fits_all(self):
            self.skipTest("A map is always one file")

        def test_all_references_stay_listed_in_the_order_of_the_scan(self):
            scan = write(self.root, "YZ900~tg-8to+7x6_bg-8to+7x7~VbNC~760nm_0.25sx4~p5_PIXIS.csv")
            self.show([scan])
            self.assertEqual(set(self.listed()), {self.near, self.far, self.unnamed, self.spot, self.slow})
            self.assertEqual(self.listed()[:2], [self.near, self.far])
            self.assertEqual(self.notes(), {self.slow: "500 ms ≠ 250 ms", self.spot: "p5n2 ≠ p5"})

    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(case) for case in (Cases, MegasweepCases))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(f"SCAN_ORDER_TESTS={result.testsRun}")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(_isolated() if "--isolated" in sys.argv else unittest.main())
