"""Production-minded lead-intake core. Python standard library only.

This is the executable reference implementation for the n8n workflow in
../workflow/. It deliberately mirrors the workflow contract (same outcomes,
error codes, dedupe key and RAW/anti-formula storage rule) so the logic can
be proven locally with mock Google Sheets / Telegram servers before any
live account is touched.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import random
import re
import threading
import time
import unicodedata
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

# ---------------------------------------------------------------- digits ---
_DIGIT_MAP: dict[str, str] = {}
for _start in (0x06F0, 0x0660, 0x0966, 0xFF10):  # Persian, Arabic-Indic, Devanagari, fullwidth
    for _i in range(10):
        _DIGIT_MAP[chr(_start + _i)] = str(_i)


def normalize_digits(text: str) -> str:
    return "".join(_DIGIT_MAP.get(ch, ch) for ch in text)


_INVISIBLE = dict.fromkeys(
    [0x200B, 0xFEFF, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069], None
)


def well_formed(text: str) -> str:
    """Replace lone UTF-16 surrogates (e.g. JSON \\ud800) with U+FFFD."""
    out = []
    for ch in text:
        code = ord(ch)
        out.append("\ufffd" if 0xD800 <= code <= 0xDFFF else ch)
    return "".join(out)


def clean_text(value: str, *, keep_newlines: bool = False) -> str:
    text = unicodedata.normalize("NFC", well_formed(value)).translate(_INVISIBLE)
    # ZWNJ/ZWJ (U+200C/U+200D, category Cf) are kept: Persian orthography
    # and emoji sequences need them (matches the n8n Validate node).
    text = "".join(
        ch for ch in text
        if ch in ("\n", "\t", "\u200c", "\u200d")
        or unicodedata.category(ch)[0] != "C"
    )
    if keep_newlines:
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    else:
        text = re.sub(r"\s+", " ", text).strip()
    return text


def slugify_source(value: str) -> str:
    # Same rule as the n8n Validate node: underscores kept, 50 chars max.
    slug = re.sub(r"[^a-z0-9_-]+", "-", clean_text(value).lower()).strip("-")
    return slug[:50] or "unknown"


_EMAIL_LOCAL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+$")
_EMAIL_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?$")
# Same link-spam pattern as the n8n Validate node (non-capturing groups so
# findall returns whole matches).
_LINK_RE = re.compile(
    r"(?:https?://|www\.)[^\s]+|(?:t\.me|bit\.ly|tinyurl\.com)/[^\s]*"
    r"|(?:[a-z0-9-]+\.)+(?:com|net|org|io|co|me|ly|info|xyz|top|click|site|online)"
    r"(?:/[^\s]*)?", re.I)
_CORRELATION_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def is_email_shape(email: str) -> bool:
    """Shape-only check, identical rule to the n8n Validate node: one @,
    dotted local part without leading/trailing/consecutive dots (<=64),
    domain labels without leading/trailing hyphen, alphabetic TLD of 2+."""
    parts = email.split("@")
    if len(parts) != 2:
        return False
    local, domain = parts
    if not local or len(local) > 64 or not _EMAIL_LOCAL_RE.match(local):
        return False
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    labels = domain.split(".")
    if len(labels) < 2 or not all(_EMAIL_LABEL_RE.match(x) for x in labels):
        return False
    return bool(re.fullmatch(r"[A-Za-z]{2,}", labels[-1]))
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,127}$")


@dataclass
class Config:
    webhook_secret: str = ""                 # empty = auth disabled (local demo only)
    default_country_code: str = ""           # e.g. "98"; empty = never guess a country
    duplicate_window_days: int = 0           # 0 = duplicate forever
    rate_limit_per_minute: int = 60
    downstream_timeout_s: float = 5.0
    max_attempts: int = 3
    retry_base_s: float = 0.25
    retry_cap_s: float = 4.0
    sanitize_cells: bool = True              # OWASP prefix on top of Sheets RAW
    dlq_path: str = ""                       # optional JSONL dead-letter file
    circuit_failure_threshold: int = 5
    circuit_open_s: float = 30.0
    log_stdout: bool = True


@dataclass
class ValidationResult:
    valid: bool
    errors: list[str]
    lead: dict[str, Any]


def normalize_phone(raw: Any, default_country_code: str = "") -> tuple[str, str | None]:
    """Return (normalized, error_code). International-first, never guesses."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return "", "missing_phone"
    if isinstance(raw, bool) or isinstance(raw, (list, dict)):
        return "", "invalid_type_phone"
    if isinstance(raw, (int, float)):
        if isinstance(raw, float) and not raw.is_integer():
            return "", "invalid_type_phone"
        if raw < 0:
            return "", "invalid_phone"
        text = str(int(raw))
    else:
        text = clean_text(str(raw))
        if text.startswith("-") or text.startswith("+-"):
            return "", "invalid_phone"
    text = normalize_digits(text)
    if re.fullmatch(r"\+?\d+\.\d{1,2}", text.replace(" ", "")):
        return "", "invalid_phone"  # a decimal number, not a phone
    text = re.sub(r"[\s\-()/.]", "", text)
    if text.startswith("00"):
        text = "+" + text[2:]
    if default_country_code and re.fullmatch(r"0\d{6,14}", text):
        text = "+" + default_country_code + text[1:]
    if not re.fullmatch(r"\+?\d{7,15}", text):
        return text, "invalid_phone"
    if text.startswith("+0"):
        return text, "invalid_phone"
    return text, None


