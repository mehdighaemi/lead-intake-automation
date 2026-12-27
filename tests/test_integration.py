import unittest

from tests.helpers import LEAD, SECRET, Stack


class Integration(unittest.TestCase):
    def setUp(self):
        self.s = Stack()

    def tearDown(self):
        self.s.close()

    def test_new_lead_end_to_end(self):
        status, body = self.s.post_lead(LEAD)
        self.assertEqual((status, body["status"]), (200, "accepted"))
        state = self.s.state()
        self.assertEqual(len(state["tabs"]["Leads"]), 1)
        row = state["tabs"]["Leads"][0]
        self.assertEqual(row["phone"], "+15550102030")
        self.assertEqual(row["status"], "new")
        self.assertEqual(len(state["telegram"]), 1)
        self.assertIn("Alice Example", state["telegram"][0]["text"])
        self.assertTrue(body["correlation_id"].startswith("corr_"))

    def test_sequential_duplicate_no_second_row(self):
        self.s.post_lead(LEAD)
        status, body = self.s.post_lead(
            {**LEAD, "email": "ALICE@Example.COM", "phone": "+1 (555) 010-2030",
             "message": "Following up again, thank you.", "source": "google-ads"})
        self.assertEqual((status, body["status"]), (200, "duplicate"))
        state = self.s.state()
        self.assertEqual(len(state["tabs"]["Leads"]), 1)
        self.assertEqual(len(state["tabs"]["Duplicates"]), 1)
        self.assertEqual(len(state["telegram"]), 2)  # new + repeat alert

    def test_persian_digit_duplicate(self):
        self.s.post_lead({**LEAD, "email": "sara@example.com", "phone": "+989123456789"})
        _, body = self.s.post_lead({**LEAD, "email": "sara@example.com",
                                    "phone": "+۹۸ ۹۱۲ ۳۴۵ ۶۷۸۹"})
        self.assertEqual(body["status"], "duplicate")

    def test_invalid_lead_rejected_and_logged(self):
        status, body = self.s.post_lead({**LEAD, "email": "not-an-email"})
        self.assertEqual(status, 400)
        self.assertIn("invalid_email", body["errors"])
        state = self.s.state()
        self.assertEqual(len(state["tabs"]["Leads"]), 0)
        self.assertEqual(len(state["tabs"]["Rejected"]), 1)
        self.assertEqual(len(state["telegram"]), 0)

    def test_honeypot_spam_rejected(self):
        status, body = self.s.post_lead({**LEAD, "website": "http://spam.example"})
        self.assertEqual(status, 400)
        self.assertIn("spam_honeypot", body["errors"])

    def test_formula_input_stored_as_text(self):
        status, _ = self.s.post_lead({**LEAD, "name": "=2+2",
                                      "email": "formula@example.com"})
        self.assertEqual(status, 200)
        state = self.s.state()
        self.assertEqual(state["tabs"]["Leads"][0]["name"], "'=2+2")
        self.assertEqual(state["formula_evaluated"], 0)

    def test_same_email_different_phone_is_new_lead(self):
        self.s.post_lead(LEAD)
        _, body = self.s.post_lead({**LEAD, "phone": "+44 20 7946 0958"})
        self.assertEqual(body["status"], "accepted")
        self.assertEqual(len(self.s.state()["tabs"]["Leads"]), 2)

    def test_idempotency_key_replay(self):
        headers = {"Idempotency-Key": "form-submit-12345"}
        first = self.s.post_lead(LEAD, headers)
        second = self.s.post_lead(LEAD, headers)
        self.assertEqual(first[1]["lead_id"], second[1]["lead_id"])
        self.assertTrue(second[1].get("idempotent_replay"))
        self.assertEqual(len(self.s.state()["tabs"]["Leads"]), 1)
        self.assertEqual(len(self.s.state()["telegram"]), 1)

    def test_health_and_daily_report(self):
        self.s.post_lead(LEAD)
        self.s.post_lead(LEAD)  # duplicate
        status, health = self.s.get("/health")
        self.assertEqual((status, health["status"]), (200, "ok"))
        report = self.s.service.daily_report()
        self.assertIn("New leads: 1", report)
        self.assertIn("Duplicates: 1", report)
        self.assertIn("website-form: 1", report)

    def test_structured_logs_have_correlation_no_pii(self):
        self.s.post_lead(LEAD)
        logs = self.s.service.logs
        self.assertTrue(any(e["event"] == "lead_outcome" for e in logs))
        blob = str(logs)
        self.assertNotIn("alice@example.com", blob)
        self.assertNotIn("quote for your service", blob)


if __name__ == "__main__":
    unittest.main()


class AuditRegressions(unittest.TestCase):
    def setUp(self):
        self.s = Stack()

    def tearDown(self):
        self.s.close()

    def test_formula_email_prefixed_on_every_tab(self):
        lead = {**LEAD, "email": "=cmd@example.com"}
        status, _ = self.s.post_lead(lead)
        self.assertEqual(status, 200)
        self.s.post_lead(lead)  # duplicate -> Duplicates tab
        self.s.post_lead({**lead, "email": "=cmd@bad"})  # rejected tab
        tabs = self.s.state()["tabs"]
        self.assertEqual(tabs["Leads"][0]["email"], "'=cmd@example.com")
        self.assertEqual(tabs["Duplicates"][0]["email"], "'=cmd@example.com")
        self.assertTrue(tabs["Rejected"][0]["email"].startswith("'="))
        self.assertEqual(self.s.state()["formula_evaluated"], 0)

    def test_correlation_id_injection_replaced_not_logged(self):
        # Direct process() call: a real HTTP stack rejects the newline, but
        # the service must never log/echo an unsanitized caller ID either way.
        evil = "victim@example.com\nINJECTED " + "x" * 5000
        outcome = self.s.service.process(LEAD, headers={"x-correlation-id": evil, "x-lead-secret": SECRET})
        self.assertEqual(outcome.http_status, 200)
        self.assertNotIn("@", outcome.body["correlation_id"])
        self.assertLessEqual(len(outcome.body["correlation_id"]), 64)
        self.assertNotIn("victim@example.com", str(self.s.service.logs))
        self.assertNotIn("INJECTED", str(self.s.service.logs))
