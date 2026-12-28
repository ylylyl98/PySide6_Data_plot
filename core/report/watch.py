"""Session-scoped polling of enrolled local exports and NAS reports."""
from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
from threading import Event, Thread
import time

from .measurement import inventory
from .project import encode, read_json, write


MARKER_NAME = "report-background.txt"
DISABLED_NAME = "report-background-disabled"
STATUS_NAME = "report-background-status.json"
CLOSED_NAME = "report-background-closed.txt"
_POLL_SECONDS = 20
_NAS_SECONDS = 180
_RETRY_SECONDS = 60
_MAX_RETRY_SECONDS = 900
_WORKER_RETRY_SECONDS = 5
_MAX_WORKER_RETRY_SECONDS = 60


def _active(marker, session):
    try:
        if (not _plain_directory(marker.parent) or os.path.lexists(marker.with_name(DISABLED_NAME))
                or marker.is_symlink()
                or not marker.is_file() or marker.stat().st_size > 64):
            return False
        return marker.read_text(encoding="utf-8").strip() == session
    except (OSError, ValueError, RuntimeError):
        return False


def _plain_directory(path):
    # Bindings are stored as resolved absolute paths. Do not follow a later
    # replacement by a symlink, junction, or a remote UNC share.
    return (path.is_absolute() and not str(path).startswith(("\\\\", "//"))
            and ".." not in path.parts and path.resolve() == path and path.is_dir())


def _signature(root, alive):
    """One cheap stat pass. Ignore staged files, report assets and app indexes."""
    if not _plain_directory(root):
        raise FileNotFoundError("Experiment unavailable")
    exports = root / "Processed Data"
    if not _plain_directory(exports):
        return None
    pending = [exports]
    digest = sha256()
    found = False
    deadline = time.monotonic() + 1
    while pending:
        parent = pending.pop()
        with os.scandir(parent) as entries:
            for n, entry in enumerate(sorted(entries, key=lambda e: e.name)):
                if n % 256 == 0 and time.monotonic() >= deadline:
                    if not alive():
                        return None
                    deadline = time.monotonic() + 1
                name = entry.name.lower()
                if name.startswith(".") or name.endswith(".assets") or entry.is_symlink():
                    continue
                info = entry.stat(follow_symlinks=False)
                # Name-surrogate reparse points include Windows junctions.
                if getattr(info, "st_reparse_tag", 0) & 0x20000000:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    pending.append(Path(entry.path))
                elif stat.S_ISREG(info.st_mode) and name.endswith((".png", ".dat", ".json", ".csv")):
                    digest.update(os.fsencode(entry.path))
                    digest.update(f"\0{info.st_size}:{info.st_mtime_ns}:{info.st_ino}\0".encode())
                    found = True
    return digest.digest() if found else None


