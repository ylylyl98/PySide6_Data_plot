"""Decide whether an average replaces the current one, from its members and their times.

Neither the export time nor the number of scans is enough on its own. A 48-hour
window can drop five old batches, gain one and still be the newer result.
"""
from __future__ import annotations

NEWER, OLDER, REVIEW = "newer", "older", "review"


def _sources(result):
    return {path: (digest, time) for path, digest, time in result.get("average_sources") or ()}


def members(result):
    return set(_sources(result))


def _changed(old, new):
    """The same file name with other content was measured again."""
    return old[0] != new[0] if old[0] and new[0] else old[1] != new[1]


def _by_membership(row, entry, later):
    """Without measurement times only a growing or identical member set is conclusive."""
    old, new = (set(x.get("average_members") or ()) for x in (row, entry))
    if old and new and row["average_base"] == entry["average_base"]:
        if new == old:
            return (NEWER if later else OLDER), ""
        if new > old and later:
            return NEWER, ""
        if new < old and not later:
            return OLDER, ""
    return REVIEW, "The measurement times or source files of these averages are not recorded."


def compare(row, entry, correction=None):
    """Return the state of ``entry`` against the current result, and why it needs review."""
    later = entry["exported_utc"] > row["exported_utc"]
    old, new = _sources(row), _sources(entry)
    if not old or not new:
        return _by_membership(row, entry, later)
    shared = old.keys() & new.keys()
    revised = {path for path in shared if _changed(old[path], new[path])}
    # A copied file keeps its content but not its time. Trust the first record.
    new = {path: old[path] if path in shared - revised else value for path, value in new.items()}
    removed = old.keys() - new.keys()
    if correction and removed and not revised:
        excluded = set(correction["excluded"])
        if removed <= excluded and not excluded & new.keys():
            return NEWER, ""
    end_old, end_new = (max(time for _, time in x.values()) for x in (old, new))
    if set(row.get("average_excluded") or ()) & new.keys():
        if later:
            return REVIEW, "It contains a batch that was excluded by a correction."
        return OLDER, ""
    if row["average_base"] != entry["average_base"]:
        # A single acquisition is not a member of the repeated scans.
        if not entry["average_base"] and end_new > end_old:
            return NEWER, ""
        if entry["average_base"] and end_new < end_old:
            return OLDER, ""
        return REVIEW, "The single scan was measured after the repeated scans."
    if new.keys() == old.keys() and not revised:
        return (NEWER if later else OLDER), ""  # Only the plot changed.
    if end_new > end_old:
        return NEWER, ""
    if end_new < end_old:
        return OLDER, ""
    # The window did not move. Only added batches explain a new result.
    if new.keys() > old.keys() and not revised and later:
        return NEWER, ""
    if new.keys() < old.keys() and not revised and not later:
        return OLDER, ""
    return REVIEW, "The window did not move, and no correction explains the changed batches."


def order(entry):
    """Import order of results that arrive together."""
    times = [time for _, time in _sources(entry).values()]
    return max(times, default=entry["exported_utc"]), entry["exported_utc"], entry["average_count"], entry["id"]
