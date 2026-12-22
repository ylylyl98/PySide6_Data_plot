"""Publish every measured background of a DRR group, one stable figure for each.

Off unless a report opts in with ``drr_backgrounds``. The Auto Save record stays
the only authority for the default, so the default follows each new comparison.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import json

from .average_key import _digest, _relative
from .average_series import advance, latest_part

LABELS = {"bn": "BN", "p": "P", "n": "N", "self": "Last", "self-first": "First"}
FIELDS = ("drr_measurement", "drr_slot", "drr_recommended", "drr_batches", "drr_mismatch")


def enabled(report):
    return report.data.get("drr_backgrounds") == 1


def batch_index(root):
    """Finished source files -> [(finish time, acquisition run)], from the run logs."""
    found = defaultdict(list)
    base = root / "Initial Data"
    for log in sorted(base.glob("*.events.jsonl")):
        try:
            lines = log.read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError):
            continue
        for line in lines:
            if '"file_completed"' not in line:
                continue
            try:
                event = json.loads(line)
                name = event["output"]["file"].replace("\\", "/")
                done = datetime.fromisoformat(event["finished_utc"]).timestamp()
                if event["event"] == "file_completed" and event["run_id"]:
                    found[f"Initial Data/{name}".casefold()].append((done, str(event["run_id"])))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue  # A run in progress may end in a partial line.
    return found


def _batches(root, sources, index):
    """The run of every source, or nothing if one of them cannot be proven."""
    runs = set()
    for source in sources:
        path = _relative(root, source)
        try:
            when = datetime.fromisoformat(str(source.get("modified_utc"))).timestamp()
        except ValueError:
            return []
        near = [(abs(done - when), run) for done, run in index.get(path.as_posix().casefold(), ())] if path else []
        if not near or min(near)[0] > 120:
            return []
        runs.add(min(near)[1])
    return sorted(runs)


def describe(root, entry, payload, sources, result, index, angle_of):
    """Add the private evidence used to group one collected export."""
    paths = [_relative(root, source) for source in sources]
    if not sources or not all(paths):
        return
    entry["drr_measurement"] = _digest(sorted([p.as_posix(), str(s.get("sha256") or s.get("modified_utc") or "")]
                                              for p, s in zip(paths, sources)))
    if batches := _batches(root, sources, index):
        entry["drr_batches"] = batches
    if entry.get("drr_background") in ("P", "N", "P+N"):
        names = [str(s.get("filename") or s.get("name") or "").replace("\\", "/").rsplit("/", 1)[-1]
                 for s in payload.get("sources") or payload.get("inputs") or []
                 if isinstance(s, dict) and str(s.get("role", "")).casefold() != "measurement"]
        used = {angle_of(name) for name in names} - {""}
        if entry.get("angle") and used - {entry["angle"]}:
            entry["drr_mismatch"] = sorted(used)
    if result:
        entry["drr_recommended"] = LABELS.get(result["default"], "")
        entry["_result"] = result


def current_renderings(entries):
    """Keep the newest drawing of each saved view and name its lasting figure."""
    views, others = defaultdict(list), []
    for entry in entries:
        if entry.get("_result"):
            result = entry["_result"]
            views[result["group"], result["kind"], entry["product"], entry["metadata"],
                  json.dumps(entry.get("average_limits"))].append(entry)
        else:
            others.append(entry)
    slots = defaultdict(list)
    for (group, kind, product, *_), rows in views.items():
        rows.sort(key=lambda e: e["exported_utc"])
        newest = rows[-1]
        result = newest.pop("_result")
        for row in rows[:-1]:
            row.pop("_result")
        others.append(newest)
        if not newest.get("average_series"):
            slots[group, kind, product].append((result["order"], rows[0]["exported_utc"], newest))
    for key, found in slots.items():
        # A view saved by hand beside the automatic one remains its own figure.
        min(found, key=lambda item: item[:2])[2]["drr_slot"] = _digest(key)
    return others


def place_results(report, root, figures, entries):
    """Append a replaced reference to the figure of its background."""
    from .averages import _version, identify
    others, accepted = [], []
    rows = {row["drr_slot"]: row for row in figures.values() if row.get("drr_slot") and not row.get("exports")}
    for entry in entries:
        row = latest_part(figures, rows.get(entry.get("drr_slot")))
        if row is None or row["id"] == entry["id"] and row["png_sha256"] == entry["png_sha256"]:
            others.append(entry)
            continue
        if (row["png_sha256"], row["dat_sha256"]) != (entry["png_sha256"], entry["dat_sha256"]):
            identify(row)
            src = report.store((root / entry["png"]).read_bytes(), entry["png_sha256"])
            row = advance(figures, row, _version(entry, src), dict(entry, average_id=entry["id"]))
        accepted.append(dict(entry, id=row["id"]))
    return others, accepted


def assign(figures, entries, accepted):
    """Store lasting groups and recompute the default of every group."""
    by_data = {e["dat_sha256"]: e for e in entries if e.get("workflow") == "DRR"}
    for entry in accepted:
        row = latest_part(figures, figures.get(entry["id"]))
        if row and entry.get("drr_measurement") and row["dat_sha256"] == entry["dat_sha256"]:
            for name in FIELDS:
                if name in entry:
                    row[name] = entry[name]
                elif name != "drr_slot":
                    row.pop(name, None)
    owners, groups = {}, defaultdict(list)
    drr = [r for r in figures.values() if r.get("workflow") == "DRR"]
    for row in drr:
        for version in row["versions"]:
            entry = by_data.get(version.get("dat_sha256", row["dat_sha256"] if len(row["versions"]) == 1
                                            or not row.get("average_id") else None))
            if entry and entry.get("drr_batches"):
                version.setdefault("drr_batches", entry["drr_batches"])
        if row.get("drr_group") and row.get("drr_measurement") and not row.get("continued_by"):
            owners.setdefault(row["drr_measurement"], row["drr_group"])
    used = {row["drr_group"] for row in drr if row.get("drr_group")}
    for row in drr:
        members = row.get("drr_measurement")
        if members and not row.get("drr_group"):
            if members not in owners:
                key, n = _digest(["group", members])[:24], 0
                while key in used:  # An average outgrew the measurement it started with.
                    n += 1
                    key = _digest(["group", members, n])[:24]
                used.add(key)
                owners[members] = key
            row["drr_group"] = owners[members]
        if row.get("drr_group"):
            groups[row["drr_group"]].append(row)
    fresh = {}
    for entry in accepted:
        row = latest_part(figures, figures.get(entry["id"]))
        if row and entry.get("drr_recommended") and row.get("drr_group"):
            fresh[row["drr_group"]] = entry["drr_recommended"]
    for key, rows in groups.items():
        wanted = fresh.get(key) or next((r["drr_recommended"] for r in rows if r.get("drr_recommended")), "")
        valid = [r for r in rows if r.get("drr_background") and not r.get("drr_mismatch")]
        # Without an automatic comparison, the last background saved by hand counts.
        if wanted not in {r["drr_background"] for r in valid}:
            wanted = max(valid, key=lambda r: (r.get("exported_utc", ""), r["id"]))["drr_background"] if valid else ""
        elif key in fresh:
            for row in rows:
                row["drr_recommended"] = wanted
        # DR/R and D2E of one saved view share a card. Mark exactly one card,
        # also when the same background was saved twice.
        views = defaultdict(list)
        for row in valid:
            if row["drr_background"] == wanted and not row.get("continued_by"):
                views[row.get("view_group") or row["id"]].append(row)
        chosen = max(views.values(), default=[], key=lambda view: (
            any(r.get("drr_slot") for r in view), any(r["product"].startswith("d²") for r in view),
            len({r["product"] for r in view}), max(r.get("exported_utc", "") for r in view), min(r["id"] for r in view)))
        # Other drawings of the chosen background and results with an unsuitable
        # reference carry no recommendation, rather than contradicting the default.
        for row in rows:
            if any(row is r for r in chosen):
                row["drr_default"] = True
            elif chosen and not row.get("drr_mismatch") and row.get("drr_background") not in ("", None, wanted):
                row["drr_default"] = False
            else:
                row.pop("drr_default", None)


def public_fields(row, figure):
    """Add the agreed website fields to one projected figure."""
    if not row.get("drr_group"):
        return
    figure["drr_group"] = row["drr_group"]
    if type(row.get("drr_default")) is bool:
        figure["drr_default"] = row["drr_default"]
    for original, version in zip(row["versions"], figure["versions"], strict=True):
        count = original.get("average_count", row.get("average_count"))
        if type(count) is int and count > 0:
            version["drr_is_average"] = count > 1
        if original.get("drr_batches"):
            version["drr_batch_ids"] = list(original["drr_batches"])
