"""One-command local demo: mocks + webhook + fixture submissions.

  python3 -m app.run_demo
No accounts, no secrets, nothing leaves this machine.
"""
from __future__ import annotations

import json
import pathlib
import urllib.request

from . import mocks
from .clients import SheetsClient, TelegramClient
from .core import Config, LeadService
from .server import serve


def post(url: str, payload: dict, headers: dict) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def main() -> None:
    mock = mocks.serve(0)
    mock_url = f"http://127.0.0.1:{mock.server_address[1]}"
    config = Config(webhook_secret="demo-secret", retry_base_s=0.05)
    service = LeadService(SheetsClient(mock_url, 2), TelegramClient(mock_url, "demo-chat", 2), config)
    app = serve(service, 0)
    base = f"http://127.0.0.1:{app.server_address[1]}"
    fixtures = json.loads((pathlib.Path(__file__).parent.parent / "fixtures" / "leads.json")
                          .read_text(encoding="utf-8"))
    headers = {"X-Lead-Secret": "demo-secret"}
    for i, lead in enumerate(fixtures, 1):
        status, body = post(f"{base}/webhook/lead", lead, headers)
        print(f"[{i}] HTTP {status} -> {body}")
    print("\nHealth:", json.dumps(service.health(), indent=2))
    print("\n" + service.daily_report().replace("<b>", "").replace("</b>", ""))
    with urllib.request.urlopen(f"{mock_url}/__state", timeout=5) as resp:
        state = json.loads(resp.read())
    print("\nSheet rows:", {k: len(v) for k, v in state["tabs"].items()},
          "| Telegram messages:", len(state["telegram"]),
          "| formulas evaluated:", state["formula_evaluated"])
    app.shutdown(); mock.shutdown()


if __name__ == "__main__":
    main()
