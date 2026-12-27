// Executes the actual Code-node JavaScript directly (outside n8n) from all three n8n workflows with
// minimal n8n stubs ($input, $('Node'), $getWorkflowStaticData).
// Run: node tests/run_code_nodes.js
const fs = require('fs');
const path = require('path');
const load = (f) => JSON.parse(fs.readFileSync(
  path.join(__dirname, '..', 'workflow', f), 'utf8'));
const wf1 = load('01-lead-automation-main.json');
const wf2 = load('02-error-dlq.json');
const wf3 = load('03-ops-daily-health.json');
const codeOf = (wf, name) => wf.nodes.find((n) => n.name === name).parameters.jsCode;

function runCode(code, { input = [{}], nodes = {}, staticData = {} } = {}) {
  const items = input.map((json) => ({ json }));
  const $input = { first: () => items[0], all: () => items };
  const $ = (name) => {
    const arr = (nodes[name] || []).map((json) => ({ json }));
    return { first: () => arr[0] || { json: {} }, all: () => arr };
  };
  const $getWorkflowStaticData = () => staticData;
  const fn = new Function('$input', '$', '$getWorkflowStaticData', code);
  const origLog = console.log;
  console.log = () => {}; // structured log lines are not asserted here
  try { return fn($input, $, $getWorkflowStaticData).map((i) => i.json); }
  finally { console.log = origLog; }
}

const cases = [];
function expect(name, cond) { cases.push([name, !!cond]); }

const validateCode = codeOf(wf1, 'Validate & Normalize');
const base = { name: 'Alice Example', email: 'alice@example.com',
  phone: '+1 555 010 2030', message: 'Hello, I would like a quote.' };
const validate = (body, headers = {}, staticData = {}) =>
  runCode(validateCode, { input: [{ body, headers }], staticData })[0];

let r = validate(base, { 'x-correlation-id': 'corr_test123', 'idempotency-key': 'submit-abc-123' });
expect('validate: valid lead', r.valid === true && r.outcome === 'valid');
expect('validate: correlation id honored', r.correlation_id === 'corr_test123');
expect('validate: idempotency key honored', r.idempotency_key === 'submit-abc-123');
expect('validate: phone normalized', r.phone === '+15550102030');

r = validate(base, { 'x-correlation-id': 'a@b.com\nINJECTED ' + 'x'.repeat(5000) });
expect('validate: correlation injection replaced, not echoed',
  /^[A-Za-z0-9._-]{1,64}$/.test(r.correlation_id) && !r.correlation_id.includes('@'));

r = validate(base);
expect('validate: absent idempotency key stores empty (not dedupe key)',
  r.idempotency_key === '' && r.idempotency_key_supplied === false);

r = validate(base, { 'idempotency-key': 'x' });
expect('validate: bad idempotency key -> invalid_idempotency_key outcome (400)',
  r.outcome === 'invalid_idempotency_key' && r.errors.includes('invalid_idempotency_key'));

r = validate({ ...base, email: 'sara@example.com', phone: '+۹۸ ۹۱۲ ۳۴۵ ۶۷۸۹' });
expect('validate: persian digits normalized', r.phone === '+989123456789' && r.valid);

r = validate({ ...base, website: 'http://spam.example' });
expect('validate: honeypot rejected', r.valid === false && r.errors.includes('spam_honeypot'));

r = validate({ ...base, name: '=2+2', email: '=cmd@example.com', company: '@SUM(A1)' });
expect('validate: formula name/email/company sheet-safe',
  r.name_sheet === "'=2+2" && r.email_sheet === "'=cmd@example.com"
  && r.company_sheet === "'@SUM(A1)");

r = validate({ ...base, email: 'ALICE@Example.COM', phone: '+1 (555) 010-2030' });
expect('validate: dedupe key stable across formatting',
  r.dedupe_key === validate(base).dedupe_key);
expect('validate: payload_hash stable for same normalized payload',
  r.payload_hash === validate(base).payload_hash);
expect('validate: payload_hash differs for different message',
  validate({ ...base, message: 'A different message entirely.' }).payload_hash
  !== validate(base).payload_hash);

