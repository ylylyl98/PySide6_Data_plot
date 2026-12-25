"""Reports that DPTK creates on its own for new samples.

Everything about them is kept under ``automatic`` in the local report settings: the NAS
reports folder, optional measurement data folders, and one record per sample folder.
A record outlives its report, so a report the user unlinked is not created again.

Creation is local and works offline. The background publisher enrolls the NAS folder later,
only after it has seen that no other report of the sample is there.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import re
from shutil import rmtree
import tempfile
import time
from uuid import uuid4

from core.measurement_activity import RECENT_DAYS, measured_recently, saved_recently
from core.sample_folder import sample_root

from .project import _BUSY_DELAYS, Report, encode, read_json, write

PENDING, ENROLLED, HELD = "pending", "enrolled", "held"
_RETRY_SECONDS = 60
# YZ900, YZD900 and D900 are ways to write one sample. A bare D needs three digits.
_SAMPLE = re.compile(r"(?i)YZD?(\d+)|D(\d{3,})")
_NOT_DATA = {"temp", "tmp", "downloads", "desktop", "$recycle.bin", ".trash", "trash", "backup", "backups",
             "archive", "processed data", "initial data", "reports"}


class NotCreated(ValueError):
    """Why a folder gets no automatic report. ``code`` is stable, the text is for people."""

    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


@dataclass(frozen=True)
class Sample:
    root: Path
    device: str


def sample_key(name):
    """The number shared by every way of writing one sample, or an empty string."""
    match = _SAMPLE.fullmatch(name or "")
    return (match[1] or match[2]) if match else ""


def folder_key(root):
    return os.path.normcase(str(root))


def settings(cfg):
    value = cfg.get("automatic")
    return value if isinstance(value, dict) else {}


def record(cfg, root):
    value = (settings(cfg).get("samples") or {}).get(folder_key(root))
    return value if isinstance(value, dict) else {}


def _records(cfg):
    return cfg.setdefault("automatic", {}).setdefault("samples", {})


def _temporary(path):
    try:
        return path.is_relative_to(Path(tempfile.gettempdir()).resolve())
    except (OSError, RuntimeError):
        return False


def recognize(folder, data_folders=()):
    """Accept only an unmistakable sample folder. Raise NotCreated with the reason otherwise."""
    root = sample_root(folder)
    if not root.is_dir():
        raise NotCreated("unavailable", "The sample folder is not available.")
    if str(root).startswith(("\\\\", "//")):
        raise NotCreated("network", "This is a network copy. The report is created on the PC with the local data.")
    if not sample_key(root.name):
        with os.scandir(root) as entries:
            parent = any(sample_key(e.name) and e.is_dir() for e in entries)
        raise NotCreated("not-sample", "This folder holds several samples. Choose one of them." if parent
                         else f'"{root.name}" is not a sample name such as YZ900.')
    if not (root / "Initial Data").is_dir():
        raise NotCreated("not-sample", f"{root.name} has no Initial Data folder.")
    if data_folders:
        if folder_key(root.parent) not in {folder_key(p) for p in data_folders}:
            raise NotCreated("outside", f"{root.name} is outside the measurement data folders.")
    elif (_temporary(root) or root.parent == Path.home()
          or any(p.name.casefold() in _NOT_DATA or sample_key(p.name) for p in root.parents)):
        raise NotCreated("outside", f"{root.name} is in a temporary, backup or nested folder.")
    return Sample(root, root.name.upper())


def check(cfg, folder, *, manual=False):
    """The sample to create a report for. Only reads local settings and file names."""
    sample = recognize(folder, settings(cfg).get("data_folders") or ())
    reports = cfg.get("reports", {})
    if any(folder_key(info["root"]) == folder_key(sample.root) for info in reports.values()):
        raise NotCreated("linked", f"{sample.device} already has a linked report.")
    key = sample_key(sample.device)
    for info in reports.values():
        if key in (sample_key(info["device"]), sample_key(info.get("sample_id"))):
            raise NotCreated("elsewhere", f"The report of {sample.device} is linked to another folder: {info['root']}")
    if not manual:
        if record(cfg, sample.root):
            raise NotCreated("unlinked", f"You unlinked the report of {sample.device}.")
        if not measured_recently(sample.root) and not saved_recently(sample.root):
            raise NotCreated("old", f"No confirmed measurement of {sample.device} in {RECENT_DAYS} days.")
    return sample


def same_sample(entries, device):
    """Give every spelling of this sample the report's name. Other samples stay unchanged."""
    for entry in entries:
        if entry["device"] and sample_key(entry["device"]) == sample_key(device):
            entry["device"] = device
    return entries


