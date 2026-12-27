# Test report (executed locally, mock Sheets/Telegram)

**65/65 tests passed** (0 failures, 0 errors).

| Suite | Passed | Total | Seconds |
|---|---|---|---|
| unit | 36 | 36 | 0.03 |
| integration | 12 | 12 | 0.37 |
| failure | 16 | 16 | 2.03 |
| load | 1 | 1 | 1.19 |

## Light load (local mocks, not a production capacity claim)

- 240 unique leads, 20 concurrent clients
- accepted 240, errors 0
- 205.7 req/s, p50 95.5 ms, p95 103.5 ms, p99 106.4 ms

n8n Code-node JavaScript executed directly: 49/49 code-node cases passed.

Environment: local mocks only; n8n/docker not available on this machine.
Live Google Sheets / Telegram / n8n import were NOT tested (no accounts, no n8n/docker on this machine).
