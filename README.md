# Lead Intake Automation — every form lead stored once, alerted, or in the DLQ

![Cover](docs/cover.png)

**▶ [Watch the narrated demo](docs/demo.mp4)** — animated explainer with synthetic English voice-over and burned captions (not a screen recording, not a client result).

**Every lead is accounted for — stored once, answered duplicate, or routed to a response, an alert, or the DLQ.** An authenticated
form webhook that validates and normalizes submissions (including Persian /
Arabic digits), rejects spam with an audit trail, deduplicates
resubmissions idempotently, stores new leads in Google Sheets as RAW text
(anti formula-injection), alerts your team on Telegram with a correlation
ID, and routes failures to a retry, a dead-letter queue, or an ops
alert (with one stated exception: if Google Sheets itself is down, the
Sheets-hosted DLQ cannot capture either, and the caller's 503 retry is
the safety net) — plus a daily report and hourly health check.

![Architecture](docs/architecture.png)

| | |
|---|---|
| **What this is** | A production-style reference implementation: **3 n8n workflow JSON files (live import not yet tested)** (main intake 41 nodes, error+DLQ 16, ops 15), a **runnable local reference implementation** (Python standard library only) with Sheets/Telegram contract doubles servers and failure injection, architecture diagram, cover, and a 74-second narrated animated demo (`docs/demo.mp4`, English voice-over, burned captions + `demo.srt`/`demo.vtt` (WebVTT), −14 LUFS). |
| **Evidence (executed)** | **65/65 local tests pass** — 36 unit, 12 integration, 16 failure-mode, 1 light-load (240 unique leads, 20 concurrent clients, 0 errors, 159.4 req/s in the local test environment, p95 139.9 ms in the recorded run on this machine; `test-report.md` is regenerated on every run and is the source of truth — load numbers are machine-dependent). The n8n Code-node JavaScript from all three workflows is executed directly (outside n8n): **49/49 cases**, including a simulated two-cycle DLQ replay (row leaves `queued`, second cycle does not re-replay). `verify_workflow.py`: **372 static checks pass** (RAW writes, Header Auth, outcome routing, DLQ lifecycle wiring, no swallowed failures, formula-safe mappings, placeholders, connection integrity, Code-node syntax). |
| **Verification status** | No client, no production traffic, no business results. **Not yet imported into a live n8n and not live-tested with real Google Sheets / Telegram** — neither n8n nor Docker was available on the build machine (`which n8n` / `which docker` returned nothing), so everything above is contract-tested logic, and live import is step one of a paid trial. All credentials are `REPLACE_ME` placeholders; sample data is fictional. |
| **Paid trial** | I connect this to your form (via a small backend proxy), your sheet and your Telegram chat, confirm field mapping and dedupe rules, and run live submissions (new, duplicate, invalid, formula-looking, missing secret header) so you see real outcomes before any ongoing commitment. |

## Architecture

```
Form ──► Backend proxy ──► Auth webhook ──► Validate ──► Dedupe ──► Sheets (RAW) ──► Telegram
         (secret header,    (Header Auth)    normalize     SHA-256     append-or-     new + repeat
          captcha,                           honeypot      email|phone  update         alerts
          rate limit)                        link spam                                    │
                                                                                          ▼
Ops layer:  retry backoff+jitter · DLQ + replay · error workflow · daily report · hourly health
```

| Workflow | File | Role |
|---|---|---|
| 01 Main intake | `workflow/01-lead-automation-main.json` | Webhook → validate → outcome routing (429/413/400) → dedupe + idempotency-conflict lookup → Sheets → Telegram, explicit HTTP outcome per submission, DLQ writes on storage/notify/audit failure. |
| 02 Error + DLQ | `workflow/02-error-dlq.json` | Wired as the Error Workflow for 01/03: logs to `Errors` + `DLQ` (workflow-error rows written `dead`, never replayed), plain-text Telegram alert. DLQ replay branch (15-min schedule, backoff + deterministic-jitter planner, outcome classifier, post-replay row update matched on `dlq_id`) ships **disabled** — HTTP node + both update nodes — until the main webhook URL + header credential are configured and one replay is verified to mark its row `done`. |
| 03 Ops | `workflow/03-ops-daily-health.json` | Daily 09:00 UTC report (new / duplicates / rejected / errors / DLQ queued + dead / top sources) and hourly health check that alerts only on DLQ rows queued >1h, rows dead in the last 24h, or ≥5 errors/hour — silence means healthy. Report/alert send failures error into workflow 02 instead of being swallowed. |

