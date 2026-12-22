"""Portable grouping evidence for explicitly averaged PL and DR/R scans."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path, PurePosixPath
import re

from core.measurement_names import REP_ONLY_SUFFIX_RE, REP_SUB_SUFFIX_RE, RUN_SUFFIX_RE


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:32]


def _exported_at(figure, payload, png):
    # A shared sidecar can be updated after this particular view was created.
    for value in (figure.get("created_utc"), payload.get("created_utc"), payload.get("updated_utc")):
        try:
            stamp = datetime.fromisoformat(str(value))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")
        except (ValueError, OverflowError):
            continue
    return datetime.fromtimestamp(png.stat().st_mtime, timezone.utc).isoformat(timespec="microseconds")


def _relative(root, source):
    """Use a recorded relative path before considering legacy absolute paths."""
    name = source.get("name") or ""
    value = source.get("source_relative_path") or source.get("relative_path") or name
    if not value or ("/" not in value and "\\" not in value):
        value = source.get("source_path") or source.get("path") or value or source.get("filename")
    if not isinstance(value, str):
        return None
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or ":" in path.as_posix():
        try:
            path = PurePosixPath(Path(path).relative_to(root).as_posix())
        except ValueError:
            return None
    if (".." in path.parts or path.suffix.lower() != ".csv"
            or source.get("filename", path.name) != path.name):
        return None
    return path


def _limits(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or not all(type(endpoint) in (int, float) for endpoint in value)):
        return None
    try:
        start, stop = map(float, value)
    except OverflowError:
        return None
    if isfinite(start) and isfinite(stop) and start != stop:
        # Preserve direction as well as extent.
        return [start, stop]
    return None


def _continuous_rounds(rounds, count):
    """An unsuffixed first round, then _001, _002, ... with rep numbers restarting at 1."""
    if (sorted(rounds) != list(range(len(rounds)))
            or sum(map(len, rounds.values())) != count):
        return False
    size = len(rounds[0])
    for run, numbers in rounds.items():
        # Only the latest round may still be growing.
        if len(numbers) > size or (run < len(rounds) - 1 and len(numbers) != size):
            return False
        if sorted(numbers) != list(range(1, len(numbers) + 1)):
            return False
    return True


def _measured(sources):
    """Finish times of the source files, or nothing if any is unknown."""
    try:
        return [datetime.fromisoformat(str(s.get("modified_utc"))).timestamp() for s in sources]
    except (ValueError, OverflowError, OSError):
        return []


def _distant(sources):
    """Files whose finish times leave a long gap come from separate batches."""
    from core.drr_sources import split_by_time
    return len(split_by_time(_measured(sources), lambda t: t)) > 1


def average_fields(root, record, payload, sources, conditions, product):
    """Identify compatible series, leaving the version/merge decision to the report."""
    figure = (payload.get("figures") or {}).get(record.png_path.name, {})
    result = dict(average_key="", average_count=0, average_members=[], average_base=False,
                  exported_utc=_exported_at(figure, payload, record.png_path))
    times = [datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="microseconds") for t in _measured(sources)]
    paths = [_relative(root, source) for source in sources]
    if times and all(paths):
        # Which files, which revision of each, and when each one was finished.
        result["average_sources"] = sorted([_digest(path.as_posix()), str(source.get("sha256") or ""), time]
                                           for path, source, time in zip(paths, sources, times))
        result["measured_utc"] = [min(times), max(times)]
    processing = payload.get("processing") or {}
    count = len(sources)
    declared = processing.get("average_count")
    tokens = re.findall(r"(?i)(?:^|_)avg(\d+)(?=_|$)", record.dat_path.stem)
    if (not count or not conditions["device"] or not conditions["position"]
            or (declared is not None and (type(declared) is not int or declared != count))
            or (tokens and tokens != [str(count)])
            or (declared is None and not tokens and count == 1)):
        return result

    bases, rounds, members = set(), {}, []
    numbered = None
    for source in sources:
        path = _relative(root, source)
        if path is None:
            return result
        stem = path.stem
        if match := REP_ONLY_SUFFIX_RE.search(stem):
            rounds.setdefault(0, []).append(int(match["rep"]))
            stem = stem[:match.start()]
        elif record.workflow == "drr" and (match := REP_SUB_SUFFIX_RE.search(stem)):
            if len(match["sub"]) != 3 or len(match["rep"]) > 3 or int(match["sub"]) == 0:
                return result
            rounds.setdefault(int(match["sub"]), []).append(int(match["rep"]))
            stem = stem[:match.start()]
        elif record.workflow == "drr" and count == 1 and (match := RUN_SUFFIX_RE.search(stem)):
            if len(match["run"]) != 3 or int(match["run"]) == 0:
                return result
            numbered = int(match["run"])
            stem = stem[:match.start()]
        # Never strip a second suffix or treat an averaged file as a raw scan.
        if not stem or re.search(r"(?i)(?:^|_)(?:rep\d+|avg\d+)(?:_|$)|_\d{3,}$", stem):
            return result
        bases.add((path.parent / stem).as_posix())
        revision = source.get("sha256") or source.get("modified_utc") or ""
        members.append(_digest((path.as_posix(), revision)))
    baseline = count == 1 and not rounds
    if len(bases) != 1 or (not baseline and not _continuous_rounds(rounds, count)):
        return result

    # Changing the measured BN reference within the same background type is
    # a new version. It is not a change to the sequence of measurements.
    background = (processing.get("background_mode") or processing.get("baseline_selection"),
                  processing.get("background_kind"), figure.get("png_background", payload.get("png_background")))
    width = record.plot.get("png_width_scale", 1.)
    key = _digest((record.workflow, bases.pop(), conditions, product, background, float(width)))
    result.update(average_key=key, average_count=count,
                  average_members=sorted(members), average_base=baseline)
    if record.workflow == "drr" and _distant(sources):
        result["cross_batch"] = True
    if numbered is not None:
        result["average_run"] = numbered
    if record.workflow == "drr":
        limits = [_limits(record.plot.get(axis)) for axis in ("xlim", "ylim")]
        if any(limits):
            result["average_limits"] = limits
    return result
