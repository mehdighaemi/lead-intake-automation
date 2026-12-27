"""Shared test harness: real HTTP against mock Sheets/Telegram + webhook."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from app import mocks
from app.clients import SheetsClient, TelegramClient
from app.core import Config, LeadService
from app.server import serve

SECRET = "test-secret"
LEAD = {"name": "Alice Example", "email": "alice@example.com",
        "phone": "+1 555 010 2030", "company": "Example Co",
        "message": "Hello, I would like a quote for your service.",
        "source": "website-form"}


class Stack:
    def __init__(self, **config_overrides):
        mocks.STATE.reset()
        self.mock = mocks.serve(0)
        self.mock_url = f"http://127.0.0.1:{self.mock.server_address[1]}"
        defaults = dict(webhook_secret=SECRET, retry_base_s=0.02, retry_cap_s=0.2,
                        downstream_timeout_s=2.0, log_stdout=False)
        defaults.update(config_overrides)
        config = Config(**defaults)
        self.service = LeadService(
            SheetsClient(self.mock_url, config.downstream_timeout_s),
            TelegramClient(self.mock_url, "test-chat", config.downstream_timeout_s),
            config)
        self.app = serve(self.service, 0)
        self.base = f"http://127.0.0.1:{self.app.server_address[1]}"

    def close(self):
        self.app.shutdown()
        self.mock.shutdown()

    def post_lead(self, payload, headers=None, raw=None):
        return self._request("POST", "/webhook/lead", payload, headers, raw)

    def get(self, path, headers=None):
        return self._request("GET", path, None, headers)

    def control(self, body):
        req = urllib.request.Request(
            f"{self.mock_url}/__control", data=json.dumps(body).encode(),
            method="POST", headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()

    def state(self):
        with urllib.request.urlopen(f"{self.mock_url}/__state", timeout=5) as resp:
            return json.loads(resp.read())

    def _request(self, method, path, payload, headers, raw=None):
        data = raw if raw is not None else (
            json.dumps(payload).encode() if payload is not None else None)
        req = urllib.request.Request(
            f"{self.base}{path}", data=data, method=method,
            headers={"Content-Type": "application/json",
                     "X-Lead-Secret": SECRET, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")
