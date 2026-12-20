"""Project public DPTK reports into the offline report interface."""

from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path, PureWindowsPath
import re

from .project import device_name


_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"{stem}{n}" for stem in ("COM", "LPT") for n in range(10)
}
_CSV = re.compile(r'[^/\\<>:"|?*\x00-\x1f]+\.csv', re.IGNORECASE)
_BASENAME = re.compile(r'[^/\\<>:"|?*\x00-\x1f]+')
_UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|\+00:00)")
_REPORT_STATUS = {"running", "finished"}
_FILE_EVENTS = {
    "file_started": "",
    "file_completed": "completed",
    "file_failed": "failed",
    "file_stopped": "cancelled",
}
_EVENT_STATUS = {
    "file_completed": {"completed"},
    "file_failed": {"failed"},
    "file_stopped": {"cancelled", "stopped"},
}
_LOCAL_FIGURE_FIELDS = ("date_source", "workflow", "gate")
_ACQUISITION_FIELDS = (
    "polarization_channel", "rot_in", "rot_out", "integration_seconds",
    "accumulations", "center_wavelength_nm",
)
_CHANNELS = {"KK", "KK′", "K′K", "K′K′"}
_LOG_SUFFIX = ".experiment.events.jsonl"
_MAX_LOG_BYTES = 64 << 20
_MAX_EVENT_BYTES = 1 << 20


def _text(value):
    if isinstance(value, str):
        return value
    return str(value) if _number(value) else ""


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _basename(value, pattern=_BASENAME):
    return (isinstance(value, str) and pattern.fullmatch(value) is not None
            and not value.endswith((".", " "))
            and value.partition(".")[0].rstrip(" ").upper() not in _RESERVED)


def _utc(value):
    if not isinstance(value, str) or not _UTC.fullmatch(value):
        raise ValueError("Acquisition times must be ISO UTC")
    return datetime.fromisoformat(value)


def _records(records):
    if records is None:
        return {}
    if not isinstance(records, dict):
        raise ValueError("Expected acquisitions keyed by CSV basename")
    for name, record in records.items():
        if (not _basename(name, _CSV) or not isinstance(record, dict)
                or not {"batch", "start", "status"} <= record.keys() <= {"batch", "start", "end", "status"}
                or not _basename(record["batch"]) or not record["batch"].strip()
                or record["status"] not in ("completed", "running", "failed", "cancelled")):
            raise ValueError("Invalid acquisition record")
        start = _utc(record["start"])
        if "end" in record and _utc(record["end"]) < start:
            raise ValueError("Acquisition ends before it starts")
    return records


def _single_source(figure, version):
    count = version.get("average_count", figure.get("average_count"))
    return not _number(count) or count <= 1


def _figure_sources(figure):
    """Bind historical versions to their own recorded names."""
    versions = figure["versions"]
    for index, version in enumerate(versions):
        source = version.get("source")
        if index == len(versions) - 1:
            source = source or figure.get("source")
        yield source if _basename(source) else ""


def _acquisition_fields(figure, version, current, source, latest_source):
    """Prefer version evidence and allow same-source figure defaults."""
    fields = {}
    defaults = figure if current or (source and source == latest_source) else {}
    for key in _ACQUISITION_FIELDS:
        value = version.get(key, defaults.get(key))
        if key == "polarization_channel":
            if isinstance(value, str):
                channel = value.strip().upper().replace("P", "′").replace("'", "′")
                if channel in _CHANNELS:
                    fields[key] = channel
        elif _number(value) and (
            key in ("rot_in", "rot_out") or value > 0
        ) and (key != "accumulations" or type(value) is int):
            fields[key] = value
    return fields


_IMAGE = re.compile(r"images/([0-9a-f]{64})\.png")
_GATE_SCAN = re.compile(r"(?:TG|BG|TG\s*\+\s*BG|BG\s*\+\s*TG)", re.IGNORECASE)