r = validate('not-an-object', { 'x-correlation-id': 'corr_x1' });
expect('validate: non-object payload carries full field set',
  r.outcome === 'rejected' && r.correlation_id === 'corr_x1'
  && r.email_sheet === '' && r.idempotency_key === '' && r.errors[0] === 'invalid_payload');

r = validate({ ...base, company: 'x'.repeat(21000) });
expect('validate: oversized payload -> payload_too_large outcome (413)',
  r.outcome === 'payload_too_large');

r = validate({ ...base, name: 'سارا احمدی', message: 'سلام، می‌خواهم مشاوره بگیرم.' });
expect('validate: ZWNJ preserved exactly', r.message.includes('می‌خواهم'));

for (const email of ['..a@b.com', 'a..b@c.com', 'a@-b.com', 'a@b.c']) {
  expect('validate: email shape rejected ' + email,
    validate({ ...base, email }).errors.includes('invalid_email'));
}
r = validate({ ...base, source: 'Google_Ads! ' + 'x'.repeat(80) });
expect('validate: source slug keeps underscore, capped at 50',
  r.source.startsWith('google_ads-') && r.source.length === 50);

// Per-client rate bucket: client A exhausts, client B unaffected.
{
  const sd = {};
  let last;
  for (let i = 0; i < 61; i++) {
    last = validate(base, { 'x-forwarded-for': '203.0.113.7, 10.0.0.1' }, sd);
  }
  expect('validate: 61st request from one client -> rate_limited (429)',
    last.outcome === 'rate_limited' && last.retry_after_s > 0);
  const other = validate(base, { 'x-forwarded-for': '198.51.100.9' }, sd);
  expect('validate: other client not rate limited', other.outcome === 'valid');
}

// --- Check Duplicate / conflict ---
const checkCode = codeOf(wf1, 'Check Duplicate');
const lead = validate(base, { 'idempotency-key': 'submit-abc-123' });
const checkDup = (dedupeRows, idemRows, leadJson = lead) => runCode(checkCode, {
  input: idemRows,
  nodes: { 'Validate & Normalize': [leadJson],
           'Read Existing Leads': dedupeRows,
           'Read By Idempotency Key': idemRows },
})[0];
r = checkDup([], []);
expect('dedupe: no rows -> not duplicate, no conflict', !r.duplicate && !r.conflict);
r = checkDup([{ dedupe_key: lead.dedupe_key, lead_id: lead.lead_id }], []);
expect('dedupe: dedupe_key match -> duplicate', r.duplicate && !r.conflict);
r = checkDup([], [{ idempotency_key: 'submit-abc-123', payload_hash: lead.payload_hash,
                    dedupe_key: lead.dedupe_key }]);
expect('dedupe: same key + same payload_hash -> idempotent replay duplicate',
  r.duplicate && r.idempotent_replay && !r.conflict);
r = checkDup([], [{ idempotency_key: 'submit-abc-123', payload_hash: 'f'.repeat(64),
                    dedupe_key: 'e'.repeat(64) }]);
expect('dedupe: same key + different payload_hash -> conflict (409)',
  r.conflict === true && r.duplicate === false);

// --- Telegram message builders (HTML escaping / replay title) ---
const evil = { ...lead, name: '<b>x</b> & y', message: '<script>&' };
r = runCode(codeOf(wf1, 'Build Telegram Message'),
  { nodes: { 'Validate & Normalize': [evil] } })[0];
expect('telegram: new-lead text HTML-escaped',
  r.telegram_text.includes('&lt;b&gt;x&lt;/b&gt; &amp; y')
  && !r.telegram_text.includes('<script>'));
r = runCode(codeOf(wf1, 'Build Duplicate Message'),
  { nodes: { 'Check Duplicate': [{ ...evil, existing_lead_id: lead.lead_id,
                                   replay_stage: 'telegram:notify' }] } })[0];
expect('telegram: DLQ notify replay sends delayed new-lead alert, escaped',
  r.telegram_text.includes('delayed alert replay') && r.telegram_text.includes('&amp;'));

