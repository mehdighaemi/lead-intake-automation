import unittest

from app.core import (Config, RateLimiter, RetryPolicy, DownstreamError,
                      normalize_digits, normalize_phone, sanitize_cell,
                      slugify_source, telegram_text, validate_payload)

BASE = {"name": "Alice Example", "email": "alice@example.com",
        "phone": "+1 555 010 2030", "message": "Hello, I would like a quote."}


def check(**over):
    return validate_payload({**BASE, **over}, Config())


class DigitsAndPhone(unittest.TestCase):
    def test_persian_digits(self):
        self.assertEqual(normalize_digits("۰۱۲۳۴۵۶۷۸۹"), "0123456789")

    def test_arabic_indic_digits(self):
        self.assertEqual(normalize_digits("٠١٢٣٤٥٦٧٨٩"), "0123456789")

    def test_devanagari_and_fullwidth(self):
        self.assertEqual(normalize_digits("०१२३４５"), "012345")

    def test_intl_formats_converge(self):
        for raw in ("+1 555 010 2030", "+1 (555) 010-2030", "001 555 010 2030",
                    "+1.555.010.2030"):
            self.assertEqual(normalize_phone(raw), ("+15550102030", None), raw)

    def test_persian_phone(self):
        self.assertEqual(normalize_phone("+۹۸ ۹۱۲ ۳۴۵ ۶۷۸۹"), ("+989123456789", None))

    def test_negative_phone_rejected(self):
        self.assertEqual(normalize_phone(-15550102030)[1], "invalid_phone")
        self.assertEqual(normalize_phone("-15550102030")[1], "invalid_phone")

    def test_decimal_phone_rejected(self):
        self.assertEqual(normalize_phone("1234567.89")[1], "invalid_phone")
        self.assertEqual(normalize_phone(1234567.89)[1], "invalid_type_phone")

    def test_integer_phone_accepted(self):
        self.assertEqual(normalize_phone(15550102030), ("15550102030", None))

    def test_too_short_and_too_long(self):
        self.assertEqual(normalize_phone("+12345")[1], "invalid_phone")
        self.assertEqual(normalize_phone("+" + "1" * 16)[1], "invalid_phone")

    def test_default_country_code(self):
        self.assertEqual(normalize_phone("09123456789", "98"), ("+989123456789", None))
        self.assertEqual(normalize_phone("09123456789"), ("09123456789", None))


class Validation(unittest.TestCase):
    def test_valid_baseline(self):
        r = check()
        self.assertTrue(r.valid, r.errors)
        self.assertEqual(r.lead["phone"], "+15550102030")

    def test_email_lowercased_and_dedupe_stable(self):
        a, b = check(), check(email="ALICE@Example.COM", phone="+1(555)010-2030")
        self.assertEqual(a.lead["dedupe_key"], b.lead["dedupe_key"])
        self.assertEqual(a.lead["lead_id"], b.lead["lead_id"])

    def test_missing_fields(self):
        r = validate_payload({}, Config())
        for code in ("missing_name", "missing_email", "missing_phone", "missing_message"):
            self.assertIn(code, r.errors)

    def test_non_object_payload(self):
        self.assertEqual(validate_payload([1, 2], Config()).errors, ["invalid_payload"])
        self.assertEqual(validate_payload(None, Config()).errors, ["invalid_payload"])

    def test_wrong_types(self):
        r = check(name=42, email=["a@b.com"], message={"x": 1})
        for code in ("invalid_type_name", "invalid_type_email", "invalid_type_message"):
            self.assertIn(code, r.errors)

    def test_invalid_emails(self):
        for email in ("alice", "alice@", "@example.com", "a b@example.com", "a@example"):
            self.assertIn("invalid_email", check(email=email).errors, email)

    def test_message_bounds(self):
        self.assertIn("message_too_short", check(message="hi").errors)
        self.assertIn("message_too_long", check(message="x" * 1001).errors)
        self.assertTrue(check(message="x" * 1000).valid)

    def test_honeypot_variants(self):
        for value in ("http://spam", 1, True, ["x"], {"x": 1}):
            self.assertIn("spam_honeypot", check(website=value).errors, repr(value))
        for value in ("", "  ", None, False, 0):
            self.assertNotIn("spam_honeypot", check(website=value).errors, repr(value))

    def test_link_spam(self):
        msg = "see http://a.example and www.b.example and c.example.com now"
        self.assertIn("spam_like_too_many_links", check(message=msg).errors)
        self.assertTrue(check(message="see http://a.example please").valid)

    def test_unicode_and_zwnj_preserved(self):
        r = check(name="سارا احمدی", message="سلام، برای مشاوره پیام می‌دهم.")
        self.assertTrue(r.valid, r.errors)
        self.assertIn("سارا", r.lead["name"])
        # Exact ZWNJ (U+200C) preservation, matching the n8n Validate node.
        r = check(message="سلام، می‌خواهم مشاوره بگیرم.")
        self.assertIn("می\u200cخواهم", r.lead["message"])

    def test_bidi_and_zero_width_stripped(self):
        r = check(name="Al\u202eice\u200b Example")
        self.assertNotIn("\u202e", r.lead["name"])
        self.assertNotIn("\u200b", r.lead["name"])

    def test_lone_surrogate_sanitized_not_crash(self):
        r = check(name="Al\ud800ice Example", email="al\ud800ice@example.com")
        self.assertIn("invalid_email", r.errors)
        self.assertIn("\ufffd", r.lead["name"])

    def test_source_slug(self):
        self.assertEqual(slugify_source("Google Ads! 2026"), "google-ads-2026")
        self.assertEqual(check(source="").lead["source"], "unknown")
        # Same rule as n8n: underscores kept, 50-char cap.
        self.assertTrue(slugify_source("Google_Ads! " + "x" * 80)
                        .startswith("google_ads-"))
        self.assertEqual(len(slugify_source("Google_Ads! " + "x" * 80)), 50)

    def test_email_shape_parity_with_n8n(self):
        for email in ("..a@b.com", "a..b@c.com", "a@-b.com", "a@b.c", "a@b-.com"):
            self.assertIn("invalid_email", check(email=email).errors, email)
        self.assertTrue(check(email="first.last+tag@sub.example.co").valid)

    def test_payload_hash_canonical(self):
        a = check()
        b = check(email="ALICE@Example.COM", phone="+1 (555) 010-2030")
        self.assertEqual(a.lead["payload_hash"], b.lead["payload_hash"])
        c = check(message="A different message entirely.")
        self.assertNotEqual(a.lead["payload_hash"], c.lead["payload_hash"])

    def test_oversized_payload(self):
        r = check(company="x" * 21000)
        self.assertIn("payload_too_large", r.errors)


