"""Mock Google Sheets + Telegram servers with failure injection.

Run standalone:  python3 -m app.mocks --port 8791
Control plane (tests/demo only, never in production):
  POST /__control {"fail_next": {"sheets": 2, "telegram": 1},
                   "status": 503, "latency_ms": 0,
                   "drop_after_write": {"sheets": 1}}
  GET  /__state   -> tabs, telegram messages, attempt counters
  POST /__reset
`drop_after_write` simulates the nasty case: the write succeeds but the
response is lost, so the client retries -- append-or-update must not
create a second row.
"""
from __future__ import annotations

import argparse
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

TABS = ("Leads", "Rejected", "Duplicates", "Errors")


class MockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        with self.lock:
            self.tabs = {t: [] for t in TABS}
            self.telegram = []
            self.attempts = {"sheets": 0, "telegram": 0}
            self.fail_next = {"sheets": 0, "telegram": 0}
            self.drop_after_write = {"sheets": 0, "telegram": 0}
            self.fail_status = 503
            self.latency_ms = 0
            self.formula_evaluated = 0

    def gate(self, kind: str) -> int | None:
        """Return an HTTP status to fail with, or None to proceed."""
        with self.lock:
            self.attempts[kind] += 1
            latency = self.latency_ms
            if self.fail_next[kind] > 0:
                self.fail_next[kind] -= 1
                status = self.fail_status
            else:
                status = None
        if latency:
            time.sleep(latency / 1000)
        return status

    def should_drop(self, kind: str) -> bool:
        with self.lock:
            if self.drop_after_write[kind] > 0:
                self.drop_after_write[kind] -= 1
                return True
            return False


STATE = MockState()


def _store_row(tab: str, row: dict, value_input_option: str) -> None:
    # Demonstrates why RAW matters: USER_ENTERED would evaluate formulas.
    if value_input_option != "RAW":
        for value in row.values():
            if isinstance(value, str) and value.lstrip().startswith("="):
                STATE.formula_evaluated += 1
    STATE.tabs.setdefault(tab, []).append(dict(row))


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def log_message(self, *args):
        pass

    def _send(self, status: int, obj: dict):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if status == 429:
            self.send_header("Retry-After", "1")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # client timed out (failure-injection tests)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode())
        except (ValueError, UnicodeDecodeError):
            return {}

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            return self._send(200, {"ok": True})
        if parsed.path == "/__state":
            with STATE.lock:
                return self._send(200, {
                    "tabs": STATE.tabs, "telegram": STATE.telegram,
                    "attempts": STATE.attempts,
                    "formula_evaluated": STATE.formula_evaluated})
        if parsed.path.startswith("/sheets/"):
            status = STATE.gate("sheets")
            if status:
                return self._send(status, {"error": "injected_failure"})
            tab = parsed.path.split("/")[2]
            filters = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            with STATE.lock:
                rows = [dict(r) for r in STATE.tabs.get(tab, [])
                        if all(str(r.get(k, "")) == v for k, v in filters.items())]
            return self._send(200, {"rows": rows})
        return self._send(404, {"error": "not_found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        body = self._body()
        if parsed.path == "/__reset":
            STATE.reset()
            return self._send(200, {"ok": True})
        if parsed.path == "/__control":
            with STATE.lock:
                for kind in ("sheets", "telegram"):
                    if kind in body.get("fail_next", {}):
                        STATE.fail_next[kind] = int(body["fail_next"][kind])
                    if kind in body.get("drop_after_write", {}):
                        STATE.drop_after_write[kind] = int(body["drop_after_write"][kind])
                STATE.fail_status = int(body.get("status", STATE.fail_status))
                STATE.latency_ms = int(body.get("latency_ms", STATE.latency_ms))
            return self._send(200, {"ok": True})

        if parsed.path.startswith("/sheets/"):
            status = STATE.gate("sheets")
            if status:
                return self._send(status, {"error": "injected_failure"})
            parts = parsed.path.split("/")  # ['', 'sheets', tab, action]
            tab, action = parts[2], parts[3] if len(parts) > 3 else ""
            row, option = body.get("row", {}), body.get("value_input_option", "RAW")
            with STATE.lock:
                if action == "append":
                    _store_row(tab, row, option)
                    result = {"appended": True}
                elif action == "append-or-update":
                    match = body.get("match_column", "dedupe_key")
                    existing = next((r for r in STATE.tabs.setdefault(tab, [])
                                     if str(r.get(match)) == str(row.get(match))), None)
                    if existing is None:
                        _store_row(tab, row, option)
                        result = {"appended": True, "updated": False}
                    else:
                        existing.update(row)
                        result = {"appended": False, "updated": True}
                else:
                    return self._send(404, {"error": "unknown_action"})
            if STATE.should_drop("sheets"):
                return self._send(503, {"error": "response_lost_after_write"})
            return self._send(200, result)

        if parsed.path == "/telegram/sendMessage":
            status = STATE.gate("telegram")
            if status:
                return self._send(status, {"error": "injected_failure"})
            with STATE.lock:
                STATE.telegram.append({"chat_id": body.get("chat_id"),
                                       "text": body.get("text", ""),
                                       "parse_mode": body.get("parse_mode")})
            if STATE.should_drop("telegram"):
                return self._send(503, {"error": "response_lost_after_send"})
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "not_found"})


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


def serve(port: int = 0) -> ThreadingHTTPServer:
    server = _Server(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval":0.02}, daemon=True).start()
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8791)
    args = parser.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"mock Sheets+Telegram on http://127.0.0.1:{args.port}")
    srv.serve_forever()
