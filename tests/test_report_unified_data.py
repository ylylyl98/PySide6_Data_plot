import copy
import json
import os
from pathlib import Path
import tempfile
import unittest

from core.report.unified_data import make_documents, read_acquisitions


IMAGE = "images/" + "a" * 64 + ".png"
FULL = "images/" + "b" * 64 + ".png"
CSV = "demo_630nmC_0.5sx4.csv"
OLD = "demo_630nmC_500msx4.csv"
START = "2026-01-01T00:00:00Z"
END = "2026-01-01T00:01:00Z"


def report(*figures, **kwargs):
    return dict(format="dptk-report", schema=1, revision=2, device="DEMO", report_id="demo",
                title="Synthetic device", figures=list(figures), **kwargs)


def figure(**kwargs):
    return dict(dict(id="curve", title="Synthetic curve", kind="DR/R", width=1,
                     versions=[dict(src=IMAGE, source=CSV)]), **kwargs)


class ProjectionTests(unittest.TestCase):
    def test_empty_and_map_only(self):
        index, doc = make_documents(report(status="running"))
        self.assertEqual(doc["intro"]["map"], "")
        self.assertEqual(doc["intro"]["status"], "running")
        self.assertEqual(doc["sections"], [])
        self.assertEqual(index["devices"][0]["figures"], 0)
        _, doc = make_documents(report(map=IMAGE, points=[dict(name="A", x=.1, y=.2)]))
        self.assertEqual(doc["intro"]["map"], "media/dptk-" + "a" * 64 + ".png")
        self.assertEqual(doc["intro"]["points"][0]["layers"], [])

    def test_card_ranking_sections_versions_and_bilingual_fields(self):
        old = dict(src=IMAGE, source=OLD, when=START, average_count=1)
        main = figure(card="spot", point="A", section="result", position="A", workflow="DRR",
                      gate=0, date_source="acquisition", average_count=2,
                      versions=[old, dict(src=IMAGE, full_src=FULL, source=CSV, average_count=3)])
        derivative = figure(id="d2e", card="spot", kind="d²(DR/R)/dE²")
        wide = figure(id="wide", card="spot", kind="D2E", width=2, priority=None)
        data = report(main, wide, derivative,
                      sections=[dict(anchor="result", title="Results", details="Details")],
                      zh={"Synthetic curve": "合成曲线", "Results": "结果", "Details": "说明"})
        records = {old_name: dict(batch=f"batch-{i}", start=START, end=END, status="completed")
                   for i, old_name in enumerate((CSV, OLD))}
        original = copy.deepcopy(data)
        index, doc = make_documents(data, records)
        self.assertEqual(data, original)
        current, history = doc["sections"]
        self.assertEqual((current["title"], current["titleEn"], current["details"]), ("结果", "Results", "说明"))
        self.assertEqual(current["slots"], 1)
        self.assertEqual(current["clusters"][0]["point"], "A")
        self.assertEqual([i["figureId"] for i in current["items"]], ["d2e", "curve", "wide"])
        item = current["items"][1]
        self.assertEqual(item["title"], "合成曲线")
        self.assertEqual(item["titleEn"], "Synthetic curve")
        self.assertEqual((item["workflow"], item["gate"], item["date_source"]), ("DRR", 0, "acquisition"))
        self.assertEqual(item["average_count"], 3)
        self.assertNotIn("acquisition", item)
        self.assertEqual(current["items"][0]["acquisition"], records[CSV])
        self.assertIsNot(current["items"][0]["acquisition"], records[CSV])
        self.assertEqual(len(item["images"]), 2)
        self.assertTrue(history["extra"])
        self.assertEqual(history["items"][0]["acquisition"], records[OLD])
        self.assertEqual(index["devices"][0]["figures"], 5)
        self.assertEqual(doc["primary"], 1)

    def test_spot_and_chapter_keep_regions_distinct(self):
        stem = "YZ98001_p1n1_2T_4.2KREF_610nmc_0.5sx4_RotIn{}deg_TG-1BG=0_PIXIS.csv"
        section = "gate-sweep-1000000000000000"
        fig_a = figure(id="in30", point="p1", position="p1n1", field="2 T", scan="TG",
                       section=section, versions=[dict(src=IMAGE, source=stem.format(30))])
        fig_b = dict(fig_a, id="in75", versions=[dict(src=IMAGE, source=stem.format(75))])
        fig_c = dict(fig_a, id="pan1", point="pa", position="pan1", section="")
        _, doc = make_documents(report(
            fig_a, fig_b, fig_c,
            points=[dict(name="p1", x=.3, y=.4, layers=["hBN", "WSe₂"]),
                    dict(name="pa", x=.7, y=.8, layers=[])],
            sections=[dict(title="p1n1 · 2 T 栅压扫描", anchor=section)],
        ))
        explicit, fallback = doc["sections"]
        self.assertEqual(explicit["anchor"], section)
        self.assertEqual(explicit["titleEn"], "p1n1 · 2 T gate sweep")
        self.assertEqual(explicit["slots"], 2)
        self.assertEqual([row["source"] for row in explicit["items"]], [stem.format(30), stem.format(75)])
        self.assertEqual([row["point"] for row in explicit["items"]], ["p1", "p1"])
        self.assertTrue(all("polarization_channel" not in row for row in explicit["items"]))
        self.assertEqual(fallback["items"][0]["point"], "pa")
        self.assertEqual([p["layers"] for p in doc["intro"]["points"]], [["hBN", "WSe₂"], []])

    def test_acquisition_conditions_keep_history_tied_to_its_own_export(self):
        latest = dict(src=IMAGE, source=CSV, dat_sha256="a" * 64, rot_in=0)
        stable = dict(src=IMAGE, source=CSV, dat_sha256=latest["dat_sha256"])
        old = dict(src=IMAGE, source=OLD, integration_seconds=.5,
                   polarization_channel="KpKp", rot_out=75)
        known = figure(
            polarization_channel="K'K", rot_in=30, rot_out=-10, integration_seconds=1,
            accumulations=10, center_wavelength_nm=700,
            versions=[dict(src=IMAGE, dat_sha256=latest["dat_sha256"]), old, stable, latest],
        )
        record = dict(batch="experiment", start=START, status="completed")
        _, doc = make_documents(report(known), {CSV: record})
        current = doc["sections"][0]["items"][0]
        self.assertEqual((current["polarization_channel"], current["rot_in"], current["rot_out"]),
                         ("K′K", 0, -10))
        self.assertEqual((current["integration_seconds"], current["accumulations"],
                          current["center_wavelength_nm"]), (1, 10, 700))
        self.assertEqual(current["acquisition"], record)
        matched, different, unknown = doc["sections"][1]["items"]
        self.assertEqual(matched["source"], CSV)
        self.assertEqual(matched["acquisition"], record)
        self.assertEqual(different["source"], OLD)
        self.assertEqual((different["polarization_channel"], different["rot_out"],
                          different["integration_seconds"]), ("K′K′", 75, .5))
        self.assertNotIn("center_wavelength_nm", different)
        self.assertNotIn("acquisition", different)
        for key in ("source", "rot_in", "polarization_channel", "acquisition"):
            self.assertNotIn(key, unknown)

    def test_device_names_match_existing_report_rules(self):
        index, _ = make_documents(dict(report(), device="样品 A.1"))
        self.assertEqual(index["devices"][0]["id"], "样品 A.1")
        with self.assertRaises(ValueError):
            make_documents(dict(report(), device="../DEMO"))

    def test_source_and_image_paths(self):
        item = figure(source=CSV, versions=[dict(src=IMAGE), dict(src=IMAGE, source="../demo.csv")])
        _, doc = make_documents(report(item), {CSV: dict(batch="batch", start=START, status="running")})
        for section in doc["sections"]:
            self.assertNotIn("acquisition", section["items"][0])
        self.assertNotIn("source", doc["sections"][0]["items"][0])
        with self.assertRaises(ValueError):
            make_documents(report(map="../map.png"))
        with self.assertRaises(ValueError):
            make_documents(report(figure()), {CSV: dict(batch="batch", start=END, end=START,
                                                         status="completed")})


