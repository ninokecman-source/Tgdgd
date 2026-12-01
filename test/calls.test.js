// Automatski pozivi: odabir pacijenata, pokretanje poziva i tijek poziva s lažnim Infobip i Cliniko serverom.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { loadConfig, assertConfig } from '../src/config.js';
import { openDb } from '../src/db.js';
import { ClinikoClient } from '../src/cliniko.js';
import { InfobipVoice, normalizeEvents, spokenTime } from '../src/voice.js';
import { runCalls } from '../src/calls.js';
import { createServer, startScheduler, healthStatus } from '../src/server.js';
import { statusRows } from '../src/status.js';
import { pickAnyPhone } from '../src/phone.js';

const DAY = '2026-10-01';
const NOW = new Date('2026-09-30T15:00:00Z'); // 17:00 u Zagrebu, dan prije termina
const ZG = 'Europe/Zagreb';
let infobip, cliniko, app, base;
const ib = []; // zahtjevi prema Infobipu
const patched = [];
let nextCall = 0;

const listen = (handler) => new Promise((r) => { const s = http.createServer(handler).listen(0, '127.0.0.1', () => r(s)); });
const readBody = (req) => new Promise((r) => { const c = []; req.on('data', (d) => c.push(d)); req.on('end', () => r(Buffer.concat(c).toString())); });
const json = (res, code, obj) => { res.writeHead(code, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(obj)); };

before(async () => {
  infobip = await listen(async (req, res) => {
    assert.equal(req.headers.authorization, 'App IBKEY');
    const raw = await readBody(req);
    ib.push({ method: req.method, url: req.url, body: raw ? JSON.parse(raw) : null });
    if (req.method === 'POST' && req.url === '/calls/1/calls') return json(res, 201, { id: `call-${++nextCall}`, state: 'CALLING' });
    if (req.method === 'GET' && req.url === '/calls/1/configurations/CONF1') return json(res, 200, { id: 'CONF1', name: 'Podsjetnici' });
    if (/^\/calls\/1\/calls\/[^/]+\/(say|capture\/dtmf|hangup)$/.test(req.url)) return json(res, 200, {});
    json(res, 404, { errorMessage: 'not found' });
  });
  cliniko = await listen(async (req, res) => {
    const url = new URL(req.url, 'http://x');
    if (url.pathname === '/v1/patients/5') {
      return json(res, 200, { id: 5, first_name: 'Fiksni', last_name: 'Broj', patient_phone_numbers: [{ phone_type: 'Home', number: '023 333 444' }] });
    }
    const am = /^\/v1\/individual_appointments\/(\d+)$/.exec(url.pathname);
    if (am && req.method === 'GET') return json(res, 200, { id: am[1], notes: '' });
    if (am && req.method === 'PATCH') {
      patched.push({ id: am[1], body: JSON.parse(await readBody(req)) });
      return json(res, 200, {});
    }
    json(res, 404, {});
  });
});

after(() => {
  infobip.close();
  cliniko.close();
  app?.close();
});

function makeCtx(overrides = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pwc-calls-'));
  const consentFile = path.join(dir, 'consent.txt');
  fs.writeFileSync(consentFile, '1\n2\n3\n4\n5\n7\n');
  const cfg = loadConfig({
    cliniko: { apiKey: 'K-uk1', userAgent: 'test (t@proprio.hr)', baseUrl: `http://127.0.0.1:${cliniko.address().port}/v1`, writeNotes: true },
    consent: { mode: 'allowlist', file: consentFile },
    voice: {
      enabled: true, baseUrl: `http://127.0.0.1:${infobip.address().port}`, apiKey: 'IBKEY', configurationId: 'CONF1',
      from: '38523000111', webhookUser: 'infobip', webhookPassword: 'tajna-lozinka-za-webhook', maxAttempts: 2, afterHours: 3,
    },
    timezone: ZG,
    receptionPassword: 'tajna',
    testPhone: '',
    ...overrides,
  });
  const db = openDb(':memory:');
  return { cfg, db, cliniko: new ClinikoClient(cfg.cliniko), voice: new InfobipVoice(cfg.voice) };
}

