"""Webhook HTTP server for the reference implementation (stdlib only).

  POST /webhook/lead          header X-Lead-Secret, optional Idempotency-Key
  GET  /health                downstream checks + DLQ depth + metrics
  POST /internal/daily-report auth header; sends the report to Telegram
  GET  /internal/dlq          auth header; DLQ depth + stages (no payloads)

Config comes from environment variables -- see ../.env.example.
Run:  python3 -m app.server            (mocks expected on :8791 by default)
"""
from __future__ import annotations

import argparse
import hmac
import json
import socket
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .clients import SheetsClient, TelegramClient
from .core import Config, LeadService

MAX_BODY_BYTES = 64 * 1024


def config_from_env() -> Config:
    return Config(
        webhook_secret=os.environ.get("LEAD_WEBHOOK_SECRET", ""),
        default_country_code=os.environ.get("DEFAULT_COUNTRY_CODE", ""),
        duplicate_window_days=int(os.environ.get("DUPLICATE_WINDOW_DAYS", "0")),
        rate_limit_per_minute=int(os.environ.get("RATE_LIMIT_PER_MINUTE", "60")),
        downstream_timeout_s=float(os.environ.get("DOWNSTREAM_TIMEOUT_S", "5")),
        max_attempts=int(os.environ.get("MAX_ATTEMPTS", "3")),
        dlq_path=os.environ.get("DLQ_PATH", ""),
    )


def build_service(config: Config | None = None) -> LeadService:
    config = config or config_from_env()
    sheets = SheetsClient(os.environ.get("SHEETS_BASE_URL", "http://127.0.0.1:8791"),
                          config.downstream_timeout_s,
                          os.environ.get("SHEETS_API_KEY", ""))
    telegram = TelegramClient(os.environ.get("TELEGRAM_BASE_URL", "http://127.0.0.1:8791"),
                              os.environ.get("TELEGRAM_CHAT_ID", "REPLACE_ME"),
                              config.downstream_timeout_s)
    return LeadService(sheets, telegram, config)


def make_handler(service: LeadService):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        def log_message(self, *args):
            pass

        def _send(self, status: int, obj: dict):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self):
            secret = service.config.webhook_secret
            given = self.headers.get("X-Lead-Secret") or ""
            return bool(secret) and hmac.compare_digest(given, secret)

        def do_GET(self):
            if self.path == "/health":
                health = service.health()
                return self._send(200 if health["status"] == "ok" else 503, health)
            if self.path == "/internal/dlq":
                if not self._authorized():
                    return self._send(401, {"status": "unauthorized"})
                return self._send(200, {
                    "depth": len(service.dlq),
                    "stages": [e["stage"] for e in service.dlq.entries]})
            return self._send(404, {"status": "not_found"})

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._send(400, {"status": "rejected",
                                        "errors": ["invalid_content_length"]})
            if length < 0:
                return self._send(400, {"status": "rejected",
                                        "errors": ["invalid_content_length"]})
            if length > MAX_BODY_BYTES:
                return self._send(413, {"status": "payload_too_large"})
            raw = self.rfile.read(length) if length else b""
            if self.path == "/webhook/lead":
                try:
                    payload = json.loads(raw.decode() or "null")
                except (ValueError, UnicodeDecodeError):
                    return self._send(400, {"status": "rejected",
                                            "errors": ["invalid_json"]})
                outcome = service.process(
                    payload, headers=dict(self.headers.items()),
                    client_key=self.client_address[0])
                return self._send(outcome.http_status, outcome.body)
            if self.path == "/internal/daily-report":
                if not self._authorized():
                    return self._send(401, {"status": "unauthorized"})
                report = service.daily_report()
                service.telegram.send(report)
                return self._send(200, {"status": "sent", "report": report})
            return self._send(404, {"status": "not_found"})

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


def serve(service: LeadService, port: int = 0) -> ThreadingHTTPServer:
    server = _Server(("127.0.0.1", port), make_handler(service))
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval":0.02}, daemon=True).start()
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8787")))
    args = parser.parse_args()
    svc = build_service()
    if not svc.config.webhook_secret:
        raise SystemExit("Set LEAD_WEBHOOK_SECRET (no default secret).")
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(svc))
    print(f"lead webhook on http://127.0.0.1:{args.port}/webhook/lead")
    srv.serve_forever()