class ReadAcquisitionTests(unittest.TestCase):
    def setUp(self):
        runtime = os.environ.get("DPTK_TEST_TMP")
        self.temp = tempfile.TemporaryDirectory(dir=runtime)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.initial = self.root / "Initial Data"
        self.initial.mkdir()

    def save_events(self, *events, run="run-1", metadata_status="finished", device="DEMO"):
        identity = dict(run_id=run, experiment_id="experiment")
        metadata = dict(identity, device_id=device, status=metadata_status)
        (self.initial / f"{run}.experiment.metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        payload = "\n".join(json.dumps(dict(identity, **event)) for event in events)
        (self.initial / f"{run}.experiment.events.jsonl").write_text(payload, encoding="utf-8")

    def completed(self, path="REF/" + CSV, **kwargs):
        return dict(dict(event="file_completed", file_id="file-1", output={"file": path}, status="completed",
                         started_utc=START, finished_utc=END, csv_closed=True), **kwargs)

    def test_run_clock_and_complete_averages_only(self):
        from core.report.average_key import _digest
        from core.report.unified_data import local_documents
        other = "other_630nmC_0.5sx4.csv"
        self.save_events(self.completed(), self.completed("REF/" + other, file_id="second"))
        meta, = self.initial.glob("*.experiment.metadata.json")
        start = "2025-12-31T23:50:00Z"
        meta.write_text(json.dumps(dict(json.loads(meta.read_bytes()), started_utc=start)), "utf8")
        folder = self.root / "Processed Data"
        folder.mkdir()
        sources = [dict(name="Initial Data/REF/" + name, role="measurement", filename=name, sha256="a"*64)
                   for name in (CSV, other)]
        sidecar = folder / "picked.metadata.json"
        sidecar.write_text(json.dumps(dict(sources=sources)), "utf8")
        members = sorted(_digest((s["name"], s["sha256"])) for s in sources)
        avg = figure(average_count=2, source=CSV, metadata="Processed Data/picked.metadata.json",
                     position="p1n1", average_members=members)

        def current():
            _, doc = local_documents(report(avg), self.root, [avg])
            return doc["sections"][0]["items"][0]

        item = current()
        self.assertEqual(item["acquisition"]["start"], start.replace("Z", "+00:00"))
        self.assertEqual(item["measurementStartUtc"], START.replace("Z", "+00:00"))
        self.assertEqual(item["acquisition"]["end"], END.replace("Z", "+00:00"))
        members[0] = "0"*32
        self.assertNotIn("acquisition", current())
        members[:] = sorted(_digest((s["name"], s["sha256"])) for s in sources)
        self.save_events(self.completed())
        self.assertNotIn("acquisition", current())
        self.save_events(self.completed("REF/" + other, file_id="second"), run="another")
        self.assertNotIn("acquisition", current())
        avg["metadata"] = "../picked.metadata.json"
        self.assertNotIn("acquisition", current())

    def test_explicit_completion_and_opaque_batch_without_original_csv(self):
        self.save_events(self.completed(f"REF\\{CSV}"))
        record = read_acquisitions(self.root, report(figure()))[CSV]
        self.assertEqual(record["start"], START.replace("Z", "+00:00"))
        self.assertEqual(record["end"], END.replace("Z", "+00:00"))
        self.assertEqual(record["status"], "completed")
        self.assertRegex(record["batch"], "^[a-f0-9]{64}$")
        self.assertNotEqual(record["batch"], "run-1")

    def test_active_file_and_explicit_failed_or_stopped(self):
        started = dict(event="file_started", file_id="file-1", started_utc=START, output={"file": "REF/" + CSV})
        for state, kind, status, expected in (
            ("running", "", "", "running"),
            ("finished", "file_failed", "failed", "failed"),
            ("finished", "file_stopped", "stopped", "cancelled"),
        ):
            with self.subTest(kind=kind):
                tail = [dict(started, event=kind, status=status, finished_utc=END)] if kind else []
                self.save_events(started, *tail, metadata_status=state)
                self.assertEqual(read_acquisitions(self.root, report(figure()))[CSV]["status"], expected)
        self.save_events(started)
        self.assertEqual(read_acquisitions(self.root, report(figure())), {})

    def test_terminal_start_precedence_and_interrupted_run(self):
        started = dict(event="file_started", file_id="file-1", utc="2026-01-01T00:00:00.001Z",
                       output={"file": "REF/" + CSV})
        self.save_events(started, self.completed())
        records = read_acquisitions(self.root, report(figure()))
        self.assertEqual(records[CSV]["start"], START.replace("Z", "+00:00"))
        self.save_events(started, dict(event="run_interrupted", active_files=[dict(file_id="file-1")]),
                         metadata_status="running")
        self.assertEqual(read_acquisitions(self.root, report(figure())), {})

    def test_conflicts_and_invalid_bindings_are_omitted(self):
        for events in (
            (self.completed("REF/" + CSV), self.completed("PL/" + CSV)),
            (self.completed(), self.completed(file_id="different")),
            (self.completed("../REF/" + CSV),),
            (self.completed("REF/" + CSV.upper()),),
            (self.completed(csv_closed=False),),
            (self.completed(started_utc="2026-01-01"),),
        ):
            with self.subTest(events=events):
                self.save_events(*events)
                self.assertEqual(read_acquisitions(self.root, report(figure())), {})
        self.save_events(self.completed(), device="OTHER")
        self.assertEqual(read_acquisitions(self.root, report(figure())), {})
        self.save_events(self.completed())
        self.save_events(self.completed(), run="run-2")
        self.assertEqual(read_acquisitions(self.root, report(figure())), {})
