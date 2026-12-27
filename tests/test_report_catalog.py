from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from core.report.catalog import collect


SOURCE = "YZ98003_pan1_9T_1.67KREF_730nmc_0p1sx20_RotIn49deg_TG−1BG=0_PIXIS.csv"


class ReportCatalogTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "Processed Data" / "DRR"
        self.folder.mkdir(parents=True)
        self.png = self.folder / "result_view_002.png"
        Image.new("RGB", (3, 4)).save(self.png)
        self.dat = self.folder / "result.dat"
        self.dat.write_text("Energy\t1\t2\n1\t3\t4\n2\t5\t6\n", encoding="utf-8")
        self.meta = self.dat.with_suffix(".metadata.json")
        self.source = dict(role="measurement", name="Initial Data/" + SOURCE,
                           modified_utc="2026-10-01T00:00:00Z")
        self.plot = dict(xlim=[1, 2], ylim=[1, 2], title="View", xlabel="Energy", ylabel="Gate",
                         vmin=3, vmax=6, cmap="viridis", cbar_label="Signal")
        self.figure = dict(data_file=self.dat.name, plot=self.plot)
        self.payload = dict(operation="DR/R", created_utc="2026-11-01",
                            processing=dict(derivative_order=2),
                            outputs=[self.dat.name, self.png.name], figures={self.png.name: self.figure},
                            sources=[dict(role="background", filename="YZ98007_p1_6T_400K.csv",
                                          modified_utc="2025-03-14"), self.source])

    def write_metadata(self):
        self.meta.write_text(json.dumps(self.payload), encoding="utf-8")

    def test_rescan_decodes_only_new_png_content_and_rejects_corruption(self):
        self.write_metadata()
        entries = collect(self.root)
        self.assertEqual(len(entries), 1)
        with patch("core.report.catalog.Image.open", wraps=Image.open) as opened:
            self.assertEqual(collect(self.root), entries)
            opened.assert_not_called()
            # A file with the same size and mtime must pass content checks again.
            stat = self.png.stat()
            self.png.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(stat.st_size - 8))
            os.utime(self.png, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            self.assertEqual(collect(self.root), [])
            opened.assert_called_once()

    def test_shared_drr_sidecar_uses_measurement_and_per_figure_plot(self):
        self.payload["plot"] = dict(title="Most recent")
        self.write_metadata()
        entry, = collect(self.root, [self.png])
        self.assertEqual([entry], collect(self.root))
        self.assertEqual(entry["workflow"], "DRR")
        self.assertEqual(entry["source"], SOURCE)
        self.assertEqual((entry["device"], entry["position"]), ("YZ98003", "pan1"))
        self.assertEqual((entry["field"], entry["temperature"], entry["angle"]),
                         ("9 T", "1.67 K", "In 49°"))
        self.assertEqual(entry["scan"], "TG+BG")
        self.assertEqual(entry["title"], "View")
        self.assertEqual(entry["product"], "d²(DR/R)/dE²")
        self.assertEqual((entry["date"], entry["date_source"]), ("2026-10-01", "modified_utc"))
        self.assertTrue(entry["editable"])
        for key, path in [("png", self.png), ("dat", self.dat), ("metadata", self.meta)]:
            self.assertEqual(entry[key], path.relative_to(self.root).as_posix())
            if key != "metadata":
                self.assertEqual(entry[key + "_sha256"], sha256(path.read_bytes()).hexdigest())

    def test_date_priority_and_missing_conditions(self):
        self.source.update(name=r"C:\old\PIXIS_2026-02-13_9T.csv", started_utc="2026-02-12T12:13:14Z")
        self.write_metadata()
        item, = collect(self.root)
        self.assertEqual((item["date"], item["date_source"]), ("2026-02-12", "acquisition"))
        self.assertTrue(all(not item[key] for key in ("device", "position", "temperature", "angle", "scan")))
        self.source.pop("started_utc")
        self.write_metadata()
        item, = collect(self.root)
        self.assertEqual((item["date"], item["date_source"]), ("2026-02-13", "filename"))
        self.payload["sources"].pop()
        self.figure["created_utc"] = "2026-12-01"
        self.write_metadata()
        item, = collect(self.root)
        self.assertEqual((item["date"], item["date_source"]), ("2026-12-01", "created_utc"))
        self.assertFalse(item["source"] or item["field"])

    def test_report_background_comes_from_processing_not_the_plot_title(self):
        self.plot["title"] = "BN reference"
        for mode, kind, expected in (("external", "n", "N"), ("external", "bn", "BN"),
                                     ("external", "pn", "P+N"), ("self-first", "self", "First"),
                                     ("self-last", "self", "Last"), ("external", "custom", None)):
            with self.subTest(mode=mode, kind=kind):
                self.payload["processing"].update(background_mode=mode, background_kind=kind)
                self.figure["png_background"] = "private reference.csv"
                self.write_metadata()
                entry, = collect(self.root)
                self.assertEqual(entry.get("drr_background"), expected)

    def test_processing_axis_and_relative_measurement_identity(self):
        self.payload["processing"]["y_axis_label"] = "BG (V)"
        self.plot["y_axis_log"] = True
        self.write_metadata()
        item, = collect(self.root)
        self.assertEqual(item["scan"], "BG")
        self.assertFalse(item["editable"])
        self.source["source_path"] = "E:/another/copy/" + self.source["name"]
        self.write_metadata()
        self.assertEqual(collect(self.root), [item])
        self.source["name"] = "another/" + SOURCE
        self.write_metadata()
        self.assertNotEqual(collect(self.root)[0]["id"], item["id"])

    def test_averages_only_label_shared_conditions_and_flag_mixed_devices(self):
        other = dict(role="measurement", filename=SOURCE.replace("pan1", "pan2").replace("9T", "6T"))
        self.payload["sources"].append(other)
        self.write_metadata()
        item, = collect(self.root)
        self.assertEqual((item["device"], item["position"], item["field"]), ("YZ98003", "", ""))
        self.assertEqual(item["temperature"], "1.67 K")
        self.assertFalse(item["mixed_device"])
        other["filename"] = SOURCE.replace("YZ98003", "YZ98004")
        self.write_metadata()
        item, = collect(self.root)
        self.assertEqual(item["device"], "")
        self.assertTrue(item["mixed_device"])
        other["filename"] = "unknown.csv"
        self.write_metadata()
        item, = collect(self.root)
        self.assertFalse(item["mixed_device"])
        self.assertTrue(all(not item[k] for k in ("device", "temperature", "position", "field", "angle", "scan")))

    def test_pl_numbered_angle_and_device_prefix(self):
        self.payload["operation"] = "PL"
        self.figure["role"] = "linear"
        self.source["name"] = "YZD98005_pen3_6KPL_690nm1508.355uW_880nmc_1sx1_Rot220p5deg_Stage0_TG-0.8BG=0.csv"
        self.write_metadata()
        item, = collect(self.root)
        self.assertEqual((item["device"], item["position"], item["angle"]), ("YZD98005", "pen3", "Out 20.5°"))

    def test_generic_sample_prefix_does_not_make_a_condition_into_a_device(self):
        from core.report.catalog import _conditions
        for name in ("sample_4K.csv", "sample_3.6K.csv", "sample_9T.csv", "sample_PL_KK.csv"):
            self.assertEqual(_conditions(name, "cmp")["device"], "")
        self.assertEqual(_conditions("sample_3.6K_YZ98001.csv", "pl")["device"], "YZ98001")
        self.assertEqual(_conditions("device_A84_3.6K.csv", "pl")["device"], "A84")

    def test_reject_incomplete_pending_or_unlinked_outputs(self):
        outside = self.root / "other.png"
        outside.write_bytes(self.png.read_bytes())
        for key in ("display_save_pending", "pl_display_save_pending"):
            self.payload[key] = True
            self.write_metadata()
            self.assertEqual(collect(self.root), [])
            del self.payload[key]
        self.write_metadata()
        self.assertEqual(collect(self.root, [outside]), [])
        self.assertEqual(collect(self.root, [outside, self.dat]), [])
        self.assertEqual(collect(self.root, []), [])
        self.payload["outputs"].append("../../other.png")
        self.payload["figures"]["../../other.png"] = self.figure
        self.write_metadata()
        self.assertEqual(len(collect(self.root)), 1)
        self.png.write_bytes(b"invalid")
        self.assertEqual(collect(self.root), [])
        self.png.write_bytes(outside.read_bytes())
        self.figure["data_file"] = "../result.dat"
        self.write_metadata()
        self.assertEqual(collect(self.root), [])
        self.meta.write_text("{", encoding="utf-8")
        self.assertEqual(collect(self.root), [])

    def test_real_pl_reexport_and_distinct_drr_views(self):
        import numpy as np
        from core.export import export_drr_png_and_dat, export_pl_pngs_and_dat
        from core.loader import DataCube
        from core.plotting import HeatmapParams

        cube = DataCube(np.array([1., 2., 3.]), np.array([0., 1.]),
                        np.array([[1., 2., 3.], [2., 3., 4.]]), "TG+BG (V)", "A", "Signal")
        params = HeatmapParams("A", "Energy", "Gate", "Signal", 1., 4., (1., 3.), (0., 1.),
                               png_width_scale=2.)
        pl = dict(cube_linear=cube, cube_log=cube, params_linear=params,
                  params_log=replace(params, log_scale=True), processed_name="Processed Data/PL",
                  include_original_png=True, include_pair=False)
        first = export_pl_pngs_and_dat(str(self.root), SOURCE, **pl)
        second = export_pl_pngs_and_dat(str(self.root), SOURCE, **pl)
        batch = collect(self.root, first.values())
        self.assertEqual(len(batch), 4)
        self.assertEqual({item["id"] for item in batch},
                         {item["id"] for item in collect(self.root, second.values())})
        self.assertEqual(len(collect(self.root)), 4)
        wide, = collect(self.root, [first["png_log_wide"]])
        self.assertEqual(wide["dat"], first["dat"].relative_to(self.root).as_posix())
        self.assertEqual(wide["product"], "Log · 2×")
        drr = dict(cube=cube, export_base="raw", processed_name="Processed Data/DRR",
                   metadata_input_files=[("measurement", SOURCE)], metadata_processing={"derivative_order": None})
        first = export_drr_png_and_dat(str(self.root), params=params, **drr)
        second = export_drr_png_and_dat(str(self.root), params=replace(params, vmin=.25), **drr)
        self.assertEqual(first["dat"], second["dat"])
        a, = collect(self.root, first.values())
        b, = collect(self.root, second.values())
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(len(collect(self.root)), 6)

    def test_workflows_use_their_own_export_metadata(self):
        sample = dict(filename=SOURCE, path="C:/private/data/" + SOURCE)
        background = dict(role="background", filename="YZ98007_p1_6T_400K.csv")
        cases = [
            ("cmp", "Compare", "channel", "channel.metadata.json",
             dict(operation="Compare/KK", sources=[dict(sample, role="source")])),
            ("power", "Power Dependence", "sweep", "sweep.metadata.json",
             dict(operation="Power Dependent", sources=[dict(sample, role="KK")])),
            ("mcd", "MCD", "MCD_map_result", "result_MCD_settings_result.json",
             dict(workflow="MCD", source_file=SOURCE, export_id="result")),
            ("mcd_peak_shift", "MCD Peak Shift", "track", "track.metadata.json",
             dict(workflow="MCD Peak Shift", source_descriptor=sample)),
            ("shg", "SHG", "shg_polar", "analysis_settings.json",
             dict(workflow="SHG", inputs=[background, dict(background, role="reference"), dict(sample, role="sample")])),
            ("megasweep", "Megasweep", "slice", "slice.json",
             dict(mode="Reflection", kind="slice", source_path=sample["path"])),
        ]
        ids = set()
        for key, folder, stem, settings, metadata in cases:
            with self.subTest(key=key):
                directory = self.root / "Processed Data" / folder / "package"
                directory.mkdir(parents=True)
                png = directory / f"{stem}.png"
                png.write_bytes(self.png.read_bytes())
                meta = directory / settings
                meta.write_text(json.dumps(dict(metadata, outputs=[png.name], title=sample["path"])), encoding="utf-8")
                entry, = collect(self.root, [png], workflow=key)
                self.assertEqual(entry["editable"], key != "mcd_peak_shift")
                self.assertEqual(entry["source"], SOURCE)
                self.assertEqual(entry["device"], "YZ98003")
                self.assertNotIn("private", json.dumps(entry))
                self.assertEqual(entry["metadata"], meta.relative_to(self.root).as_posix())
                self.assertEqual([entry], collect(self.root, [png]))
                self.assertEqual([entry], collect(self.root, workflow=key))
                ids.add(entry["id"])
        self.assertEqual(len(ids), len(cases))
        self.assertEqual({f["id"] for f in collect(self.root)}, ids)

    def test_custom_absolute_paths_are_explicit_local_only_and_never_scanned(self):
        from core.report.project import Report
        directory = self.root / "private"
        directory.mkdir()
        png = directory / "product.png"
        png.write_bytes(self.png.read_bytes())
        (directory / "product.json").write_text('{"source_path":"private.csv"}', encoding="utf-8")
        (directory / "unrelated.png").write_bytes(self.png.read_bytes())
        self.assertEqual(collect(self.root), [])
        self.assertEqual(collect(self.root, [png]), [])
        self.assertEqual(collect(self.root, [png.relative_to(self.root)], workflow="megasweep"), [])
        item, = collect(self.root, [png], workflow="megasweep")
        self.assertEqual(item["local_png"], str(png))
        self.assertEqual((item["png"], item["metadata"], item["source"]), ("product.png", "", ""))
        report = Report(self.root / "Reports", "YZ98003")
        report.ingest(self.root, [item])
        self.assertNotIn("private", json.dumps(report.data))
        png.write_bytes(b"invalid")
        self.assertEqual(collect(self.root, [png], workflow="megasweep"), [])

    def test_plain_pngs_ignore_staging_and_unsupported_directories(self):
        for name in ("SHG", "SHG/.staging", "Unknown", "PL"):
            folder = self.root / "Processed Data" / name
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "test.png").write_bytes(self.png.read_bytes())
        good = self.root / "Processed Data/SHG/test.png"
        second = good.with_name("other.png")
        second.write_bytes(good.read_bytes())
        self.assertEqual(len(collect(self.root)), 2)
        self.assertEqual(collect(self.root, [good], workflow="cmp"), [])
        selected, = collect(self.root, [good], workflow="shg")
        self.assertEqual(selected["png"], good.relative_to(self.root).as_posix())
