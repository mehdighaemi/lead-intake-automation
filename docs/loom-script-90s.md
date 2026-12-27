# Loom demo script — 90 seconds (English, to be recorded by Mehdi)

> Script only — no recording exists yet. Record screen + face cam, show
> the demo terminal and the architecture diagram. Say the honest status
> line out loud; do not skip it. The animated `demo.mp4` is a separate
> explainer, not this recording.

**0:00–0:10 — Hook.**
"This is my Lead Intake Automation. Every form lead is accounted for —
stored once, answered as a duplicate, rejected with an audit trail, or
in the dead-letter queue. Nothing silently disappears."
*(Show cover / architecture diagram.)*

**0:10–0:35 — Live local demo.**
"Here is the runnable reference with mock Google Sheets and Telegram."
*(Run `python3 -m app.run_demo`.)*
"A new lead: validated, phone normalized — including Persian and Arabic
digits — stored as raw text so a formula-looking name can never become
a spreadsheet formula, and the team gets a Telegram alert with a
correlation ID. Same person again, different formatting: duplicate, not
a second row. Honeypot spam: rejected, with an audit row."

**0:35–0:58 — The engineering.**
"Three things employers ask about. One: duplicates — a SHA-256 dedupe
key on normalized email and phone, plus idempotency keys, so a retry
never double-stores. Two: failure — retries with backoff and jitter, a
DLQ with replay, an error workflow, daily report and hourly health
check. Three: security — header-auth webhook behind a small proxy, so
the browser never holds the secret."

**0:58–1:15 — Evidence.**
"Sixty-five local tests pass, including failure injection and a
240-lead load test. The n8n Code-node JavaScript is executed directly,
49 cases, and a verifier runs 372 checks on the workflow JSON."
*(Show test-report.md + workflow files.)*

**1:15–1:30 — Honest close.**
"Honest status: this is a reference implementation, contract-tested locally, not yet
live on a real sheet. Step one of a paid trial is importing it into
your n8n, connecting your form, sheet and Telegram, and running these
same cases live together. If that sounds useful, I would love to do it."
