# Demo script (English narration, ~74 seconds)

The video is an animated architecture explainer built from this script —
not a screen recording of a live n8n canvas, and not a client result.
Captions are burned in and also shipped as `demo.srt`/`demo.vtt`.
Narration cites the current 65-test count (see README evidence table).

| # | Scene | Narration |
|---|---|---|
| 1 | The quiet failures | Every lead form fails in the same quiet ways. Duplicates. Typos. Spam. And notifications that never arrive. |
| 2 | Authenticated intake | This automation fixes the intake, end to end. A submission enters through an authenticated webhook. It is validated and normalized first, including international phone numbers and Persian or Arabic digits. |
| 3 | Anti-spam | Honeypot and link spam are rejected, with an audit trail. |
| 4 | Idempotency | Then comes idempotency. The same person, resubmitting with different formatting, is recognized as a duplicate, not a second row. |
| 5 | Storage + alert | New leads are stored in Google Sheets as raw text, so a formula-looking name can never become a formula. Your team gets a Telegram alert in seconds, with a correlation ID that traces the whole journey. |
| 6 | Failure handling | And when a service fails? Retries with backoff, a dead-letter queue, ops alerts, a daily report, and hourly health checks. Nothing vanishes silently. |
| 7 | Package + proof | It ships as three n8n workflow JSON files, live import not yet tested, plus a tested local reference implementation: sixty-five tests, including failure injection and load. Connect your form, sheet, and Telegram, and every lead lands exactly once, or tells you why not. |

On-screen labels: Auth webhook → Validate → Dedupe → Sheets RAW → Telegram,
with DLQ / daily report / health as the ops layer.
