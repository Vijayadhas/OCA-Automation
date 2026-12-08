"""The web app: serves the chat page and a small JSON API. Standard library only.

  GET  /                      chat page
  GET  /api/status            AI mode, models
  POST /api/chat              {"session_id", "message"} -> reply, configuration, UCID
  GET  /api/ucids?q=          saved UCIDs (search)
  GET  /api/ucids/<ucid>      one saved UCID with its parts
  GET  /api/ucids/<ucid>.xlsx Excel download
  GET  /api/template.xlsx     Excel import template (the OCA automation's input workbook)
  GET  /api/template-simple.xlsx  one-sheet template, a column per field
  POST /api/import            body = .xlsx file -> results; results Excel at /api/imports/<id>.xlsx
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import threading
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from . import excel_io
from .ai import AIClient
from .catalog import Catalog
from .chat import ChatService
from .config import ROOT, Settings
from .store import Store

STATIC = ROOT / "static"
MAX_UPLOAD = 10 * 1024 * 1024
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class App:
    """Everything the request handler needs, built once from the settings."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.catalog = Catalog.load(settings.catalog_file)
        self.store = Store(settings.db_file, settings.ucid_style)
        self.ai = AIClient(settings, self.catalog)
        self.chat = ChatService(self.catalog, self.store, self.ai)
        settings.exports_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def status(self) -> dict[str, Any]:
        return {
            "ai": {"enabled": self.ai.enabled, "description": self.ai.describe()},
            "ucid_style": self.settings.ucid_style,
            "end_bom": {"default": bool(self.catalog.end_bom.get("default")), "growth_factor": self.catalog.end_bom.get("growth_factor")},
            "models": self.catalog.summary(),
        }

    def import_excel(self, data: bytes) -> dict[str, Any]:
        rows = excel_io.read_rows(data)
        results = excel_io.import_rows(rows, self.catalog, self.store)
        import_id = uuid.uuid4().hex[:12]
        (self.settings.exports_dir / f"import-{import_id}.xlsx").write_bytes(excel_io.results_workbook(results))
        created = sum(1 for r in results if r["ucid"])
        return {
            "import_id": import_id,
            "download": f"/api/imports/{import_id}.xlsx",
            "created": created,
            "failed": len(results) - created,
            "counts": {s: sum(1 for r in results if r["status"] == s) for s in ("Failed", "Unsupported", "Skipped")},
            "results": [{k: v for k, v in r.items() if k != "lines"} for r in results],
        }


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "UCID-POC/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:  # quieter console
            if not self.path.startswith("/api/status"):
                super().log_message(fmt, *args)

        # -- helpers --
        def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, data: Any, status: int = 200) -> None:
            self._send(status, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

        def _error(self, status: int, message: str) -> None:
            self._json({"error": message}, status)

        def _file(self, data: bytes, name: str) -> None:
            self._send(200, data, XLSX, {"Content-Disposition": f'attachment; filename="{name}"'})

        def _body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_UPLOAD:
                raise ValueError("The file is larger than 10 MB")
            return self.rfile.read(length) if length else b""

        # -- routes --
        def do_GET(self) -> None:  # noqa: N802
            try:
                self._get()
            except Exception as error:  # keep the server up whatever happens
                self._error(500, f"Server error: {error}")

        def do_POST(self) -> None:  # noqa: N802
            try:
                self._post()
            except ValueError as error:
                self._error(400, str(error))
            except Exception as error:
                self._error(500, f"Server error: {error}")

        def _get(self) -> None:
            url = urlparse(self.path)
            path = unquote(url.path)
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/static/"):
                return self._static(path[len("/static/"):])
            if path == "/api/status":
                return self._json(app.status())
            if path == "/api/template.xlsx":
                return self._file(excel_io.template(app.catalog), "OCA-Input-Template.xlsx")
            if path == "/api/template-simple.xlsx":
                return self._file(excel_io.simple_template(app.catalog), "ucid-simple-template.xlsx")
            if path == "/api/ucids":
                query = parse_qs(url.query).get("q", [""])[0]
                return self._json({"ucids": app.store.list(query)})
            match = re.fullmatch(r"/api/ucids/([A-Za-z0-9\-]+?)(\.xlsx)?", path)
            if match:
                saved = app.store.get(match.group(1))
                if not saved:
                    return self._error(404, f"UCID {match.group(1)} not found")
                if match.group(2):
                    return self._file(excel_io.ucid_workbook(saved), f"UCID-{saved['ucid']}.xlsx")
                return self._json(saved)
            match = re.fullmatch(r"/api/imports/([a-f0-9]{12})\.xlsx", path)
            if match:
                file = app.settings.exports_dir / f"import-{match.group(1)}.xlsx"
                if not file.is_file():
                    return self._error(404, "Import results not found")
                return self._file(file.read_bytes(), f"import-results-{match.group(1)}.xlsx")
            self._error(404, "Not found")

        def _post(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/chat":
                try:
                    data = json.loads(self._body() or b"{}")
                except json.JSONDecodeError as error:
                    raise ValueError("Body must be JSON") from error
                message = str(data.get("message") or "").strip()
                if not message:
                    raise ValueError("Empty message")
                return self._json(app.chat.handle(data.get("session_id"), message))
            if path == "/api/import":
                data = self._body()
                if not data:
                    raise ValueError("No file received")
                return self._json(app.import_excel(data))
            self._error(404, "Not found")

        def _static(self, name: str) -> None:
            file = (STATIC / name).resolve()
            if STATIC.resolve() not in file.parents or not file.is_file():
                return self._error(404, "Not found")
            kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            if kind.startswith("text/") or kind in ("application/javascript",):
                kind += "; charset=utf-8"
            self._send(200, file.read_bytes(), kind)

    return Handler


# Tried in order after POC_PORT when Windows refuses it (WinError 10013: port reserved by
# Hyper-V/WSL/Docker or blocked by security software) or another program uses it. 0 = any free port.
FALLBACK_PORTS = (8765, 8888, 5080, 9090, 0)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets two programs share a port silently; only reuse elsewhere.
    allow_reuse_address = os.name != "nt"


def create_server(settings: Settings, fallback_ports: tuple[int, ...] = FALLBACK_PORTS) -> tuple[ThreadingHTTPServer, App]:
    """The server on POC_PORT, or on the first fallback port Windows allows.
    `server.server_address[1]` is the port actually used."""
    app = App(settings)
    errors: list[str] = []
    for port in dict.fromkeys((settings.port, *fallback_ports)):
        try:
            return Server((settings.host, port), make_handler(app)), app
        except OSError as error:
            errors.append(f"{port}: {error}")
    app.store.close()
    raise OSError("No port could be opened (" + "; ".join(errors) + ")")
