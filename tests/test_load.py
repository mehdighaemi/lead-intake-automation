"""Light load test: 240 unique leads, 20 concurrent clients, local mocks.
This measures the reference implementation + mocks on this machine only;
it is NOT a production capacity claim for Google Sheets / Telegram."""
import statistics
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from tests.helpers import LEAD, Stack

REQUESTS, WORKERS = 240, 20
RESULTS: dict = {}


class LightLoad(unittest.TestCase):
    def test_unique_lead_throughput_and_latency(self):
        stack = Stack(rate_limit_per_minute=100_000)
        try:
            def submit(i):
                started = time.monotonic()
                status, body = stack.post_lead({
                    **LEAD, "email": f"load{i}@example.com",
                    "phone": f"+1555{i:07d}"[:13],
                    "message": f"Load test enquiry number {i}, please reply."})
                return status, body.get("status"), (time.monotonic() - started) * 1000

            started = time.monotonic()
            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                results = list(pool.map(submit, range(REQUESTS)))
            elapsed = time.monotonic() - started
            latencies = sorted(r[2] for r in results)
            def pct(p):
                return round(latencies[min(len(latencies) - 1, int(len(latencies) * p))], 1)
            RESULTS.update({
                "requests": REQUESTS, "workers": WORKERS,
                "accepted": sum(1 for r in results if r[1] == "accepted"),
                "errors": sum(1 for r in results if r[0] != 200),
                "elapsed_s": round(elapsed, 2),
                "requests_per_s": round(REQUESTS / elapsed, 1),
                "p50_ms": pct(0.50), "p95_ms": pct(0.95), "p99_ms": pct(0.99),
                "mean_ms": round(statistics.mean(latencies), 1),
            })
            print("LOAD", RESULTS)
            self.assertEqual(RESULTS["accepted"], REQUESTS)
            self.assertEqual(RESULTS["errors"], 0)
            self.assertEqual(len(stack.state()["tabs"]["Leads"]), REQUESTS)
            self.assertLess(RESULTS["p95_ms"], 2000)  # sanity bound, local mocks
        finally:
            stack.close()


if __name__ == "__main__":
    unittest.main()
