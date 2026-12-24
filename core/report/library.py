"""Local enrollment and serialized publishing of portable report folders."""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import time

from core.report.measurement import measurement_status
from core.report.project import JOURNAL_NAME, Report, device_name, encode, write


def configuration_path():
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DPTK" / "report-links.json"


def journal_path(config_path):
    """Notes on unfinished publishing stay beside the local links, outside any synced folder."""
    return Path(config_path).with_name(JOURNAL_NAME)


def read_configuration(path):
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(config, dict) or not isinstance(config.get("port"), int)
            or not 1024 <= config["port"] <= 65535 or not isinstance(config.get("figures"), dict)
            or not isinstance(config.get("reports", {}), dict)):
        raise ValueError("Invalid local report configuration.")
    for report in config.get("reports", {}).values():
        if (not isinstance(report, dict) or not isinstance(report.get("auto"), bool)
                or not all(isinstance(report.get(field), str) and report[field]
                           for field in ("root", "output", "device", "title"))):
            raise ValueError("Invalid local report folder mapping.")
    return config


def infer_device(root, output, entries):
    """A synced report is authoritative. Never guess between multiple samples."""
    existing = [device_name(json.loads(p.read_bytes())["device"])
                for p in output.glob("* Report.assets/catalog.json") if p.resolve() == p]
    known = {f["device"] for f in entries if f.get("device")}
    match = re.search(r"(?i)(?<![a-z0-9])YZD?\d+(?![a-z0-9])", root.name)
    if len(existing) == 1:
        previous = Report(output, existing[0])
        expected = previous.data.get("sample_id", existing[0])
        if match and not known:
            known.add(match.group())
        if expected and known and expected.casefold() not in {d.casefold() for d in known}:
            raise ValueError("The selected folder contains a different sample's report.")
        return existing[0]
    if len(known) == 1:
        return next(iter(known))
    if len(known) > 1 or len(existing) > 1:
        raise ValueError("Multiple samples detected. Specify the device ID in Report.")
    if match:
        return match.group().upper()
    return re.sub(r"[^\w .()+-]", "_", root.name).strip(" .-+")[:80].rstrip(" .") or "Experiment"