@dataclass
class _State:
    root: Path
    output: Path
    seen: bytes | None = None
    completed: bytes | None = None
    seen_metadata: tuple | None = None
    completed_metadata: tuple | None = None
    retry_at: float = 0
    delay: int = 0
    error: str = ""
    last_scan_utc: str = ""
    last_success_utc: str = ""

    def check(self, signature, metadata, library, rid, alive, isolated):
        # Independently debounce the two inputs. A continuously changing export
        # directory cannot delay a run ending, even when no new plot is saved.
        import_data = bool(signature and signature == self.seen and signature != self.completed)
        check_run = metadata == self.seen_metadata and metadata != self.completed_metadata
        self.seen, self.seen_metadata = signature, metadata
        if not signature:
            self.completed = None
        if not import_data and not check_run:
            if not signature and not metadata and self.error:
                self.error = ""
                self.delay = self.retry_at = 0
                self.last_scan_utc = _utc()
            return
        if (not _plain_directory(self.output) or self.output == self.root
                or any(self.output.is_relative_to(self.root / d) for d in ("Initial Data", "Processed Data"))):
            raise FileNotFoundError("Report unavailable")
        if not alive():
            return
        if import_data:
            try:
                _import_exports(library, rid, isolated)
            except Exception:
                # An unreadable export must not mask a valid end of acquisition.
                if check_run and (metadata or self.completed_metadata) and alive():
                    library.run("measurement", rid, {})
                    self.completed_metadata = metadata
                raise
            self.completed = signature
        else:
            # On restart, an empty inventory can mean the last run was removed.
            # Never initialize a new report in an incomplete synced directory.
            if not metadata and self.completed_metadata is None and not (self.output / "layout.json").is_file():
                return
            library.run("measurement", rid, {})
        self.completed_metadata = metadata
        self.delay = self.retry_at = 0
        self.error = ""
        self.last_scan_utc = self.last_success_utc = _utc()

    def failed(self, exc):
        self.completed = None
        self.delay = min(_MAX_RETRY_SECONDS, max(_RETRY_SECONDS, 2 * self.delay))
        self.retry_at = time.monotonic() + self.delay
        error = _error(exc)
        if error != self.error:
            self.error = error
            self.last_scan_utc = _utc()


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _error(exc):
    # Exception messages can include local paths or measurement details.
    name = type(exc).__name__
    return f"{name} ({exc.errno})" if isinstance(exc, OSError) and exc.errno is not None else name


def _bindings(reports, previous):
    current = {}
    for rid, info in reports.items():
        if not isinstance(info, dict) or info.get("auto") is not True:
            continue
        if not all(isinstance(info.get(key), str) and info[key] for key in ("root", "output")):
            continue
        root, output = Path(info["root"]), Path(info["output"])
        state = previous.get(rid)
        if state is None or (state.root, state.output) != (root, output):
            state = _State(root, output)
        current[rid] = state
    return current


def _publish(library, rid):
    library.run("startup", rid, {})


def _import_exports(library, rid, isolated):
    if not isolated:
        return _publish(library, rid)
    # Release scientific and plotting libraries with the short-lived worker.
    from multiprocessing import get_context
    worker = get_context("spawn").Process(target=_publish, args=(library, rid))
    worker.start()
    worker.join()
    if worker.exitcode:
        raise RuntimeError("Could not update the report")


@dataclass(frozen=True)
class _NasBinding:
    root: str
    output: str
    device: str
    custom_name: str | None
    settings: dict


def _nas_binding(info):
    if (isinstance(info, dict) and info.get("auto") is True
            and isinstance(info.get("nas"), dict) and info["nas"]):
        return _NasBinding(info["root"], info["output"], info["device"], info.get("legacy_html"), info["nas"])
    return None


def _file_stamp(info):
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _catalog_stamp(binding):
    name = f"{binding.device} Report.html" if binding.custom_name is None else binding.custom_name
    if not isinstance(name, str) or not re.fullmatch(r"[^/\\:\x00-\x1f]+\.html", name, re.I):
        return None
    catalog = Path(binding.output) / Path(name).with_suffix(".assets") / "catalog.json"
    if not _plain_directory(catalog.parent):
        return None
    info = catalog.lstat()
    if stat.S_ISREG(info.st_mode):
        return _file_stamp(info)
    return None


def _stamp_or_none(state):
    try:
        return _catalog_stamp(state.binding)
    except (OSError, ValueError, RuntimeError):
        return None


def _background(function):
    result = Future()

    def run():
        try:
            result.set_result(function())
        except Exception as exc:
            result.set_exception(exc)

    # A blocked share must not keep a stopped helper or DPTK session alive.
    Thread(target=run, name="dptk-report-nas", daemon=True).start()
    return result


