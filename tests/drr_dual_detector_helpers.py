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


def executed_plan(plan):
    """The stored plan with every column of the real records and the way each is stored.

    Equal neighbours of a column share one entry, also across two scans. ``seq_i``
    and ``execution_order`` count through the whole run, not within a scan.
    """
    def runs(values):
        merged = []
        for number, value in values:
            if merged and merged[-1][1] == value:
                merged[-1][0] += number
            else:
                merged.append([number, value])
        return dict(kind="constant", value=merged[0][1]) if len(merged) == 1 else dict(kind="runs", runs=merged)

    def constant(value):
        return dict(kind="constant", value=value)

    def points(first=0):
        return dict(kind="values", values=[i + first for _, n in plan for i in range(n)])

    def sweep(low, high):
        return dict(kind="values", values=[round(low + (high - low) * i / max(1, n - 1), 4) for _, n in plan for i in range(n)])
    count = sum(n for _, n in plan)
    names = ["Run", "When", "MeasurePower", "condition_label", "repeat", "frames", "Vbg_start", "Vbg_stop", "Vtg_start",
             "Vtg_stop", "Vbias_start", "Vbias_stop", "bias2_mode", "Vbias2_start", "Vbias2_stop", "bias2_offset_v"]
    fixed = dict(Run=True, When="", MeasurePower=False, repeat=1, Vbg_start=-5., Vbg_stop=5., Vtg_start=-4., Vtg_stop=4.,
                 Vbias_start=None, Vbias_stop=None, bias2_mode="off", Vbias2_start=0., Vbias2_stop=0., bias2_offset_v=0.)
    rows = [dict(fixed, condition_label=label, frames=n) for label, n in plan]
    unused = [dict(fixed, Run=False, condition_label=label, frames=33) for label in ("TGonly", "BGonly", plan[0][0])]
    references = [{"$ref": f"#/settings/requested/executed_plan/batch_table/data/{i}"} for i in range(len(rows))]
    ctx = {"Accumulations (EPF)": 25., "Center Wavelength (nm)": 760., "Exposure Time (ms)": 80.}
    return dict(
        batch_table={"__type__": "dataframe", "columns": names, "data": rows, "index": list(range(len(rows)))},
        batch_definition={"__type__": "dataframe", "columns": names, "data": [*unused, *references],
                          "index": list(range(len(rows) + 3))},
        acquisition_schedule={"$table": dict(count=count, columns=dict(
            ctx=constant(ctx), execution_order=constant("nested"), group_instances=constant(None),
            group_order_by_param=constant({}), group_values=constant({}), loop_context_i=constant(1),
            loop_context_total=constant(1), nested=constant(False), repeat_i=constant(0), repeat_total=constant(1),
            row=dict(kind="records", columns={k: runs([(n, label) for label, n in plan]) if k == "condition_label" else
                              constant(1 if k == "frames" else fixed[k]) for k in names}),
            row_i=runs([(n, i + 3) for i, (_, n) in enumerate(plan)]),
            seq_i=dict(kind="values", values=list(range(count))),
            gate_point=dict(kind="records", columns=dict(
                Vbg=sweep(-5., 5.), Vtg=sweep(-4., 4.), Vbias=constant(None), Vbias2=constant(0.), point_i=points(),
                point_number=dict(kind="dictionary", values=list(range(1, 1 + max(n for _, n in plan))),
                                  indices=[i for _, n in plan for i in range(n)]), point_total=runs([(n, n) for _, n in plan])))))})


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
            summary=summary, **({} if plan is None else dict(settings=dict(requested=dict(executed_plan=executed_plan(plan)))))), ensure_ascii=False), encoding="utf-8")
    stamp = max(time() - hours_ago * 3600 + 60, moment.timestamp() + 1)  # nothing is older than its last point
    for path in initial.rglob("*"):
        if path.is_file() and path.stat().st_mtime > time() - 300:
            os.utime(path, (stamp, stamp))
    return paths
