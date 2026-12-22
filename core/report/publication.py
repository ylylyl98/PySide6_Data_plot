"""What this PC knows about figures the website may already have.

A figure missing from the current index may have been published before. The
ledger keeps two kinds of evidence for good, one file per report, and never guesses:

* ``figures``: versions seen in a report.json on the NAS. This PC can check that itself.
* ``registered``: versions the website accepted, from evidence its server exported.

It only supports checks. It is never a source for restoring or replacing a figure.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
import re

from .project import encode, read_json, write

PUBLISHED, UNPUBLISHED, UNKNOWN = "published", "unpublished", "unknown"


def ledger_path(config_path, rid):
    return config_path.with_name(f"nas-published-{rid}.json")


def _new(rid):
    return dict(report_id=rid, revision=None, figures={}, unknown=[], conflicts=[], review={},
                registered={}, registered_revision=None, moved=[], evidence=[])


def load(path, rid):
    """Return the ledger, or None before the first check. A damaged one is set aside."""
    try:
        value = read_json(path)
        if (value["report_id"] == rid and isinstance(value["figures"], dict) and isinstance(value["unknown"], list)
                and value.keys() == _new(rid).keys() and isinstance(value["registered"], dict)
                and all(isinstance(v, list) for v in value["figures"].values())):
            return value
    except FileNotFoundError:
        return None
    except (ValueError, KeyError):
        pass
    os.replace(path, path.with_suffix(".damaged"))
    return None


def _identity(version):
    return {k: version[k] for k in ("src", "when", "dat_sha256") if k in version}


def _extends(short, long):
    return len(long) >= len(short) and all(
        old.get(k) == new.get(k) for old, new in zip(short, long) for k in old)


def record(ledger, index):
    """Add the figures of one published index. Nothing is removed or shortened."""
    for figure in index["figures"]:
        seen = [_identity(v) for v in figure["versions"]]
        saved = ledger["figures"].get(figure["id"])
        if saved is None or _extends(saved, seen):
            ledger["figures"][figure["id"]] = seen
        elif not _extends(seen, saved) and figure["id"] not in ledger["conflicts"]:
            ledger["conflicts"].append(figure["id"])
    _settle(ledger)


def _settle(ledger):
    ledger["unknown"] = [key for key in ledger["unknown"] if status(ledger, key) == UNKNOWN]


def observe(ledger, rid, index, local, *, untouched):
    """Update the ledger from the index on the NAS, before publishing.

    ``untouched`` means the destination never held a report. Otherwise a figure that
    already exists here and is not in the index stays unknown: it may have been removed.
    The same applies when another PC published in between.
    """
    if ledger is None:
        ledger = _new(rid)
    # Nothing seen by this PC yet. Registrations prove that there was a history.
    gap = ledger["revision"] is None and (not untouched or bool(ledger["registered"]))
    if index is not None:
        gap = gap or ledger["revision"] != index["revision"]
        record(ledger, index)
        ledger["revision"] = index["revision"]
    if gap:
        ledger["unknown"] += [key for key in local if status(ledger, key) == UNPUBLISHED]
    return ledger


def status(ledger, key):
    if key in ledger["figures"] or key in ledger["registered"]:
        return PUBLISHED
    return UNKNOWN if key in ledger["unknown"] else UNPUBLISHED


def missing(ledger, index):
    """Published figures the current index lost. They wait for a check against the original."""
    if index is None:
        return set()
    return (ledger["figures"].keys() | ledger["registered"].keys()) - {figure["id"] for figure in index["figures"]}


def awaiting_registration(ledger, index):
    """Versions on the NAS without registration evidence. That is for the server to index."""
    return [(figure["id"], i) for figure in index["figures"] for i in range(len(figure["versions"]))
            if str(i) not in ledger["registered"].get(figure["id"], {})]


def counterparts(ledger, figure, index):
    """Keys that carry the same data and pictures as this one, in either direction."""
    key, found = [figure, index], []
    for item in ledger["moved"]:
        if item["previous"] == key:
            found += item["same_content"]
        elif key in item["same_content"]:
            found.append(item["previous"])
    return found


def _content(version):
    return version.get("src"), version.get("dat_sha256")


def _known_versions(ledger, key):
    saved = ledger["registered"].get(key, {})
    return [*ledger["figures"].get(key, ()), *(saved[i] for i in sorted(saved, key=int))]


def review(ledger, report, model):
    """Figures to check by hand. They never hold up the others."""
    present = {figure["id"] for figure in model["figures"]}
    online = {}
    for figure in model["figures"]:
        for version in figure["versions"]:
            online.setdefault(_content(version), figure["id"])
    found = {}
    for figure in model["figures"]:
        saved = ledger["registered"].get(figure["id"], {})
        if any(str(i) in saved and _content(saved[str(i)]) != _content(v) for i, v in enumerate(figure["versions"])):
            found[figure["id"]] = "A version position the website registered before now holds another result."
    # Include figures that this PC no longer has.
    for key in sorted(missing(ledger, model)):
        places = {online.get(_content(version)) for version in _known_versions(ledger, key)}
        if None not in places:
            found[key] = f"Its results are online under another ID ({', '.join(sorted(places))}). Do not restore it."
        else:
            found[key] = ("Published before and now missing from the website. Restoring it needs the complete "
                          "original record. This ledger is not enough.")
    for row in report.data["figures"]:
        key = row["id"]
        state = status(ledger, key)
        if key in ledger["conflicts"]:
            found[key] = "Two published histories of this figure differ."
        elif key not in present and state == PUBLISHED:
            local = {(v["src"], v.get("dat_sha256", row.get("dat_sha256"))) for v in row["versions"]}
            same = {_content(v) for v in _known_versions(ledger, key)} <= local
            found[key] += f" The local versions {'match' if same else 'do not match'} the record."
        elif key not in present and state == UNKNOWN:
            found[key] = "It is not known whether this figure was published before."
        before = row.get("continues")
        if key in present and before and before not in present and status(ledger, before) != UNPUBLISHED:
            found.setdefault(key, f"The figure it continues ({before}) is not in the report.")
    return found


def add_history(config_path, rid, device, snapshots):
    """Record earlier report.json files from the NAS, for example from its backups."""
    from .library import locked
    path = ledger_path(config_path, rid)
    with locked(path):
        ledger = load(path, rid)
        if ledger is None:
            raise ValueError("Publish this report once before adding its history.")
        for index in snapshots:
            if (index.get("format"), index.get("schema"), index.get("report_id"), index.get("device")) != (
                    "dptk-report", 1, rid, device):
                raise ValueError("The snapshot belongs to another report.")
        # Oldest first, so later versions extend the earlier ones.
        for index in sorted(snapshots, key=lambda x: x["revision"]):
            record(ledger, index)
        write(path, encode(ledger))
    return len(ledger["figures"])


_ID, _HEX, _PNG = (re.compile(x) for x in (r"[A-Za-z0-9_-]{1,128}", r"[0-9a-f]{64}", r"images/[0-9a-f]{64}\.png"))


def _check_evidence(data, rid, device):
    """Return the registered versions as {key: (version, first revision, last revision)}."""
    def need(ok):
        if not ok:
            raise ValueError("The registration evidence is incomplete or inconsistent.")

    if (data.get("schema"), data.get("report_id"), data.get("device")) != (1, rid, device):
        raise ValueError("The registration evidence belongs to another report.")
    versions, found = data["versions"], {}
    keys = [(v["figureId"], v["versionIndex"]) for v in versions]
    need(len(set(keys)) == len(keys))
    for v in versions:
        need(_ID.fullmatch(v["figureId"]) and type(v["versionIndex"]) is int and 0 <= v["versionIndex"] < 256
             and _PNG.fullmatch(v["src"]) and (v.get("full_src") is None or _PNG.fullmatch(v["full_src"]))
             and (v.get("dat_sha256") is None or _HEX.fullmatch(v["dat_sha256"])))
    for snapshot in data["snapshots"]:
        revision, listed = snapshot["revision"], []
        need(type(revision) is int)
        for start, end in snapshot["members"]:
            need(type(start) is int and type(end) is int and 0 <= start < end <= len(versions))
            listed += range(start, end)
        figures = {}
        for i in listed:
            figures.setdefault(keys[i][0], set()).add(keys[i][1])
            version, first, last = found.get(keys[i], (versions[i], revision, revision))
            found[keys[i]] = version, min(first, revision), max(last, revision)
        need(len(set(listed)) == len(listed) == snapshot["version_count"] and len(figures) == snapshot["figure_count"]
             and all(positions == set(range(len(positions))) for positions in figures.values()))
    need(found)
    return found


def add_registrations(config_path, rid, device, path, digest):
    """Record which versions the website registered. ``digest`` comes with the file.

    ``not_unique_in_manifest`` is about finding a DAT file. It says nothing against a registration.
    """
    from .library import locked
    content = path.read_bytes()
    if sha256(content).hexdigest() != digest.lower():
        raise ValueError("The file does not match the given SHA-256.")
    data = json.loads(content)
    found = _check_evidence(data, rid, device)
    ledger_file = ledger_path(config_path, rid)
    with locked(ledger_file):
        ledger = load(ledger_file, rid) or _new(rid)
        if digest.lower() in ledger["evidence"]:
            return ledger
        for (figure, index), (version, first, last) in found.items():
            entry = {k: version[k] for k in ("src", "full_src", "dat_sha256") if version.get(k)}
            saved = ledger["registered"].setdefault(figure, {}).setdefault(
                str(index), dict(entry, first_revision=first, last_revision=last))
            if _content(saved) != _content(entry):
                if figure not in ledger["conflicts"]:
                    ledger["conflicts"].append(figure)
                continue
            saved.update(first_revision=min(first, saved["first_revision"]), last_revision=max(last, saved["last_revision"]))
        for item in data.get("comparison", {}).get("committed_history", {}).get(
                "removed_keys_with_matching_dat_and_both_pngs", ()):
            link = dict(previous=list(item["previous_key"]), same_content=[list(k) for k in item["same_content_keys"]],
                        last_seen_revision=item["last_seen_revision"], next_observed_revision=item["next_observed_revision"])
            # Believe a link only if the registered contents agree.
            contents = {tuple(found[tuple(key)][0].get(k) for k in ("src", "full_src", "dat_sha256"))
                        for key in (link["previous"], *link["same_content"])}
            if len(contents) != 1:
                raise ValueError("A moved version does not match its counterpart.")
            if link not in ledger["moved"]:
                ledger["moved"].append(link)
        ledger["registered_revision"] = max(ledger["registered_revision"] or 0,
                                            *(s["revision"] for s in data["snapshots"]))
        ledger["evidence"].append(digest.lower())
        _settle(ledger)
        write(ledger_file, encode(ledger))
    return ledger