// --- Format Workflow Error (plain text + sheet-safe) ---
r = runCode(codeOf(wf2, 'Format Workflow Error'), { input: [{
  execution: { error: { message: '=cmd <b>boom</b> & "quoted"' },
               lastNodeExecuted: 'Notify <Telegram>', id: '42' },
  workflow: { name: '01 Main' } }] })[0];
expect('error format: plain text keeps <b>/& verbatim (no parse mode downstream)',
  r.telegram_error_text.includes('<b>boom</b> &'));
expect('error format: error_message_sheet formula-prefixed',
  r.error_message_sheet.startsWith("'=cmd"));

// --- DLQ planner + classifier: two-cycle replay simulation ---
const planCode = codeOf(wf2, 'Plan DLQ Replay (backoff + jitter)');
const classifyCode = codeOf(wf2, 'Classify Replay Outcome');
const hourAgo = new Date(Date.now() - 3600_000).toISOString();
function dlqRow(over = {}) {
  return { queued_at: hourAgo, dlq_id: 'dlq_test1', stage: 'telegram:notify',
    correlation_id: 'corr_1', lead_id: 'lead_x', dedupe_key: 'd'.repeat(64),
    idempotency_key: '', payload_json: JSON.stringify(base),
    error_message: 'down', attempts: '0', status: 'queued',
    last_attempt_at: '', last_error: '', ...over };
}
// Simulate one replay cycle: plan -> fake HTTP responses -> classify -> apply
// updates to the row store exactly as the Sheets update nodes would.
function replayCycle(store, httpFor) {
  const queued = store.filter((row) => row.status === 'queued');
  const planned = runCode(planCode, { input: queued });
  for (const p of planned.filter((x) => x.action === 'dead')) {
    const row = store.find((x) => x.dlq_id === p.dlq_id);
    Object.assign(row, { status: 'dead', attempts: String(p.attempts),
      last_attempt_at: new Date().toISOString(), last_error: p.action_reason });
  }
  const replaying = planned.filter((x) => x.action === 'replay');
  if (replaying.length) {
    const responses = replaying.map((p) => httpFor(p));
    const classified = runCode(classifyCode,
      { input: responses, nodes: { 'Plan DLQ Replay (backoff + jitter)': planned } });
    for (const c of classified) {
      if (c.update_action !== 'update') continue;
      const row = store.find((x) => x.dlq_id === c.dlq_id);
      Object.assign(row, { status: c.status, attempts: String(c.attempts),
        last_attempt_at: c.last_attempt_at, last_error: c.last_error });
    }
  }
  return planned;
}
{
  const store = [dlqRow()];
  replayCycle(store, () => ({ statusCode: 200, body: { status: 'duplicate' } }));
  expect('dlq: replay 200 duplicate -> row done, attempts 1, last_attempt_at set',
    store[0].status === 'done' && store[0].attempts === '1' && !!store[0].last_attempt_at);
  const planned2 = replayCycle(store, () => ({ statusCode: 200, body: { status: 'duplicate' } }));
  expect('dlq: second cycle does not replay a done row (no loop)',
    planned2.length === 0 && store[0].attempts === '1');
}
{
  const store = [dlqRow({ stage: 'workflow:error', payload_json: '{"error":"x"}' })];
  replayCycle(store, () => ({ statusCode: 200, body: { status: 'accepted' } }));
  expect('dlq: workflow:error row marked dead, never replayed to lead webhook',
    store[0].status === 'dead');
}
{
  const store = [dlqRow({ attempts: '5' })];
  replayCycle(store, () => ({ statusCode: 200, body: { status: 'accepted' } }));
  expect('dlq: attempt cap -> dead', store[0].status === 'dead');
}
{
  const store = [dlqRow({ stage: 'sheets:storage' })];
  replayCycle(store, () => ({ statusCode: 503, body: { status: 'service_unavailable' } }));
  expect('dlq: replay 503 -> requeued with attempts+1 and last_error',
    store[0].status === 'queued' && store[0].attempts === '1'
    && store[0].last_error.includes('503'));
  const planned = runCode(planCode, { input: store });
  expect('dlq: requeued row not due until backoff from last_attempt_at elapses',
    planned[0].action === 'skip');
  store[0].last_attempt_at = hourAgo;
  expect('dlq: row due again after backoff window',
    runCode(planCode, { input: store })[0].action === 'replay');
}
{
  const store = [dlqRow()];
  replayCycle(store, () => ({ statusCode: 409, body: { status: 'idempotency_conflict' } }));
  expect('dlq: replay 409 -> dead for a human', store[0].status === 'dead');
}
{
  const store = [dlqRow({ stage: 'audit:rejected' })];
  replayCycle(store, () => ({ statusCode: 400, body: { status: 'rejected' } }));
  expect('dlq: audit:rejected replay 400 -> done (audit row landed)',
    store[0].status === 'done');
}
{
  const store = [dlqRow({ stage: 'sheets:storage' })];
  replayCycle(store, () => ({ error: { message: 'ECONNREFUSED' } }));
  expect('dlq: network error -> requeued, not lost',
    store[0].status === 'queued' && store[0].last_error.includes('ECONNREFUSED'));
}
{
  // Disabled HTTP node passes planner items through: classifier must skip.
  const planned = runCode(planCode, { input: [dlqRow()] });
  const classified = runCode(classifyCode,
    { input: planned, nodes: { 'Plan DLQ Replay (backoff + jitter)': planned } });
  expect('dlq: disabled replay node passthrough -> skip, row untouched',
    classified[0].update_action === 'skip' && classified[0].attempts === 0);
}
{
  const planned = runCode(planCode, { input: [dlqRow({ dlq_id: '' })] });
  expect('dlq: legacy row without dlq_id -> skip with backfill reason',
    planned[0].action === 'skip' && planned[0].action_reason.includes('dlq_id'));
  const a = runCode(planCode, { input: [dlqRow({ queued_at: new Date().toISOString() })] })[0];
  const b = runCode(planCode, { input: [dlqRow({ queued_at: new Date().toISOString() })] })[0];
  expect('dlq: jitter deterministic per row (planner re-run stable)',
    a.next_delay_s === b.next_delay_s);
}