@contextmanager
def locked(path):
    """OS releases the writer lock on exit, including abnormal termination."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".writer.lock").open("a+b") as stream:
        deadline = time.monotonic() + 15
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise ValueError("Another process is updating reports. Try again.") from error
                time.sleep(.1)
        yield


def binding_report(item):
    report = Report(item["output"], item["device"])
    if report.id != item["report_id"]:
        raise ValueError("This report has moved or changed. Reconnect it from Report.")
    row = report.figure(item["figure_id"])
    if row["dat_sha256"] != item["dat_sha256"] or row["png_sha256"] != item["png_sha256"]:
        raise ValueError("The report now uses a different export. Sync the source data before editing.")
    return report, report.image(row["versions"][-1]["src"])


def publish_edit(path, item, view, staged, validate, *, drr=None):
    with locked(path):
        validate()
        report, current = binding_report(item)
        if current != view.preview:
            raise ValueError("The report has changed. Reopen it before saving.")
        preview = report.append(item["figure_id"], current, staged.read_bytes())
        if drr is not None and preview != current:
            from .full_range import attach_edit
            attach_edit(report, report.current(item["figure_id"]), *drr)
            validate()
        report.journal = journal_path(path)
        report.experiment_root = _registered_root(path, report)
        report.publish()
    return preview


def _registered_root(path, report):
    if path.is_file():
        info = read_configuration(path).get("reports", {}).get(report.id)
        if info and info["device"] == report.device and Path(info["output"]) == report.folder:
            return Path(info["root"])
    return None


def _update_public_fields(report, root, info):
    """Keep acquisition state and any public text migration in one local revision."""
    migrate = False
    if info.get("nas") and "public_text_version" not in report.data:
        from .public import needs_text_migration
        migrate = needs_text_migration(report)
        if migrate:
            report.data["public_text_version"] = 1
    status = measurement_status(root, report.data.get("sample_id", report.device))
    previous = report.data.get("status")
    if status is None:
        report.data.pop("status", None)
    else:
        report.data["status"] = status
    return migrate or previous != status or report.needs_gate_sections()


class ReportLibrary:
    def __init__(self, path):
        self.path = path

    def config(self):
        return read_configuration(self.path) if self.path.is_file() else dict(port=63807, figures={})

    def reports(self):
        return self.config().get("reports", {})

    def _register(self, cfg, report, info, entries, *, full):
        rid = report.id
        links = cfg["figures"]
        if full:
            # Preserve legacy links, including reports with a custom local filename.
            cfg["figures"] = links = {k: v for k, v in links.items() if v.get("report_id") != rid
                                      or v.get("supplemental")}
        else:
            # Another PC may have promoted an average after our last local
            # export. Never keep a link to an older numerical source.
            for row in report.data["figures"]:
                if row.get("average_id") or row.get("kind") == "mcd_peak_shift":
                    token = report.token(row["id"])
                    item = links.get(token)
                    if item and item.get("report_id") == rid and (
                            row["dat_sha256"] != item["dat_sha256"] or row["png_sha256"] != item["png_sha256"]):
                        del links[token]
        root = Path(info["root"])
        for f in entries:
            if not f["editable"]:
                continue
            # Only a successful local catalog scan may create a binding. Never
            # interpret a path supplied by Dropbox, layout.json or a browser.
            token = report.token(f["id"])
            if token in links and links[token].get("report_id") != rid:
                raise ValueError("Report link conflict. Check the destination folder.")
            links[token] = dict(report_id=rid, figure_id=f["id"], device=report.device,
                                output=str(report.folder), png=str(root / f["png"]),
                                metadata=str(root / f["metadata"]), dat_sha256=f["dat_sha256"],
                                png_sha256=f["png_sha256"])
            if kind := f.get("kind"):
                metadata = root / f["metadata"]
                links[token].update(kind=kind, metadata_sha256=sha256(metadata.read_bytes()).hexdigest(),
                                    artifact=str(root / (f["dat"] if kind == "mcd_peak_shift" else f["png"])))
        cfg.setdefault("reports", {})[rid] = info
        if report.html.name != f"{report.device} Report.html":
            info["legacy_html"] = report.html.name
        # A local scan on another machine must not change the shared page
        # just because its editor uses a different local port.
        report.data.setdefault("port", cfg["port"])

    def run(self, action, rid, payload, *, paths=None):
        if action in {"save", "link", "import", "auto", "startup", "correction", "backgrounds"}:
            from core.report.catalog import collect

        with locked(self.path):
            cfg = self.config()
            original = encode(cfg)
            reports = cfg.get("reports", {})
            info = reports.get(rid)
            entries = None
            if action in {"save", "link"}:
                if not payload.get("root") or not Path(payload["root"]).is_dir():
                    raise ValueError("Select an existing experiment folder.")
                root = Path(payload["root"]).resolve()
                infer = action == "link" and not payload.get("device")
                if action == "link":
                    if not payload.get("output") or not Path(payload["output"]).is_dir():
                        raise ValueError("Choose a report folder.")
                    entries = collect(root)
                    payload = dict(payload, auto=True, device=payload.get("device") or
                                   infer_device(root, Path(payload["output"]), entries))
                    rid = ""
                device = device_name(payload.get("device", ""))
                output = Path(payload["output"]).resolve() if payload.get("output") else root / "Reports" / device
                if output == root or any(output.is_relative_to(root / d) for d in ("Initial Data", "Processed Data")):
                    raise ValueError("Choose a separate report folder outside the data directories.")
                report = Report(output, device)
                if (infer and not report.catalog.exists() and not any(f["device"] for f in entries)
                        and not re.fullmatch(r"YZD?\d+", device, re.I)):
                    # An experiment can be linked before the first acquisition.
                    # Keep its filename and bind the first unambiguous device later.
                    report.data["sample_id"] = ""
                if rid and rid != report.id:
                    raise ValueError("Use New for another device or destination.")
                if report.id in reports and not rid and Path(reports[report.id]["output"]) != output:
                    raise ValueError("This report is already linked to another folder on this PC.")
                # When connecting another PC to a synced report, retain its title
                # and description until the user has seen them in the workspace.
                if rid or not report.catalog.is_file():
                    report.data.update(title=payload.get("title", "").strip() or f"{device} Report",
                                       description=payload.get("description", "").strip())
                info = dict(root=str(root), output=str(output), device=device, title=report.data["title"],
                            auto=bool(payload.get("auto", True)))
                # Only the local CLI can enroll a destination. Preserve it when
                # editing the same binding, never transfer it to a new folder.
                prior = reports.get(report.id, {})
                if prior.get("nas") and all(prior.get(k) == info[k] for k in ("device", "root", "output")):
                    info["nas"] = prior["nas"]
                if action == "link":
                    for key, other in reports.items():
                        if key != report.id and Path(other["root"]) == root and other["device"] == device:
                            other["auto"] = False
            else:
                if not info:
                    raise ValueError("Select a report first.")
                root = Path(info["root"])
                report = Report(info["output"], info["device"])
                if report.id != rid:
                    raise ValueError("Report missing or changed. Check the synced folder before continuing.")

            report.journal = journal_path(self.path)
            report.experiment_root = root
            message = ""
            if action == "correction":
                report.confirm_correction(payload["id"], payload["reason"])
                action = "import"
            if action == "backgrounds":
                report.data["drr_backgrounds"], action = 1, "import"
            if report.data.get("drr_backgrounds") == 1:
                entries = None  # Linking collected them before the report was known.
            manual = action == "measurement" and payload.get("manual")
            if manual and not info.get("nas"):
                raise ValueError("This report is not enrolled for NAS publishing.")
            if action in {"measurement", "startup", "auto"} and not info["auto"] and not manual:
                return report, info, ""
            if action in {"save", "link", "import", "auto", "startup", "measurement"} and not root.is_dir():
                raise ValueError("Experiment folder unavailable. Reconnect to the local data.")
            if action == "measurement" or (action == "startup" and not (root / "Processed Data").is_dir()):
                if _update_public_fields(report, root, info) or report._pending() or action == "startup":
                    report.publish()
                return report, info, "" if action == "measurement" else "Waiting for the processed data directory."
            if action in {"save", "link", "import", "auto", "startup"}:
                if entries is None:
                    entries = collect(root, paths, workflow=payload.get("workflow", ""),
                                      every_background=report.data.get("drr_backgrounds") == 1)
                if report.data.get("automatic"):
                    from .automatic import same_sample
                    same_sample(entries, report.device)
                # A shared experiment root must never route unidentified exports
                # to every device. A dedicated root is itself a manual assignment.
                devices = {r.get("sample_id", r["device"]).casefold() for k, r in reports.items()
                           if k != report.id and Path(r["root"]) == root and r["auto"]}
                identified = {f["device"] for f in entries if f["device"] and not f.get("mixed_device")}
                if report.data.get("sample_id") == "" and len(identified) == 1:
                    report.data["sample_id"] = next(iter(identified))
                info["sample_id"] = report.data.get("sample_id", report.device)
                devices.update(value.casefold() for value in identified)
                devices.add(info["sample_id"].casefold())
                if len(devices) > 1:
                    entries = [f for f in entries if f["device"]]
                rejected = sum(bool(f.get("mixed_device")) or bool(f["device"]) and
                               f["device"].casefold() != info["sample_id"].casefold() for f in entries)
                if action in {"auto", "startup"} and rejected == len(entries):
                    if _update_public_fields(report, root, info) or report._pending() or action == "startup":
                        report.publish()
                    return report, info, "No matching figures in this export."
                accepted = report.ingest(root, entries, editing=payload.get("editing") if action == "auto" else None)
                self._register(cfg, report, info, accepted, full=paths is None)
                if rejected:
                    message = f"Skipped {rejected} figures from other devices."
            elif action == "map":
                report.set_map(payload["url"])
            elif action == "point":
                report.point(**payload)
            elif action == "removePoint":
                report.point(payload["name"], remove=True)
            elif action == "figure":
                key = payload["id"]
                report.figure(key)
                overrides = report.layout["figures"].setdefault(key, {})
                for name in ("hidden", "section", "note", "title"):
                    overrides[name] = payload[name]
            elif action == "standalone":
                message = f"Saved {report.snapshot()}"
            elif action not in {"select", "refresh"}:
                raise ValueError("Unknown report action.")
            if action == "select":
                # Viewing never publishes. Still tell the user why updates have stopped.
                message = report.conflict_message()
            if action not in {"standalone", "select"}:
                if action in {"save", "link", "import", "auto", "startup", "refresh"} and root.is_dir():
                    _update_public_fields(report, root, info)
                report.publish(force=action == "refresh", edit_layout=action == "figure")
                if encode(cfg) != original:
                    write(self.path, encode(cfg))
            return report, info, message