The reference implementation in `app/` mirrors the same contract
(outcomes, error codes, dedupe key, payload hash, RAW rule, email/source/
link-spam rules) so the logic is executable and testable without any
account. Remaining known divergences are listed under Limitations.

```bash
python3 -m app.run_demo        # contract doubles + webhook + 5 fixture submissions
python3 -m tests.run_all       # 65 tests + report (test-report.md/.json)
python3 verify_workflow.py     # 372 static checks on the workflow JSON
node tests/run_code_nodes.js   # executes the real n8n Code-node JS (49 cases)
```

## Outcomes — one explicit answer per submission (n8n and reference)

| Outcome | HTTP | Stored | Notified | Body |
|---|---|---|---|---|
| Accepted | 200 | New `Leads` row | Yes | `{"status":"accepted","lead_id":"lead_…","correlation_id":"corr_…"}` |
| Accepted, notify failed | 200 | New `Leads` row | No — DLQ + `Errors` | `… "warning":"notification_failed"` |
| Duplicate | 200 | Full repeat in `Duplicates` | Repeat alert | `{"status":"duplicate","lead_id":…,"reason":…}` |
| Rejected | 400 | Audit row in `Rejected` | No | `{"status":"rejected","errors":["invalid_email",…]}` |
| Idempotency conflict | 409 | Nothing new | No | Same `Idempotency-Key`, different payload |
| Rate limited | 429 | Nothing | No | `retry_after_s` included; per-client bucket (proxy forwards `X-Forwarded-For`) |
| Unauthorized | 401 | Nothing | No | Missing/wrong secret header |
| Payload too large | 413 | Nothing | No | Reference: body > 64 KB. n8n: post-parse payload > 20k code points; the byte cap belongs to the proxy / n8n body-size config |
| Service unavailable | 503 | Unconfirmed — DLQ row | Ops alert attempted | `{"status":"service_unavailable","retryable":true}` — safe to retry |

## Validation & normalization

- **Phone, international-first:** separators stripped, `00` → `+`,
  **Persian (۰–۹), Arabic-Indic (٠–٩), Devanagari and fullwidth digits**
  converted to ASCII, 7–15 digits, negative/decimal numbers rejected.
  No country is ever guessed (`0912…` ≠ `+98912…`) unless
  `DEFAULT_COUNTRY_CODE` is configured for a single-country form.
- **Email:** lowercased, shape-checked (ASCII, ≤254 chars, local part ≤64,
  no leading/trailing/consecutive dots, no hyphen-edge domain labels,
  alphabetic TLD ≥2 — identical rule in n8n and Python). Plus-tags and
  Gmail dots are deliberately **not** folded.
- **Text:** Unicode NFC, whitespace collapsed, bidi/zero-width spoofing
  characters stripped, ZWNJ preserved (Persian orthography), lone UTF-16
  surrogates sanitized to U+FFFD instead of crashing, lengths counted in
  code points.
- **Anti-spam:** honeypot field (`website`), >2 links in the message,
  length caps, 20k-code-point payload guard. This is a basic layer —
  captcha + rate limiting belong at the edge proxy for public forms.
- **Correlation ID:** a caller `X-Correlation-Id` is honored only if it
  matches `^[A-Za-z0-9._-]{1,64}$`; anything else is replaced with a minted
  ID and never logged or echoed (no log injection / PII via header).