/** Podsjetnici za dan: svaki pacijent u drugom stanju. */
function seed(db) {
  const row = (id, phone, start) => ({
    reminder_key: `${id}|${start}`, patient_id: String(id), patient_name: `Pacijent ${id}`, phone, starts_at: start, local_date: DAY,
    appointments: JSON.stringify([{ kind: 'individual', id: `10${id}`, attendeeId: null }]),
  });
  const sent = (r, sentAt) => {
    db.claim(r);
    db.markSent(r.reminder_key, `wamid.${r.patient_id}`);
    db.raw.prepare('UPDATE reminders SET sent_at = ? WHERE reminder_key = ?').run(sentAt, r.reminder_key);
  };
  const r = {
    a: row(1, '385981111111', '2026-10-01T07:00:00Z'), // WhatsApp poslan jutros, bez odgovora -> poziv
    b: row(2, '385982222222', '2026-10-01T08:00:00Z'), // WhatsApp poslan prije pola sata -> čeka
    c: row(3, '385983333333', '2026-10-01T09:00:00Z'), // potvrdio na WhatsAppu -> ne zove se
    d: row(4, '385984444444', '2026-10-01T10:30:00Z'), // WhatsApp nije uspio (131026) -> poziv
    e: row(5, null, '2026-10-01T11:00:00Z'), // nema mobitela, ima fiksni -> poziv na fiksni
    f: row(6, '385986666666', '2026-10-01T12:00:00Z'), // nema privole -> ne zove se
    g: row(7, '385987777777', '2026-10-01T13:00:00Z'), // traži promjenu na WhatsAppu -> ne zove se
  };
  sent(r.a, '2026-09-30T08:00:00Z');
  sent(r.b, '2026-09-30T14:30:00Z');
  sent(r.c, '2026-09-30T08:00:00Z');
  db.setReply(db.get(r.c.reminder_key).id, 'confirmed', 'Potvrđujem');
  db.claim(r.d);
  db.markFailed(r.d.reminder_key, 131026, 'Message undeliverable');
  db.markSkipped(r.e, 'skipped_no_phone');
  db.markSkipped(r.f, 'skipped_no_consent');
  sent(r.g, '2026-09-30T08:00:00Z');
  db.setReply(db.get(r.g.reminder_key).id, 'change_requested', 'Trebam promjenu');
  return r;
}

let ctx;
let rows;

test('odabir: zove samo one bez potvrde, s privolom i brojem; čeka 3 h nakon WhatsAppa', async () => {
  ctx = makeCtx();
  rows = seed(ctx.db);
  const s = await runCalls({ ...ctx, date: DAY, dryRun: true, now: NOW });
  assert.deepEqual(s.preview.map((p) => p.patient), ['Pacijent 1', 'Pacijent 4', 'Pacijent 5']);
  assert.equal(s.skipped.waiting, 1);
  assert.equal(s.skipped.answered, 2);
  assert.match(s.preview[0].prompt, /termin sutra u 9 sati\. Za potvrdu dolaska pritisnite 1/);
  assert.match(s.preview[2].to, /^38523/); // fiksni broj
  assert.equal(ib.length, 0); // probni prikaz nikoga ne zove
});

test('pokretanje poziva: Infobip dobije broj, pošiljatelja i konfiguraciju', async () => {
  const s = await runCalls({ ...ctx, date: DAY, now: NOW });
  assert.equal(s.started, 3);
  const creates = ib.filter((r) => r.url === '/calls/1/calls');
  assert.deepEqual(creates.map((r) => r.body.endpoint), [
    { type: 'PHONE', phoneNumber: '385981111111' },
    { type: 'PHONE', phoneNumber: '385984444444' },
    { type: 'PHONE', phoneNumber: '38523333444' },
  ]);
  assert.equal(creates[0].body.from, '38523000111');
  assert.equal(creates[0].body.callsConfigurationId, 'CONF1');
  // poziv u tijeku se ne pokreće ponovno
  const again = await runCalls({ ...ctx, date: DAY, dryRun: true, now: NOW });
  assert.equal(again.preview.length, 0);
  assert.equal(again.skipped.inProgress, 3);
});

