"""Static verification of the three n8n workflow files (no n8n required).

Checks: JSON shape, connection targets exist, Header Auth on, RAW on every
Sheets write, retry policy on network nodes, placeholders only (no real
IDs/secrets), outcome routing (409/413/429/400), DLQ lifecycle wiring
(dlq_id + post-replay update + dead marking), no swallowed failures
(continueRegularOutput only on the replay HTTP node, whose error items the
classifier requeues), formula-safe (*_sheet) mappings on every tab,
plain-text error alert, and Code-node JavaScript syntax via `node --check`
when Node is present. This does NOT prove live import -- that needs a real
n8n instance. Behavioral Code-node tests live in tests/run_code_nodes.js.
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
FILES = sorted((ROOT / "workflow").glob("*.json"))
failures: list[str] = []
checks = 0


def check(cond: bool, message: str) -> None:
    global checks
    checks += 1
    print(("PASS " if cond else "FAIL ") + message)
    if not cond:
        failures.append(message)


def load(name: str) -> dict:
    return json.loads((ROOT / "workflow" / name).read_text(encoding="utf-8"))


def node(wf: dict, name: str) -> dict:
    return next(n for n in wf["nodes"] if n["name"] == name)


def targets(wf: dict, source: str, branch: int = 0) -> list[str]:
    return [t["node"] for t in wf["connections"][source]["main"][branch]]


USER_TEXT_COLUMNS = {"name", "email", "company", "message", "error_message",
                     "workflow", "node", "last_error"}
HTML_TELEGRAM_OK = {"Notify Telegram", "Notify Duplicate on Telegram",
                    "Send Daily Report", "Send Health Alert"}

all_text = ""
for path in FILES:
    text = path.read_text(encoding="utf-8")
    all_text += text
    wf = json.loads(text)
    names = [n["name"] for n in wf["nodes"]]
    check(len(names) == len(set(names)), f"{path.name}: node names unique ({len(names)})")
    for source, conns in wf["connections"].items():
        check(source in names, f"{path.name}: connection source '{source}' exists")
        for branch in conns["main"]:
            for target in branch:
                check(target["node"] in names,
                      f"{path.name}: '{source}' -> '{target['node']}' exists")
    for n in wf["nodes"]:
        params = n["parameters"]
        if n["type"] == "n8n-nodes-base.googleSheets" and \
                params.get("operation") in ("append", "appendOrUpdate", "update"):
            check(params["options"].get("cellFormat") == "RAW",
                  f"{path.name}: '{n['name']}' writes RAW")
            value = params["columns"]["value"]
            schema_ids = [c["id"] for c in params["columns"].get("schema", [])]
            check(schema_ids == list(value.keys()),
                  f"{path.name}: '{n['name']}' schema matches mapped columns")
            for column, expr in value.items():
                if column in USER_TEXT_COLUMNS and isinstance(expr, str) \
                        and expr.startswith("={{"):
                    check("_sheet" in expr or "[=+\\-@|%]" in expr,
                          f"{path.name}: '{n['name']}' column '{column}' is formula-safe")
        if n["type"] in ("n8n-nodes-base.googleSheets", "n8n-nodes-base.telegram"):
            check(n.get("retryOnFail") and n.get("maxTries") == 3,
                  f"{path.name}: '{n['name']}' retry x3")
        if n.get("onError") == "continueRegularOutput":
            check(n["name"].startswith("Replay to Main Webhook"),
                  f"{path.name}: '{n['name']}' does not swallow failures "
                  "(continueRegularOutput only on replay HTTP, classifier requeues)")
        if n["type"] == "n8n-nodes-base.telegram" and \
                params.get("additionalFields", {}).get("parse_mode") == "HTML":
            check(n["name"] in HTML_TELEGRAM_OK,
                  f"{path.name}: '{n['name']}' HTML parse mode only where text is escaped")
        creds = json.dumps(n.get("credentials", {}))
        check("REPLACE_ME" in creds or not n.get("credentials"),
              f"{path.name}: '{n['name']}' credentials are placeholders")

# ---- 01 main: outcomes, conflict, silent-failure routing ----
main = load("01-lead-automation-main.json")
webhook = next(n for n in main["nodes"] if n["type"] == "n8n-nodes-base.webhook")
check(webhook["parameters"]["authentication"] == "headerAuth", "main: Header Auth enabled")
validate = node(main, "Validate & Normalize")["parameters"]["jsCode"]
for token in ("correlation_id", "idempotency_key", "sheetSafe", "rate_limited",
              "spam_honeypot", "dedupeKey", "email_sheet", "payload_hash",
              "outcome", "retry_after_s", "clientKey", "x-forwarded-for",
              "invalid_idempotency_key", "payload_too_large", "replay_stage"):
    check(token in validate, f"main: Validate code contains {token}")
check("[A-Za-z0-9._-]{1,64}" in validate,
      "main: correlation ID shape/length validated before logging")
codes = {n["parameters"]["options"]["responseCode"]
         for n in main["nodes"] if n["name"].startswith("Respond")}
check({200, 400, 409, 413, 429, 503} <= codes,
      f"main: Respond codes cover 200/400/409/413/429/503 (got {sorted(codes)})")
check(all("correlation_id" in n["parameters"]["responseBody"]
          for n in main["nodes"] if n["name"].startswith("Respond")),
      "main: every Respond body carries correlation_id")
check(targets(main, "Is Rate Limited?") == ["Respond Rate Limited"]
      and targets(main, "Is Rate Limited?", 1) == ["Is Payload Too Large?"],
      "main: rate-limited outcome routes to 429 before validation audit")
check(targets(main, "Is Conflict?") == ["Respond Conflict"],
      "main: idempotency conflict routes to 409")
idem_read = node(main, "Read By Idempotency Key")
check("idempotency_key" in json.dumps(idem_read["parameters"])
      and "__none__" in json.dumps(idem_read["parameters"]),
      "main: idempotency lookup filtered, sentinel when no key supplied")
check("payload_hash" in node(main, "Check Duplicate")["parameters"]["jsCode"],
      "main: conflict check compares payload_hash")
for src, err_target in [
        ("Log Duplicate Attempt", "Log to DLQ (Duplicate Audit Failed)"),
        ("Notify Duplicate on Telegram", "Log to DLQ (Duplicate Notify Failed)"),
        ("Log Rejected Lead", "Log to DLQ (Rejected Audit Failed)"),
        ("Log to DLQ (Notify Failed)", "Alert Ops (DLQ Write Failed: Notify)"),
        ("Log to DLQ (Storage Failed)", "Alert Ops (DLQ Write Failed: Storage)"),
        ("Log to DLQ (Duplicate Audit Failed)", "Alert Ops (DLQ Write Failed: Duplicate)"),
        ("Log to DLQ (Rejected Audit Failed)", "Alert Ops (DLQ Write Failed: Rejected)")]:
    check(node(main, src).get("onError") == "continueErrorOutput"
          and targets(main, src, 1) == [err_target],
          f"main: '{src}' failure routes to '{err_target}', not swallowed")
for n in main["nodes"]:
    if n["name"].startswith("Log to DLQ"):
        cols = n["parameters"]["columns"]["value"]
        check({"dlq_id", "stage", "payload_json", "attempts", "status",
               "last_attempt_at", "last_error"} <= set(cols),
              f"main: '{n['name']}' writes full DLQ lifecycle columns")
        check(cols["status"] == "queued" and cols["attempts"] == "0",
              f"main: '{n['name']}' queued with 0 replay attempts")

# ---- 02 error + DLQ lifecycle ----
wf2 = load("02-error-dlq.json")
replay = next(n for n in wf2["nodes"] if "Replay to Main" in n["name"])
check(replay.get("disabled") is True, "02: DLQ replay HTTP node ships disabled")
check(replay["parameters"]["options"]["timeout"] == 10000, "02: replay timeout 10s")
resp_opts = replay["parameters"]["options"]["response"]["response"]
check(resp_opts.get("fullResponse") is True and resp_opts.get("neverError") is True,
      "02: replay HTTP returns status codes to the classifier (fullResponse+neverError)")
check("X-DLQ-Replay-Stage" in json.dumps(replay["parameters"]),
      "02: replay sends X-DLQ-Replay-Stage header")
for upd_name in ("Update DLQ Row (after replay)", "Update DLQ Row (mark dead)"):
    upd = node(wf2, upd_name)
    check(upd.get("disabled") is True, f"02: '{upd_name}' ships disabled with replay")
    check(upd["parameters"]["operation"] == "update"
          and upd["parameters"]["columns"]["matchingColumns"] == ["dlq_id"],
          f"02: '{upd_name}' updates matched on dlq_id")
    cols = upd["parameters"]["columns"]["value"]
    check({"status", "attempts", "last_attempt_at", "last_error"} <= set(cols),
          f"02: '{upd_name}' writes status/attempts/last_attempt_at/last_error")
check(targets(wf2, "Classify Replay Outcome") == ["Update Row?"]
      and targets(wf2, "Update Row?") == ["Update DLQ Row (after replay)"],
      "02: classify -> update wiring present (row leaves queued)")
check(targets(wf2, "Mark Dead?") == ["Update DLQ Row (mark dead)"],
      "02: dead-marking wiring present")
planner = node(wf2, "Plan DLQ Replay (backoff + jitter)")["parameters"]["jsCode"]
for token in ("REPLAYABLE", "last_attempt_at", "action", "dlq_id", "MAX_ATTEMPTS"):
    check(token in planner, f"02: planner contains {token}")
check("workflow:error" not in planner.split("REPLAYABLE = [")[1].split("]")[0],
      "02: workflow:error is not a replayable stage")
wf_err_dlq = node(wf2, "Log to DLQ (Workflow Error)")["parameters"]["columns"]["value"]
check(wf_err_dlq["status"] == "dead",
      "02: workflow:error DLQ rows written dead (never replayed)")
notify_err = node(wf2, "Notify Error on Telegram")
check("parse_mode" not in notify_err["parameters"].get("additionalFields", {}),
      "02: error Telegram alert is plain text (no HTML parse mode)")
check(notify_err.get("onError") is None,
      "02: error alert failure propagates (not swallowed)")

# ---- 03 ops ----
wf3 = load("03-ops-daily-health.json")
for send_name in ("Send Daily Report", "Send Health Alert"):
    check(node(wf3, send_name).get("onError") is None,
          f"03: '{send_name}' failure goes to Error Workflow, not swallowed")
health = node(wf3, "Evaluate Health")["parameters"]["jsCode"]
check("dlqStale" in health and "3600_000" in health,
      "03: health uses DLQ age threshold, not any-queued-row")

check(not re.search(r"\b\d{8,}:[A-Za-z0-9_-]{30,}\b", all_text),
      "no Telegram-bot-token-shaped secret anywhere")
check("REPLACE_ME_SPREADSHEET_ID" in all_text and "REPLACE_ME_TELEGRAM_CHAT_ID" in all_text,
      "spreadsheet/chat placeholders present")

# Code-node syntax via node --check (wrapped, since n8n code uses top-level return)
if shutil.which("node"):
    for path in FILES:
        wf = json.loads(path.read_text())
        for n in wf["nodes"]:
            if n["type"] == "n8n-nodes-base.code":
                wrapped = "async function __n8n(){\n" + n["parameters"]["jsCode"] + "\n}\n"
                with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
                    fh.write(wrapped)
                    tmp = fh.name
                proc = subprocess.run(["node", "--check", tmp],
                                      capture_output=True, text=True)
                check(proc.returncode == 0,
                      f"{path.name}: Code node '{n['name']}' syntax"
                      + ("" if proc.returncode == 0 else " :: " + proc.stderr[:200]))
else:
    print("SKIP node --check (Node.js not found)")

print(f"\n{checks} checks: "
      f"{'ALL CHECKS PASSED' if not failures else str(len(failures)) + ' FAILURES'}")
sys.exit(1 if failures else 0)