def _image_url(path):
    match = _IMAGE.fullmatch(path) if isinstance(path, str) else None
    if not match:
        raise ValueError("Invalid report image reference")
    return f"media/dptk-{match[1]}.png"


def _ordered_sections(report, fields):
    translations = report["zh"]

    def translate(value):
        text = _text(value)
        return translations.get(text, text)

    sections = []
    references = {}
    for raw in report["sections"]:
        chapter = {"title": raw} if isinstance(raw, str) else raw
        section = {"items": []}
        for key in ("title", "note", "caption", "details"):
            if key in chapter:
                section[key] = translate(chapter[key])
                section[key + "En"] = _text(chapter[key])
        if chapter.get("anchor"):
            section["anchor"] = chapter["anchor"]
        for key in ("title", "id", "anchor"):
            if chapter.get(key):
                references[chapter[key]] = section
        sections.append(section)

    other = dict(title="其他报告视图", titleEn="Other report views", items=[])
    history = dict(title="历史处理版本", titleEn="Earlier processing versions", extra=True, items=[])
    cards = {}
    for figure in report["figures"]:
        figure_id = figure["id"]
        card = figure.get("card")
        group = ("dptk-card-" + card) if card else ("dptk-single-" + figure_id)
        cards.setdefault(group, []).append(figure)

    generated = {}
    for group, figures in cards.items():
        section = next((references[f["section"]] for f in figures if f.get("section") in references), None)
        conditions = {tuple(_text(f.get(key)) for key in ("point", "position", "field")) for f in figures}
        if section is None and len(conditions) == 1 and all(
            not f.get("section") and _GATE_SCAN.fullmatch(_text(f.get("scan"))) for f in figures
        ):
            point, position, field = next(iter(conditions))
            if (point or position) and field:
                label = " · ".join(dict.fromkeys(filter(None, (point, position, field))))
                if label not in generated:
                    generated[label] = dict(title=f"{label} 栅压扫描", titleEn=f"{label} gate sweep", items=[])
                    sections.append(generated[label])
                section = generated[label]
        now, older = [], []
        for f in figures:
            kind = f["kind"]
            product = {"d²(DR/R)/dE²": "D2E", "DR/R": "DRR"}.get(kind, kind)
            width = f["width"]
            label = f'{("D2E" if product == "D2E" else kind)} · {width:g}×'
            rank = (width != 1, product != "D2E", width, f["priority"] if _number(f.get("priority")) else 0)
            for index, version in enumerate(f["versions"]):
                if not version.get("src"):
                    continue
                latest = index == len(f["versions"]) - 1
                prefix = "" if latest else f'版本 {index + 1} · {translate(version.get("when"))} · '
                images = [_image_url(version["src"])]
                labels = [prefix + label + " · 重点"]
                if version.get("full_src") and version["full_src"] != version["src"]:
                    images.append(_image_url(version["full_src"]))
                    labels.append(prefix + label + " · 完整 X")
                parts = [f.get(k) for k in ("position", "temperature", "field", "angle", "scan", "gate", "note")
                         if k not in ("scan", "gate") or not re.search("[TB]G", f["title"], re.IGNORECASE)]
                if not latest:
                    parts.extend((version.get("when"), version.get("source")))
                link = group if latest else "history-" + group
                item = dict(
                    title=translate(f["title"]), titleEn=f["title"], type=product, kind=kind,
                    note=" · ".join(filter(None, map(translate, parts))),
                    noteEn=" · ".join(filter(None, map(_text, parts))),
                    images=images, viewLabels=labels, linked=link, catalogLink=link, dptk=True,
                    figureId=f["id"], versionIndex=index, versionCount=len(f["versions"]),
                    width=width, data=[], match="none",
                )
                for key in ("point", "position", "field", "temperature", "angle", "scan",
                            "product", "card", "drr_background", "earlier_for", "date"):
                    if key in f:
                        item[key] = f[key]
                for key in ("source", "when", "average_count"):
                    value = version.get(key, f.get(key) if key == "average_count" else None)
                    if value is not None:
                        item[key] = value
                item.update(fields[(f["id"], index)])
                (now if latest else older).append(((0 if latest else -index, *rank), item))
        for target, rows in ((section or other, now), (history, older)):
            if rows:
                items = [item for _, item in sorted(rows, key=lambda row: row[0])]
                point = next((item["point"] for item in items if item.get("point")), "")
                clusters = target.setdefault("clusters", [])
                if not clusters or clusters[-1]["point"] != point:
                    clusters.append(dict(start=len(target["items"]), point=point,
                                         title=translate(point) or target["title"], note=target.get("note", "")))
                target["items"].extend(items)

    result = [section for section in [*sections, other, history] if section["items"]]
    for section in result:
        section["slots"] = len({item["linked"] for item in section["items"]})
    return result