- Error codes: `invalid_payload`, `payload_too_large`, `invalid_type_<field>`,
  `missing_name/email/phone/message`, `invalid_name_length`, `invalid_email`,
  `invalid_phone`, `invalid_company_length`, `message_too_short/long`,
  `spam_honeypot`, `spam_like_too_many_links`, `rate_limited`,
  `invalid_idempotency_key`, `invalid_json` (reference server).

## Idempotency, dedupe — and the race note

```
dedupe_key = SHA-256(normalized_email + "|" + normalized_phone)
lead_id    = "lead_" + first 12 hex chars of dedupe_key
```

Resubmissions that map to the same key — exact retry, double click,
different email case, different phone formatting, `00` prefix, Persian
digits, different `source` — are answered `duplicate`, logged in full and
alerted, with **no second `Leads` row**. An optional client
`Idempotency-Key` header (8–128 chars) replays the first outcome for the
same normalized payload and returns `409` for a different normalized
payload under the same key — in n8n via a second filtered lookup on
`idempotency_key` plus the stored `payload_hash` column (SHA-256 of the
canonical normalized fields), in the reference via its in-memory store. A
malformed key is `400 invalid_idempotency_key` in both, never a silent
fallback; an absent key stores empty, not the dedupe key.

**Race note (stated plainly):** Google Sheets has no unique constraint and
the n8n path is lookup-then-write, so two *truly simultaneous* submissions
of the same lead could both pass the lookup. Append-or-update matched on
`dedupe_key` narrows the window (a retry after a lost response updates the
same row — tested) but cannot close it. The reference implementation
always locks on the `dedupe_key` (plus an inner lock on the
Idempotency-Key for same-key/different-payload calls), which closes the
race within one process (tested: 10 concurrent submissions with mixed
key/no-key presence → 1 accepted, 9 duplicate, 1 row; concurrent
same-key/different-payload → one 200, one 409). For a hard guarantee at volume, move dedupe to a
database/CRM with a unique index on `dedupe_key` — that is the first
roadmap item, not a hidden flaw.

## Storage: RAW + anti formula-injection

Every Sheets write uses cell format **RAW**, so values are stored as text
exactly as sent: `+15550102030` keeps its `+`, and a name of `=2+2` stays
text instead of becoming a live formula. Defence in depth: formula-looking
text (`=`, `+`, `-`, `@`, `|`, `%` prefixes) also gets an OWASP apostrophe
prefix in sheet-safe copies (`name_sheet`, `email_sheet`, `company_sheet`,
`message_sheet`, sheet-safe error text), and **every** Sheets append/update
on every tab — Leads, Duplicates, Rejected, Errors, DLQ — maps those
copies, so a later CSV/Excel export cannot evaluate it either (the
verifier asserts no user-text column maps a raw field). Validated phone
numbers are exempt (digits after `+` cannot be a formula). Confirm the apostrophe display behavior on your sheet during
the live trial; it can be switched off once RAW display is verified.

Tabs (header row = exactly these columns):

| Tab | Columns |
|---|---|
| `Leads` | `received_at, lead_id, name, email, phone, company, message, source, dedupe_key, status, correlation_id, idempotency_key, payload_hash` |
| `Rejected` | `received_at, name, email, phone, company, message, source, errors` |
| `Duplicates` | `received_at, lead_id, name, email, phone, company, message, source` |
| `Errors` | `received_at, workflow, node, error_message, execution_id` |
| `DLQ` | `queued_at, dlq_id, stage, correlation_id, lead_id, dedupe_key, idempotency_key, payload_json, error_message, attempts, status, last_attempt_at, last_error` |

`status` starts as `new`, so the sheet doubles as a lightweight pipeline
(`contacted`, `qualified`, …). Backfill `dedupe_key` on any pre-existing
rows or the filtered lookup will treat those people as new. Legacy DLQ
rows without `dlq_id` are skipped by the replay planner (health keeps
surfacing them) until a `dlq_id` is backfilled.

## Resilience design

