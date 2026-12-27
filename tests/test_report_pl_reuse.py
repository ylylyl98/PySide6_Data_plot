from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core.plotting import HeatmapParams
from ui_qt.quick.pl_application import PlApplicationMixin
from ui_qt.quick.pl_workflow import PlRequest, load_pl_source


class AutoReportPlReuseTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "scan.dat"
        self.source.write_text("Energy\t-1\t0\t1\n1\t1\t2\t3\n2\t2\t3\t4\n3\t3\t4\t5\n", encoding="utf-8")
        request = PlRequest(str(self.source))
        self.params = HeatmapParams("PL", "Energy", "Y", "Signal", .25, 6., (1., 3.), (-1., 1.))
        bank = dict(vmin=.25, vmax=6., leftMin=.25, leftMax=6., middleMin=.25,
                    middleMax=6., rightMin=.25, rightMax=6.)
        self.display = dict(
            version=1, values=dict(xmin=1., xmax=3., ymin=-1., ymax=1., scale="linear",
                                   cmap="viridis", gate=0., sideBySide=False),
            geometry=dict(count=1, x0=1.5, x1=2.5, showBoundary=False),
            banks=dict(linear=dict(bank, log=False), log=dict(bank, log=True)))
        self.bridge = SimpleNamespace(
            _cube=load_pl_source(request), _source=str(self.source), _folder=str(self.root),
            _pl_loading_request=request, _params=lambda scale: replace(self.params, log_scale=scale == "log"),
            _png_export_width=lambda: 1., _report_auto_enabled=lambda folder: folder == str(self.root),
            _pl_display=SimpleNamespace(capture_state=lambda: self.display))

    def export(self):
        return PlApplicationMixin._pl_export_request(self.bridge)()

    def test_identical_wide_save_reuses_every_file_and_recovers_display_history(self):
        from core import pl_display_settings as history
        self.bridge._png_export_width = lambda: 1.5
        first = self.export()
        self.assertEqual(len(first), 5)
        metadata = first["dat"].with_suffix(".metadata.json")
        before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in [*first.values(), metadata]}
        (metadata.parent / history.INDEX_NAME).unlink()
        with patch("core.export.export_pl_pngs_and_dat", side_effect=AssertionError("Unexpected export")):
            self.assertEqual(self.export(), first)
        self.assertTrue(self.bridge._pl_export_context["wasProcessed"])
        self.assertTrue((metadata.parent / history.INDEX_NAME).is_file())
        self.assertEqual(history.find_snapshot(self.root, self.source)["values"]["gate"], 0.)
        self.assertEqual(before, {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in before})
        corrupted = first["png_log_wide"]
        damaged = before[corrupted][1][:-1] + b"?"
        corrupted.write_bytes(damaged)
        self.assertNotEqual(self.export()["dat"], first["dat"])
        self.assertEqual(corrupted.read_bytes(), damaged)

    def test_opt_in_is_captured_at_request_time_and_never_adopts_old_files(self):
        del self.bridge._report_auto_enabled
        first = self.export()
        pending = PlApplicationMixin._pl_export_request(self.bridge)
        self.bridge._report_auto_enabled = lambda folder: True
        second = pending()
        third = self.export()
        self.assertEqual([x["dat"].stem for x in (first, second, third)],
                         ["scan_PL_linear", "scan_PL_01_linear", "scan_PL_02_linear"])
        self.assertEqual(self.export(), third)
        self.bridge._report_auto_enabled = lambda folder: False
        self.assertNotEqual(self.export(), third)

    def test_changes_to_snapshot_plot_and_numerical_data_get_new_exports(self):
        outputs = [self.export()]
        self.display["values"]["gate"] = 1.
        outputs.append(self.export())
        self.params = replace(self.params, vmax=7.)
        outputs.append(self.export())
        self.bridge._cube.Z = self.bridge._cube.Z + 1.
        outputs.append(self.export())
        self.assertEqual(len({result["dat"] for result in outputs}), 4)
        self.assertNotEqual(outputs[-1]["dat"].read_bytes(), outputs[-2]["dat"].read_bytes())
        self.source.write_text("source changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "changed after loading"):
            self.export()

    def test_pending_metadata_or_modified_dat_prevents_reuse(self):
        first = self.export()
        meta = first["dat"].with_suffix(".metadata.json")
        pending = dict(json.loads(meta.read_bytes()), pl_display_save_pending=True)
        meta.write_text(json.dumps(pending), encoding="utf-8")
        second = self.export()
        self.assertNotEqual(first, second)
        self.assertEqual(json.loads(meta.read_bytes()), pending)
        second["dat"].write_bytes(b"replaced")
        self.assertNotEqual(self.export(), second)
        self.assertEqual(second["dat"].read_bytes(), b"replaced")
