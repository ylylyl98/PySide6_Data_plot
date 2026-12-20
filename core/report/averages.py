"""Merge growing sets of repeated scans without merging different acquisitions."""
from __future__ import annotations

from collections import defaultdict


def _rank(entry):
    return entry["average_count"], entry["exported_utc"], entry.get("average_id", entry["id"])


def _same_series(a, b):
    if max(a["average_count"], b["average_count"]) <= 1 and a["workflow"] == "DRR":
        # No growing average yet. Only style variants of the very same DAT
        # belong together, even for two identically named single acquisitions.
        return bool(a.get("drr_view_key") and a["drr_view_key"] == b.get("drr_view_key"))
    if a["average_base"] != b["average_base"]:
        # A single acquisition is a baseline, not a ninth member of rep01..rep08.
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


def _display_match(older, newer):
    """Looser than a history merge. Each export still has its own card and DAT."""
    if newer["average_count"] <= older["average_count"] or not _same_series(older, newer):
        return 0
    left, right = older.get("average_limits"), newer.get("average_limits")
    if not left or not right or not all(left) or not all(right) or left[1] != right[1]:
        return 0
    x, y = left[0], right[0]
    if x == y:
        return 2
    if (x[1] > x[0]) != (y[1] > y[0]):
        return 0
    # Allow a small energy shift without hiding a deliberate narrow detail view.
    span = min(abs(x[1] - x[0]), abs(y[1] - y[0]))
    return int(max(abs(i - j) for i, j in zip(x, y)) <= min(.010, .10 * span) + 1e-12)


def mark_earlier_results(rows, layout):
    """Fold only complete DRR cards with one unambiguous higher-count counterpart."""
    series, cards = defaultdict(list), defaultdict(list)
    labels = ("average_key", "drr_background", "section", "point", "position", "angle", "scan",
              "temperature", "field", "product")
    for row in rows:
        if row.get("workflow") == "DRR":
            cards[row.get("card") or row["id"]].append(row)
            if row.get("average_key") and row.get("average_count") and row.get("drr_background"):
                series[tuple(row.get(k) for k in labels)].append(row)
    targets = {}
    for peers in series.values():
        for row in peers:
            if _curated(row, layout):
                continue
            matches = [(other["average_count"], score, other.get("card") or other["id"])
                       for other in peers if (score := _display_match(row, other))]
            if matches:
                best = max(v[:2] for v in matches)
                winners = {v[2] for v in matches if v[:2] == best}
                if len(winners) == 1:
                    targets[row["id"]] = winners.pop()
    for members in cards.values():
        # A single missing derivative or width keeps the whole card visible.
        destination = {targets.get(row["id"]) for row in members}
        if len(destination) == 1 and None not in destination:
            key = destination.pop()
            if not any(row["id"] in targets for row in cards[key]):
                for row in members:
                    row["earlier_for"] = key


def _competing_single(single, repeated, by_count):
    # A numbered single is a fallback. Prefer the original unsuffixed
    # acquisition, and never pick arbitrarily among several numbered runs.
    score = _view_match(single, repeated)
    return single.get("average_run") and any(
        peer["average_base"] and peer["average_members"] != single["average_members"]
        and _view_match(repeated, peer) >= score for peer in by_count[1])


def _compatible_view(entry, row, by_count):
    score = _view_match(entry, row)
    if not score:
        return 0
    if entry.get("average_limits") and any(
            v.get("export_id") and not _view_match(entry, v) for v in row["versions"]):
        return 0
    if entry["average_base"] != row["average_base"]:
        single, repeated = (entry, row) if entry["average_base"] else (row, entry)
        if _competing_single(single, repeated, by_count):
            return 0
        if single is entry and any(
                v.get("average_base") and v.get("drr_view_key") != single.get("drr_view_key")
                for v in row["versions"]):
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
    if entry["average_base"] and entry.get("drr_view_key"):
        version.update(average_base=True, drr_view_key=entry["drr_view_key"])
    return version


def _match(entry, group, repeats, by_count):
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
    return matches[0] if len(matches) == 1 else None


def _attach(old, entry, version):
    """Keep the original ID and all previews, promoting only the highest-ranked export."""
    versions = old["versions"]
    if _rank(entry) > _rank(old):
        versions.append(version)
        for key in ("average_limits", "average_run", "drr_view_key"):
            old.pop(key, None)
        old.update(dict(entry, id=old["id"], average_id=entry["id"]))
    else:
        # A late historical import must not displace an edited image or an
        # average of more scans. Keep edits next to their numerical parent.
        index = next((i for i, v in enumerate(versions) if v.get("export_id")
                      and (v["average_count"], v["when"], v["export_id"]) > _rank(entry)), 0)
        versions.insert(index, version)


def _include(report, root, figures, entry, group, known, repeats, by_count):
    key = entry["id"]
    if key in known:
        return
    old = _match(entry, group, repeats, by_count)
    src = report.store((root / entry["png"]).read_bytes(), entry["png_sha256"])
    version = _version(entry, src)
    if old is None:
        current = dict(entry, average_id=key, versions=[version])
        figures[key] = current
        group.append(current)
    else:
        _attach(old, entry, version)
    known.add(key)