test('tijek poziva: tipka 1, tipka 2, bez odgovora; webhook traži prijavu', async () => {
  app = createServer(ctx);
  await new Promise((r) => app.listen(0, '127.0.0.1', r));
  base = `http://127.0.0.1:${app.address().port}`;
  const auth = 'Basic ' + Buffer.from('infobip:tajna-lozinka-za-webhook').toString('base64');
  const send = async (body, authorization = auth) => {
    const res = await fetch(`${base}/voice/events`, { method: 'POST', body: JSON.stringify(body), headers: { 'Content-Type': 'application/json', Authorization: authorization } });
    await ctx.voicePending;
    return res.status;
  };
  const ev = (type, callId, properties = {}) => ({ type, callId, callsConfigurationId: 'CONF1', timestamp: '2026-09-30T15:00:05Z', properties });
  const lastTo = (callId) => ib.filter((r) => r.url.startsWith(`/calls/1/calls/${callId}/`)).at(-1);

  assert.equal(await send(ev('CALL_ESTABLISHED', 'call-1'), 'Basic ' + Buffer.from('infobip:krivo').toString('base64')), 401);
  assert.equal(await send(ev('CALL_ESTABLISHED', 'call-1'), ''), 401);

  // Pacijent 1 pritisne 1 dok glas još čita
  assert.equal(await send(ev('CALL_ESTABLISHED', 'call-1')), 200);
  let r = lastTo('call-1');
  assert.ok(r.url.endsWith('/say'));
  assert.equal(r.body.language, 'hr');
  assert.deepEqual(r.body.stopOn, { type: 'DTMF', terminator: '#' });
  assert.match(r.body.text, /sutra u 9 sati/);
  await send(ev('SAY_FINISHED', 'call-1', { dtmf: '1' }));
  assert.equal(ctx.db.get(rows.a.reminder_key).reply, 'confirmed');
  r = lastTo('call-1');
  assert.ok(r.url.endsWith('/say'));
  assert.equal(r.body.text, 'Hvala, Vaš dolazak je potvrđen. Podsjećamo, plaćanje je moguće samo gotovinom. Doviđenja.');
  assert.equal(r.body.stopOn, undefined);
  await send(ev('SAY_FINISHED', 'call-1'));
  assert.ok(lastTo('call-1').url.endsWith('/hangup'));
  await send(ev('CALL_FINISHED', 'call-1', { callLog: { errorCode: { name: 'NORMAL_HANGUP' } } }));
  assert.deepEqual([ctx.db.callById('call-1').state, ctx.db.callById('call-1').outcome], ['finished', 'confirmed']);
  assert.deepEqual(patched.map((p) => [p.id, p.body.notes]), [['101', '[Poziv] Pacijent potvrdio dolazak.']]);

  // Pacijent 4 sasluša pa pritisne 2 (događaj nakon čekanja na tipku)
  await send([ev('CALL_ESTABLISHED', 'call-2')]); // Infobip može poslati i polje događaja
  await send(ev('SAY_FINISHED', 'call-2'));
  r = lastTo('call-2');
  assert.ok(r.url.endsWith('/capture/dtmf'));
  assert.deepEqual(r.body, { maxLength: 1, timeout: 8000 });
  await send({ results: [ev('DTMF_CAPTURED', 'call-2', { dtmf: '2' })] });
  assert.equal(ctx.db.get(rows.d.reminder_key).reply, 'change_requested');
  assert.match(lastTo('call-2').body.text, /Recepcija će Vas nazvati/);
  await send(ev('CALL_FINISHED', 'call-2'));
  assert.equal(ctx.db.callById('call-2').outcome, 'change_requested');

  // Pacijent 5 se javi ali ništa ne pritisne: pitanje se ponovi jednom, pa pozdrav i kraj
  await send(ev('CALL_ESTABLISHED', 'call-3'));
  await send(ev('SAY_FINISHED', 'call-3'));
  await send(ev('DTMF_CAPTURED', 'call-3', {}));
  assert.match(lastTo('call-3').body.text, /pritisnite 1/); // ponovljeno pitanje
  await send(ev('SAY_FINISHED', 'call-3'));
  await send(ev('DTMF_COLLECTED', 'call-3'));
  assert.match(lastTo('call-3').body.text, /Nismo zaprimili odgovor/);
  await send(ev('SAY_FINISHED', 'call-3'));
  assert.ok(lastTo('call-3').url.endsWith('/hangup'));
  await send(ev('CALL_FINISHED', 'call-3'));
  assert.equal(ctx.db.callById('call-3').outcome, 'no_input');
  assert.equal(ctx.db.get(rows.e.reminder_key).reply, null);

  // događaji za tuđi poziv se zanemaruju
  const before = ib.length;
  await send(ev('CALL_ESTABLISHED', 'tudji-poziv'));
  assert.equal(ib.length, before);
});

