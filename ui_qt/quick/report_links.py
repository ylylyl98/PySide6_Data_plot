"""Opt-in handoff from offline reports to an already running Quick app.

Only local configuration maps opaque identifiers to exports. Nothing received
from the browser is interpreted as a path, argument, URL or display setting.
"""
from __future__ import annotations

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


def _replace(path, data):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load_link(path, token):
    from core.pptx_figure_edit import experiment_root, load_figure
    from core.pptx_figure_index import FigureIndex
    item = _read(path)["figures"][token]
    png = Path(item["png"]).resolve(strict=True)
    index = FigureIndex(experiment_root(png))
    records = index.find_png(png, metadata_path=png.with_suffix(".metadata.json"))
    if len(records) != 1 or records[0].workflow not in {"pl", "drr"}:
        raise ValueError("This report figure needs its original DAT and display metadata.")
    return (*load_figure(records[0]), None, token)


def publish_edit(path, token, previous, updated):
    """Only an explicit App save may advance the link and its display copy."""
    config = _read(path)
    item = config["figures"][token]
    if Path(item["png"]).resolve() != previous.png_path.resolve():
        raise ValueError("The report link changed. Reopen the figure before editing again.")
    preview = Path(item["preview"])
    if preview.suffix.lower() != ".png" or not preview.parent.name.lower().endswith(".assets"):
        raise ValueError("The report preview location is invalid.")
    preview.parent.mkdir(exist_ok=True)
    item["png"] = str(updated.png_path)
    _replace(preview, updated.png_path.read_bytes())
    _replace(path, json.dumps(config, ensure_ascii=False, indent=2).encode("utf-8"))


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