@dataclass
class _NasState:
    binding: _NasBinding
    seen: tuple | None = None
    completed: tuple | None = None
    waiting_since: float | None = None
    published_at: float | None = None
    retry_at: float = 0
    delay: int = 0
    last_attempt_utc: str = ""
    last_success_utc: str = ""
    revision: int | None = None
    html_status: str = ""
    error: str = ""

    def due(self, now, settled, closed):
        """Publish a burst of saves once, but never hold them back for long.

        Readers of the NAS also get a quiet period between two publications.
        """
        if now - self.waiting_since >= _NAS_SECONDS:
            return True
        return settled and (closed or self.published_at is None or now - self.published_at >= _NAS_SECONDS)

    def failed(self, exc, now, *, superseded=False):
        # Files that are still on their way arrive soon, and a save during the
        # upload is no fault of the NAS. Do not wait longer each time.
        from .nas_data import DataNotReady
        longer = 0 if superseded or isinstance(exc, DataNotReady) else 2 * self.delay
        self.delay = min(_MAX_RETRY_SECONDS, max(_RETRY_SECONDS, longer))
        self.retry_at = now + self.delay
        self.error = _error(exc)


class _NasPublisher:
    def __init__(self, library, config_path, alive, closed=lambda: False):
        self.library = library
        self.config_path = config_path
        self.alive = alive
        self.closed = closed
        self.stopped = Event()
        self.states = {}
        self.attempts = {}

    def configure(self, reports):
        states = {}
        for rid, info in reports.items():
            if binding := _nas_binding(info):
                state = self.states.get(rid)
                states[rid] = state if state and state.binding == binding else _NasState(binding)
        self.states = states

    def _upload(self, rid, state):
        cached = None

        def authorized():
            nonlocal cached
            if self.stopped.is_set() or self.states.get(rid) is not state or not self.alive():
                return False
            try:
                info = self.config_path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    return False
                stamp = _file_stamp(info)
                observed = cached
                if observed is None or observed[0] != stamp:
                    observed = stamp, _nas_binding(self.library.reports().get(rid)) == state.binding
                    cached = observed
                return observed[1] and not self.stopped.is_set() and self.alive()
            except (OSError, ValueError, AttributeError, TypeError, KeyError, RecursionError):
                return False

        if not authorized():
            return False
        from .nas import sync_report
        published = sync_report(self.config_path, rid, alive=authorized)
        if isinstance(published, dict):
            state.revision = published.get("revision")
            state.html_status = published.get("html_status", "")
        return True

    def poll(self):
        if not self.states and not self.attempts:
            return
        now = time.monotonic()
        closed = self.closed()
        for rid, (state, signature, started, result) in list(self.attempts.items()):
            if not result.done():
                continue
            del self.attempts[rid]
            if self.states.get(rid) is not state:
                continue
            try:
                if result.result():
                    state.completed = signature
                    state.published_at = now
                    # A save during the upload has waited since then at most.
                    state.waiting_since = started
                    state.last_success_utc = _utc()
                    state.retry_at = state.delay = 0
                    state.error = ""
            except Exception as exc:
                state.failed(exc, now, superseded=isinstance(exc, ValueError) and _stamp_or_none(state) != signature)

        for rid, state in self.states.items():
            signature = _stamp_or_none(state)
            # Catalog and HTML can arrive separately on a synced PC.
            settled = signature == state.seen
            state.seen = signature
            if signature is None or signature == state.completed:
                state.waiting_since = None
                continue
            if state.waiting_since is None:
                state.waiting_since = now
            if (rid in self.attempts or now < state.retry_at or not state.due(now, settled, closed)
                    or not self.alive()):
                continue
            state.last_attempt_utc = _utc()
            try:
                result = _background(lambda rid=rid, state=state: self._upload(rid, state))
                self.attempts[rid] = state, signature, now, result
            except RuntimeError as exc:
                state.failed(exc, now)

    def status(self, reports):
        for rid, state in self.states.items():
            reports.setdefault(rid, {})["nas"] = dict(
                last_attempt_utc=state.last_attempt_utc, last_success_utc=state.last_success_utc,
                revision=state.revision, html_status=state.html_status,
                error=state.error, pending=bool(state.seen and state.seen != state.completed),
                running=self.attempts.get(rid, (None,))[0] is state,
            )


