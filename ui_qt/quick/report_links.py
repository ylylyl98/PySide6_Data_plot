"""Opt-in handoff from offline reports to an already running Quick app.

Only local configuration maps opaque identifiers to exports. Nothing received
from the browser is interpreted as a path, argument, URL or display setting.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
import threading

from PySide6.QtCore import QObject, Signal, Slot, Qt


def configuration_path():
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DPTK" / "report-links.json"


def _read(path):
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(config, dict) or not isinstance(config.get("port"), int)
            or not 1024 <= config["port"] <= 65535 or not isinstance(config.get("figures"), dict)):
        raise ValueError("Invalid local report configuration.")
    return config


# Only visual settings travel with the preview. Never store the local link
# token, paths, measurement values or full UI state in the shared PNG.
_VIEW_KEY = "DPTK.Views"
_VIEW_LIMIT = 10
_FIELDS = ("xlim", "ylim", "cmap", "log_scale", "center_zero", "clip_outliers",
           "split_scale", "vmin", "vmax", "png_width_scale")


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
    return {key: values[key] for key in _FIELDS}


def _preview(item):
    preview = Path(item["preview"])
    if (preview.suffix.lower() != ".png" or not preview.parent.name.lower().endswith(".assets")
            or preview.resolve() == Path(item["png"]).resolve() or preview.is_symlink()):
        raise ValueError("The report preview location is invalid.")
    return preview


def _digest(path):
    return sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _load_view(preview, record, cube, params):
    from io import BytesIO
    from PIL import Image
    from core.pptx_figure_edit import figure_params

    identity = [record.png_path.name, cube._quick_pl_signatures[0][-1],
                cube._ppt_metadata_signatures[str(record.metadata_path.resolve())]]
    source = sha256(json.dumps(identity).encode()).hexdigest()
    original = (_settings(params),)
    if not preview.exists():
        return params, ReportView(preview, None, source, original)
    data = preview.read_bytes()
    digest = sha256(data).hexdigest()
    # Earlier releases published an exact copy of the numbered HTML export.
    with Image.open(BytesIO(data)) as image:
        raw = image.info.get(_VIEW_KEY)
    if raw is None and digest == _digest(record.png_path):
        return params, ReportView(preview, digest, source, original)
    if not isinstance(raw, str) or len(raw) > 65536:
        raise ValueError("The report PNG has no DPTK display settings. Check the link before saving.")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or payload.get("version") != 1 or payload.get("source") != source:
        raise ValueError("The report PNG belongs to another data version. Check its source before saving.")
    views = payload.get("views")
    if (not isinstance(views, list) or not 1 <= len(views) <= _VIEW_LIMIT + 1
            or any(not isinstance(view, dict) or set(view) != set(_FIELDS) for view in views)):
        raise ValueError("Invalid DPTK report display history.")
    params = figure_params(replace(record, plot={**record.plot, **views[-1]}))
    return params, ReportView(preview, digest, source, tuple(views))


def load_link(path, token):
    from core.pptx_figure_edit import experiment_root, load_figure
    from core.pptx_figure_index import FigureIndex
    item = _read(path)["figures"][token]
    png = Path(item["png"]).resolve(strict=True)
    index = FigureIndex(experiment_root(png))
    records = index.find_png(png, metadata_path=png.with_suffix(".metadata.json"))
    if len(records) != 1 or records[0].workflow not in {"pl", "drr"}:
        raise ValueError("This report figure needs its original DAT and display metadata.")
    record, cube, params = load_figure(records[0])
    params, view = _load_view(_preview(item), record, cube, params)
    return record, cube, params, None, token, view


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
    views = (*view.views[-_VIEW_LIMIT:], settings)
    text = json.dumps(dict(version=1, source=view.source, views=views),
                      separators=(",", ":"), allow_nan=False)
    if len(text) > 65536:
        raise ValueError("The report display history is too large.")
    preview = view.preview
    preview.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".dptk-", dir=preview.parent) as folder:
        staged = Path(folder) / preview.name
        _save_heatmap_png(staged, cube, params, drr=record.workflow == "drr", png_title=title,
                          png_metadata={_VIEW_KEY: text})
        updated = replace(view, digest=_digest(staged), views=views)
        validate()
        staged.replace(preview)
    return updated


def _listen(port, tokens, dispatch):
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
                    or token not in tokens):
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
        tokens = {key.encode("ascii") for key in config["figures"] if re.fullmatch("[a-f0-9]{64}", key)}
        self.requested.connect(self.open, Qt.ConnectionType.QueuedConnection)
        self.server = _listen(config["port"], tokens, self.requested.emit)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.1,),
                                       name="dptk-report", daemon=True)
        self.thread.start()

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
        owner._submit("ppt-load", lambda: load_link(self.path, token))

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
