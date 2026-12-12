"""Minimal loopback HTTP miner implementing the Dummy (query * 2) contract."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable


class TemplateMinerServer:
    """Context-managed loopback HTTP server answering POST /dummy."""

    def __init__(self, solver: Callable[[int], int | None] | None = None) -> None:
        self._solver = solver or (lambda q: q * 2)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def endpoint(self) -> str:
        if self._server is None:
            raise RuntimeError("Miner server is not running")
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> TemplateMinerServer:
        solver = self._solver

        class _DaemonHTTPServer(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        class Handler(BaseHTTPRequestHandler):
            def _send_json(self, code: int, data: dict) -> None:
                raw = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802
                if self.path != "/dummy":
                    self.send_response(404)
                    self.end_headers()
                    return
                raw_len = self.headers.get("Content-Length", "0") or "0"
                try:
                    length = int(raw_len)
                except ValueError:
                    self._send_json(400, {"error": "invalid_content_length"})
                    return
                if length < 0 or length > 1024 * 1024:
                    self._send_json(400, {"error": "invalid_content_length"})
                    return
                body = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    payload = json.loads(body.decode("utf-8"))
                    q = int(payload["dummy_input"])
                except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                    self._send_json(400, {"error": "invalid_payload"})
                    return
                self._send_json(200, {"dummy_output": solver(q)})

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        self._server = _DaemonHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