def _entries(sample, folder):
    from .catalog import collect

    entries = same_sample(collect(sample.root, every_background=True), sample.device)
    maps = [e for e in entries if e["workflow"] == "DRR"]
    selected = Path(folder).resolve()
    if not maps and selected != sample.root and (selected / "Processed Data" / "DRR").is_dir():
        raise NotCreated("subfolder", f"Results are saved in {selected.name}. Open the {sample.device} folder "
                                      "itself and save there.")
    if not maps:
        raise NotCreated("no-results", f"No complete DR/R result in {sample.device} yet.")
    if all(e.get("mixed_device") or e["device"] not in ("", sample.device) for e in maps):
        raise NotCreated("other-sample", f"The DR/R results in {sample.device} name another sample.")
    return entries


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _existing(cfg, sample, *, manual):
    """The report of this sample that this installation may continue, or None if there is none.

    Any other report on disk belongs to a person or another PC. It is not even read further,
    and only Link report connects it.
    """
    base = sample.root / "Reports"
    output = base / sample.device
    found = []
    for catalog in (*base.glob("*.assets/catalog.json"), *base.glob("*/*.assets/catalog.json")):
        if any(part.startswith(".dptk-new-") for part in catalog.relative_to(base).parts):
            continue  # Never completed.
        try:
            data = read_json(catalog)
            device, rid = str(data.get("device") or ""), data.get("report_id")
        except (OSError, ValueError, AttributeError):
            device, rid = "", None
        if sample_key(device) in ("", sample_key(sample.device)):
            found.append((catalog, device, rid))
    if not found:
        if output.exists() and (not output.is_dir() or any(output.iterdir())):
            raise NotCreated("blocked", f"{output} already holds other files.")
        return None
    if len(found) == 1:
        (catalog, device, rid), = found
        started = settings(cfg).get("creating") or {}
        if (rid and catalog.parent.parent == output and catalog.resolve() == catalog
                and started.get("report_id") == rid and started.get("output") == str(output)
                and started.get("catalog_sha256") == _digest(catalog)):
            return output, device
        # The user unlinked it here and now asks for it again.
        if manual and rid and record(cfg, sample.root).get("report_id") == rid:
            return catalog.parent.parent, device
    raise NotCreated("existing", f"{sample.root.name} already has a report in {found[0][0].parent.parent}. "
                                 "It was not changed. Use File > Link report folder to connect it.")


def _move(source, target):
    for delay in (*_BUSY_DELAYS, None):
        try:
            if target.is_dir():
                target.rmdir()  # Windows does not replace even an empty folder.
            source.rename(target)
            return
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def _build(library, cfg, sample, folder):
    """Complete the report beside its final place. A crash leaves no half report behind."""
    from . import map_placeholder
    from .library import _update_public_fields

    entries = _entries(sample, folder)
    output = sample.root / "Reports" / sample.device
    staging = output.with_name(f".dptk-new-{uuid4().hex}")
    report = Report(staging, sample.device)
    # Own reports carry the additional public fields. Existing reports never change.
    report.data.update(automatic=1, drr_backgrounds=1, port=cfg["port"])
    report.experiment_root = sample.root
    try:
        report.data["map"] = report.data["map_placeholder"] = report.store(map_placeholder.PNG)
        accepted = report.ingest(sample.root, entries)
        info = dict(root=str(sample.root), output=str(output), device=sample.device, title=report.data["title"],
                    auto=True, sample_id=sample.device)
        _update_public_fields(report, sample.root, info)
        report.publish()
        # Proof for the next start that a report found here is this interrupted creation.
        cfg.setdefault("automatic", {})["creating"] = dict(output=str(output), report_id=report.id,
                                                            catalog_sha256=_digest(report.catalog))
        write(library.path, encode(cfg))
        _move(staging, output)
    except BaseException:
        rmtree(staging, ignore_errors=True)
        raise
    report = Report(output, sample.device)
    library._register(cfg, report, info, accepted, full=True)
    return report, info


