"""Synthetic dual-detector runs with the record structure of the 2100 acquisition.

Each experiment has an event log holding only ``plan_requested``, one metadata
record and, for every scan, two CSVs with a shared pair record. The CSVs and
pairs carry a run_id of their own, which the metadata never mentions: only its
``files`` connect them. Its ``acquisitions`` count stays 0.
"""
import json
import os
from datetime import datetime, timedelta, timezone
from time import time
from uuid import NAMESPACE_URL, uuid5

import numpy as np

# Rows and columns follow the files written on 2100. The PIXIS camera is recorded under the name of its program.
BACKENDS = {"pixis": "lightfield", "andor_ingaas": "andor_ingaas"}
DETECTORS = (("pixis", "760nmc_0.08sx25", "PIXIS", 760., 80., 25, np.linspace(720., 800., 121)),
             ("andor_ingaas", "1100nmc_0.5sx4", "Andor_InGaAs", 1100., 500., 4, np.linspace(1180.5, 1020., 121)))
GATES = {"TGonly": (0., 1.), "BGonly": (1., 0.), "TG−1BG=0": (1., 1.), "BNbackground": (0., 0.)}
FIXED = {"nBackground": (7., 7.), "pBackground": (-8., -8.)}  # voltages of a doped reference, repeated for every point


SCHEDULE = "#/settings/requested/executed_plan/acquisition_schedule/"


def planned_points(scans, angles=(None,), *, turns=False):
    """Every planned point with all the values of the real records.

    ``scans`` holds (row_i, condition, points, repeats). One angle is finished
    before the next, and each scan before its repeat unless they take ``turns``.
    """
    order = [dict(kind="group", id="group:1", label="Exposure Time (ms)", parameters=["Exposure Time (ms)"]),
             dict(kind="conditions", id="conditions", label="Gate conditions"),
             dict(kind="points", id="points", label="Gate points")]
    rows = []
    for loop, angle in enumerate(angles):
        ctx = {"Accumulations (EPF)": 25., "Center Wavelength (nm)": 760., "Exposure Time (ms)": 80.,
               "Measurement setup": "pixis_andor_ingaas", **({} if angle is None else {"Rotation1 Angle (deg)": angle})}
        for row_i, label, count, repeats in scans:
            pairs = [(n, i) for n in range(repeats) for i in range(count)]
            for n, i in sorted(pairs, key=lambda x: x[::-1]) if turns else pairs:
                gate = dict(Vbg=round(-5 + .05 * i, 4), Vbias=None, Vbias2=None, Vtg=round(-4 + .04 * i, 4),
                            point_i=i, point_number=i + 1, point_total=count)
                rows.append(dict(
                    ctx=dict(ctx), execution_order=order, gate_point=gate, group_instances={"group:1": 0, "group:2": loop},
                    group_order_by_param={"Exposure Time (ms)": 0, "Rotation1 Angle (deg)": 2},
                    group_values={"group:1": {"Exposure Time (ms)": 80.}, "group:2": {"Rotation1 Angle (deg)": angle}},
                    loop_context_i=loop, loop_context_total=len(angles), nested=True, repeat_i=n, repeat_total=repeats,
                    row=dict(MeasurePower=False, Run=True, Vbg_start=-5., Vbg_stop=5., Vbias2_start=0., Vbias2_stop=0.,
                             Vbias_start=None, Vbias_stop=None, Vtg_start=-4., Vtg_stop=4., When="", _gate_point=dict(gate),
                             _nested_original_frames=count, bias2_mode="off", bias2_offset_v=0., condition_label=label,
                             frames=1, repeat=1),
                    row_i=row_i, seq_i=len(rows)))
    return rows


def as_table(rows):
    """The same points as the compressed table. Equal neighbours share one entry, also across two scans."""
    def store(values):
        runs = []
        for value in values:
            if runs and runs[-1][1] == value:
                runs[-1][0] += 1
            else:
                runs.append([1, value])
        if len(runs) == 1:
            return dict(kind="constant", value=values[0])
        if len(runs) * 4 < len(values):
            return dict(kind="runs", runs=runs)
        if isinstance(values[0], dict):
            return dict(kind="records", columns={key: store([x[key] for x in values]) for key in values[0]})
        if isinstance(values[0], float) and len(set(values)) * 4 < len(values):
            known = list(dict.fromkeys(values))
            return dict(kind="dictionary", values=known, indices=[known.index(x) for x in values])
        return dict(kind="values", values=list(values))
    return {"$table": dict(count=len(rows), columns={key: store([x[key] for x in rows]) for key in rows[0]})}


def as_list(rows):
    """The same points as a list, in which equal values refer to their first place."""
    first, result = {}, []
    for i, row in enumerate(rows):
        stored = dict(row)
        for name in ("execution_order", "row"):
            # A reused row keeps the gate point of its first use.
            key = name, str({k: v for k, v in row[name].items() if k != "_gate_point"} if name == "row" else row[name]), (
                row["gate_point"]["point_i"] if name == "row" else 0)
            if key in first:
                stored[name] = {"$ref": f"{SCHEDULE}{first[key]}/{name}"}
            else:
                first[key] = i
        result.append(stored)
    return result


def as_record(schedule):
    return dict(settings=dict(requested=dict(executed_plan=dict(acquisition_schedule=schedule))))


