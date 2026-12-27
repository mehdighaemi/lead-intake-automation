import threading
import time
import unittest

from tests.helpers import LEAD, SECRET, Stack


class FailureModes(unittest.TestCase):
    def setUp(self):
        self.s = Stack()

    def tearDown(self):
        self.s.close()

    def test_missing_or_wrong_secret_401(self):
        status, _ = self.s.post_lead(LEAD, {"X-Lead-Secret": "wrong"})
        self.assertEqual(status, 401)
        self.assertEqual(len(self.s.state()["tabs"]["Leads"]), 0)

    def test_invalid_json_400(self):
        status, body = self.s.post_lead(None, raw=b"{not json")
        self.assertEqual((status, body["errors"]), (400, ["invalid_json"]))

    def test_oversized_body_413(self):
        status, _ = self.s.post_lead(None, raw=b"x" * 70_000)
        self.assertEqual(status, 413)

    def test_sheets_transient_failure_recovers_via_retry(self):
        self.s.control({"fail_next": {"sheets": 2}, "status": 503})
        status, body = self.s.post_lead(LEAD)
        self.assertEqual((status, body["status"]), (200, "accepted"))
        self.assertGreaterEqual(self.s.state()["attempts"]["sheets"], 3)

    def test_sheets_down_503_dlq_and_safe_retry(self):
        self.s.control({"fail_next": {"sheets": 99}, "status": 503})
        status, body = self.s.post_lead(LEAD)
        self.assertEqual((status, body["status"]), (503, "service_unavailable"))
        self.assertTrue(body["retryable"])
        self.assertGreaterEqual(len(self.s.service.dlq), 1)
        # Caller retries after recovery: accepted exactly once.
        self.s.control({"fail_next": {"sheets": 0}})
        status, body = self.s.post_lead(LEAD)
        self.assertEqual((status, body["status"]), (200, "accepted"))
        self.assertEqual(len(self.s.state()["tabs"]["Leads"]), 1)

    def test_telegram_down_accepted_with_warning_and_dlq(self):
        self.s.control({"fail_next": {"telegram": 99}, "status": 502})
        status, body = self.s.post_lead(LEAD)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "accepted")
        self.assertEqual(body["warning"], "notification_failed")
        self.assertEqual(len(self.s.state()["tabs"]["Leads"]), 1)
        self.assertTrue(any(e["stage"] == "telegram:notify"
                            for e in self.s.service.dlq.entries))

    def test_lost_response_after_write_no_duplicate_row(self):
        # Sheets write succeeds but response is lost -> client retries ->
        # append-or-update on dedupe_key must update, not duplicate.
        self.s.control({"drop_after_write": {"sheets": 1}})
        # First sheets call is the lookup (no write); arm drop only affects
        # writes, so the append is the one that drops.
        status, body = self.s.post_lead(LEAD)
        self.assertEqual((status, body["status"]), (200, "accepted"))
        self.assertEqual(len(self.s.state()["tabs"]["Leads"]), 1)

    def test_lost_telegram_response_may_duplicate_notification(self):
        # Telegram has no idempotency key: documented, recognizable by Lead ID.
        self.s.control({"drop_after_write": {"telegram": 1}})
        status, body = self.s.post_lead(LEAD)
        self.assertEqual(body["status"], "accepted")
        texts = [m["text"] for m in self.s.state()["telegram"]]
        self.assertEqual(len(texts), 2)
        self.assertEqual(texts[0], texts[1])

    def test_idempotency_conflict_409(self):
        headers = {"Idempotency-Key": "submit-key-9999"}
        self.s.post_lead(LEAD, headers)
        status, body = self.s.post_lead({**LEAD, "message": "A different message entirely."},
                                        headers)
        self.assertEqual((status, body["status"]), (409, "idempotency_conflict"))

    def test_invalid_idempotency_key_400(self):
        status, body = self.s.post_lead(LEAD, {"Idempotency-Key": "x"})
        self.assertEqual(status, 400)
        self.assertIn("invalid_idempotency_key", body["errors"])

    def test_concurrent_same_lead_one_row(self):
        results = []
        def submit():
            results.append(self.s.post_lead(LEAD)[1]["status"])
        threads = [threading.Thread(target=submit) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results.count("accepted"), 1)
        self.assertEqual(results.count("duplicate"), 9)
        self.assertEqual(len(self.s.state()["tabs"]["Leads"]), 1)

    def test_rate_limit_429(self):
        stack = Stack(rate_limit_per_minute=3)
        try:
            codes = [stack.post_lead({**LEAD, "email": f"u{i}@example.com",
                                      "phone": f"+1555010203{i}"})[0]
                     for i in range(5)]
            self.assertIn(429, codes)
        finally:
            stack.close()

    def test_downstream_timeout_503(self):
        stack = Stack(downstream_timeout_s=0.2, max_attempts=2)
        try:
            stack.control({"latency_ms": 800})
            status, body = stack.post_lead(LEAD)
            self.assertEqual((status, body["status"]), (503, "service_unavailable"))
        finally:
            stack.control({"latency_ms": 0})
            stack.close()

    def test_dlq_endpoint_requires_auth_and_hides_payloads(self):
        self.s.control({"fail_next": {"telegram": 99}, "status": 502})
        self.s.post_lead(LEAD)
        status, body = self.s.get("/internal/dlq")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(body["depth"], 1)
        self.assertNotIn("alice@example.com", str(body))
        status, _ = self.s.get("/internal/dlq", {"X-Lead-Secret": "nope"})
        self.assertEqual(status, 401)
        self.assertNotEqual(SECRET, "nope")


if __name__ == "__main__":
    unittest.main()


class MixedKeyRace(unittest.TestCase):
    def setUp(self):
        self.s = Stack()

    def tearDown(self):
        self.s.close()

    def _slow_lookup(self):
        orig_read = self.s.service.sheets.read
        def slow(tab, filters):
            time.sleep(0.05)  # widen the lookup-then-write window
            return orig_read(tab, filters)
        self.s.service.sheets.read = slow

    def test_concurrent_mixed_idempotency_key_presence(self):
        # Regression: locking on "idempotency_key or dedupe_key" let mixed
        # key/no-key submissions of one lead both be accepted.
        self._slow_lookup()
        results = []
        def submit(i):
            headers = {"Idempotency-Key": "mixed-key-12345"} if i % 2 else None
            results.append(self.s.post_lead(LEAD, headers)[1])
        threads = [threading.Thread(target=submit, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        # Exactly one real acceptance. Keyed retries replay that first
        # outcome (status accepted + idempotent_replay); unkeyed retries
        # are duplicates. Nobody else is accepted as new.
        fresh = [b for b in results
                 if b["status"] == "accepted" and not b.get("idempotent_replay")]
        self.assertEqual(len(fresh), 1, results)
        self.assertTrue(all(b["status"] in ("accepted", "duplicate")
                            for b in results), results)
        self.assertEqual(len(self.s.state()["tabs"]["Leads"]), 1)

    def test_concurrent_same_key_different_payload_one_conflict(self):
        self._slow_lookup()
        results = []
        def submit(msg):
            status, _ = self.s.post_lead(
                {**LEAD, "message": msg}, {"Idempotency-Key": "race-key-9999"})
            results.append(status)
        threads = [threading.Thread(target=submit, args=(m,)) for m in
                   ("First message, please quote.", "Second, different message.")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), [200, 409], results)
        self.assertEqual(len(self.s.state()["tabs"]["Leads"]), 1)
