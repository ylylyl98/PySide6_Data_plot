"""Publish a verified, read-only report for a locally enrolled NAS destination."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
import re
import stat

from .library import locked, read_configuration
from .project import Report, encode, read_json, write
from .public import check_history, check_publishable, public_report
from . import nas_data, publication
from .automatic import require_folder
from .render import render_html


class ForeignReport(ValueError):
    """The NAS folder belongs to another report. It is never replaced."""


def report_id(config_path, device):
    matches = [rid for rid, info in read_configuration(config_path).get("reports", {}).items()
               if info["device"].casefold() == device.casefold()]
    if len(matches) != 1:
        raise ValueError("Choose one uniquely linked device for NAS publishing.")
    return matches[0]


def _check_source(report, rid):
    if report.id != rid or not re.fullmatch("[a-f0-9]{32}", rid):
        raise ValueError("The local report identity changed.")
    if report.data.get("sample_id", report.device) != report.device:
        raise ValueError("Confirm the sample before publishing to NAS.")
    if conflict := report.conflict_message():
        raise ValueError(conflict)
    if (report._previous is None or report.catalog.read_bytes() != report._previous
            or sha256(report.layout_path.read_bytes()).hexdigest() != report.data.get("layout_sha256")
            or sha256(report.html.read_bytes()).hexdigest() != report.data.get("html_sha256")):
        raise ValueError("Wait for a complete local report, including its layout and HTML.")


def _destination(directory, report, info):
    # Pin the resolved share, including the server/share behind a mapped drive.
    # The destination only comes from local settings, never a synced catalog.
    target = Path(directory)
    if (not target.is_absolute() or target.name != report.device or target.resolve() != target
            or target.is_relative_to(report.folder) or report.folder.is_relative_to(target)
            or target.is_relative_to(Path(info["root"]).resolve())):
        raise ValueError("Use a separate NAS directory named after the device.")
    return target


def configure(config_path, rid, directory):
    """Opt in on one PC, or disconnect without deleting any published images."""
    target = None if directory is None else Path(directory).resolve()
    with locked(config_path):
        cfg = read_configuration(config_path)
        info = cfg["reports"][rid]
        if target is None:
            info.pop("nas", None)
        else:
            report = Report(info["output"], info["device"])
            _check_source(report, rid)
            _destination(target, report, info)
            info["nas"] = dict(info.get("nas", {}), directory=str(target))
            info["nas"].pop("automatic", None)  # Now chosen for this report, independent of the common folder.
        write(config_path, encode(cfg))


def set_data_directory(config_path, rid, directory, *, upload=True):
    """Publish only results whose files are complete in this NAS copy of the experiment."""
    with locked(config_path):
        cfg = read_configuration(config_path)
        info = cfg["reports"][rid]
        binding = info.get("nas")
        if not isinstance(binding, dict) or not binding.get("directory"):
            raise ValueError("Link a NAS destination first.")
        if directory is None:
            binding.pop("data_directory", None)
            binding.pop("data_upload", None)
        else:
            binding.update(data_directory=str(Path(directory).resolve()), data_upload=bool(upload))
            _data_directory(info)
        write(config_path, encode(cfg))


def _data_directory(info):
    nas = info["nas"]
    return nas_data.directory(nas, Path(info["root"]).resolve(), (Path(nas["directory"]), Path(info["output"])))


def set_publish_html(config_path, rid, enabled):
    """Change only the local publishing preference, even when the NAS is offline."""
    if type(enabled) is not bool:
        raise ValueError("Expected a boolean HTML publishing preference.")
    with locked(config_path):
        cfg = read_configuration(config_path)
        binding = cfg["reports"][rid].get("nas")
        if not isinstance(binding, dict) or not binding.get("directory"):
            raise ValueError("Link a NAS destination first.")
        binding["publish_html"] = enabled
        write(config_path, encode(cfg))


def _images(model):
    refs = {v[k] for f in model["figures"] for v in f["versions"]
            for k in ("src", "full_src") if k in v}
    if model.get("map"):
        refs.add(model["map"])
    if any(not isinstance(p, str) or not re.fullmatch(r"images/[0-9a-f]{64}\.png", p) for p in refs):
        raise ValueError("Only content-addressed report PNGs can be published.")
    return refs


def _stamp(info):
    if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_reparse_tag", 0) & 0x20000000):
        raise ValueError("Unexpected link in the NAS image directory.")
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _validate(data, expected):
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or sha256(data).hexdigest() != expected:
        raise ValueError("An image differs from its report digest. The NAS index was not advanced.")


def _remote_index(path, model):
    if path.is_symlink():
        raise ValueError("Unexpected link at the NAS report index.")
    try:
        previous = read_json(path)
    except FileNotFoundError:
        return None
    if any(previous.get(k) != model[k] for k in ("format", "schema", "device", "report_id")):
        raise ForeignReport("The NAS folder already contains a different report.")
    revision = previous.get("revision")
    if type(revision) is not int or revision > model["revision"] or (
            revision == model["revision"] and previous != model):
        raise ValueError("NAS contains a newer or conflicting revision. Check the linked report.")
    return previous


def _current(index, report):
    """The index to extend. Its identity and revision are checked again before writing."""
    try:
        value = read_json(index)
        if value.get("report_id") == report.id and all(figure["versions"] for figure in value["figures"]):
            return value
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        pass
    return None


def _publish_html(report, destination, model, check):
    page = destination / "index.html"
    mark = f'<!-- DPTK read-only {report.id} -->'.encode("ascii")
    if page.is_symlink():
        return "skipped"
    try:
        prior_page = page.read_bytes()
        if not prior_page.endswith(mark):
            return "skipped"
    except FileNotFoundError:
        prior_page = None
    rendered = render_html(model, relative_images=True).encode("utf-8") + mark
    if rendered == prior_page:
        return "unchanged"
    check(final=True)
    # External editors do not share our writer lock.
    if prior_page is not None and page.read_bytes() != prior_page:
        return "skipped"
    write(page, rendered, create=prior_page is None, before=lambda: check(final=True))
    return "updated"


def _publish(report, destination, model, cache_path, check, *, background, publish_html, known, ledger, gate=None):
    index = destination / "report.json"
    previous = _remote_index(index, model)
    if previous != known:
        raise ValueError("The NAS index changed while publishing. Try again.")
    if previous is not None:
        check_history(previous, model)
    ledger_path, ledger, stored = ledger
    if ledger != stored:
        # Remember what was online even if this update fails.
        write(ledger_path, encode(ledger))
        stored = deepcopy(ledger)
    images = destination / "images"
    if images.resolve() != images:
        raise ValueError("The NAS image directory must stay inside the enrolled folder.")
    images.mkdir(exist_ok=True)
    refs = _images(model)
    # One directory listing obtains timestamps and sizes on Windows SMB. Only
    # skip bytes we previously checked on this PC at this exact destination.
    try:
        cache = read_json(cache_path)
    except (OSError, ValueError):
        cache = {}
    verified = cache.get("images") if cache.get("directory") == str(destination) else None
    if not isinstance(verified, dict):
        verified = {}
    with os.scandir(images) as files:
        existing = {entry.name: _stamp(entry.stat(follow_symlinks=False))
                    for entry in files if "images/" + entry.name in refs}

    def transfer(src):
        path = destination / src
        stamp = existing.get(path.name)
        if stamp is not None and verified.get(path.name) == stamp:
            return path.name, stamp, 0
        check()
        copied = 0
        if stamp is None:
            data = report.image(src).read_bytes()
            _validate(data, path.stem)
            check()
            write(path, data, create=True, before=check)
            copied = len(data)
        _validate(path.read_bytes(), path.stem)
        return path.name, _stamp(path.lstat()), copied

    # A watcher already has a dedicated daemon thread. An executor would wait
    # for a blocked network path on exit. Parallelize only explicit imports.
    if background:
        results = [transfer(src) for src in sorted(refs)]
    else:
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="dptk-nas-image") as pool:
            results = list(pool.map(transfer, sorted(refs)))
    state = dict(directory=str(destination), images={name: stamp for name, stamp, _ in results})
    if state != cache:
        write(cache_path, encode(state))
    if gate is not None:
        gate.confirm()
    check(final=True)
    if previous != model:
        write(index, encode(model), create=previous is None, before=lambda: check(final=True))
    publication.record(ledger, model)
    ledger["revision"] = model["revision"]
    ledger["review"] = publication.review(ledger, report, model)
    if ledger != stored:
        write(ledger_path, encode(ledger))
    # The website consumes the committed JSON independently of the optional page.
    html_status = "disabled"
    if publish_html:
        try:
            html_status = _publish_html(report, destination, model, check)
        except Exception:
            html_status = "failed"
    return dict(html_status=html_status, device=model["device"], revision=model["revision"], images=len(refs),
                review=len(ledger["review"]),
                copied=sum(size > 0 for _, _, size in results),
                bytes=sum(size for _, _, size in results), data_files=gate.sent if gate else 0,
                data_bytes=gate.bytes if gate else 0, updated=previous != model or html_status == "updated")


def sync_report(config_path, rid, *, alive=None):
    """Send images first and atomically advance report.json after validation.

    No network transfer runs under the application's report writer lock.
    """
    signature = config_path.stat()
    cfg = read_configuration(config_path)
    info = cfg["reports"][rid]
    nas = info.get("nas")
    if not isinstance(nas, dict) or not isinstance(nas.get("directory"), str):
        raise ValueError("This report is not enrolled for NAS publishing.")
    require_folder(cfg, info)
    report = Report(info["output"], info["device"])
    _check_source(report, rid)
    destination = _destination(nas["directory"], report, info)
    known = _current(destination / "report.json", report)
    ledger_path = publication.ledger_path(config_path, rid)
    ledger = publication.load(ledger_path, rid)
    stored = deepcopy(ledger)
    ledger = publication.observe(ledger, rid, known, [row["id"] for row in report.data["figures"]],
                                 untouched=not (destination / "images").exists())
    published = [f["id"] for f in known["figures"]] if known else list(ledger["figures"])
    model = public_report(report, published, publication.missing(ledger, known))
    check_publishable(model)
    cache = config_path.with_name(f"nas-verified-{rid}.json")

    def check(*, final=False):
        if alive is not None and not alive():
            raise RuntimeError("NAS publishing session stopped.")
        if final or config_path.stat() != signature:
            current = read_configuration(config_path)
            if current.get("reports", {}).get(rid) != info:
                raise ValueError("The NAS publication settings changed.")
            require_folder(current, info)
        if final:
            _check_source(report, rid)

    check()
    gate = None
    if (data := _data_directory(info)) is not None:
        # Before the publication lock: a slow transfer must not block another PC.
        gate = nas_data.Gate(config_path, rid, report, Path(info["root"]).resolve(), data,
                             upload=nas.get("data_upload", True) is True, check=check)
        gate.prepare(model, known)
    if report.data.get("automatic") and not destination.parent.is_dir():
        # An unmounted share must not be replaced by a new local folder.
        raise FileNotFoundError("NAS reports folder unavailable")
    check(final=True)
    destination.mkdir(parents=True, exist_ok=True)
    guard = destination / ".publish.writer.lock"
    if guard.is_symlink():
        raise ValueError("Unexpected link at the publication lock.")
    with locked(destination / ".publish"):
        check(final=True)
        return _publish(report, destination, model, cache, check, background=alive is not None,
                        publish_html=nas.get("publish_html", True) is True, known=known,
                        ledger=(ledger_path, ledger, stored), gate=gate)