def validate_payload(payload: Any, config: Config) -> ValidationResult:
    received_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    if not isinstance(payload, dict):
        return ValidationResult(False, ["invalid_payload"], {"received_at": received_at})
    errors: list[str] = []
    if len(json.dumps(payload, ensure_ascii=False, default=str)) > 20_000:
        errors.append("payload_too_large")

    # Honeypot: hidden field humans leave empty. false/0/blank/null/absent
    # count as untouched (some form builders serialize it that way).
    honeypot = payload.get("website")
    if honeypot not in (None, False, 0, "") and not (
        isinstance(honeypot, str) and not honeypot.strip()
    ):
        errors.append("spam_honeypot")

    def text_field(name: str, *, keep_newlines: bool = False) -> str:
        value = payload.get(name)
        if value is None:
            return ""
        if not isinstance(value, str):
            errors.append(f"invalid_type_{name}")
            return ""
        return clean_text(value, keep_newlines=keep_newlines)

    name = text_field("name")
    email = text_field("email").lower()
    company = text_field("company")
    message = text_field("message", keep_newlines=True)
    source_raw = payload.get("source")
    source = slugify_source(source_raw) if isinstance(source_raw, str) else "unknown"
    if source_raw is not None and not isinstance(source_raw, str):
        errors.append("invalid_type_source")

    phone, phone_error = normalize_phone(payload.get("phone"), config.default_country_code)
    if phone_error:
        errors.append(phone_error)

    if not name:
        if "invalid_type_name" not in errors:
            errors.append("missing_name")
    elif not 2 <= len(name) <= 100:
        errors.append("invalid_name_length")
    if not email:
        if "invalid_type_email" not in errors:
            errors.append("missing_email")
    elif len(email) > 254 or not is_email_shape(email):
        errors.append("invalid_email")
    if len(company) > 120:
        errors.append("invalid_company_length")
    if not message:
        if "invalid_type_message" not in errors:
            errors.append("missing_message")
    elif len(message) < 5:
        errors.append("message_too_short")
    elif len(message) > 1000:
        errors.append("message_too_long")
    if len(_LINK_RE.findall(message)) > 2:
        errors.append("spam_like_too_many_links")

    dedupe_key = hashlib.sha256(f"{email}|{phone}".encode()).hexdigest()
    lead = {
        "received_at": received_at,
        "lead_id": "lead_" + dedupe_key[:12],
        "name": name[:200], "email": email[:320], "phone": phone[:32],
        "company": company[:200], "message": message[:1000],
        "source": source, "dedupe_key": dedupe_key, "status": "new",
        # Canonical hash of the normalized payload: same Idempotency-Key +
        # different normalized payload = 409, in both implementations.
        "payload_hash": hashlib.sha256(json.dumps(
            [name, email, phone, company, message, source],
            ensure_ascii=False, separators=(",", ":")).encode()).hexdigest(),
    }
    # Stable, de-duplicated error order for API consumers and tests.
    errors = list(dict.fromkeys(errors))
    return ValidationResult(not errors, errors, lead)