| Mechanism | n8n workflows | Reference implementation |
|---|---|---|
| Retry | Sheets/Telegram nodes retry ×3, fixed 2 s (native n8n retry has no backoff/jitter setting) | Exponential backoff + **full jitter**, capped, honors `Retry-After` (429) |
| Timeout | Workflow execution timeout 120 s; replay HTTP node 10 s | Per-attempt downstream timeout (default 5 s, configurable) |
| Rate limit | Best-effort 60/min **per-client** in-workflow bucket (client from `X-Forwarded-For`/`X-Real-IP`/`X-Client-Id`, shared `unknown` bucket without a proxy header; per-instance, resets) → `429` + `retry_after_s`; edge proxy is the real control | Sliding-window limiter per client, `429` + `retry_after_s` |
| DLQ | `DLQ` tab rows (unique `dlq_id`) on storage/notify/audit failure; replay planner (backoff + deterministic jitter from `last_attempt_at`) → classifier → row update (`done`/`dead`/requeue, `attempts+1`, `last_attempt_at`, `last_error`), max 5 replay attempts then `dead` for a human; `workflow:error` rows written `dead`, never replayed | In-memory + optional JSONL file; depth/stages via authenticated `/internal/dlq` (payloads never exposed) |
| Circuit breaker | — (health workflow alerts instead) | Opens after repeated downstream failures, half-opens after cooldown |
| Logging | Structured PII-free JSON log line in Validate; error executions retained, success executions not | Structured JSON logs with `correlation_id`, outcome, latency — **no name/email/message in logs** (tested) |
| Health/alert | Hourly check: DLQ queued >1h, DLQ dead in last 24h, or ≥5 errors/h → Telegram alert | `GET /health` downstream checks + DLQ depth + metrics |
| Daily report | 09:00 UTC Telegram summary | `daily_report()` + authenticated endpoint |

Failure semantics are deliberate: storage failure → `503` + DLQ + ops
alert (caller retry is safe); Telegram failure after storage →
`accepted` + `notification_failed` + DLQ (caller must **not** resubmit);
duplicate/rejected audit failures and duplicate-alert failures queue DLQ
rows (`audit:duplicates`, `audit:rejected`, `telegram:duplicate`) instead
of being swallowed — no node uses `continueRegularOutput` except the
replay HTTP node, whose error items the classifier requeues. If a DLQ
append itself fails (the DLQ lives in Sheets, so a Sheets outage hits
capture too), an ops Telegram alert fires; if that also fails the
execution errors into the Error Workflow and the caller gets no success
answer, so retry is the safety net on every branch. Replay semantics by
stage: `sheets:storage` re-submits the lead; `telegram:notify` re-submits
and, the lead already being stored, sends the delayed new-lead alert
(marked as a replay, with a `Duplicates` audit row); `telegram:duplicate`
re-sends the repeat alert; `audit:*` retries the audit append (a 400 on
an `audit:rejected` replay marks the row `done`). Telegram has no
idempotency key, so a lost response can duplicate a notification — both
copies carry the same Lead ID and correlation ID (tested, not hidden).

## Security

- **Header Auth ships enabled.** Your backend proxy sends a long random
  secret header; a browser form cannot hold a secret, so
  browser → proxy → webhook is the supported shape (the proxy is also
  where captcha, CORS and edge rate limiting live).
- Without auth, anyone who learns the URL can inject fake leads and probe
  whether an email+phone pair exists via the duplicate answer. Removing
  it is an explicit trade-off, not the default.
- Telegram notifications contain lead PII by design — use a private
  chat/group; a redacted variant is a normal trial adjustment.
- DLQ rows contain the lead payload (replay needs it): protect the sheet /
  JSONL file like the lead data itself, purge after replay, set a
  retention period for `Rejected`/`Duplicates`.
- Workflow settings keep error executions only
  (`saveDataSuccessExecution: none`), so successful runs don't retain lead
  copies in n8n history. Confirm on your n8n version during the trial.
- No real credentials, chat IDs or personal data anywhere in this package.

## Activation checklist (≈15 minutes after accounts/proxy exist)

