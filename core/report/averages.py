"""Merge growing sets of repeated scans without merging different acquisitions."""
from __future__ import annotations

from collections import defaultdict


def _rank(entry):
    return entry["average_count"], entry["exported_utc"], entry.get("average_id", entry["id"])


def _same_series(a, b):
    if a["average_base"] != b["average_base"]:
        # The unsuffixed acquisition is a baseline, not a ninth member of
        # rep01..rep08. Both have already passed the exact stem/conditions test.
        return max(a["average_count"], b["average_count"]) > 1
    left, right = set(a["average_members"]), set(b["average_members"])
    return left <= right or right <= left


def _view_match(a, b):
    """Rank exact, approximate and unknown range evidence for this pair."""
    left, right = a.get("average_limits"), b.get("average_limits")
    same_count = a["average_count"] == b["average_count"]
    if not left or not right:
        if same_count and (left or right):
            return 0
        return 1
    if not any(x is not None and y is not None for x, y in zip(left, right)):
        return 0 if same_count else 1
    score = 3
    for x, y in zip(left, right):
        if x is None or y is None:
            score = min(score, 2)
        elif x != y:
            span = min(abs(x[1] - x[0]), abs(y[1] - y[0]))
            # Two ranges saved at the same count are deliberate views. Across
            # counts the automatic limits can drift slightly with data support.
            if same_count or max(abs(i - j) for i, j in zip(x, y)) > span * .005:
                return 0
            score = min(score, 2)
    return score


def _compatible_view(entry, row, by_count):
    score = _view_match(entry, row)
    if not score:
        return 0
    if entry.get("average_limits") and any(
            v.get("export_id") and not _view_match(entry, v) for v in row["versions"]):
        return 0
    if score < 3 and (entry.get("average_limits") or row.get("average_limits")):
        # A partial match must not take a version whose exact view has not
        # been ingested yet, or choose arbitrarily between nearby views.
        for a, b in ((entry, row), (row, entry)):
            if any(peer.get("average_limits") and peer["average_limits"] != b.get("average_limits")
                   and _same_series(a, peer) and _view_match(a, peer) >= score
                   for peer in by_count[b["average_count"]]):
                return 0
    return score


def _version(entry, src):
    version = dict(src=src, when=entry["exported_utc"], average_count=entry["average_count"],
                   export_id=entry["id"], source=entry["source"], dat_sha256=entry["dat_sha256"])
    if limits := entry.get("average_limits"):
        version["average_limits"] = limits
    return version


def _include(report, root, figures, entry, group, known, repeats, by_count):
    """Keep a stable card ID and the latest data pointer, even on a partial second PC."""
    key = entry["id"]
    if key in known:
        return
    matches = [(score, row) for row in group if _same_series(entry, row)
               and (score := _compatible_view(entry, row, by_count))]
    if matches:
        best = max(score for score, _ in matches)
        matches = [row for score, row in matches if score == best]
    same_base = [row for row in matches if entry["average_base"] == row["average_base"]]
    if same_base:
        matches = same_base
    elif matches:
        related = [r for r in repeats if _view_match(r, entry) >= best]
        largest = max(related, key=_rank, default=None)
        if largest and not all(_same_series(r, largest) for r in related):
            matches = []
    # Never guess which of two unrelated repeat sets owns an older single scan.
    old = matches[0] if len(matches) == 1 else None
    src = report.store((root / entry["png"]).read_bytes(), entry["png_sha256"])
    version = _version(entry, src)
    if old is None:
        current = dict(entry, average_id=key, versions=[version])
        figures[key] = current
        group.append(current)
        known.add(key)
        return

    versions = old["versions"]
    if _rank(entry) > _rank(old):
        versions.append(version)
        old.pop("average_limits", None)
        old.update(dict(entry, id=old["id"], average_id=key))
    else:
        # A late historical import must not displace an edited image or an
        # average of more scans. Keep edits next to their numerical parent.
        index = next((i for i, v in enumerate(versions) if v.get("export_id")
                      and (v["average_count"], v["when"], v["export_id"]) > _rank(entry)), 0)
        versions.insert(index, version)
    known.add(key)


def _refresh_limits(row, local):
    current = local.get(row.get("average_id", row["id"]))
    if (current and current.get("average_limits") and row["png_sha256"] == current["png_sha256"]
            and row["dat_sha256"] == current["dat_sha256"]):
        row["average_limits"] = current["average_limits"]
    for version in row["versions"]:
        entry = local.get(version.get("export_id"))
        if (entry and entry.get("average_limits") and version["src"] == f'images/{entry["png_sha256"]}.png'
                and version.get("dat_sha256") == entry["dat_sha256"]):
            version["average_limits"] = entry["average_limits"]


def merge_averages(report, root, figures, entries):
    """Return remaining entries and verified local bindings for the displayed averages."""
    batches = defaultdict(list)
    others = []
    local_exports = {}
    for row in entries:
        if row.get("average_key"):
            batches[row["average_key"]].append(row)
            local_exports[row["id"]] = row
        else:
            others.append(row)
    accepted = []
    saved = defaultdict(list)
    for row in figures.values():
        # Enrich pre-upgrade entries only when revalidated from a local export.
        if not row.get("average_key") and (source := local_exports.get(row["id"])):
            row.update({k: source[k] for k in ("average_key", "average_count", "average_members",
                                               "average_base", "exported_utc")})
        if row.get("average_key") in batches:
            saved[row["average_key"]].append(row)
    for key, batch in batches.items():
        local = {row["id"]: row for row in batch}
        group = saved[key]
        if not any(row["average_count"] > 1 for row in (*batch, *group)):
            # Single-scan re-exports (including detail views) remain distinct.
            others.extend(batch)
            continue
        for row in group:
            _refresh_limits(row, local)
            if not row.get("average_id"):
                row["average_id"] = row["id"]
                row["versions"][0].update(_version(row, row["versions"][0]["src"]))
        repeats = [r for r in (*batch, *group) if not r["average_base"]]
        by_count = defaultdict(list)
        # Snapshot the saved observations before an incoming export can promote
        # a card to a different count.
        for row in (*batch, *map(dict, group)):
            by_count[row["average_count"]].append(row)
        largest = max(repeats, key=_rank)
        unique = all(_same_series(r, largest) for r in repeats)
        # Early catalogs displayed each average as a separate card. Rebuild
        # plain revalidated cards in order, retaining any curated or edited ones.
        if unique and len(group) > 1:
            earlier = []
            for row in sorted(group, key=_rank):
                if (row["id"] in local and row["id"] == row["average_id"]
                        and len(row["versions"]) == 1 and row["id"] not in report.layout["figures"]
                        and row["id"] not in report.layout["order"]
                        and not row["versions"][0].get("full_src")
                        and row["png_sha256"] == local[row["id"]]["png_sha256"]
                        and sum(bool(_compatible_view(row, other, by_count)) for other in earlier) == 1):
                    group.remove(row)
                    del figures[row["id"]]
                else:
                    earlier.append(row)
        known = {row["id"] for row in group}
        known.update(v.get("export_id") for row in group for v in row["versions"])
        for source in sorted(batch, key=_rank):
            _include(report, root, figures, source, group, known, repeats, by_count)
        for row in group:
            current = local.get(row["average_id"])
            if current and current["png_sha256"] == row["png_sha256"]:
                if "view_group" in current:
                    row["view_group"] = current["view_group"]
                accepted.append(dict(current, id=row["id"]))
    return others, accepted