test('drugi pokušaj, nije se javio, pa nema više pokušaja; stranica recepcije', async () => {
  const s = await runCalls({ ...ctx, date: DAY, now: NOW });
  assert.equal(s.started, 1); // samo pacijent 5 (prvi poziv bez odgovora)
  const auth = 'Basic ' + Buffer.from('infobip:tajna-lozinka-za-webhook').toString('base64');
  await fetch(`${base}/voice/events`, {
    method: 'POST', headers: { Authorization: auth },
    body: JSON.stringify({ type: 'CALL_FAILED', callId: 'call-4', properties: { callLog: { errorCode: { name: 'NO_ANSWER' } } } }),
  });
  await ctx.voicePending;
  assert.equal(ctx.db.callById('call-4').outcome, 'no_answer');
  const third = await runCalls({ ...ctx, date: DAY, dryRun: true, now: NOW });
  assert.equal(third.preview.length, 0);
  assert.equal(third.skipped.attempts, 1);

  const byName = Object.fromEntries(statusRows(ctx.db, ZG, [DAY]).map((x) => [x.pacijent, x]));
  assert.equal(byName['Pacijent 1'].poziv, 'potvrdio tipkom 1');
  assert.equal(byName['Pacijent 4'].poziv, 'traži promjenu (tipka 2)');
  assert.equal(byName['Pacijent 4'].problem, true); // traži promjenu -> nazvati
  assert.equal(byName['Pacijent 5'].poziv, 'nije se javio (2×)');
  assert.equal(byName['Pacijent 5'].problem, true);
  assert.equal(byName['Pacijent 1'].problem, false);

  // WhatsApp više ne šalje podsjetnik onome tko je potvrdio tipkom
  assert.equal(ctx.db.claim({ ...rows.d, phone: '385984444444' }), false);
});

test('TEST_PHONE: poziv ide samo na testni broj', async () => {
  const c = makeCtx({ testPhone: '091 555 0000' });
  seed(c.db);
  const before = ib.length;
  await runCalls({ ...c, date: DAY, now: NOW });
  const creates = ib.slice(before).filter((r) => r.url === '/calls/1/calls');
  assert.equal(creates.length, 3);
  assert.ok(creates.every((r) => r.body.endpoint.phoneNumber === '385915550000'));
});

test('neispravan Infobip ključ zaustavlja krug i javlja se na /health', async () => {
  const c = makeCtx();
  seed(c.db);
  c.voice = new InfobipVoice({ ...c.cfg.voice, apiKey: 'KRIVO' });
  // lažni server odbija svaki drugi ključ (assert u handleru vraća grešku), zato zasebni server s 401
  const bad = await listen((req, res) => json(res, 401, { requestError: { serviceException: { text: 'Invalid login details' } } }));
  c.voice.base = `http://127.0.0.1:${bad.address().port}`;
  const s = await runCalls({ ...c, date: DAY, now: NOW });
  bad.close();
  assert.equal(s.started, 0);
  assert.equal(s.failed, 1); // stao nakon prvog
  assert.match(s.error, /401: Invalid login details/);
  const h = healthStatus({ lastCallRun: { at: 'x', error: s.error } });
  assert.equal(h.ok, false);
  assert.match(h.problems[0], /poziva/);
});

test('događaji s Infobipa: različiti oblici', () => {
  assert.deepEqual(normalizeEvents({ type: 'DTMF_CAPTURED', callId: 'c1', properties: { capturedDtmf: '1#' } }), [
    { type: 'DTMF_CAPTURED', callId: 'c1', digit: '1', errorName: null },
  ]);
  assert.equal(normalizeEvents([{ type: 'SAY_FINISHED', callId: 'c1', properties: { result: { dtmf: '2' } } }])[0].digit, '2');
  assert.equal(normalizeEvents({ type: 'CALL_FINISHED', properties: { call: { id: 'c9' }, callLog: { errorCode: { name: 'BUSY' } } } })[0].errorName, 'BUSY');
  assert.equal(normalizeEvents({ type: 'CALL_FINISHED', properties: { call: { id: 'c9' } } })[0].callId, 'c9');
  assert.deepEqual(normalizeEvents({ type: 'X' }), []); // bez ID-a poziva
  assert.deepEqual(normalizeEvents({ foo: 1 }), []);
});