def create(library, folder, *, manual=False):
    """Create or reconnect the report of one sample folder and ask for its NAS publication.

    The first of several DPTK windows wins. The others get NotCreated("linked").
    """
    from .library import locked

    check(library.config(), folder, manual=manual)  # Without waiting for another writer.
    with locked(library.path):
        cfg = library.config()
        sample = check(cfg, folder, manual=manual)
        existing = _existing(cfg, sample, manual=manual)
        if existing is None:
            report, info = _build(library, cfg, sample, folder)
            _records(cfg)[folder_key(sample.root)] = _new_record(report)
            cfg["automatic"].pop("creating", None)
            write(library.path, encode(cfg))
            return report, info, f"Created the report of {sample.device}."
        _entries(sample, folder)
    output, device = existing
    report, info, message = library.run("link", "", dict(root=str(sample.root), output=str(output), device=device))
    with locked(library.path):
        cfg = library.config()
        settings(cfg).pop("creating", None)
        if not info.get("nas"):
            _records(cfg)[folder_key(sample.root)] = _new_record(report)
        write(library.path, encode(cfg))
    return report, info, message or f"Connected the report of {sample.device} again."


def _new_record(report):
    return dict(report_id=report.id, device=report.device, nas=PENDING,
                created_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"))


def retry(library, folder):
    """Look at the NAS again after the user resolved what held the publication."""
    from .library import locked

    with locked(library.path):
        cfg = library.config()
        item = record(cfg, sample_root(folder))
        if item.get("nas") == HELD:
            item.update(nas=PENDING)
            item.pop("reason", None)
            write(library.path, encode(cfg))


def unlink(library, folder):
    """Stop updating and publishing this sample. Every file stays, here and on the NAS."""
    from .library import locked

    root = sample_root(folder)
    with locked(library.path):
        cfg = library.config()
        reports = cfg.get("reports", {})
        gone = {rid: info for rid, info in reports.items() if folder_key(info["root"]) == folder_key(root)}
        if not gone:
            return
        for rid in gone:
            del reports[rid]
        cfg["figures"] = {k: v for k, v in cfg["figures"].items() if v.get("report_id") not in gone}
        rid, info = next(iter(gone.items()))
        _records(cfg)[folder_key(root)] = dict(report_id=rid, device=info["device"], nas="")
        write(library.path, encode(cfg))


def set_folders(library, *, nas=None, data=None):
    """Store the NAS reports folder or the measurement data folders. Empty values reset them."""
    from .library import locked

    def absolute(value):
        path = Path(value)
        if not path.is_absolute():
            raise ValueError("Use the full path of the folder.")
        return str(path.resolve())
    changes = {}
    if nas is not None:
        changes["nas_folder"] = absolute(nas) if nas else ""
        if nas and sample_key(Path(nas).name):
            raise ValueError("Choose the folder that holds the reports of all samples, not one sample.")
    if data is not None:
        changes["data_folders"] = [absolute(value) for value in data]
    with locked(library.path):
        cfg = library.config()
        before = nas_folder(cfg)
        cfg.setdefault("automatic", {}).update(changes)
        if nas_folder(cfg) != before:
            _withdraw(cfg)
        write(library.path, encode(cfg))


def _withdraw(cfg):
    """End every publication that only followed the former common folder.

    Reports enrolled one by one keep theirs. The others wait for the new folder.
    """
    for item in _records(cfg).values():
        info = cfg.get("reports", {}).get(item.get("report_id"), {})
        if (info.get("nas") or {}).get("automatic"):
            old = info.pop("nas")
            item["nas"] = PENDING
            if options := {k: v for k, v in old.items() if k not in ("directory", "automatic")}:
                item["options"] = options
        elif item.get("nas") == HELD:
            item["nas"] = PENDING
            item.pop("reason", None)


def require_folder(cfg, info):
    """Refuse an automatic enrollment that the current common folder no longer covers."""
    followed = (info.get("nas") or {}).get("automatic")
    if followed and followed != nas_folder(cfg):
        raise ValueError("The NAS reports folder changed. This report waits for the new one.")


def nas_folder(cfg):
    """Only the folder set on this PC. The place of another report is no permission to publish."""
    return settings(cfg).get("nas_folder") or ""


def _taken(base, report, own):
    """Why the NAS folder must not be used. Raise OSError while the share is unavailable."""
    if not base.is_dir():
        raise FileNotFoundError("NAS reports folder unavailable")
    with os.scandir(base) as entries:
        names = sorted(e.name for e in entries if sample_key(e.name) == sample_key(report.device))
    for name in names:
        try:
            found = read_json(base / name / "report.json")
        except FileNotFoundError:
            # An interrupted first upload of this very report left a ledger here.
            if not (own and name == report.device) and any(
                    not item.startswith(".") for item in os.listdir(base / name)):
                return f"The NAS folder {name} already holds files."
            continue
        except ValueError:
            return f"The report of {name} on the NAS cannot be read."
        if found.get("report_id") != report.id or name != report.device:
            return f"NAS already has a report of this sample ({name}, revision {found.get('revision')})."
    return ""


def enroll(library, root, rid):
    """Give one pending report its NAS folder, unless the sample is already published there.

    The share is only read, and never while holding the local writer lock.
    """
    from .library import locked
    from .nas import _destination
    from .publication import ledger_path

    cfg = library.config()
    info, base = cfg.get("reports", {}).get(rid), nas_folder(cfg)
    if not info or not base:
        return ""
    base = Path(base).resolve()
    report = Report(info["output"], info["device"])
    if report.id != rid:
        raise ValueError("The local report identity changed.")
    reason = _taken(base, report, ledger_path(library.path, rid).exists())
    target = None if reason else _destination(base / report.device, report, info)
    with locked(library.path):
        now = library.config()
        item, current = record(now, root), now.get("reports", {}).get(rid)
        if (item.get("nas") != PENDING or item.get("report_id") != rid or current != info
                or nas_folder(now) != nas_folder(cfg)):
            return ""  # Changed meanwhile. The next check starts from the new settings.
        if reason:
            item.update(nas=HELD, reason=reason)
        else:
            item["nas"] = ENROLLED
            current["nas"] = dict(item.pop("options", {}), directory=str(target), automatic=nas_folder(now))
        write(library.path, encode(now))
        return item["nas"]


class Enroller:
    """Retry pending reports from the background publisher, one share access at a time."""

    def __init__(self, library, start):
        self.library = library
        self.start = start
        self.pending = {}
        self.attempt = None
        self.retry_at = {}

    def configure(self, cfg):
        reports = cfg.get("reports", {})
        self.pending = {}
        if nas_folder(cfg):
            for root, item in (settings(cfg).get("samples") or {}).items():
                rid = item.get("report_id")
                if item.get("nas") == PENDING and reports.get(rid, {}).get("auto") and not reports[rid].get("nas"):
                    self.pending[rid] = root
        self.retry_at = {rid: at for rid, at in self.retry_at.items() if rid in self.pending}

    def poll(self, now):
        if self.attempt is not None:
            rid, task = self.attempt
            if not task.done():
                return
            self.attempt = None
            if task.exception() is not None:
                self.retry_at[rid] = now + _RETRY_SECONDS
        for rid, root in self.pending.items():
            if now >= self.retry_at.get(rid, 0):
                self.retry_at[rid] = now + _RETRY_SECONDS
                self.attempt = rid, self.start(lambda rid=rid, root=root: enroll(self.library, root, rid))
                return