class FormulaInjection(unittest.TestCase):
    def test_dangerous_prefixes_escaped(self):
        for value in ("=2+2", "+2+2", "-2+2", "@SUM(A1)", "=IMPORTXML(x)", "  =2+2"):
            self.assertTrue(sanitize_cell(value, "name").lstrip().startswith("'"), value)

    def test_phone_plus_preserved(self):
        self.assertEqual(sanitize_cell("+15550102030", "phone"), "+15550102030")

    def test_normal_text_untouched(self):
        self.assertEqual(sanitize_cell("Alice Example", "name"), "Alice Example")

    def test_can_be_disabled_when_raw_display_verified(self):
        self.assertEqual(sanitize_cell("=2+2", "name", enabled=False), "=2+2")


class TelegramText(unittest.TestCase):
    def test_html_escaped(self):
        text = telegram_text({**check().lead, "name": "<b>x</b> & y"})
        self.assertIn("&lt;b&gt;x&lt;/b&gt; &amp; y", text)

    def test_message_truncated(self):
        text = telegram_text({**check().lead, "message": "x" * 900})
        self.assertIn("x" * 500 + "...", text)


class RetryAndLimits(unittest.TestCase):
    def test_backoff_grows_and_jitters_within_ceiling(self):
        policy = RetryPolicy(3, base_s=1.0, cap_s=10.0, rand=lambda: 1.0)
        self.assertEqual([policy.delay(i) for i in range(4)], [1.0, 2.0, 4.0, 8.0])
        policy.rand = lambda: 0.0
        self.assertEqual(policy.delay(3), 0.0)

    def test_retry_after_honored_and_capped(self):
        policy = RetryPolicy(3, base_s=0.1, cap_s=2.0, rand=lambda: 0.0)
        self.assertEqual(policy.delay(0, retry_after=1.5), 1.5)
        self.assertEqual(policy.delay(0, retry_after=99), 2.0)

    def test_retry_then_succeed_and_give_up(self):
        calls = {"n": 0}
        def flaky():
            calls["n"] += 1
            if calls["n"] < 3:
                raise DownstreamError("boom")
            return "ok"
        policy = RetryPolicy(3, base_s=0.01, sleep=lambda s: None)
        self.assertEqual(policy.run(flaky), "ok")
        self.assertEqual(calls["n"], 3)
        with self.assertRaises(DownstreamError):
            policy.run(lambda: (_ for _ in ()).throw(DownstreamError("x", retryable=False)))

    def test_rate_limiter_window(self):
        limiter = RateLimiter(3)
        self.assertTrue(all(limiter.allow("k", now=100 + i)[0] for i in range(3)))
        allowed, retry_after = limiter.allow("k", now=103)
        self.assertFalse(allowed)
        self.assertGreater(retry_after, 0)
        self.assertTrue(limiter.allow("k", now=161)[0])
        self.assertTrue(limiter.allow("other", now=103)[0])


if __name__ == "__main__":
    unittest.main()