def watch(config_path: Path, session: str, *, isolated=False) -> int:
    """Catch up after launch and after stable export or report updates.

    DPTK rotates the session on restart. The independent helper never creates
    or repairs an enrollment, the session marker, or a missing report folder.
    """
    config_path = Path(config_path)
    marker = config_path.with_name(MARKER_NAME)

    def alive():
        return _active(marker, session)

    if not isinstance(session, str) or not re.fullmatch("[a-f0-9]{32}", session) or not alive():
        return 0
    from .automatic import Enroller
    from .library import ReportLibrary

    library = ReportLibrary(config_path)
    nas = _NasPublisher(library, config_path, alive,
                        closed=lambda: _active(marker.with_name(CLOSED_NAME), session))
    enroller = Enroller(library, _background)
    try:
        return _watch(library, config_path, alive, nas, isolated, enroller)
    finally:
        nas.stopped.set()


def _watch_worker(config_path, session):
    raise SystemExit(watch(config_path, session, isolated=True))


def supervise(config_path: Path, session: str) -> int:
    """Keep the detached watcher recoverable after the DPTK window closes."""
    from multiprocessing import get_context

    if not isinstance(session, str) or not re.fullmatch("[a-f0-9]{32}", session):
        return 0
    config_path = Path(config_path)
    marker = config_path.with_name(MARKER_NAME)
    context = get_context("spawn")
    delay = _WORKER_RETRY_SECONDS
    while _active(marker, session):
        started = time.monotonic()
        worker = context.Process(target=_watch_worker, args=(config_path, session))
        try:
            try:
                worker.start()
            except (OSError, RuntimeError):
                pass
            else:
                worker.join()
                if worker.exitcode == 0:
                    return 0
        finally:
            worker.close()
        if time.monotonic() - started >= _MAX_WORKER_RETRY_SECONDS:
            delay = _WORKER_RETRY_SECONDS
        for _ in range(delay):
            if not _active(marker, session):
                return 0
            time.sleep(1)
        delay = min(2 * delay, _MAX_WORKER_RETRY_SECONDS)
    return 0


def _watch(library, config_path, alive, nas, isolated, enroller):
    bindings = {}
    config_stamp = None
    status_path = config_path.with_name(STATUS_NAME)
    previous_status = {}
    try:
        if stat.S_ISREG(status_path.lstat().st_mode):
            previous_status = read_json(status_path).get("reports", {})
    except (OSError, ValueError, RecursionError):
        pass
    while alive():
        try:
            info = config_path.lstat()
            if not stat.S_ISREG(info.st_mode):
                return 0
            stamp = _file_stamp(info)
            if stamp != config_stamp:
                config = library.config()
                reports = config.get("reports", {})
                bindings = _bindings(reports, bindings)
                nas.configure(reports)
                enroller.configure(config)
                config_stamp = stamp
        except (OSError, ValueError, AttributeError, TypeError, RecursionError):
            # A temporarily unavailable config must not authorize stale work.
            config_stamp = None

        signatures = {}
        if config_stamp is not None:
            for rid, state in bindings.items():
                if not alive():
                    return 0
                if time.monotonic() < state.retry_at:
                    continue
                try:
                    if state.root not in signatures:
                        signatures[state.root] = _signature(state.root, alive), inventory(state.root)
                    state.check(*signatures[state.root], library, rid, alive, isolated)
                except Exception as exc:
                    # One offline folder or conflicting sync must not stop the
                    # other reports, nor force a large import on every poll.
                    state.failed(exc)
            enroller.poll(time.monotonic())
            nas.poll()
            status = {rid: dict(last_scan_utc=s.last_scan_utc, last_success_utc=s.last_success_utc,
                                error=s.error) for rid, s in bindings.items() if s.last_scan_utc}
            nas.status(status)
            if status != previous_status and alive():
                try:
                    write(status_path, encode(dict(reports=status)))
                    previous_status = status
                except (OSError, ValueError):
                    pass
        for _ in range(_POLL_SECONDS):
            if not alive():
                return 0
            time.sleep(1)
    return 0
