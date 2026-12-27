# Ops runbook — Lead Intake Automation

## Signals and first actions

| Signal | Meaning | First action |
|---|---|---|
| Telegram "Lead workflow error" (plain text) | An execution failed outside the handled branches | Open the execution by ID in n8n; check the `DLQ` and `Errors` tabs for the same time. The DLQ row for this is written `dead` (a record, never replayed). Fix the cause before replaying anything. |
| Telegram "DLQ write FAILED" | The DLQ append itself failed — usually Sheets is down, and the DLQ lives in Sheets | Check Sheets/API status first. Until it recovers, caller retry (503 / resubmit) is the safety net; reconcile by correlation ID afterwards. |
| Health alert: DLQ queued >1h | Storage/notification/audit work is waiting past replay backoff | Read the `stage` column: `sheets:storage` = lead may not be stored (caller got 503 and may retry); `telegram:*` = lead is stored, only the alert failed; `audit:*` = audit append failed. Check `attempts`/`last_error`; replay only after the downstream is healthy. |
| Health alert: DLQ dead (24h) | Rows exhausted replay attempts or hit a non-retryable outcome (400/401/409/413) | Read `last_error` per row; fix the cause, then either handle manually or reset `status=queued, attempts=0` deliberately — never blindly. |
| Health alert: errors ≥ 5/hour | Something systemic (auth expiry, quota, outage) | Check Google/Telegram credential validity and quotas first; then n8n execution history. |
| Daily report shows 0 new leads | Either no traffic or intake is broken | Send a test submission through the proxy. If it fails, check webhook activation, header secret rotation, and proxy logs — in that order. |
| Duplicate alerts spike | Form double-submit bug or a retry storm upstream | Check `source` distribution in `Duplicates`; fix at the form/proxy, not by weakening dedupe. |

## DLQ replay procedure

1. Confirm the downstream (Sheets/Telegram) is healthy with a manual test.
2. Inspect queued rows: `dlq_id`, stage, attempts, `last_attempt_at`,
   `last_error`. Rows at 5 replay attempts are marked `dead` automatically.
   Legacy rows without `dlq_id` are skipped — backfill `dlq_id` first.
3. Replay is idempotent by design (same `Idempotency-Key` / dedupe key):
   a lead that actually stored returns `duplicate`, not a second row.
   A `telegram:notify` replay sends the delayed new-lead alert (marked as
   a replay) and writes a `Duplicates` audit row.
4. Enable the replay HTTP node and both Update DLQ Row nodes together,
   after verifying one row ends `done` (200), `dead` (400/401/409/413 or
   attempt cap), or requeued with `attempts+1` (429/5xx/network) — never
   left `queued` unchanged. Purge `done`/`dead` payloads per retention —
   they contain personal data.

## Stop conditions

- Stop replaying if duplicates appear in `Leads`: dedupe is not matching
  (check `dedupe_key` backfill and normalization config) — fix that first.
- Stop and rotate the secret header if unauthorized (401) attempts spike
  from unknown sources; the webhook URL may have leaked.
- Never point a workflow's Error Workflow at itself; never enable DLQ
  replay against a production webhook you have not test-replayed.

## Routine

- Weekly: glance at `Rejected`/`Duplicates` growth, prune per retention.
- Monthly: rotate the header secret, re-check sheet sharing (least
  privilege), confirm error-execution retention settings in n8n.
- After any n8n upgrade: re-run the live test set (new / duplicate / 409 / 429 /
  invalid / formula-looking / missing header / DLQ mark-done) before trusting the intake.