test('izgovor sata i datuma', () => {
  const at = (h, m = 0) => new Date(Date.UTC(2026, 9, 1, h - 2, m)).toISOString(); // listopad 2026: UTC+2
  assert.equal(spokenTime(at(9), ZG), '9 sati');
  assert.equal(spokenTime(at(21), ZG), '21 sat');
  assert.equal(spokenTime(at(22), ZG), '22 sata');
  assert.equal(spokenTime(at(12), ZG), '12 sati');
  assert.equal(spokenTime(at(13), ZG), '13 sati');
  assert.equal(spokenTime(at(9, 30), ZG), '9 i 30');
  assert.equal(spokenTime(at(14, 5), ZG), '14 i 5');
});

test('fiksni broj vrijedi za poziv; postavke poziva se provjeravaju', () => {
  assert.equal(pickAnyPhone({ patient_phone_numbers: [{ phone_type: 'Home', number: '023 333 444' }] }), '38523333444');
  assert.equal(pickAnyPhone({ patient_phone_numbers: [{ phone_type: 'Home', number: '023 333 444' }, { phone_type: 'Mobile', number: '098 111 1111' }] }), '385981111111');
  assert.throws(() => assertConfig(loadConfig({ voice: { enabled: true } }), ['voice']), /INFOBIP_BASE_URL[\s\S]*INFOBIP_API_KEY[\s\S]*CALL_FROM[\s\S]*VOICE_WEBHOOK_PASSWORD/);
  const ok = makeCtx().cfg;
  assert.throws(() => assertConfig(ok, ['voice']), /INFOBIP_BASE_URL/); // samo https
  ok.voice.baseUrl = 'https://abc123.api.infobip.com';
  assert.doesNotThrow(() => assertConfig(ok, ['voice']));
  ok.voice.text.prompt = 'Podsjetnik bez vremena';
  assert.throws(() => assertConfig(ok, ['voice']), /CALL_TEXT/);
});

test('raspored: pozivi u satima poziva, jednom po satu, samo kad su uključeni', () => {
  const runs = [];
  let t = new Date('2026-09-30T15:00:10Z'); // 17:00 u Zagrebu
  const cfg = { timezone: ZG, hours: new Set([10, 17]), voice: { enabled: true, hours: new Set([17, 18]) } };
  const id = startScheduler({ cfg }, () => runs.push('r'), () => runs.push('p'), () => runs.push('c'), () => t);
  clearInterval(id);
  assert.deepEqual(runs.sort(), ['c', 'r']);
  const id2 = startScheduler({ cfg: { ...cfg, voice: { enabled: false, hours: new Set([17]) } } }, () => {}, () => {}, () => runs.push('X'), () => t);
  clearInterval(id2);
  assert.ok(!runs.includes('X'));
});

test('CALL_DEBUG: događaj ide u log, ali bez punog broja telefona', async () => {
  const c = makeCtx();
  c.cfg.voice.debug = true;
  const srv = createServer(c);
  await new Promise((r) => srv.listen(0, '127.0.0.1', r));
  const lines = [];
  const orig = console.log;
  console.log = (...a) => lines.push(a.join(' '));
  try {
    await fetch(`http://127.0.0.1:${srv.address().port}/voice/events`, {
      method: 'POST',
      headers: { Authorization: 'Basic ' + Buffer.from('infobip:tajna-lozinka-za-webhook').toString('base64') },
      body: JSON.stringify({ type: 'CALL_RECEIVED', callId: 'x1', properties: { call: { endpoint: { phoneNumber: '385981234567' } } } }),
    });
    await c.voicePending;
  } finally {
    console.log = orig;
    srv.close();
  }
  const line = lines.find((l) => l.includes('Infobip događaj'));
  assert.ok(line);
  assert.match(line, /CALL_RECEIVED/);
  assert.match(line, /38598\*\*\*4567/);
  assert.doesNotMatch(line, /385981234567/);
});

test('{terapeut} u tekstu poziva: ime iz Clinika ili "našim terapeutom"', async () => {
  const c = makeCtx();
  const r = seed(c.db);
  c.db.raw.prepare('UPDATE reminders SET practitioner_name = ? WHERE reminder_key = ?').run('Ivana Horvat', r.a.reminder_key);
  c.cfg.voice.text.prompt = 'Podsjećamo Vas na termin s {terapeut} {datum} u {sat}.';
  const s = await runCalls({ ...c, date: DAY, dryRun: true, now: NOW });
  assert.equal(s.preview[0].prompt, 'Podsjećamo Vas na termin s Ivana Horvat sutra u 9 sati.');
  assert.equal(s.preview[1].prompt, 'Podsjećamo Vas na termin s našim terapeutom sutra u 12 i 30.');
});