// --- Ops: daily report + health ---
const nowIso = new Date().toISOString();
r = runCode(codeOf(wf3, 'Build Daily Report'), { nodes: {
  'Read Leads': [{ received_at: nowIso, source: 'website-form' }],
  'Read Duplicates': [], 'Read Rejected': [{ received_at: nowIso }],
  'Read Errors': [],
  'Read DLQ': [{ status: 'queued', queued_at: nowIso },
               { status: 'dead', stage: 'telegram:notify', last_attempt_at: nowIso }],
} })[0];
expect('ops: daily report counts leads/rejected/DLQ queued+dead',
  r.telegram_text.includes('New leads: 1') && r.telegram_text.includes('DLQ queued: 1')
  && r.telegram_text.includes('DLQ dead (24h): 1'));
const health = (errors, dlq) => runCode(codeOf(wf3, 'Evaluate Health'),
  { nodes: { 'Health: Read Errors': errors, 'Health: Read DLQ': dlq } })[0];
expect('ops: fresh queued DLQ row does not page (age threshold)',
  health([], [{ status: 'queued', queued_at: nowIso }]).unhealthy === false);
expect('ops: stale queued DLQ row alerts',
  health([], [{ status: 'queued', queued_at: hourAgo }]).unhealthy === true);
expect('ops: dead workflow:error record does not re-alert',
  health([], [{ status: 'dead', stage: 'workflow:error', last_attempt_at: nowIso }])
    .unhealthy === false);
expect('ops: error burst alerts',
  health(Array(5).fill({ received_at: nowIso }), []).unhealthy === true);

let failed = 0;
for (const [name, ok] of cases) {
  console.log((ok ? 'PASS ' : 'FAIL ') + name);
  if (!ok) failed++;
}
console.log(`${cases.length - failed}/${cases.length} code-node cases passed`);
process.exit(failed ? 1 : 0);