def dual_run(root, run, scans, *, points=21, sample="YZ900_p1", hours_ago=1., status="completed", count=None,
             drop=0, open_point=False, repeat="", split=0, record=True, pairs=True, events=True, shared_id=False, plan=None):
    """Write one experiment. Each scan has its own CSV run_id unless ``shared_id``. ``drop`` removes that many final rows of the last scan from both CSVs.
    ``points`` can name its own number for each scan. ``repeat`` is the number of a
    repeat in every name, as "_001". ``split`` starts new CSVs after that many points,
    as a changed wavelength axis does. ``plan`` holds (condition, points) of every
    scan that the experiment was asked for. Without it the record has no plan."""
    def csv_name(scan, detector, part=""):
        _, condition, suffix, *_ = next(d for d in DETECTORS if d[0] == detector)
        return f"{sample}_1.67KREF_{condition}_{scan}{repeat}_{suffix}{part}.csv"
    each = points if isinstance(points, dict) else dict.fromkeys(scans, points)
    initial = root / "Initial Data"
    ref = initial / "REF"
    ref.mkdir(parents=True, exist_ok=True)
    began = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    if events:
        (initial / f"{run}.experiment.events.jsonl").write_text(json.dumps(dict(event="plan_requested", event_index=1,
            experiment_id=run, run_id=run, utc=began.isoformat())) + "\n", encoding="utf-8")
    paths, total, moment = {}, 0, began
    files = [dict(kind="experiment_metadata", path=f"{run}.experiment.metadata.json", role="metadata"),
             dict(kind="experiment_events", path=f"{run}.experiment.events.jsonl", role="intermediate")]
    for scan in scans:
        points, (bg, tg) = each[scan], FIXED.get(scan) or GATES.get(scan, (1.25, 1.))
        scan_id = str(uuid5(NAMESPACE_URL, run if shared_id else run + scan))
        rows = {name: [] for name, *_ in DETECTORS}
        lines = []
        for i in range(points):
            number, total = i + 1, total + 1
            moment += timedelta(seconds=2)
            gate = 1. if scan in FIXED else -5 + 10 * i / (points - 1)
            last = scan == scans[-1] and i == points - 1
            common = dict(run_id=scan_id, point_id=str(number), station_id="station")
            lines.append(dict(common, status="writing"))
            if not (last and open_point):
                lines.append(dict(common, status="complete", detectors={BACKENDS[d]: dict(
                    started_at=moment.isoformat(), finished_at=moment.isoformat(), axis_unit="nm",
                    file=csv_name(scan, d, "_002" if split and i >= split else ""),
                    settings=dict(center_nm=c, exposure_ms=e, frames=f)) for d, _, _, c, e, f, _ in DETECTORS}))
            for name, _, _, center, exposure, frames, waves in DETECTORS:
                x = np.linspace(0, 1, len(waves))
                signal = 900 + 200 * x + (5 + 4 * i / points) * np.exp(-((x - .3 - .2 * i / points) / .05) ** 2)
                volts = [f"{bg * gate:.6g}"] * 2 + [f"{tg * gate:.6g}"] * 2
                rows[name].append([scan_id, number, BACKENDS[name], moment.isoformat(), moment.isoformat(), center, exposure,
                                   frames, *volts, "1e-10", "2e-10", "", *(f"{v:.4f}" for v in signal)])
        kept = points - (drop if scan == scans[-1] else 0)
        for name, condition, suffix, *_, waves in DETECTORS:
            path = ref / csv_name(scan, name)
            header = ("run_id,point_id,backend,started_at,finished_at,center_nm,exposure_ms,frames,"
                      "Vbg_set,Vbg_meas,Vtg_set,Vtg_meas,Ibg,Itg,Ibias," + ",".join(f"nm_{w:.4f}" for w in waves))
            parts = [(path, rows[name][:split or kept])]
            if split:
                parts.append((ref / csv_name(scan, name, "_002"), rows[name][split:kept]))
            for target, lines_ in parts:
                target.write_text("\n".join([header, *(",".join(map(str, r)) for r in lines_)]) + "\n", encoding="utf-8")
                files.append(dict(path="REF/" + target.name, role="raw"))
            paths[scan, name] = path
        if pairs:
            first, second = DETECTORS
            name = f"{sample}_1.67KREF_{first[1]}_{scan}_Andor_{second[1]}{repeat}_pairs.jsonl"
            files.append(dict(path="REF/" + name, role="intermediate"))
            (ref / name).write_text(
                "".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    if record:
        ended = status in ("completed", "cancelled", "failed")
        summary = dict(message="Run complete.", metadata_recording_policy="file",
                       completed_points=total if count is None else count) if status == "completed" else {}
        (initial / f"{run}.experiment.metadata.json").write_text(json.dumps(dict(
            acquisitions=dict(count=0, outputs=[], recent_ids=[], total_count=0),
            experiment_id=run, run_id=run, experiment_type="dual_gate_sweep", metadata_schema=3, schema_version=1,
            # A running experiment has not listed its measurements yet.
            files=files if ended else files[:2], recording_policy=dict(mode="file", per_capture_events=False),
            status=status, started_utc=began.isoformat(), completed_utc=moment.isoformat() if ended else None,
            result=dict(cancellation=None, error=None, status=status, summary=summary) if ended else None,
            summary=summary, **({} if plan is None else dict(settings=dict(requested=dict(executed_plan=dict(
                acquisition_schedule=as_table(planned_points([(i + 3, label, n, 1) for i, (label, n) in enumerate(plan)])))))))), ensure_ascii=False), encoding="utf-8")
    stamp = max(time() - hours_ago * 3600 + 60, moment.timestamp() + 1)  # nothing is older than its last point
    for path in initial.rglob("*"):
        if path.is_file() and path.stat().st_mtime > time() - 300:
            os.utime(path, (stamp, stamp))
    return paths
