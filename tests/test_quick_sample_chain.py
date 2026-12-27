"""Manual frames of a real 2100 sample, completed by Auto Save and collected in its report.

The records are written like the acquisition program writes them: the experiment record has
another run ID than its CSV and pair files, its acquisition count is 0, one experiment holds
two scans whose points both start at 1, and the event log knows only the plan.
The report stays on this PC until its NAS reports folder is set, even beside an enrolled YZ301.
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from uuid import uuid4

import numpy as np

SCANS = {"TG−1BG=0": (1, 1), "TGonly": (0, 1), "BGonly": (1, 0)}
DETECTORS = (("lightfield", "760nmc_0.08sx25", "PIXIS", 760., 80., 25, np.linspace(720., 800., 121)),
             ("andor_ingaas", "1100nmc_0.5sx4", "Andor_InGaAs", 1100., 500., 4, np.linspace(1020., 1180., 121)))


class QuickSampleChainTests(unittest.TestCase):
    def test_manual_frames_are_kept_completed_and_reported_once(self):
        with TemporaryDirectory() as folder:
            folder = str(Path(folder).resolve())  # macOS and Windows runners name it differently.
            for stage in ("manual", "automatic"):
                proc = stage_process(folder, stage)
                self.assertEqual(proc.returncode, 0, stage + (proc.stdout + proc.stderr).decode("utf-8", "replace"))

    def test_a_computer_without_any_report_starts_with_its_first_saved_group(self):
        with TemporaryDirectory() as folder:
            proc = stage_process(str(Path(folder).resolve()), "fresh")
            self.assertEqual(proc.returncode, 0, (proc.stdout + proc.stderr).decode("utf-8", "replace"))

    def test_a_selected_raw_data_folder_saves_and_reports_in_its_sample(self):
        for stage in ("selected", "restored"):
            with self.subTest(stage=stage), TemporaryDirectory() as folder:
                proc = stage_process(str(Path(folder).resolve()), stage)
                self.assertEqual(proc.returncode, 0, (proc.stdout + proc.stderr).decode("utf-8", "replace"))


def stage_process(folder, stage, repo=None):
    env = dict(os.environ, LOCALAPPDATA=str(folder), HOME=str(folder), QT_QPA_PLATFORM="offscreen",
               QT_QUICK_BACKEND="software", QT_QUICK_CONTROLS_STYLE="Basic", MPLCONFIGDIR=str(folder),
               PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-B", "-m", "tests.test_quick_sample_chain", str(folder), stage],
                          env=env, cwd=repo, capture_output=True, timeout=400)


def experiment(root, scans, points, hours_ago, sample="YZ900_p1"):
    """One dual-detector experiment, finished ``hours_ago``."""
    initial = root / "Initial Data"
    ref = initial / "REF"
    ref.mkdir(parents=True, exist_ok=True)
    name, step = str(uuid4()), timedelta(seconds=4)
    ended = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    began = ended - step * points * len(scans) - timedelta(seconds=40)
    moment, written = began + timedelta(seconds=34), []
    for scan in scans:
        run, rows, pairs = str(uuid4()), {d[0]: [] for d in DETECTORS}, []
        names = {backend: f"{sample}_1.67KREF_{condition}_{scan}_{suffix}.csv"
                 for backend, condition, suffix, *_ in DETECTORS}
        for i in range(points):
            finished = moment + timedelta(seconds=2.4)
            gate = -8 + 15 * i / (points - 1)
            bg, tg = (use * gate for use in SCANS[scan])
            line = dict(run_id=run, point_id=str(i + 1), station_id="station")
            detectors = {}
            for backend, _, _, center, exposure, frames, waves in DETECTORS:
                x = np.linspace(0, 1, len(waves))
                signal = 35000 + 400 * x + (300 + 200 * i / points) * np.exp(-((x - .3 - .2 * i / points) / .05) ** 2)
                rows[backend].append([run, i + 1, backend, moment.isoformat(), finished.isoformat(), center, exposure,
                                      frames, bg, bg, tg, tg, "1e-10", "2e-10", "", *signal.round(4)])
                detectors[backend] = dict(started_at=moment.isoformat(), finished_at=finished.isoformat(),
                    settings=dict(center_nm=center, exposure_ms=exposure, frames=frames), axis_unit="nm",
                    file=names[backend])
            pairs += [dict(line, status="writing"), dict(line, status="complete", detectors=detectors)]
            moment += step
        for backend, *_, waves in DETECTORS:
            header = ["run_id", "point_id", "backend", "started_at", "finished_at", "center_nm", "exposure_ms",
                      "frames", "Vbg_set", "Vbg_meas", "Vtg_set", "Vtg_meas", "Ibg", "Itg", "Ibias",
                      *(f"{w:.4f}" for w in waves)]
            path = ref / names[backend]
            path.write_text("".join(",".join(map(str, row)) + "\n" for row in (header, *rows[backend])), encoding="utf-8")
            written.append((path, "raw", moment))
        path = ref / f"{sample}_1.67KREF_760nmc_0.08sx25_{scan}_Andor_1100nmc_0.5sx4_pairs.jsonl"
        path.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in pairs), encoding="utf-8")
        written.append((path, "intermediate", moment))
    stamp = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
    events, record = (initial / f"{name}.experiment.{x}" for x in ("events.jsonl", "metadata.json"))
    events.write_text(json.dumps(dict(event="plan_requested", event_id=str(uuid4()), event_index=1, experiment_id=name,
        plan_id="dual-gate-plan-1", plan_summary=dict(batch_rows=len(scans), sequence_count=1), run_id=name,
        utc=stamp(began))) + "\n", encoding="utf-8")
    summary = dict(completed_points=points * len(scans), message="Run complete.", metadata_recording_policy="file")
    record.write_text(json.dumps(dict(
        acquisitions=dict(count=0, outputs=[], recent_ids=[], total_count=0),
        completed_at=stamp(ended), completed_utc=stamp(ended), conditions=[], device=dict(device_id=root.name),
        device_id=root.name, event_log=dict(append_only=True, format="jsonl", index="event_index", path=events.name),
        experiment_id=name, experiment_type="dual_gate_sweep",
        files=[dict(kind="experiment_metadata", path=record.name, role="metadata"),
               dict(kind="experiment_events", path=events.name, role="intermediate"),
               *(dict(path="REF/" + p.name, role=role) for p, role, _ in written)],
        metadata_path=record.name, metadata_schema=3, observed={}, plan={},
        recording_policy=dict(acquisition_attempt_counts="not recorded", mode="file", per_capture_events=False,
            point_counts="successful CSV writes; see file terminal events"),
        result=dict(cancellation=None, error=None, status="completed", summary=summary),
        run_id=name, safety_policy={}, schema_version=1, started_at=stamp(began), started_utc=stamp(began),
        status="completed", summary=summary)), encoding="utf-8")
    for path, when in ((events, began), (record, ended), *((p, t) for p, _, t in written)):
        os.utime(path, (when.timestamp(),) * 2)


def state(folder):
    return {str(p.relative_to(folder)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(folder.rglob("*")) if p.is_file() and not p.name.startswith(".")}


def product(metadata):
    """Measurement, background and derivative of one saved result."""
    x = json.loads(metadata.read_text(encoding="utf-8"))
    source, = [s["name"] for s in x["sources"] if s["role"] == "measurement"]
    return Path(source).name, x["processing"]["background_mode"], x["processing"]["derivative_order"]


def waiter(app, bridge):
    def wait(check, limit=float(os.environ.get("CHAIN_LIMIT", 120))):
        until = time.monotonic() + limit
        while time.monotonic() < until:
            app.processEvents()
            if check():
                return
            time.sleep(.01)
        raise AssertionError((bridge._status, getattr(bridge, "_auto_message", ""), getattr(bridge, "_auto_error", ""),
                              bridge.snapshot.get("reportNote"), bridge._log[-6:]))
    return wait


def manual(temp, app):
    """What the user did in the earlier version: one frame of each group, saved with the Save button."""
    from PySide6.QtCore import QSettings, QUrl
    from tests.quick_drr_helpers import apply_self_background
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    root = temp / "data" / "YZ900"
    experiment(root, ["TG−1BG=0"], 301, 3)
    experiment(root, ["TGonly", "BGonly"], 151, 2)
    experiment(root, ["TGonly"], 151, 1.5, "YZ900_p2")  # The same condition on another spot.
    settings = QSettings(str(temp / "manual.ini"), QSettings.IniFormat)
    settings.setValue("drr/auto_save", False)
    b = QuickApplicationBridge(settings=settings)
    wait = waiter(app, b)
    b.selectWorkflow("drr")
    b.setSourcePath(str(root))
    for path in sorted((root / "Initial Data" / "REF").glob("YZ900_p1*.csv")):
        b.selectFiles([QUrl.fromLocalFile(str(path))])
        wait(lambda: not b._busy)
        apply_self_background(b, wait, frame=0 if "Andor" in path.name else 1)
        b.setParameter("drrView", "pair" if "PIXIS" in path.name else "raw")
        wait(lambda: not b._busy)
        b.invoke("export")
        wait(lambda: not b._busy)
    b.close()
    saved = Counter(map(product, (root / "Processed Data/DRR").glob("*.metadata.json")))
    assert Counter((mode, order) for _, mode, order in saved) == {
        ("self-first", None): 3, ("self-last", None): 3, ("self-last", 2): 3}, saved


def automatic(temp, app):
    import socket
    from threading import Thread
    from unittest.mock import patch
    from PySide6.QtCore import QSettings, QUrl
    from core.report import automatic as rules, map_placeholder, nas, watch as watcher
    from core.report.library import ReportLibrary
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.report_links import configuration_path
    root, share = temp / "data" / "YZ900", temp / "NAS" / "_dptk_reports"
    share.mkdir(parents=True)
    raw, before = state(root / "Initial Data"), state(root / "Processed Data")
    config = configuration_path()
    assert config.is_relative_to(temp)
    library = ReportLibrary(config)
    rules.set_folders(library, data=[temp / "data"])
    # YZ301 already publishes to the same place from this PC.
    other = temp / "data" / "YZ301"
    (other / "Reports" / "YZ301").mkdir(parents=True)
    linked = library.run("link", "", dict(root=str(other), output=str(other / "Reports" / "YZ301"), device="YZ301"))[0]
    linked.data["map"] = linked.store(map_placeholder.PNG)
    linked.publish()
    nas.configure(config, linked.id, share / "YZ301")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        cfg = dict(library.config(), port=sock.getsockname()[1])
    config.write_text(json.dumps(cfg), encoding="utf-8")
    local = root / "Reports" / "YZ900" / "YZ900 Report.assets" / "catalog.json"

    def figures(path=local):
        try:
            return json.loads(path.read_bytes())["figures"]
        except (OSError, ValueError):
            return []

    def session(done):
        """Start DPTK on another page, as after an update, with the background publisher running."""
        settings = QSettings(str(temp / "settings.ini"), QSettings.IniFormat)
        if not settings.contains("data/last_folder"):
            settings.setValue("data/last_folder", str(root))
            settings.setValue("drr/last_folder", str(root))
        b = QuickApplicationBridge(settings=settings)
        wait = waiter(app, b)
        marker = config.with_name(watcher.MARKER_NAME)
        marker.write_text("a" * 32, encoding="utf-8")
        with patch.object(QuickApplicationBridge, "_deckcraft_start"), \
                patch.object(watcher, "_POLL_SECONDS", 0), patch.object(rules, "_RETRY_SECONDS", 0):
            b.restoreSourceFolder()
            b.startServices()
            b.selectWorkflow("pl")
            thread = Thread(target=watcher.watch, args=(config, "a" * 32))
            thread.start()
            try:
                done(b, wait)
            finally:
                marker.unlink()
                thread.join()
        assert not b._auto_error, b._auto_error
        b.close()

    def contents():
        return Counter((f["acquisition"]["detector"], f["drr_measurement"], f["drr_background"], f["product"])
                       for f in figures())

    def shared(detector, path=local):
        return sorted((f["id"], detector(f), f["drr_background"], f["product"]) for f in figures(path))

    def settled(b, wait):
        """Nothing is left to save and nothing starts again."""
        wait(lambda: b._auto_folder)
        until = time.monotonic() + 8
        wait(lambda: time.monotonic() > until and b._auto_job is None and not b._auto_count)

    # Three scans of p1 and one of p2 with two detectors. The second derivative of a frame that
    # was saved by hand without it stays the user's choice.
    expected = 6 * 4 - 3 + 2 * 4

    def first(b, wait):
        wait(lambda: len(figures()) >= expected, 240)
        settled(b, wait)
        wait(lambda: b.snapshot["reportNote"].startswith("Report on this PC · NAS reports folder not set"), 30)
        wait(lambda: (share / "YZ301" / "report.json").exists(), 30)
    session(first)
    after, shown = state(root / "Processed Data"), contents()
    assert {k: after.get(k) for k in before} == before, "A manual file changed"
    assert state(root / "Initial Data") == raw, "Raw data changed"
    assert len(figures()) == len(shown) == expected, shown
    groups = Counter((detector, scan) for detector, scan, *_ in shown)
    assert sorted(groups.values()) == [3] * 3 + [4] * 5, groups
    assert {(d, s, frame) for d, s, frame, _ in shown} == {(*g, frame) for g in groups for frame in ("First", "Last")}
    saved = Counter(map(product, (root / "Processed Data/DRR").glob("*.metadata.json")))
    assert set(saved.values()) == {1} and len(saved) == expected, saved
    rids = set(library.reports())
    assert len(rids) == 2 and [p.name for p in share.iterdir()] == ["YZ301"], list(share.iterdir())
    enrolled = (share / "YZ301" / "report.json").read_bytes()

    # A restart finds nothing to do. Setting the folder once then publishes the finished report.
    def second(b, wait):
        settled(b, wait)
        assert [p.name for p in share.iterdir()] == ["YZ301"]
        assert state(root / "Processed Data") == after and contents() == shown
        b.setNasReportsFolder(QUrl.fromLocalFile(str(share)))
        wait(lambda: len(figures(share / "YZ900" / "report.json")) == expected)
        settled(b, wait)
    session(second)
    assert state(root / "Processed Data") == after, "The restart saved something again"
    assert contents() == shown
    assert shared(lambda f: f["acquisition"]["detector"]) == shared(
        lambda f: f["detector"], share / "YZ900" / "report.json")
    assert set(library.reports()) == rids and (share / "YZ301" / "report.json").read_bytes() == enrolled
    print("figures", len(shown), "files", len(before), "->", len(after))


def fresh(temp, app, mode=""):
    """No report settings, another folder on screen and the Report page never opened.

    ``mode`` opens Initial Data/REF instead: "selected" in DR/R, "restored" from the last session.
    """
    from unittest.mock import patch
    from PySide6.QtCore import QSettings, QUrl
    from core.report import automatic as rules
    from core.report.library import ReportLibrary
    from tests.quick_drr_helpers import apply_self_background
    from ui_qt.quick.application_bridge import QuickApplicationBridge
    from ui_qt.quick.report_links import configuration_path
    root, shown = temp / "data" / "YZ900", temp / "data" / "PL"
    experiment(root, ["TGonly"], 21, 2)
    shown.mkdir()
    config = configuration_path()
    assert config.is_relative_to(temp) and not config.exists()
    settings = QSettings(str(temp / "settings.ini"), QSettings.IniFormat)
    ref = root / "Initial Data" / "REF"
    # An earlier version saved results beside the raw data. They stay where they are.
    old = ref / "Processed Data" / "DRR" / "earlier.dat"
    if mode:
        old.parent.mkdir(parents=True)
        old.write_text("mine", encoding="utf-8")
    raw = state(root / "Initial Data")
    if mode != "selected":
        settings.setValue("data/last_folder", str(shown))
        settings.setValue("drr/last_folder", str(ref if mode else root))
    b = QuickApplicationBridge(settings=settings)
    wait = waiter(app, b)
    # The rules refuse temporary folders, which is where this test has to live.
    with patch.object(QuickApplicationBridge, "_deckcraft_start"), patch.object(rules, "_NOT_DATA", set()), \
            patch.object(rules, "_temporary", return_value=False):
        b.restoreSourceFolder()
        b.selectWorkflow("drr" if mode == "selected" else "pl")
        b.startServices()
        if mode == "selected":
            b.selectSourcePath(str(ref))
        catalog = root / "Reports" / "YZ900" / "YZ900 Report.assets" / "catalog.json"
        wait(lambda: catalog.is_file() and len(json.loads(catalog.read_bytes())["figures"]) == 8)
        assert Path(b._folder) == (root if mode == "selected" else shown), b._folder
        assert Path(b._auto_folder) == root, b._auto_folder
        assert b.snapshot["drrAuto"]["path"] == str(root), b.snapshot["drrAuto"]
        info, = ReportLibrary(config).reports().values()
        assert Path(info["root"]) == root and "nas" not in info, info
        b.selectWorkflow("drr")
        if mode:
            # A manual save goes to the same place, even if another page brought the raw folder along.
            b._folder = str(ref)
            b.selectFiles([QUrl.fromLocalFile(str(next(ref.glob("*PIXIS.csv"))))])
            wait(lambda: not b._busy)
            apply_self_background(b, wait)
            count = len(state(root / "Processed Data"))
            b.setParameter("cmap", "plasma")
            b.invoke("export")
            wait(lambda: not b._busy and len(state(root / "Processed Data")) >= count)
            assert b.snapshot["reportLinked"], b.snapshot["reportNote"]
        assert state(root / "Initial Data") == raw, "Something was written beside the raw data"
    b.close()


if __name__ == "__main__":
    from PySide6.QtGui import QGuiApplication
    stages = {"manual": manual, "automatic": automatic, "fresh": fresh}
    stage = sys.argv[2]
    stages.get(stage, lambda temp, app: fresh(temp, app, stage))(Path(sys.argv[1]).resolve(), QGuiApplication([]))