def make_documents(report: dict, acquisitions=None) -> tuple[dict, dict]:
    """Build the local viewer input from a schema 1 report."""
    device = report.get("device")
    if (report.get("format") != "dptk-report" or type(report.get("schema")) is not int
            or report["schema"] != 1):
        raise ValueError("Expected a schema 1 DPTK public report")
    if not _basename(device) or device_name(device) != device:
        raise ValueError("Invalid device ID")
    records = _records(acquisitions)
    revision = report.get("revision", 0)
    date = _text(report.get("synced_utc"))
    public = dict(
        report, title=_text(report.get("title")), description=_text(report.get("description")),
        revision=revision, report_id=_text(report.get("report_id")), map=report.get("map") or "",
        sections=report.get("sections", []), zh=report.get("zh") or {},
        points=[
            dict(name=_text(p.get("name")), x=p["x"], y=p["y"], layers=list(p.get("layers", [])))
            for p in report.get("points", [])
            if all(_number(p.get(k)) and 0 <= p[k] <= 1 for k in ("x", "y"))
        ],
        figures=[],
    )
    if public.get("status") not in _REPORT_STATUS:
        public.pop("status", None)
    if not date:
        public.pop("synced_utc", None)

    local_fields = {}
    for figure in report.get("figures", []):
        versions = figure.get("versions") or []
        if not versions:
            continue
        sources = list(_figure_sources(figure))
        width = figure.get("width", 1)
        projected = dict(figure, title=_text(figure.get("title")),
                         kind=_text(figure.get("kind") or figure.get("product")),
                         width=width if _number(width) and 0 < width <= 100 else 1,
                         versions=[])
        # Use only validated version sources in the local viewer.
        projected.pop("source", None)
        public["figures"].append(projected)
        for index, (version, source) in enumerate(zip(versions, sources, strict=True)):
            v = dict(version)
            if "when" in v:
                v["when"] = _text(v["when"])
            v.pop("source", None)
            if source:
                v["source"] = source
            projected["versions"].append(v)
            fields = {k: figure[k] for k in _LOCAL_FIGURE_FIELDS if k in figure}
            fields.update(_acquisition_fields(figure, version, index == len(versions) - 1, source, sources[-1]))
            if _single_source(figure, version) and _basename(source, _CSV) and source in records:
                fields["acquisition"] = dict(records[source])
            local_fields[(figure.get("id"), index)] = fields

    entry = dict(id=device, aliases=[], structure="", namespace="DPTK", source="HTML",
                 data=0, pages=0, revision=revision)
    zh = public["zh"]
    intro = dict(title=zh.get(public["title"], public["title"]), titleEn=public["title"],
                 note=zh.get(public["description"], public["description"]), noteEn=public["description"],
                 points=[dict(p, name=zh.get(p["name"], p["name"])) for p in public["points"]],
                 map=_image_url(public["map"]) if public["map"] else "",
                 revision=revision, report_id=public["report_id"])
    intro.update({key: public[key] for key in ("status", "synced_utc") if key in public})
    sections = _ordered_sections(public, local_fields)
    for section in sections:
        if (re.fullmatch(r"gate-sweep-[0-9a-f]{16}", section.get("anchor", ""))
                and section["titleEn"].endswith("栅压扫描")):
            section["titleEn"] = section["titleEn"].removesuffix("栅压扫描") + "gate sweep"
    entry["figures"] = sum(len(item["images"]) for section in sections for item in section["items"])
    doc = dict(entry, files=[], sections=sections, viewer=False, intro=intro,
               groups=len(sections), primary=sum(not s.get("extra") for s in sections))
    return dict(devices=[entry], date=date, review=[]), doc


