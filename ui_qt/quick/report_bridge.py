"""Qt Quick controller for automatic reports across the analysis pages."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
from urllib.parse import quote

from PySide6.QtCore import QObject, Property, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from core.report.project import SyncConflict
from core.sample_folder import sample_root
from ui_qt.quick.report_library import ReportLibrary
from ui_qt.quick.report_links import ReportLinks
from ui_qt.quick.sample_reports import SampleReports


def _url(path):
    return QUrl.fromLocalFile(str(path)).toString() if path else ""


def nas_report_url(binding, device):
    website = binding.get("site_url")
    if not website:
        folder = Path(binding["directory"])
        if not folder.is_absolute() or folder.name != device:
            raise ValueError("Invalid linked NAS report directory.")
        return QUrl.fromLocalFile(str(folder / "index.html"))
    base = QUrl(website)
    if (not base.isValid() or base.scheme() not in {"http", "https"} or not base.host()
            or base.userInfo() or base.hasFragment()):
        raise ValueError("Invalid NAS report website address.")
    return QUrl.fromEncoded(bytes(base.toEncoded()) + b"#" + quote(device, safe="").encode("ascii"))


def report_html(info):
    """Only open a local HTML filename inside the linked report directory."""
    folder = Path(info["output"])
    name = info.get("legacy_html", info["device"] + " Report.html")
    if (not isinstance(name, str) or not re.fullmatch(r'[^/\\:\x00-\x1f]+\.html', name, re.I)
            or Path(name).name != name):
        raise ValueError("Invalid report HTML filename.")
    path = folder / name
    if path.is_symlink() or path.resolve() != folder.resolve() / name:
        raise ValueError("The report HTML file must stay in the linked folder.")
    return path


class ReportBridge(QObject):
    snapshotChanged = Signal()
    _finished = Signal(str, object, str)

    def __init__(self, owner, config_path):
        super().__init__(owner)
        self.owner = owner
        self.library = ReportLibrary(config_path)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dptk-report-build")
        self._finished.connect(self._accept, Qt.ConnectionType.QueuedConnection)
        self._active = None
        self._pending = 0
        self._closed = False
        self._unassigned = set()
        self._linking = 0
        self._deferred = []
        self._show_later = None
        self._startup_started = False
        self._startup_queue = []
        self._scanning = None
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._drain)
        self.editing = None
        self._state = {}
        self.registry = {}
        self.samples = SampleReports(self)
        self._reset("")

    @Property("QVariantMap", notify=snapshotChanged)
    def snapshot(self):
        info = self.registry.get(self._state.get("reportId"), {})
        return dict(self._state, busy=self._pending > 0, scanning=bool(self._startup_queue or self._scanning),
                    nasLinked=bool(info.get("nas")),
                    nasHtml=info.get("nas", {}).get("publish_html", True) is True)

    @Slot(result=str)
    def nasStatus(self):
        """Read only a small local status file, never touch the network on the GUI thread."""
        from core.report.project import read_json
        from core.report.watch import DISABLED_NAME, STATUS_NAME
        rid = self._state.get("reportId")
        info = self.registry.get(rid, {})
        if not info.get("nas"):
            return ""
        if not info.get("auto") or self.library.path.with_name(DISABLED_NAME).exists():
            return "NAS automatic updates are off."
        try:
            status = read_json(self.library.path.with_name(STATUS_NAME))["reports"][rid]["nas"]
            if status.get("running"):
                return "Publishing to NAS…"
            if status.get("error") == "ForeignReport":
                return "NAS already has a report of this sample. It was not replaced."
            if status.get("error"):
                return "NAS update failed. Check the share. DPTK will retry."
            if status.get("pending"):
                return "NAS update pending."
            if status.get("last_success_utc") and type(status.get("revision")) is int:
                if status.get("html_status") in {"failed", "skipped"}:
                    return f"NAS JSON published · revision {status['revision']} · HTML {status['html_status']}"
                return f"Last published to NAS · revision {status['revision']}"
        except (OSError, ValueError, AttributeError, TypeError, KeyError):
            pass
        return "Waiting for the NAS publisher."

    def startup(self):
        """Schedule one scan per enabled report, independently of the selected page."""
        if self._closed or self._startup_started:
            return
        self._startup_started = True
        self._startup_queue = [key for key, info in self._reports().items() if info["auto"]]
        self._drain()

    def _drain(self):
        if self._closed or self._pending:
            return
        if self._show_later is not None:
            root, self._show_later = self._show_later, None
            self.show(root)
        if self._pending or self._scanning is not None or not self._startup_queue:
            return
        # Queue only one background transaction at a time. Interactive requests
        # share the same writer and get their turn before the next scan.
        view = getattr(self.owner, "_report_view", None)
        for rid in self._startup_queue.copy():
            info = self.registry.get(rid)
            if not info or not info["auto"]:
                self._startup_queue.remove(rid)
                continue
            if ((self.editing and self.editing[0] == rid)
                    or (view and view.preview.is_relative_to(Path(info["output"])))):
                continue
            self._startup_queue.remove(rid)
            self._scanning = rid
            self._submit("startup", rid, {})
            return
        if self._startup_queue:
            # Resume after leaving a linked figure, including PL/DRR display sessions.
            self._retry.start(1000)

    def _reset(self, root):
        self._active = None
        base = Path(root).name
        guess = re.search(r"(?i)(?<![a-z0-9])YZ\d+(?=(?:MEGASWEEP)?(?![a-z0-9]))", base)
        self._state = dict(root=root, rootUrl=_url(root), output="", outputUrl="", title="", description="",
                           device=guess.group().upper() if guess else "", reportId="", auto=True, ready=False,
                           status="", error=False, points=[], mapUrl="", figures=[], reports=[])
        self._reports()
        self.snapshotChanged.emit()

    def _reports(self):
        try:
            reports = self.library.reports()
            self.registry = reports
            self._state["reports"] = [dict(label=f"{v['device']} · {v['title']}", id=k)
                                      for k, v in reports.items()]
            return reports
        except (OSError, KeyError, TypeError, ValueError) as exc:
            self._state.update(error=True, status=f"Cannot load report settings: {exc}")
            return {}

    def show(self, root):
        if self._pending:
            self._show_later = root
            return
        reports = self._reports()
        current = self._state["reportId"]
        match = next((k for k, r in reports.items() if root and Path(r["root"]) == Path(root)), "")
        target = match if root else current or next(iter(reports), "")
        if current in reports and root and Path(reports[current]["root"]) == Path(root):
            target = current
        if target:
            self._submit("select", target, {})
        else:
            self._reset(root)

    def auto_enabled(self, root):
        return any(info["auto"] and Path(info["root"]) == Path(root)
                   for info in self.registry.values())

    def target(self, root):
        if not root:
            return None
        matches = [r for r in self.registry.values() if Path(r["root"]) == Path(root)]
        if not matches:
            return None
        if len(matches) > 1 and self._active:
            return next((r for r in matches if r["output"] == str(self._active.folder)), matches[0])
        return next((r for r in matches if r["auto"]), matches[0])

    def exported(self, receipt):
        if receipt.request.workflow not in ("pl", "drr"):
            return
        self.outputs(receipt.request.folder, receipt.request.workflow, [v.path for v in receipt.outputs])

    def outputs(self, folder, workflow, paths, unattended=False):
        """Add exported results. An unattended save never replaces the figure that is being edited."""
        if not folder or not paths or self._closed:
            return
        if self._linking or self.samples.busy(folder):
            # An export may finish while the first history import is scanning.
            self._deferred.append((folder, workflow, tuple(paths), unattended))
            return
        root = sample_root(folder) if workflow == "drr" else Path(folder)
        reports = self.registry
        matches = [(k, r) for k, r in reports.items() if Path(r["root"]) == root]
        if not matches and workflow == "drr" and self.samples.consider(root):
            return  # The new report collects every saved result, this one included.
        if not matches and reports and root not in self._unassigned:
            self._unassigned.add(root)
            self.owner._message(f"No report linked for {root.name}. Use Link report… to choose a folder.")
        for key, info in matches:
            if info["auto"]:
                payload = {"workflow": workflow}
                if not unattended and self.editing and self.editing[:2] == (key, workflow):
                    payload["editing"] = self.editing[2]
                    self.editing = None
                self._submit("auto", key, payload, tuple(Path(v) for v in paths))

    def release(self, folder):
        """Repeat exports that finished while the report of this folder was being created."""
        if self._linking:
            return
        waiting = [item for item in self._deferred if str(item[0]) == folder]
        self._deferred = [item for item in self._deferred if str(item[0]) != folder]
        if any(Path(info["root"]) == Path(folder) for info in self.registry.values()):
            for item in waiting:
                self.outputs(*item)
        elif waiting:
            self.samples.consider(folder)

    def _submit(self, action, rid, payload, paths=None):
        if action == "startup":
            refresh_rows = self._active is not None and self._active.id == rid

            def scan():
                report, info, message = self.library.run(action, rid, payload)
                # Resolving many image paths on a synced drive can be slow.
                rows = self._figure_rows(report) if refresh_rows else None
                return report, info, message, rows

            future = self._executor.submit(scan)
        else:
            if action in {"save", "link"}:
                self._linking += 1
            self._pending += 1
            self._state.update(error=False, status="Updating report…")
            self.snapshotChanged.emit()
            if action == "nas-html":
                from core.report.nas import set_publish_html
                future = self._executor.submit(set_publish_html, self.library.path, rid, payload.get("enabled"))
            else:
                future = self._executor.submit(self.library.run, action, rid, payload, paths=paths)

        def done(task):
            try:
                result, error = task.result(), ""
            except SyncConflict as exc:
                result, error = exc, str(exc)
            except Exception as exc:
                result, error = None, str(exc) or type(exc).__name__
            if not self._closed:
                self._finished.emit(action, result, error)

        future.add_done_callback(done)

    def _links(self):
        if self.owner._report_links is None:
            self.owner._report_links = ReportLinks(self.owner, self.library.path)
        else:
            self.owner._report_links.reload()
        return self.owner._report_links

    def _failed(self, message):
        self._state.update(status=message, error=True)
        self.owner._message(f"Report · {message}")
        self.snapshotChanged.emit()

    @Slot(str, object, str)
    def _accept(self, action, result, error):
        if self._closed:
            return
        try:
            if action == "startup":
                self._scan_finished(result, error)
            else:
                self._accept_request(action, result, error)
        finally:
            self._drain()

    def _scan_finished(self, result, error):
        rid, self._scanning = self._scanning, None
        if error:
            self.owner._child_log("report", f"Startup scan skipped {rid}: {error}")
            if isinstance(result, SyncConflict):
                # Updates stay paused until the user acts. Do not leave this in the log only.
                device = self.registry.get(rid, {}).get("device", "")
                self.owner._message(f"Report · {device} · {error}")
        else:
            try:
                report, info, message, rows = result
                self._reports()
                if rows is not None and not self._pending and self._active and self._active.id == report.id:
                    self._active = report
                    self._state["figures"] = rows
                if message:
                    self.owner._child_log("report", f"{info['device']} · {message}")
                self._links()
            except (OSError, TypeError, KeyError, ValueError, RuntimeError) as exc:
                self.owner._child_log("report", f"Startup report refresh failed for {rid}: {exc}")
        self.snapshotChanged.emit()

    def _figure_rows(self, report):
        rows = []
        keys = self.library.config()["figures"]
        for row in report.arranged():
            thumb = report.image(row["versions"][-1]["src"]) if row["versions"] else None
            rows.append(dict(row, thumbnailUrl=_url(thumb), editable=report.token(row["id"]) in keys))
        return rows

    def _accept_request(self, action, result, error):
        self._pending -= 1
        if action in {"save", "link"}:
            self._linking -= 1
            self._reports()
            if not self._linking:
                deferred, self._deferred = self._deferred, []
                for item in deferred:
                    self.outputs(*item)
        if error:
            self._failed(error)
            return
        if action == "nas-html":
            self._state.update(status="NAS publishing preference saved.")
            self._reports()
            background = getattr(self.owner, "reportBackground", None)
            if background is not None:
                background.start()
            self.snapshotChanged.emit()
            return
        report, info, message = result
        try:
            self._reports()
            if action != "auto" or self._active and self._active.id == report.id:
                data = report.data
                rows = self._figure_rows(report)
                self._active = report
                self._state.update(info, ready=True, reportId=report.id, rootUrl=_url(info["root"]),
                                   outputUrl=_url(info["output"]), title=data["title"], description=data["description"],
                                   mapUrl=_url(report.image(data["map"])) if data["map"] else "",
                                   points=data["points"], figures=rows)
            status = message or f"{report.device} · {len(report.data['figures'])} figures · {report.html}"
            self._state.update(error=False, status=status)
            if action in {"save", "link"}:
                background = getattr(self.owner, "reportBackground", None)
                if background is not None:
                    background.start()
                self.owner._message(f"Report linked · {report.html}")
            if action in {"auto", "save", "link", "import", "refresh"}:
                self._links()
        except (OSError, TypeError, KeyError, ValueError) as exc:
            self._failed(str(exc))
            return
        self.snapshotChanged.emit()

    @Slot(str, "QVariantMap")
    def act(self, action, payload):
        if self._closed or (self._pending and action != "link"):
            return
        try:
            if action == "new":
                self._reset(self.owner._folder)
            elif action in {"open", "folder", "edit", "open-nas"}:
                if not self._active:
                    raise ValueError("Select a report first.")
                if action == "open-nas":
                    info = self.library.reports()[self._active.id]
                    if not QDesktopServices.openUrl(nas_report_url(info["nas"], self._active.device)):
                        raise ValueError("Cannot open the linked NAS report.")
                elif action == "edit":
                    token = self._active.token(payload["id"])
                    if token not in self.library.config()["figures"]:
                        raise ValueError("Import the local export and its settings to reconnect this figure.")
                    self._links().open(token)
                else:
                    path = report_html(self.registry[self._active.id]) if action == "open" else self._active.folder
                    available = path.is_file() if action == "open" else path.is_dir()
                    if not available or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                        raise ValueError("Cannot open the local report folder or HTML file.")
            else:
                for key in ("root", "output", "url"):
                    if key in payload:
                        url = QUrl(payload[key])
                        if url.isLocalFile():
                            payload[key] = url.toLocalFile()
                rid = payload["id"] if action == "select" else self._state["reportId"]
                self._submit(action, rid, payload)
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
            self._failed(str(exc))

    def close(self):
        self._closed = True
        self._retry.stop()
        self.samples.stop()
        self._startup_queue.clear()
        self._executor.shutdown(wait=True)