def _verified_version(version, entry):
    return (entry and version["src"] == f'images/{entry["png_sha256"]}.png'
            and version.get("dat_sha256") == entry["dat_sha256"])


def _refresh_versions(row, local):
    for version in row["versions"]:
        entry = local.get(version.get("export_id"))
        if _verified_version(version, entry):
            if entry.get("average_limits"):
                version["average_limits"] = entry["average_limits"]
            if entry["average_base"] and entry.get("drr_view_key"):
                version.update(average_base=True, drr_view_key=entry["drr_view_key"])


def _curated(row, layout):
    return row.get("exports") or row["id"] in layout["figures"] or row["id"] in layout["order"]


def _recheck_numbered(group, local, figures, layout, by_count):
    """An earlier partial import may have seen only one possible numbered baseline.

    Reconsider that fallback only with all its exports verified. Never split
    edited histories, user arrangements or a partial copy on a second PC.
    """
    for row in list(group):
        versions = row["versions"]
        if row["average_count"] <= 1 or len(versions) < 2 or _curated(row, layout):
            continue
        single = local.get(versions[0].get("export_id"))
        if not single or not _competing_single(single, row, by_count):
            continue
        ids = [v.get("export_id") for v in versions]
        if (row["id"] not in ids or len(set(ids)) != len(ids)
                or any(key != row["id"] and key in figures for key in ids)
                or not all(_verified_version(v, local.get(key)) for key, v in zip(ids, versions))):
            continue
        group.remove(row)
        for key, version in zip(ids, versions):
            restored = dict(local[key], average_id=key, versions=[version])
            figures[key] = restored
            group.append(restored)


def _batch_key(row):
    if row.get("average_key"):
        return ("average", row["average_key"])
    if row.get("drr_view_key"):
        return ("view", row["drr_view_key"])


def _needs_history(batch, group):
    views = {}
    for row in (*batch, *group):
        if row["average_count"] > 1 or row.get("average_id"):
            return True
        key = row.get("drr_view_key")
        if key and views.setdefault(key, row["id"]) != row["id"]:
            return True
    return False


def merge_averages(report, root, figures, entries):
    """Return remaining entries and verified local bindings for the displayed averages."""
    batches = defaultdict(list)
    others = []
    local_exports = {}
    for row in entries:
        if key := _batch_key(row):
            batches[key].append(row)
            local_exports[row["id"]] = row
        else:
            others.append(row)
    accepted = []
    saved = defaultdict(list)
    for row in figures.values():
        # Enrich pre-upgrade entries only when revalidated from a local export.
        source = local_exports.get(row.get("average_id", row["id"]))
        if (source and row["png_sha256"] == source["png_sha256"]
                and row["dat_sha256"] == source["dat_sha256"]):
            if not row.get("average_key"):
                row.update({k: source[k] for k in ("average_key", "average_count", "average_members",
                                                   "average_base", "exported_utc", "average_run") if k in source})
            for field in ("drr_view_key", "average_limits"):
                if source.get(field):
                    row[field] = source[field]
        if (key := _batch_key(row)) in batches:
            saved[key].append(row)
    for key, batch in batches.items():
        local = {row["id"]: row for row in batch}
        group = saved[key]
        if not _needs_history(batch, group):
            others.extend(batch)
            continue
        for row in group:
            _refresh_versions(row, local)
            if not row.get("average_id"):
                row["average_id"] = row["id"]
                row["versions"][0].update(_version(row, row["versions"][0]["src"]))
        by_count = defaultdict(list)
        # Snapshot the saved observations before an incoming export can promote
        # a card to a different count.
        observations = (*batch, *map(dict, group))
        repeats = [r for r in observations if not r["average_base"]]
        for row in observations:
            by_count[row["average_count"]].append(row)
        _recheck_numbered(group, local, figures, report.layout, by_count)
        # Migrate plain local cards in place. A preview belongs to its version,
        # so carry it across intact instead of discarding and rendering it again.
        if len(group) > 1:
            earlier = []
            for row in sorted(group, key=_rank):
                source = local.get(row["id"])
                if (source and row["id"] == row["average_id"] and not _curated(row, report.layout)
                        and len(row["versions"]) == 1
                        and row["png_sha256"] == source["png_sha256"]
                        and row["dat_sha256"] == source["dat_sha256"]
                        and _verified_version(row["versions"][0], source)
                        and (old := _match(source, earlier, repeats, by_count)) is not None):
                    _attach(old, source, row["versions"][0])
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
            if (current and current["png_sha256"] == row["png_sha256"]
                    and current["dat_sha256"] == row["dat_sha256"]):
                if "view_group" in current:
                    row["view_group"] = current["view_group"]
                accepted.append(dict(current, id=row["id"]))
    return others, accepted
