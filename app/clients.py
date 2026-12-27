"""HTTP clients for Sheets-shaped and Telegram-shaped APIs (stdlib only).

Point SHEETS_BASE_URL / TELEGRAM_BASE_URL at the local mocks for the demo,
or at a thin adapter in production. Every call has a per-attempt timeout;
retry/backoff/jitter lives in core.RetryPolicy, not here.
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .core import DownstreamError

RETRYABLE = {408, 425, 429, 500, 502, 503, 504}


def _request(method: str, url: str, body: dict | None, timeout: float,
             headers: dict | None = None) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        raise DownstreamError(
            f"HTTP {exc.code} from {urllib.parse.urlparse(url).path}",
            status=exc.code, retryable=exc.code in RETRYABLE,
            retry_after=float(retry_after) if retry_after and retry_after.isdigit() else None,
        ) from exc
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as exc:
        raise DownstreamError(f"network/timeout: {exc}", retryable=True) from exc


class SheetsClient:
    """valueInputOption is always RAW: values are stored as text exactly as
    sent, so '+1555...' keeps its '+' and '=2+2' never becomes a formula."""

    def __init__(self, base_url: str, timeout_s: float = 5.0, api_key: str = ""):
        self.base, self.timeout = base_url.rstrip("/"), timeout_s
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    def read(self, tab: str, filters: dict) -> list[dict]:
        qs = urllib.parse.urlencode(filters)
        out = _request("GET", f"{self.base}/sheets/{tab}?{qs}", None,
                       self.timeout, self.headers)
        return out.get("rows", [])

    def append(self, tab: str, row: dict) -> dict:
        return _request("POST", f"{self.base}/sheets/{tab}/append",
                        {"row": row, "value_input_option": "RAW"},
                        self.timeout, self.headers)

    def append_or_update(self, tab: str, row: dict, match_column: str) -> dict:
        return _request("POST", f"{self.base}/sheets/{tab}/append-or-update",
                        {"row": row, "match_column": match_column,
                         "value_input_option": "RAW"},
                        self.timeout, self.headers)

    def ping(self) -> bool:
        return bool(_request("GET", f"{self.base}/health", None,
                             min(self.timeout, 2.0), self.headers).get("ok"))


class TelegramClient:
    def __init__(self, base_url: str, chat_id: str, timeout_s: float = 5.0):
        self.base, self.chat_id, self.timeout = base_url.rstrip("/"), chat_id, timeout_s

    def send(self, text: str) -> dict:
        return _request("POST", f"{self.base}/telegram/sendMessage",
                        {"chat_id": self.chat_id, "text": text,
                         "parse_mode": "HTML", "disable_web_page_preview": True},
                        self.timeout)

    def ping(self) -> bool:
        return bool(_request("GET", f"{self.base}/health", None,
                             min(self.timeout, 2.0)).get("ok"))