def sanitize_cell(value: Any, field_name: str = "", *, enabled: bool = True) -> Any:
    """Anti formula-injection (OWASP) on top of Sheets valueInputOption=RAW.

    RAW already stops Sheets evaluating '=2+2'; the apostrophe prefix also
    protects CSV/Excel exports of the sheet. Validated phone numbers keep
    their leading '+' (they cannot be formulas: digits only after '+').
    """
    if not enabled or not isinstance(value, str) or field_name == "phone":
        return value
    stripped = value.lstrip(" \t\r\n")
    if stripped[:1] in ("=", "+", "-", "@", "|", "%"):
        return "'" + value
    return value


def sheet_row(lead: dict[str, Any], config: Config) -> dict[str, Any]:
    return {k: sanitize_cell(v, k, enabled=config.sanitize_cells) for k, v in lead.items()}


def telegram_text(lead: dict[str, Any], *, duplicate: bool = False) -> str:
    esc = lambda v: html.escape(str(v or "-"), quote=False)  # noqa: E731
    title = "Repeat submission from existing lead" if duplicate else "New lead received"
    message = str(lead.get("message", ""))
    if len(message) > 500:
        message = message[:500] + "..."
    return "\n".join([
        f"<b>{title}</b>", "",
        f"<b>Name:</b> {esc(lead.get('name'))}",
        f"<b>Email:</b> {esc(lead.get('email'))}",
        f"<b>Phone:</b> {esc(lead.get('phone'))}",
        f"<b>Company:</b> {esc(lead.get('company'))}",
        f"<b>Source:</b> {esc(lead.get('source'))}",
        f"<b>Lead ID:</b> {esc(lead.get('lead_id'))}", "",
        "<b>Message:</b>", esc(message),
    ])


# ------------------------------------------------------------- resilience ---
class DownstreamError(Exception):
    def __init__(self, message: str, *, status: int | None = None,
                 retryable: bool = True, retry_after: float | None = None):
        super().__init__(message)
        self.status, self.retryable, self.retry_after = status, retryable, retry_after


@dataclass
class RetryPolicy:
    max_attempts: int = 3
    base_s: float = 0.25
    cap_s: float = 4.0
    sleep: Callable[[float], None] = time.sleep
    rand: Callable[[], float] = random.random

    def delay(self, attempt: int, retry_after: float | None = None) -> float:
        """Exponential backoff with full jitter; honours capped Retry-After."""
        ceiling = min(self.cap_s, self.base_s * (2 ** attempt))
        jittered = ceiling * self.rand()
        if retry_after is not None:
            return min(self.cap_s, max(jittered, retry_after))
        return jittered

    def run(self, fn: Callable[[], Any], *, on_attempt: Callable[[int, Exception | None], None] | None = None) -> Any:
        last: Exception | None = None
        for attempt in range(self.max_attempts):
            try:
                result = fn()
                if on_attempt:
                    on_attempt(attempt + 1, None)
                return result
            except DownstreamError as exc:
                last = exc
                if on_attempt:
                    on_attempt(attempt + 1, exc)
                if not exc.retryable or attempt == self.max_attempts - 1:
                    raise
                self.sleep(self.delay(attempt, exc.retry_after))
        raise last  # pragma: no cover


class RateLimiter:
    """Sliding-window limiter (per client key). Edge proxy should also limit."""

    def __init__(self, per_minute: int):
        self.limit, self._hits, self._lock = per_minute, defaultdict(deque), threading.Lock()

    def allow(self, key: str, now: float | None = None) -> tuple[bool, float]:
        now = time.monotonic() if now is None else now
        with self._lock:
            window = self._hits[key]
            while window and window[0] <= now - 60:
                window.popleft()
            if len(window) >= self.limit:
                return False, max(0.1, 60 - (now - window[0]))
            window.append(now)
            return True, 0.0


class CircuitBreaker:
    def __init__(self, threshold: int, open_s: float):
        self.threshold, self.open_s = threshold, open_s
        self.failures, self.opened_at, self._lock = 0, 0.0, threading.Lock()

    def before(self) -> None:
        with self._lock:
            if self.failures >= self.threshold and time.monotonic() - self.opened_at < self.open_s:
                raise DownstreamError("circuit_open", retryable=False)

    def success(self) -> None:
        with self._lock:
            self.failures = 0

    def failure(self) -> None:
        with self._lock:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = time.monotonic()


