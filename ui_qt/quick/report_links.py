"""Opt-in handoff from offline reports to an already running Quick app.

Only local configuration maps opaque identifiers to exports. Nothing received
from the browser is interpreted as a path, argument, URL or display setting.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import re
import tempfile
import threading

from PySide6.QtCore import QObject, Signal, Slot, Qt

from core.report.library import configuration_path, read_configuration as _read
from core.report.view_settings import FIELDS, VIEW_KEY, VIEW_LIMIT, read_views, view_source


@dataclass(frozen=True)
class ReportView:
    preview: Path
    digest: str | None
    source: str
    views: tuple[dict, ...]


def _settings(params):
    if params.right_axis is not None or params.y_axis_log:
        raise ValueError("HTML reports cannot restore a secondary or logarithmic Y axis.")
    values = asdict(params)
    for key in ("xlim", "ylim"):
        values[key] = list(values[key])
    return {key: values[key] for key in FIELDS}


def _preview(item):
    if "report_id" in item:
        from ui_qt.quick.report_library import binding_report
        return binding_report(item)[1]
    preview = Path(item["preview"])
    if (preview.suffix.lower() != ".png" or not preview.parent.name.lower().endswith(".assets")
            or preview.resolve() == Path(item["png"]).resolve() or preview.is_symlink()):
        raise ValueError("The report preview location is invalid.")
    return preview


def _digest(path):
    return sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _load_view(preview, record, cube, params, item):
    from core.pptx_figure_edit import figure_params

    identity = [record.png_path.name, cube._quick_pl_signatures[0][-1],
                cube._ppt_metadata_signatures[str(record.metadata_path.resolve())]]
    if "report_id" in item:
        # Shared metadata can legitimately grow as other views are added.
        # Bind to this figure and its numerical content across such additions.
        if identity[1] != item["dat_sha256"] or _digest(record.png_path) != item["png_sha256"]:
            raise ValueError("The exported data or figure changed. Reconnect it from Report.")
        source = view_source(item["report_id"], item["figure_id"], identity[1])
    else:
        source = sha256(json.dumps(identity).encode()).hexdigest()
    original = (_settings(params),)
    if not preview.exists():
        if "report_id" in item:
            raise ValueError("The report preview is missing. Wait for the entire folder to sync.")
        return params, ReportView(preview, None, source, original)
    data = preview.read_bytes()
    digest = sha256(data).hexdigest()
    if "report_id" in item and digest != preview.stem:
        raise ValueError("The synced report image changed. Check the report folder.")
    # Earlier releases published an exact copy of the numbered HTML export.
    views = read_views(data, source)
    if views is None:
        if digest == _digest(record.png_path):
            return params, ReportView(preview, digest, source, original)
        raise ValueError("The report PNG has no DPTK display settings. Check the link before saving.")
    params = figure_params(replace(record, plot={**record.plot, **views[-1]}))
    return params, ReportView(preview, digest, source, views)


def load_link(path, token):
    from core.pptx_figure_edit import experiment_root, load_figure
    from core.pptx_figure_index import FigureIndex
    item = _read(path)["figures"][token]
    png = Path(item["png"]).resolve(strict=True)
    index = FigureIndex(experiment_root(png))
    records = index.find_png(png, metadata_path=item.get("metadata", png.with_suffix(".metadata.json")))
    if len(records) != 1 or records[0].workflow not in {"pl", "drr"}:
        raise ValueError("This report figure needs its original DAT and display metadata.")
    record, cube, params = load_figure(records[0])
    params, view = _load_view(_preview(item), record, cube, params, item)
    return record, cube, params, None, token, view


def prepare_workflow(path, token):
    """Validate a local export and reconstruct its native analysis off the GUI thread."""
    from core.report.catalog import _inside
    from ui_qt.quick.report_library import binding_report

    config = _read(path)
    item = config["figures"][token]
    kind = item["kind"]
    if kind in {"cmp", "power"}:
        from ui_qt.quick.report_channels import prepare
    elif kind in {"mcd", "mcd_peak_shift"}:
        from ui_qt.quick.report_mcd import prepare
    elif kind in {"shg", "megasweep"}:
        from ui_qt.quick.report_scans import prepare
    else:
        raise ValueError("Unsupported local report workflow.")
    info = config["reports"][item["report_id"]]
    root = Path(info["root"]).resolve(strict=True)
    artifact, meta = Path(item["artifact"]), Path(item["metadata"])
    expected = item["dat_sha256"] if kind == "mcd_peak_shift" else item["png_sha256"]
    if (not _inside(artifact, root) or not _inside(meta, root) or _digest(artifact) != expected
            or _digest(meta) != item["metadata_sha256"]):
        raise ValueError("The original export or settings changed. Reconnect the local report.")
    report, image = binding_report(item)
    if (report.folder != Path(info["output"]) or image.stem != item["png_sha256"]
            or _digest(image) != image.stem or report.token(item["figure_id"]) != token):
        raise ValueError("The report version changed. Sync the folder and reconnect the local result.")
    apply = prepare(root, artifact, meta, kind)
    if (_read(path)["figures"].get(token) != item or _digest(meta) != item["metadata_sha256"]
            or _digest(artifact) != expected):
        raise ValueError("Report changed during loading. Reopen the figure.")
    return kind, report.id, item["figure_id"], apply


def save_report_view(path, token, record, cube, view, params):
    """Atomically publish pixels and history together, leaving the source export intact."""
    from ui_qt.quick.pl_workflow import verify_signatures

    def validate():
        item = _read(path)["figures"][token]
        if (Path(item["png"]).resolve() != record.png_path.resolve() or _preview(item) != view.preview
                or _digest(view.preview) != view.digest):
            raise ValueError("The report link or plot changed. Reopen it before saving.")
        verify_signatures(cube._quick_pl_signatures)
        metadata = record.metadata_path.resolve()
        data = metadata.read_bytes()
        if sha256(data).hexdigest() != cube._ppt_metadata_signatures[str(metadata)]:
            raise ValueError("The figure metadata changed. Reopen the plot before saving.")
        return data

    metadata = validate()
    settings = _settings(params)
    if settings == view.views[-1]:
        return view
    from core.export import _save_heatmap_png
    from core.pptx_figure_edit import figure_params
    # Confirm the edited view can be restored before replacing a working preview.
    figure_params(replace(record, plot={**record.plot, **settings}))
    payload = json.loads(metadata.decode("utf-8-sig"))
    figure = payload.get("figures", {}).get(record.png_path.name, {})
    title = figure.get("display_title", payload.get("display_title"))
    views = (*view.views[-VIEW_LIMIT:], settings)
    text = json.dumps(dict(version=1, source=view.source, views=views),
                      separators=(",", ":"), allow_nan=False)
    if len(text) > 65536:
        raise ValueError("The report display history is too large.")
    preview = view.preview
    preview.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".dptk-", dir=preview.parent) as folder:
        staged = Path(folder) / preview.name
        _save_heatmap_png(staged, cube, params, drr=record.workflow == "drr", png_title=title,
                          png_metadata={VIEW_KEY: text})
        updated = replace(view, digest=_digest(staged), views=views)
        validate()
        item = _read(path)["figures"][token]
        if "report_id" in item:
            from ui_qt.quick.report_library import publish_edit
            preview_data = (cube, params, title) if record.workflow == "drr" else None
            published = publish_edit(path, item, view, staged, validate, drr=preview_data)
            return replace(updated, preview=published)
        staged.replace(preview)
    return updated


def _listen(port, allowed, dispatch):
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        timeout = 1

        def log_message(self, *args):
            pass

        def _valid(self):
            return (self.path == "/open" and self.headers.get_all("Origin") == ["null"]
                    and self.headers.get_all("Host") == [f"127.0.0.1:{port}"])

        def _reply(self, status):
            self.send_response_only(status)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            if status < 300:
                self.send_header("Access-Control-Allow-Origin", "null")
                self.send_header("Access-Control-Allow-Methods", "POST")
                self.send_header("Access-Control-Allow-Private-Network", "true")
            self.end_headers()

        def do_OPTIONS(self):
            self._reply(204 if self._valid() and
                        self.headers.get("Access-Control-Request-Method") == "POST" else 403)

        def do_POST(self):
            size = self.headers.get("Content-Length", "")
            if ("Transfer-Encoding" in self.headers or not re.fullmatch("[0-9]{1,4}", size)
                    or self.headers.get_all("Content-Length") != [size]):
                return self._reply(403)
            # Consume small rejected requests too. Closing a socket with unread
            # data can discard the HTTP status on Windows.
            token = self.rfile.read(int(size))
            if (size != "64" or not self._valid() or self.headers.get_content_type() != "text/plain"
                    or not allowed(token)):
                return self._reply(403)
            dispatch(token.decode("ascii"))
            self._reply(202)

    class Server(HTTPServer):
        allow_reuse_address = False

    return Server(("127.0.0.1", port), Handler)


class ReportLinks(QObject):
    requested = Signal(str)

    def __init__(self, owner, path):
        super().__init__(owner)
        self.owner = owner
        self.path = path
        config = _read(path)
        self.reload()
        self.requested.connect(self.open, Qt.ConnectionType.QueuedConnection)
        self.server = _listen(config["port"], self._allowed, self.requested.emit)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.1,),
                                       name="dptk-report", daemon=True)
        self.thread.start()

    def _stamp(self):
        info = self.path.stat()
        return info.st_ino, info.st_size, info.st_mtime_ns

    def _allowed(self, token):
        # The background publisher can enroll a new figure while DPTK is
        # running. Check for a changed allowlist only on an actual open request.
        try:
            if self._stamp() != self._loaded:
                self.reload()
            return token in self.tokens
        except (OSError, ValueError):
            return False

    def reload(self):
        stamp = self._stamp()
        keys = _read(self.path)["figures"]
        self.workflows = {key for key, binding in keys.items() if isinstance(binding, dict) and binding.get("kind")}
        self.tokens = {key.encode("ascii") for key in keys if re.fullmatch("[a-f0-9]{64}", key)}
        self._loaded = stamp

    @Slot(str)
    def open(self, token):
        owner = self.owner
        if owner._closed:
            return
        owner.pptActivateRequested.emit()
        if (owner.snapshot["busy"] or owner._background_open or owner._review_switching()
                or owner._bn_controller and owner._bn_controller.running):
            owner._message("Finish the current operation, then double-click the report plot again.")
            return
        if token in self.workflows:
            owner._submit("report-load", lambda: prepare_workflow(self.path, token))
        else:
            owner._submit("ppt-load", lambda: load_link(self.path, token))

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
