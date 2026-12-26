"""Synthetic PL, reflection and motion sweep experiments with the full structure of real records. All values are invented."""
import json
import os
from datetime import datetime, timedelta, timezone
from time import time
from uuid import NAMESPACE_URL, uuid5

import numpy as np

USED = {"mode": "sweep", "start": 0, "step": 5, "stop": 355}
IDLE = {"mode": "not_used"}


def _metadata(run, began, seconds, status, kind, requested, files):
    ended = began + timedelta(seconds=seconds)
    return dict(
        acquisitions=[], completed_utc=None if status == "running" else ended.isoformat(), conditions={}, device={},
        event_log=f"{run}.experiment.events.jsonl", experiment_id=run, experiment_type=kind,
        files=[dict(kind="experiment_metadata", path=f"{run}.experiment.metadata.json", role="metadata"),
               *(dict(kind="spectra", path=name, role="raw") for name in files)],
        metadata_schema=3, metadata_storage={"format": "single_file"}, observed={}, plan={}, recording_policy={},
        result=dict(status=status, summary={}), run_id=run, settings=dict(requested=requested), software={},
        started_utc=began.isoformat(), status=status, summary={})


def _age(paths, hours):
    stamp = time() - hours * 3600
    for path in paths:
        os.utime(path, (stamp, stamp))


def lobes(angles, count, *, center=20.):
    """The intensity of an SHG pattern with this many lobes in one turn."""
    return np.cos(np.deg2rad(count / 2 * (np.asarray(angles, float) - center))) ** 2


def motion_run(root, name, *, axis="rot2", angles=np.arange(0., 360., 5.), pattern=4, peak=450.6, center=450., meter=900.,
               planned=None, status="complete", acquired="complete", hours_ago=2., cut=0, amplitude=300., axes=None, record=True,
               manifest=True, requested=None):
    """One motion sweep: CSV, manifest, record and an event log that knows only exposures. ``cut`` drops the end of the file."""
    folder = root / "motion_sweep"
    folder.mkdir(parents=True, exist_ok=True)
    run = str(uuid5(NAMESPACE_URL, name))
    began = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    waves = np.linspace(430., 470., 401)
    rng = np.random.default_rng(3)
    rows = [f"{axis}_requested,{axis}_actual,condition_id,condition_index,condition_label,doping_v,efield_v,condition_vtg,"
            "condition_vbg,condition_vbias,sequence,repeat," + ",".join(f"{w:.3f}" for w in waves)]
    for i, angle in enumerate(angles):
        signal = 600 + rng.normal(0, 2, waves.size) + amplitude * lobes(angle, pattern) * np.exp(-((waves - peak) / 1.) ** 2 / 2)
        rows.append(f"{angle:g},{angle + .002:g},condition-0001,1,,,,0,0,0,{i + 1},1," + ",".join(f"{v:.2f}" for v in signal))
    path = folder / f"{name}.csv"
    text = "\n".join(rows) + "\n"
    path.write_text(text[:-cut] if cut else text, encoding="utf-8")
    paths = [path]
    if manifest:
        file = folder / f"{name}_manifest.json"
        file.write_text(json.dumps(dict(status=status, acquisition_status=acquired, axis_unit="nm",
                                        count=planned or len(angles), cleanup_status="complete")), encoding="utf-8")
        paths.append(file)
    if record:
        final = {"complete": "completed"}.get(status, status)
        # The stored key says "stage" also for rotations, as in the real records.
        settings = dict(measurement_mode="", motion_key="stage", center_nm=center, pm_wl_nm=meter, exposure_ms=200., accumulations=1,
                        motion_axes=axes or {**dict(rot1=IDLE, rot2=IDLE, stage=IDLE), axis: USED}, **(requested or {}))
        del settings["measurement_mode"]
        file = folder / f"{run}.experiment.metadata.json"
        file.write_text(json.dumps(_metadata(run, began, len(angles), final, "motion_sweep", settings,
                                             [path.name, f"{name}_manifest.json"])), encoding="utf-8")
        log = folder / f"{run}.experiment.events.jsonl"
        log.write_text("".join(json.dumps(dict(event=event, event_index=2 * i + k, experiment_id=run, run_id=run, acquisition_index=i + 1,
                                               utc=(began + timedelta(seconds=i + 1)).isoformat())) + "\n"
                               for i in range(len(angles)) for k, event in enumerate(("capture_started", "capture_completed"))),
                       encoding="utf-8")
        paths += [file, log]
    _age(paths, hours_ago)
    return path


def gate_run(root, names, *, mode="PL", laser=None, points=21, hours_ago=2., status="completed", stopped=None, events=True,
             center=730., waves=np.linspace(700., 760., 121), requested=None):
    """One gate experiment of the single-detector writer. ``stopped`` = (name, points) of a scan that was cancelled."""
    folder = root / "Initial Data"
    began = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    run = str(uuid5(NAMESPACE_URL, "|".join(names) + mode + str(hours_ago)))
    paths, log, moment = [], [dict(event="plan_requested", utc=began.isoformat())], began
    for number, name in enumerate(names, 1):
        measured = stopped[1] if stopped and stopped[0] == name else points
        path = folder / "PL" / f"{name}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        fixed = "background" in name.casefold()
        lines = ["Vbg_set,Vbg_meas,Vtg_set,Vtg_meas,Ibg,Itg," + ",".join(f"{w:.4f}" for w in waves)]
        for i in range(measured):
            gate = 0. if fixed else -5 + 10 * i / (points - 1)
            signal = 500 + 90 * np.exp(-((waves - 730 - .1 * i) / 3) ** 2)
            lines.append(f"0,0,{gate:.6g},{gate:.6g},1e-10,2e-10," + ",".join(f"{v:.2f}" for v in signal))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        common = dict(file_id=f"file-{number}", output=dict(file=f"PL/{path.name}"), planned_points=points, settings_id=1)
        begun, moment = moment, moment + timedelta(seconds=2 * points)
        log.append(dict(common, event="file_started", utc=begun.isoformat(), started_utc=begun.isoformat()))
        done = measured == points
        log.append(dict(common, event="file_completed" if done else "file_stopped", completed_points=measured, csv_rows=measured,
                        csv_closed=True, first_point_index=1, last_point_index=measured, status="completed" if done else "cancelled",
                        started_utc=begun.isoformat(), finished_utc=moment.isoformat(), utc=moment.isoformat()))
        paths.append(path)
    settings = dict(measurement_mode=mode, laser_nm=laser, center_nm=center, **(requested or {}))
    file = folder / f"{run}.experiment.metadata.json"
    file.write_text(json.dumps(_metadata(run, began, (moment - began).total_seconds(), status, "dual_gate_sweep", settings,
                                         [f"PL/{p.name}" for p in paths])), encoding="utf-8")
    records = [file]
    if events:
        records.append(folder / f"{run}.experiment.events.jsonl")
        records[-1].write_text("".join(json.dumps(dict(event_index=i, experiment_id=run, run_id=run, **x)) + "\n"
                                       for i, x in enumerate(log, 1)), encoding="utf-8")
    _age(paths + records, hours_ago)
    return paths