| Min | Step |
|---|---|
| 0–2 | Create the spreadsheet with the 5 tabs and exact header rows above (including `payload_hash`, `dlq_id`, `last_attempt_at`, `last_error`). Create a Telegram bot (@BotFather), add it to the target chat, note the chat ID. |
| 2–5 | In n8n, import `01`, `02`, `03` (⋯ → Import from File). Do **not** activate yet. Replace every `REPLACE_ME`: spreadsheet ID, Telegram chat ID, and select real credentials (Google Sheets OAuth, Telegram bot, header-auth secret). If import complains about the webhook ID or node IDs, delete/regenerate them and save. |
| 5–7 | In workflow 01 and 03: Settings → Error Workflow = `02 Error + DLQ`. Never point a workflow at itself. |
| 7–9 | Configure your backend proxy to POST JSON to the production webhook URL with the secret header, `X-Forwarded-For` (per-client rate bucket), a body-size byte cap, and `Idempotency-Key` if your form generates one. Set a generous caller timeout (30 s) and treat timeout as "unknown — retry is safe". |
| 9–12 | Activate 01 and 03. Send live tests: new lead (row + Telegram), same lead again (`duplicate`, no second row), same `Idempotency-Key` + different message (409), malformed `Idempotency-Key` (400), invalid email (400 + `Rejected` row), name `=2+2` and email `=cmd@example.com` (stored as text on every tab, phone keeps `+`), missing secret header (rejected), burst from one client (429) while another client still passes. |
| 12–14 | Force one failure (e.g. temporarily wrong chat ID in a copy) and confirm the `DLQ`/`Errors` row + ops alert. Check the daily-report workflow with a manual execution. |
| 14–15 | Decide retention for audit tabs, confirm who can open the sheet and n8n, and only then enable DLQ replay in 02 — HTTP node **and both Update DLQ Row nodes together** — after verifying one replayed row is marked `done` (not left `queued`) and creates no second `Leads` row. |

Local demo first (no accounts): `python3 -m app.run_demo` spins up contract double
Sheets/Telegram plus the webhook and runs the 5 fixture submissions
(accepted, duplicate, Persian-digit lead, formula-looking name, honeypot
spam), then prints health, the daily report and sheet row counts.

## Configuration (reference implementation)

Copy `.env.example`; no real secrets in the repo. Key variables:
`LEAD_WEBHOOK_SECRET`, `SHEETS_BASE_URL`, `TELEGRAM_BASE_URL`,
`TELEGRAM_CHAT_ID`, `DEFAULT_COUNTRY_CODE`, `DUPLICATE_WINDOW_DAYS`
(0 = duplicate forever; e.g. 90 treats an older match as a returning lead
and refreshes the row — note this overwrites the original message),
`RATE_LIMIT_PER_MINUTE`, `DOWNSTREAM_TIMEOUT_S`, `MAX_ATTEMPTS`,
`DLQ_PATH`, `PORT`.

## Limitations — live vs contract double, stated plainly

- **Contract-tested, not live-proven.** Logic, outcomes, retries, DLQ,
  concurrency and load are tested against local contract-faithful test doubles with failure
  injection (transient 503s, lost responses after write/send, latency
  timeouts). n8n import, real Google Sheets/Telegram behavior (RAW and
  filtered-lookup parameters taking effect, OAuth, Header Auth
  enforcement) and apostrophe display are **not** yet proven — they are
  the explicit live-trial checklist above.
- **Sheets dedupe race** under truly simultaneous submissions (see race
  note). Sequential duplicates are guaranteed.
- **Load numbers are local-contract double numbers**, not a Sheets/Telegram capacity
  claim. Sheets quotas make this a small-to-medium-volume design; plan a
  DB/CRM dedupe store beyond a few thousand rows or many submissions/min.
- **Phone/email checks are shape-only** — they don't prove the mailbox or
  number exists. Anti-spam is basic without edge captcha.
