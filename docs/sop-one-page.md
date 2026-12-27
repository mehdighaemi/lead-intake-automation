# SOP — Lead Intake Automation (one page)

**Purpose:** every form submission is validated, deduplicated, stored
once in Google Sheets (RAW, formula-safe), alerted on Telegram, or
routed to rejection/DLQ with an audit trail. Reference implementation; contract-
tested locally, not live-tested. Full detail: `docs/ops-runbook.md`.

## Daily (5 min)
1. Read the daily report: new / duplicate / rejected / DLQ counts.
2. Check DLQ depth: queued rows replay every 15 min once enabled;
   investigate any row older than 1 hour or `dead`.
3. Glance at `Rejected` growth — a spike means spam wave or a form bug.

## When something breaks
| Symptom | Likely cause | Action |
|---|---|---|
| 503s + DLQ growing | Sheets/Telegram outage or revoked credential | Check provider + credential; caller retry is the safety net; do not hand-add rows meanwhile (duplicates) |
| "DLQ write FAILED" alert | Sheets itself is down (DLQ lives there) | Wait for Sheets; reconcile by correlation ID after recovery |
| Duplicate alerts spike | Form double-submit / retry storm | Fix at form/proxy; never weaken dedupe |
| 401 spike from unknown sources | Webhook URL/secret leaked | Rotate the header secret immediately |
| 0 new leads in report | No traffic or broken intake | Test submission via proxy; check webhook activation, secret, proxy logs |

## Rules that must not be "simplified" away
- Sheets writes stay RAW; formula-looking text is stored inert.
- Dedupe key + idempotency key on every intake; replay returns
  `duplicate`, never a second row.
- Secret only in the proxy + n8n credential, never in the browser form.
- DLQ replay nodes stay disabled until one row is verified `done`.
- Any validation/dedupe change ships with a test run attached
  (`python3 -m tests.run_all`, `node tests/run_code_nodes.js`,
  `python3 verify_workflow.py`).

## Escalation
Pipeline owner → `Errors`/`DLQ` tabs + correlation ID in structured
logs before touching nodes. Monthly: rotate secret, review sheet
sharing (least privilege), prune per retention.
