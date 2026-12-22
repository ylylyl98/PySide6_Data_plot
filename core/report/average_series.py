"""Automatic averages of several batches: one stable figure per series.

The experiment's Auto Save record names the series and its batches. A changed
membership appends a version. Single-batch figures are never touched.
"""
from __future__ import annotations

from hashlib import sha256
import json

from .average_order import NEWER, OLDER, compare, members, order

MAX_VERSIONS = 256  # The website accepts no more versions per figure.
_X_SLACK = .1


def _digest(value):
    return sha256(json.dumps(value).encode()).hexdigest()


def is_full(row):
    return len(row["versions"]) >= MAX_VERSIONS


def is_retry(row, entry, *, newer):
    """The same picture, data and members. Going back to an earlier result is not a retry."""
    result = f'images/{entry["png_sha256"]}.png', entry["dat_sha256"], entry["average_count"]

    def same(version):
        return ((version["src"], version.get("dat_sha256", row["dat_sha256"]),
                 version.get("average_count", row["average_count"])) == result
                and all(not version.get(k) or not entry.get(k) or version[k] == entry[k]
                        for k in ("average_members", "average_batches"))
                and (not members(version) or not members(entry) or members(version) == members(entry)))
    return any(map(same, row["versions"][-1:] if newer else row["versions"]))


def repeats_figure(rows, entry):
    """An average that stays on its own must not appear twice when it is exported again.

    Older records without a recognised average count keep their own figures.
    """
    def average(result):
        return result.get("average_count", 0) > 1 and len(members(result)) > 1
    return average(entry) and any(average(row) and is_retry(row, entry, newer=True) for row in rows)


def held_ids(report):
    """Settled older results. Those under review are compared again on every import."""
    corrected = report.data.get("average_corrections", {})
    return {item["export_id"] for item in report.data.get("held_averages", ())
            if item["state"] == OLDER and item["export_id"] not in corrected}


def _hold(report, item):
    """Keep a result on this PC. The website shows the last version as current."""
    held = report.data.setdefault("held_averages", [])
    for i, old in enumerate(held):
        if old["export_id"] == item["export_id"]:
            held[i] = item
            return
    held.append(item)


def _release(report, key):
    if held := report.data.get("held_averages"):
        report.data["held_averages"] = [item for item in held if item["export_id"] != key]


_RESULT = ("average_limits", "average_run", "drr_view_key", "average_sources", "measured_utc")


def place(report, figures, rows, row, entry, make_version):
    """Append ``entry`` if it is the newer result of this history. Otherwise keep it here."""
    key = entry["id"]
    correction = report.data.get("average_corrections", {}).get(key)
    state, reason = compare(row, entry, correction)
    if is_retry(row, entry, newer=state == NEWER):
        _release(report, key)
        return
    version = make_version()
    if state != NEWER:
        _hold(report, dict(version, figure=row["id"], state=state, reason=reason))
        return
    _release(report, key)
    if correction:
        version["average_correction"] = correction
    changes = dict(entry, average_id=key)
    before, row = row, advance(figures, row, version, changes)
    if row is not before:
        rows.append(row)
    if correction:
        row["average_excluded"] = sorted({*row.get("average_excluded", ()), *correction["excluded"]})


def advance(figures, row, version, changes):
    """Make a result current. Return its figure, a continuation if the old one was full."""
    if is_full(row):
        return next_part(figures, row, version, **changes)
    row["versions"].append(version)
    for name in _RESULT:
        row.pop(name, None)
    row.update(dict(changes, id=row["id"]))
    return row


def next_part(figures, row, version, **changes):
    """Continue a full figure under an independent ID. The full one stays as it is.

    ``continues`` names the full figure directly before this one. It stays local
    until the website accepts ``continues_figure_id``.
    """
    root = row.get("part_of", row["id"])
    number = row.get("part", 1) + 1
    while (key := _digest([root, "part", number])[:24]) in figures:
        number += 1
    part = dict(row, **{**changes, "id": key}, part_of=root, part=number, continues=row["id"], versions=[version])
    part.pop("continued_by", None)
    if changes:
        for name in _RESULT:
            if name not in changes:
                part.pop(name, None)
    row["continued_by"] = key
    figures[key] = part
    return part


def latest_part(figures, row):
    while row and row.get("continued_by") in figures:
        row = figures[row["continued_by"]]
    return row


def label(entry, info, count):
    """Mark a collected export as a member of an automatic average series."""
    series = info["series"]
    entry.update(average_series=series, average_batches=list(info["batches"]), average_count=count,
                 average_base=False, average_key="", average_members=[])
    entry.pop("drr_view_key", None)
    if entry.get("view_group"):
        # Keep the card while the source files of the average change.
        entry["view_group"] = _digest(["average", series, entry.get("drr_background", "")])[:32]


def _same_view(row, entry):
    """A deliberate detail view is its own figure. Edge detection may drift a little."""
    left, right = ((e.get("average_limits") or [None])[0] for e in (row, entry))
    if not left or not right:
        return True
    span = max(abs(left[1] - left[0]), abs(right[1] - right[0]))
    return max(abs(a - b) for a, b in zip(left, right)) <= _X_SLACK * span


def merge_series(report, root, figures, entries):
    """Return the other entries and the verified local bindings of series figures."""
    from .averages import _version
    others, accepted, series = [], [], {}
    for entry in entries:
        if entry.get("average_series"):
            key = entry["average_series"], entry["product"], entry.get("drr_background", "")
            series.setdefault(key, []).append(entry)
        else:
            others.append(entry)
    for key, batch in series.items():
        rows = [r for r in figures.values()
                if (r.get("average_series"), r.get("product"), r.get("drr_background", "")) == key]
        known = held_ids(report) | {v.get("export_id") for r in rows for v in r["versions"]}
        for entry in sorted(batch, key=order):
            if entry["id"] not in known:
                open_rows = [r for r in rows if not r.get("continued_by") and _same_view(r, entry)]
                known.add(entry["id"])

                def version(entry=entry):
                    src = report.store((root / entry["png"]).read_bytes(), entry["png_sha256"])
                    return dict(_version(entry, src), average_batches=entry["average_batches"])
                if open_rows:
                    place(report, figures, rows, open_rows[-1], entry, version)
                else:
                    views = len(rows)
                    while (figure := _digest([*key, views])[:24]) in figures:
                        views += 1
                    row = figures[figure] = dict(entry, id=figure, average_id=entry["id"], versions=[version()])
                    rows.append(row)
            for row in rows:
                if row["average_id"] == entry["id"] and row["dat_sha256"] == entry["dat_sha256"]:
                    accepted.append(dict(entry, id=row["id"]))
    return others, accepted


def separate_batches(figures, entries):
    """Keep a hand-made average over distant batches out of single-batch histories.

    A history that already contains such an average is published. It stays whole.
    """
    merged = {v.get("export_id") for r in figures.values() if r.get("average_id") and not r.get("cross_batch")
              for v in r["versions"]}
    for entry in entries:
        if entry.get("cross_batch"):
            if entry["id"] in merged:
                entry.pop("cross_batch")
                continue
            entry.update(average_key="", average_members=[])
            if row := figures.get(entry["id"]):
                row.update(cross_batch=True, average_key="", average_members=[])
