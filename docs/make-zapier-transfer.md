# Make / Zapier transfer map

> ⚠️ **Not live-tested.** A rebuild map from the n8n reference design,
> written from the platforms' documented module/action shapes. No Make
> scenario or Zap was built or run for this sample. Verify every step
> in the builder during a paid trial. The n8n version is the proven one.

| Pipeline stage | n8n (this sample) | Make | Zapier |
|---|---|---|---|
| Intake | Webhook, Header Auth | Custom webhook + filter on secret header | Webhooks by Zapier (Catch Hook) + Filter on secret header |
| Validate/normalize | Code node (JS) | Text functions + Tools; full phone/digit rules need a custom function or HTTP validator | Formatter + Code by Zapier (JS) for the full rule set |
| Anti-spam | Honeypot + link check in Code node | Router/filter on honeypot field + link count | Filter/Paths on honeypot + Formatter link count |
| Dedupe | Sheets lookup by `dedupe_key` (SHA-256) | Google Sheets "Search Rows" on dedupe key; hash via function/HTTP | Sheets "Lookup Spreadsheet Row"; hash via Code step |
| Store | Sheets append-or-update, RAW | Sheets Add/Update Row — verify RAW/value-input option per module | Sheets Create/Update Row — verify formula handling |
| Alert | Telegram Bot API HTTP | Telegram Bot "Send a Text Message" | Telegram "Send Message" (or Webhooks POST) |
| Error/DLQ | Error workflow + DLQ tab + replay branch | Error handler route → DLQ sheet row; scheduled scenario for replay | Error handling is thinner: DLQ row via Paths + scheduled Zap; replay = re-POST to intake |
| Ops | Daily report + hourly health workflows | Scheduled scenarios reading the tabs | Schedule by Zapier + Sheets lookup + Telegram |

**Known transfer risks (verify live):** RAW/formula-safe write
semantics, search-then-append race window (same caveat as n8n),
idempotency (no native key store — dedupe key lookup is the guard),
and DLQ replay marking. None of these were observed on Make/Zapier.