def _unique_json(raw):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate event field")
        return obj

    return json.loads(raw, object_pairs_hook=unique)


def _local_logs(root):
    """Inspect only the experiment root and its conventional metadata directory."""
    logs = []
    initial = root / "Initial Data"
    for parent in (root, initial, initial / "REF", initial / "PL"):
        if not parent.is_dir() or parent.resolve() != parent:
            continue
        for i, path in enumerate(parent.iterdir()):
            if i >= 100_000 or len(logs) >= 1024:
                raise ValueError("Experiment directory exceeds preview search limit")
            if (path.name.endswith(_LOG_SUFFIX) and not path.is_symlink()
                    and not path.is_junction() and path.is_file()):
                logs.append(path)
    return logs


def _signature(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _log_metadata(log, device):
    sidecar = log.with_name(log.name.removesuffix(_LOG_SUFFIX) + ".experiment.metadata.json")
    if sidecar.is_symlink() or sidecar.is_junction() or not sidecar.is_file():
        return None
    signature = _signature(sidecar)
    if signature[2] > _MAX_EVENT_BYTES:
        raise ValueError("Acquisition metadata exceeds preview size limit")
    with sidecar.open("rb") as stream:
        metadata = _unique_json(stream.read(_MAX_EVENT_BYTES + 1))
    if not isinstance(metadata, dict) or not isinstance(device, str):
        return None
    nested = metadata.get("device")
    ids = {value.casefold() for value in (
        metadata.get("device_id"), nested.get("device_id") if isinstance(nested, dict) else None,
    ) if isinstance(value, str) and value}
    if ids != {device.casefold()}:
        return None
    if any(not isinstance(metadata.get(k), str) or not metadata[k].strip()
           for k in ("experiment_id", "run_id")):
        return None
    return sidecar, signature, metadata


def _target(raw, root, parent, wanted):
    if not isinstance(raw, str) or "\0" in raw:
        return None
    win = PureWindowsPath(raw)
    name = win.name
    if not _basename(name, _CSV) or wanted.get(name.casefold()) != name:
        return None
    path = Path(raw.replace("\\", "/"))
    if ".." in path.parts:
        return None
    if not path.is_absolute():
        if win.drive or win.root:
            return None
        path = parent / path
    if not path.is_relative_to(root) or not all(
        _basename(part) for part in path.relative_to(root).parts
    ):
        return None
    # Track qualified identities separately. No event-supplied path is opened.
    return name, path.relative_to(root).as_posix().casefold()


def _event_evidence(log, root, device, wanted, evidence, remaining, batch_starts):
    bundle = _log_metadata(log, device)
    if bundle is None:
        return 0
    metadata_path, metadata_signature, metadata = bundle
    log_signature = _signature(log)
    if log_signature[2] > min(remaining, _MAX_LOG_BYTES):
        raise ValueError("Acquisition events exceed preview size limit")
    experiment, run = metadata["experiment_id"], metadata["run_id"]
    batch = sha256(json.dumps([experiment, run]).encode("utf-8")).hexdigest()
    if batch_starts is not None and metadata.get("started_utc"):
        try:
            batch_starts[batch].add(_utc(metadata["started_utc"]))
        except ValueError:
            batch_starts[batch].add(None)
    result = metadata.get("result") or {}
    active = (metadata.get("status") == "running" and not metadata.get("completed_utc")
              and isinstance(result, dict) and result.get("status", "running") == "running")
    current, interrupted = {}, set()
    read = 0
    with log.open("rb") as stream:
        while raw := stream.readline(_MAX_EVENT_BYTES + 1):
            read += len(raw)
            if len(raw) > _MAX_EVENT_BYTES or read > remaining:
                raise ValueError("Acquisition event exceeds preview size limit")
            if not raw.strip():
                continue
            event = _unique_json(raw)
            if not isinstance(event, dict):
                raise ValueError("Invalid acquisition event")
            kind, output = event.get("event"), event.get("output")
            same_run = event.get("experiment_id") == experiment and event.get("run_id") == run
            if kind == "run_interrupted" and same_run:
                interrupted.update(
                    item["file_id"] for item in event.get("active_files", ())
                    if isinstance(item, dict) and isinstance(item.get("file_id"), str)
                )
                continue
            if kind not in _FILE_EVENTS or not isinstance(output, dict):
                continue
            target = _target(output.get("file"), root, log.parent, wanted)
            if target is None:
                continue
            name, identity = target
            if not same_run:
                evidence[name].add(None)
                continue
            file_id = event.get("file_id")
            if not isinstance(file_id, str) or not file_id.strip():
                evidence[name].add(None)
                continue
            started = event.get("started_utc")
            if kind == "file_started":
                started = started or event.get("utc")
                status, ended = "", None
            else:
                status = _FILE_EVENTS[kind]
                ended = event.get("finished_utc", event.get("utc"))
                if ("status" in event and event["status"] not in _EVENT_STATUS[kind]
                        or kind == "file_completed" and event.get("csv_closed") is not True):
                    evidence[name].add(None)
                    continue
            current.setdefault((name, identity, file_id), set()).add((started, ended, status))
    if _signature(log) != log_signature or _signature(metadata_path) != metadata_signature:
        raise OSError("Acquisition metadata or events changed during preview")
    for (name, identity, file_id), events in current.items():
        starts, terminal = set(), set()
        try:
            for started, ended, status in events:
                start = _utc(started) if started is not None else None
                if status:
                    terminal.add((status, start, _utc(ended) if ended is not None else None))
                elif start is not None:
                    starts.add(start)
        except (ValueError, TypeError):
            evidence[name].add(None)
            continue
        if len(terminal) > 1 or not (terminal or active and file_id not in interrupted):
            evidence[name].add(None)
            continue
        status, start, end = next(iter(terminal)) if terminal else ("running", None, None)
        if start is None:
            if len(starts) != 1:
                evidence[name].add(None)
                continue
            start = next(iter(starts))
        if end is not None and end < start:
            evidence[name].add(None)
            continue
        evidence[name].add((batch, identity, file_id, start, end, status))
    return log_signature[2]


def read_acquisitions(root, report: dict, *, extra_sources=(), batch_starts=None) -> dict:
    """Read explicit file acquisition records beneath the local experiment root."""
    if root is None:
        return {}
    wanted = {}
    collisions = set()
    for name in extra_sources:
        key = name.casefold()
        if wanted.setdefault(key, name) != name:
            collisions.add(key)
    for figure in report.get("figures", []):
        versions = figure.get("versions") or []
        if not versions:
            continue
        for version, source in zip(versions, _figure_sources(figure), strict=True):
            if _single_source(figure, version) and _basename(source, _CSV):
                key = source.casefold()
                if key in wanted and wanted[key] != source:
                    collisions.add(key)
                wanted[key] = source
    for key in collisions:
        wanted.pop(key)
    if not wanted:
        return {}
    try:
        root = Path(root).resolve(strict=True)
        if not root.is_dir():
            return {}
        evidence = defaultdict(set)
        remaining = _MAX_LOG_BYTES
        for log in _local_logs(root):
            remaining -= _event_evidence(log, root, report.get("device"), wanted, evidence, remaining, batch_starts)
    except (OSError, ValueError, TypeError, RuntimeError):
        return {}

    records = {}
    for name, rows in evidence.items():
        if len(rows) != 1 or None in rows:
            continue
        batch, _, _, start, end, status = next(iter(rows))
        record = dict(batch=batch, start=start.isoformat(), status=status)
        if end is not None:
            record["end"] = end.isoformat()
        records[name] = record
    return records


def _average_sources(root, row):
    """Verify the complete current average against the exporter's immutable member list."""
    from .average_key import _digest, _relative
    from .catalog import _inside

    members = row.get("average_members")
    count = row.get("average_count", 0)
    if not isinstance(members, list) or type(count) is not int or not 1 < count == len(members):
        return ()
    path = PureWindowsPath(row.get("metadata") or "")
    if (path.drive or path.root or ".." in path.parts or not path.name.endswith(".metadata.json")
            or not all(_basename(part) for part in path.parts)):
        return ()
    sidecar = root.joinpath(*path.parts)
    if not _inside(sidecar, root / "Processed Data"):
        return ()
    signature = _signature(sidecar)
    if signature[2] > _MAX_EVENT_BYTES:
        return ()
    with sidecar.open("rb") as stream:
        data = _unique_json(stream.read(_MAX_EVENT_BYTES + 1))
    if signature != _signature(sidecar) or not isinstance(data, dict):
        return ()
    evidence = {}
    for source in data.get("sources", ()):
        if not isinstance(source, dict) or source.get("role") != "measurement":
            continue
        name = _relative(root, source)
        if not name or not _basename(name.name, _CSV):
            return ()
        revision = source.get("sha256") or source.get("modified_utc")
        if not revision:
            return ()
        evidence[_digest((name.as_posix(), revision))] = name.name
    names = set(evidence.values())
    if sorted(evidence) == sorted(members) and len(names) == count and row.get("source") in names:
        return tuple(sorted(names))
    return ()


def local_documents(public, root, catalog):
    """Supply verified run times to the shared viewer, retaining the actual file clock."""
    if root is None:
        return make_documents(public)
    averages = {}
    starts = defaultdict(set)
    try:
        root = Path(root).resolve(strict=True)
        for row in catalog:
            try:
                if names := _average_sources(root, row):
                    averages[row["id"]] = names
            except (OSError, ValueError, RuntimeError, TypeError):
                continue
        records = read_acquisitions(root, public, batch_starts=starts,
                                    extra_sources=(n for names in averages.values() for n in names))
    except (OSError, ValueError, RuntimeError, TypeError):
        return make_documents(public)
    index, device = make_documents(public, records)
    for section in device["sections"]:
        for item in section["items"]:
            current = item["versionIndex"] == item["versionCount"] - 1
            names = averages.get(item["figureId"]) if current else None
            if names and item.get("source") in names and item.get("average_count") == len(names):
                entries = [records.get(name) for name in names]
                if (not all(r and r["status"] == "completed" for r in entries)
                        or len({r["batch"] for r in entries}) != 1):
                    continue
                record = dict(batch=entries[0]["batch"], status="completed",
                              start=min(entries, key=lambda r: _utc(r["start"]))["start"])
                if all("end" in r for r in entries):
                    record["end"] = max(entries, key=lambda r: _utc(r["end"]))["end"]
                item["acquisition"] = record
            if record := item.get("acquisition"):
                # The v12 batch switch reads acquisition.start. Never substitute
                # a file time for the run start when the event log records both.
                candidates = starts.get(record["batch"], set())
                batch_start = next(iter(candidates)) if len(candidates) == 1 else None
                if batch_start and batch_start <= _utc(record["start"]):
                    item["measurementStartUtc"] = record["start"]
                    record["start"] = batch_start.isoformat()
    return index, device