- **DLQ replay ships disabled** on purpose (HTTP + both update nodes);
  enabling it without the mark-`done` check could re-notify leads. The
  planner/classifier/update wiring is proven by the Code-node simulation
  and static verifier, not by a live n8n run — in particular the Sheets
  `update` operation matched on `dlq_id` and the HTTP node's
  full-response/neverError options need live confirmation.
- **Sheets-hosted DLQ outage correlation:** if Sheets is down, DLQ capture
  can fail with it; the ops alert + caller 503 retry are the safety net.
  A DLQ outside Sheets (queue/DB) is the production upgrade.
- **Known reference/n8n divergences:** 413 byte cap (reference) vs
  post-parse code-point guard (n8n); rate window sliding (reference) vs
  fixed minute bucket (n8n); reference idempotency store is in-memory
  (lost on restart, dedupe still protects the row); reference audit rows
  carry extra fields the contract double accepts. The reference Sheets/Telegram
  clients also expect a thin adapter API (`/sheets/{tab}/append` shape) —
  no such adapter ships; env vars alone do not connect it to real Google
  Sheets/Telegram.
- The demo video is an animated architecture explainer with synthetic
  narration — not a screen recording and not a client result. Narration and captions cite the current
  65-test count, matching the evidence table above.

## Roadmap

1. Live trial on real accounts (import, RAW/filter verification, auth,
   forced-failure DLQ check) and a live screen recording to replace the
   animated demo.
2. Dedupe store on a database/CRM with a unique `dedupe_key` index when
   volume or concurrency demands it; CRM sync instead of Sheets.
3. UTM/landing-page/consent fields, lead scoring or AI triage, Slack/email
   notification variants, redacted-notification mode.
4. Signed webhooks (HMAC + timestamp) and per-source API keys if multiple
   forms/partners feed the same intake.

## Files

| Path | Contents |
|---|---|
| `workflow/01-lead-automation-main.json` | Main intake (41 nodes) |
| `workflow/02-error-dlq.json` | Error workflow + DLQ replay lifecycle (16 nodes, replay + update nodes disabled) |
| `workflow/03-ops-daily-health.json` | Daily report + hourly health (15 nodes) |
| `app/core.py` | Validation, normalization, dedupe, retry/backoff/jitter, rate limit, circuit breaker, DLQ, service orchestration, daily report |
| `app/clients.py` | Sheets/Telegram HTTP clients (RAW, per-attempt timeout) |
| `app/contract doubles.py` | Mock Sheets+Telegram servers with failure injection |
| `app/server.py` | Webhook server (`/webhook/lead`, `/health`, `/internal/*`) |
| `app/run_demo.py` | One-command local demo |
| `tests/` | Unit / integration / failure / load suites + Code-node JS harness (executed directly) |
| `test-report.md` / `.json` | Executed test results with numbers |
| `verify_workflow.py` | 372 static checks on the workflow files |
| `fixtures/leads.json` | Demo submissions (fictional) |
| `.env.example` | Configuration template, no secrets |
| `docs/architecture.png` / `.svg` | Architecture diagram |
| `docs/cover.png` | Cover image |
| `docs/demo.mp4` / `demo.srt` / `demo.vtt` / `demo-script.md` | 74 s narrated animated demo + captions + script |
| `docs/ops-runbook.md` | What to do when an alert fires |
| `docs/sop-one-page.md` | One-page SOP: daily routine, breakage table, non-negotiable rules |
| `docs/loom-script-90s.md` | 90-second Loom demo script (to be recorded; no recording yet) |
| `docs/make-zapier-transfer.md` | Make/Zapier rebuild map — explicitly not live-tested |
| `docs/build_assets.py` | Regenerates diagram + cover (`--video` also rebuilds the demo; needs Pillow, ffmpeg and a TTS CLI via `TTS_CLI`) |
| `.gitignore` / `.github/workflows/tests.yml` | Secret/state exclusions + CI test workflow (not yet run on GitHub) |
| `prompt-log.md` | Asset provenance + SHA-256 |