class DeadLetterQueue:
    """Failed downstream work, kept for replay instead of vanishing.

    Entries carry the lead payload (PII) because replay needs it: store the
    JSONL file with the same access controls as the sheet, and purge after
    replay. Logs, by contrast, never contain PII (see LeadService._log).
    """

    def __init__(self, path: str = ""):
        self.path, self.entries, self._lock = path, [], threading.Lock()

    def add(self, stage: str, correlation_id: str, payload: Any, error: str) -> dict:
        entry = {
            "dlq_id": "dlq_" + uuid.uuid4().hex[:12], "stage": stage,
            "correlation_id": correlation_id,
            "queued_at": datetime.now(timezone.utc).isoformat(),
            "attempts": 0, "error": str(error)[:500], "payload": payload,
        }
        with self._lock:
            self.entries.append(entry)
            if self.path:
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def __len__(self) -> int:
        return len(self.entries)


class _NullLock:
    def __enter__(self): return self
    def __exit__(self, *exc): return False


_NULL_LOCK = _NullLock()


# ---------------------------------------------------------------- service ---
@dataclass
class Outcome:
    http_status: int
    body: dict[str, Any]
    correlation_id: str


class LeadService:
    """Orchestrates one submission. `sheets`/`telegram` are client objects
    with the small interfaces in clients.py (real HTTP or mocks in tests)."""

    def __init__(self, sheets: Any, telegram: Any, config: Config | None = None):
        self.sheets, self.telegram = sheets, telegram
        self.config = config or Config()
        self.retry = RetryPolicy(self.config.max_attempts, self.config.retry_base_s,
                                 self.config.retry_cap_s)
        self.limiter = RateLimiter(self.config.rate_limit_per_minute)
        self.breaker = CircuitBreaker(self.config.circuit_failure_threshold,
                                      self.config.circuit_open_s)
        self.dlq = DeadLetterQueue(self.config.dlq_path)
        self.logs: list[dict] = []
        self.metrics: dict[str, int] = defaultdict(int)
        self._idem: dict[str, tuple[str, Outcome]] = {}
        self._key_locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    # structured, PII-free logging: email is hashed, message never logged
    def _log(self, event: str, correlation_id: str, **fields: Any) -> None:
        record = {"ts": datetime.now(timezone.utc).isoformat(), "event": event,
                  "correlation_id": correlation_id, **fields}
        with self._guard:
            self.logs.append(record)
        if self.config.log_stdout:
            print(json.dumps(record, ensure_ascii=False), flush=True)

    def _lock_for(self, key: str) -> threading.Lock:
        with self._guard:
            return self._key_locks.setdefault(key, threading.Lock())

    def _call(self, stage: str, fn: Callable[[], Any], correlation_id: str) -> Any:
        attempts = {"n": 0}

        def counted() -> Any:
            attempts["n"] += 1
            self.breaker.before()
            return fn()

        try:
            result = self.retry.run(counted)
            self.breaker.success()
            if attempts["n"] > 1:
                self._log("downstream_recovered", correlation_id, stage=stage, attempts=attempts["n"])
            return result
        except DownstreamError:
            self.breaker.failure()
            self._log("downstream_failed", correlation_id, stage=stage, attempts=attempts["n"])
            raise

    def process(self, payload: Any, *, headers: dict[str, str] | None = None,
                client_key: str = "unknown") -> Outcome:
        started = time.monotonic()
        headers = {k.lower(): v for k, v in (headers or {}).items()}
        # Caller correlation IDs are honored only in a safe shape/length;
        # anything else (newlines, PII, kilobytes) is replaced, never logged.
        supplied_corr = headers.get("x-correlation-id", "")
        correlation_id = supplied_corr if _CORRELATION_RE.match(supplied_corr) \
            else ("corr_" + uuid.uuid4().hex[:16])

        def done(status: int, body: dict) -> Outcome:
            body = {**body, "correlation_id": correlation_id}
            self.metrics[body.get("status", "unknown")] += 1
            self._log("lead_outcome", correlation_id, status=body.get("status"),
                      http_status=status,
                      latency_ms=round((time.monotonic() - started) * 1000, 1))
            return Outcome(status, body, correlation_id)

        # 1) Auth: shared-secret header, constant-time compare. A browser
        #    form cannot hold a secret -> backend proxy adds this header.
        if self.config.webhook_secret:
            supplied = headers.get("x-lead-secret", "")
            if not hmac.compare_digest(supplied, self.config.webhook_secret):
                return done(401, {"status": "unauthorized"})

        # 2) Rate limit before any downstream work.
        allowed, retry_after = self.limiter.allow(client_key)
        if not allowed:
            return done(429, {"status": "rate_limited", "retryable": True,
                              "retry_after_s": round(retry_after, 1)})

        # 3) Validate + normalize (Persian/Arabic digits, honeypot, links).
        result = validate_payload(payload, self.config)
        lead = result.lead
        lead["correlation_id"] = correlation_id
        if not result.valid:
            self._audit("Rejected", {**sheet_row(lead, self.config),
                                     "errors": ",".join(result.errors)}, correlation_id)
            return done(400, {"status": "rejected", "errors": result.errors})

        # 4) Idempotency-Key: same key + same payload replays the first
        #    outcome; same key + different payload is a 409 conflict.
        idem_key = headers.get("idempotency-key", "")
        if idem_key and not _IDEMPOTENCY_RE.match(idem_key):
            return done(400, {"status": "rejected", "errors": ["invalid_idempotency_key"]})
        payload_hash = lead["payload_hash"]
        lead["idempotency_key"] = idem_key

        # 5) Serialize submissions for the same lead: ALWAYS lock on the
        #    dedupe key (locking on "idempotency key or dedupe key" let
        #    mixed key/no-key submissions of one lead take different locks
        #    and both be accepted). A second, inner lock on the
        #    Idempotency-Key serializes same-key/different-payload calls,
        #    whose dedupe keys differ. Lock order is always dedupe -> idem,
        #    so no deadlock. This closes the lookup-then-write race in THIS
        #    process; Sheets has no unique constraint, so the n8n/Sheets
        #    path can still race -- see README "Race note".
        with self._lock_for(lead["dedupe_key"]), \
                self._lock_for("idem:" + idem_key) if idem_key else _NULL_LOCK:
            if idem_key and idem_key in self._idem:
                stored_hash, stored = self._idem[idem_key]
                if stored_hash != payload_hash:
                    return done(409, {"status": "idempotency_conflict"})
                replay = dict(stored.body)
                replay["idempotent_replay"] = True
                return done(stored.http_status, replay)
            outcome = self._process_valid(lead, correlation_id, done)
            if idem_key and outcome.http_status != 503:
                self._idem[idem_key] = (payload_hash, outcome)
            return outcome

    def _audit(self, tab: str, row: dict, correlation_id: str) -> None:
        """Best-effort audit append: failure goes to DLQ, never changes the
        caller's answer."""
        try:
            self._call(f"audit:{tab}", lambda: self.sheets.append(tab, row), correlation_id)
        except DownstreamError as exc:
            self.dlq.add(f"audit:{tab}", correlation_id, row, str(exc))

    def _process_valid(self, lead: dict, correlation_id: str,
                       done: Callable[[int, dict], Outcome]) -> Outcome:
        row = sheet_row(lead, self.config)
        # Dedupe lookup (filtered, not a whole-tab read).
        try:
            existing = self._call(
                "sheets:lookup",
                lambda: self.sheets.read("Leads", {"dedupe_key": lead["dedupe_key"]}),
                correlation_id)
        except DownstreamError as exc:
            self.dlq.add("sheets:lookup", correlation_id, row, str(exc))
            self._alert_ops(f"Lead storage lookup failed ({correlation_id})", correlation_id)
            return done(503, {"status": "service_unavailable", "retryable": True,
                              "reason": "storage_lookup_failed"})

        duplicate = self._is_duplicate(existing, lead)
        if duplicate:
            self._audit("Duplicates", row, correlation_id)
            try:
                self._call("telegram:duplicate",
                           lambda: self.telegram.send(telegram_text(lead, duplicate=True)),
                           correlation_id)
            except DownstreamError as exc:
                self.dlq.add("telegram:duplicate", correlation_id, row, str(exc))
            return done(200, {"status": "duplicate", "lead_id": lead["lead_id"],
                              "reason": "same normalized email + phone already recorded"})

        # Append-or-update matched on dedupe_key, RAW: a retry after a lost
        # response updates the same row instead of creating a second one.
        try:
            self._call("sheets:append",
                       lambda: self.sheets.append_or_update("Leads", row, "dedupe_key"),
                       correlation_id)
        except DownstreamError as exc:
            self.dlq.add("sheets:append", correlation_id, row, str(exc))
            self._alert_ops(f"Lead storage failed ({correlation_id})", correlation_id)
            return done(503, {"status": "service_unavailable", "retryable": True,
                              "reason": "storage_failed"})

        # Notify. Lead is already saved, so a Telegram failure must NOT tell
        # the caller to resubmit: accepted + warning, work queued in DLQ.
        try:
            self._call("telegram:notify",
                       lambda: self.telegram.send(telegram_text(lead)), correlation_id)
        except DownstreamError as exc:
            self.dlq.add("telegram:notify", correlation_id, row, str(exc))
            self._audit("Errors", {"received_at": lead["received_at"],
                                   "workflow": "lead-automation", "node": "Notify Telegram",
                                   "error_message": sanitize_cell(
                                       str(exc)[:500], "error_message",
                                       enabled=self.config.sanitize_cells),
                                   "correlation_id": correlation_id}, correlation_id)
            return done(200, {"status": "accepted", "lead_id": lead["lead_id"],
                              "warning": "notification_failed"})
        return done(200, {"status": "accepted", "lead_id": lead["lead_id"]})

    def _is_duplicate(self, rows: list[dict], lead: dict) -> bool:
        for row in rows or []:
            matched = (
                str(row.get("dedupe_key", "")).lower() == lead["dedupe_key"]
                or (str(row.get("email", "")).lower() == lead["email"]
                    and normalize_phone(row.get("phone"))[0] == lead["phone"])
            )
            if not matched:
                continue
            if self.config.duplicate_window_days > 0:
                try:
                    seen = datetime.fromisoformat(
                        str(row.get("received_at", "")).replace("Z", "+00:00"))
                    age_days = (datetime.now(timezone.utc) - seen).days
                    if age_days > self.config.duplicate_window_days:
                        return False  # returning lead: refresh + notify as new
                except ValueError:
                    pass
            return True
        return False

    def _alert_ops(self, text: str, correlation_id: str) -> None:
        try:
            self._call("telegram:ops", lambda: self.telegram.send(html.escape(text)),
                       correlation_id)
        except DownstreamError as exc:
            self.dlq.add("telegram:ops", correlation_id, {"text": text}, str(exc))

    # ------------------------------------------------------------ ops -----
    def health(self) -> dict:
        checks = {}
        for name, client in (("sheets", self.sheets), ("telegram", self.telegram)):
            try:
                checks[name] = bool(client.ping())
            except Exception:
                checks[name] = False
        healthy = all(checks.values())
        return {"status": "ok" if healthy else "degraded", "checks": checks,
                "dlq_depth": len(self.dlq), "metrics": dict(self.metrics)}

    def daily_report(self) -> str:
        """Counts for the last 24h from the audit tabs + DLQ depth."""
        since = time.time() - 86_400
        counts: dict[str, int] = {}
        sources: dict[str, int] = defaultdict(int)
        for tab in ("Leads", "Duplicates", "Rejected", "Errors"):
            rows = self.sheets.read(tab, {})
            recent = []
            for row in rows:
                try:
                    ts = datetime.fromisoformat(
                        str(row.get("received_at", "")).replace("Z", "+00:00")).timestamp()
                except ValueError:
                    continue
                if ts >= since:
                    recent.append(row)
            counts[tab] = len(recent)
            if tab == "Leads":
                for row in recent:
                    sources[str(row.get("source", "unknown"))] += 1
        top = ", ".join(f"{k}: {v}" for k, v in sorted(sources.items(), key=lambda x: -x[1])[:5]) or "-"
        return "\n".join([
            "<b>Daily lead report (last 24h)</b>",
            f"New leads: {counts['Leads']}",
            f"Duplicates: {counts['Duplicates']}",
            f"Rejected: {counts['Rejected']}",
            f"Errors: {counts['Errors']}",
            f"DLQ depth: {len(self.dlq)}",
            f"Top sources: {html.escape(top)}",
        ])
