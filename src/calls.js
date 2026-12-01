// Automatski poziv kao rezerva za WhatsApp: zove pacijente koji do CALL_HOURS nisu potvrdili
// dolazak (ili WhatsApp nemaju). Robotski glas pročita podsjetnik, pacijent pritisne 1 ili 2.
import crypto from 'node:crypto';
import { pickAnyPhone, normalizePhone } from './phone.js';
import { hasConsent, loadAllowlist } from './consent.js';
import { targetDate, PRACTITIONER_FALLBACK } from './reminders.js';
import { formatForTemplate, todayIn, addDays, iso } from './time.js';
import { spokenTime, fillCallText, normalizeEvents } from './voice.js';
import { writeNote } from './webhook.js';
import { log, maskPhone } from './log.js';

const STALE_MS = 15 * 60_000; // poziv bez završnog događaja nakon 15 min smatra se završenim

/** "sutra" / "danas" / "1. listopada" – kako se dan termina izgovara. */
function spokenDay(localDate, startsAt, zone, now) {
  const today = todayIn(zone, now);
  if (localDate === today) return 'danas';
  if (localDate === addDays(today, 1)) return 'sutra';
  return formatForTemplate(startsAt, zone).datum.split(', ').pop();
}

/** Koga zvati za dan `date`: tko nije potvrdio preko WhatsAppa, s privolom i brojem telefona. */
export async function selectCallCandidates({ cfg, db, cliniko, date, now = new Date() }) {
  const allowlist = cfg.consent.mode === 'allowlist' ? loadAllowlist(cfg.consent.file) : new Set();
  const skipped = { answered: 0, waiting: 0, inProgress: 0, attempts: 0, noPhone: 0, noConsent: 0 };
  const candidates = [];

  for (const r of db.forDates([date])) {
    if (r.reply === 'confirmed' || r.reply === 'change_requested') {
      skipped.answered++;
      continue;
    }
    if (r.status === 'skipped_no_consent' || r.status === 'sending') continue;

    const calls = db.callsFor(r.reminder_key);
    if (calls.some((c) => c.state !== 'finished' && now - Date.parse(c.created_at) < STALE_MS)) {
      skipped.inProgress++;
      continue;
    }
    if (calls.length >= cfg.voice.maxAttempts) {
      skipped.attempts++;
      continue;
    }
    // Poslan i isporučen WhatsApp: pacijentu dati vremena da odgovori prije poziva.
    if (r.status === 'sent' && r.delivery !== 'failed') {
      const sentAt = Date.parse(r.sent_at || r.created_at);
      if (now - sentAt < cfg.voice.afterHours * 3600_000) {
        skipped.waiting++;
        continue;
      }
    }

    let phone = r.phone;
    if (!phone) {
      // Nema mobitela (nema ni WhatsAppa) – možda ima fiksni broj; privola se tada nije provjeravala.
      const patient = await cliniko.patientByLink(`/patients/${r.patient_id}`);
      phone = patient && !patient.archived_at && !patient.deleted_at ? pickAnyPhone(patient) : null;
      if (!phone) {
        skipped.noPhone++;
        continue;
      }
      if (!hasConsent(patient, phone, cfg.consent, allowlist)) {
        skipped.noConsent++;
        continue;
      }
    }
    const prompt = fillCallText(cfg.voice.text.prompt, {
      datum: spokenDay(r.local_date, r.starts_at, cfg.timezone, now),
      sat: spokenTime(r.starts_at, cfg.timezone),
      terapeut: r.practitioner_name || PRACTITIONER_FALLBACK,
    });
    candidates.push({ row: r, phone, attempt: calls.length + 1, prompt });
  }
  return { candidates, skipped };
}

/** Pokreće pozive za `date` (zadano: isti dan kao podsjetnici). Tijek poziva vodi handleVoiceEvent. */
export async function runCalls({ cfg, db, cliniko, voice, date, dryRun = false, now = new Date() }) {
  const localDate = date || targetDate(cfg.timezone, cfg.daysAhead, now);
  const { candidates, skipped } = await selectCallCandidates({ cfg, db, cliniko, date: localDate, now });
  const summary = { date: localDate, candidates: candidates.length, started: 0, failed: 0, error: null, skipped, preview: [] };

  for (const c of candidates) {
    if (dryRun) {
      summary.preview.push({ patient: c.row.patient_name, to: maskPhone(c.phone), attempt: c.attempt, prompt: c.prompt });
      continue;
    }
    // TEST_PHONE: kao i WhatsApp, svi pozivi idu samo na testni broj.
    const to = cfg.testPhone ? normalizePhone(cfg.testPhone) || cfg.testPhone : c.phone;
    try {
      const callId = await voice.createCall(to);
      db.insertCall({ callId, reminderKey: c.row.reminder_key, phone: to, attempt: c.attempt, prompt: c.prompt, at: iso(new Date()) });
      summary.started++;
      log.info(`Pokrenut poziv: pacijent ${c.row.patient_id}, ${maskPhone(to)}, pokušaj ${c.attempt}`);
    } catch (e) {
      summary.failed++;
      summary.error = e.message;
      log.error(`Poziv NIJE pokrenut: pacijent ${c.row.patient_id} (${maskPhone(c.phone)}): ${e.message}`);
      // Neispravan ključ ili broj pošiljatelja pogodio bi svaki poziv – ne nastavljati.
      if ([401, 403].includes(e.status)) break;
    }
  }
  return summary;
}

/** Testni poziv na vlastiti broj (server mora raditi da bi primio događaje). */
export async function startTestCall({ cfg, db, voice, to }) {
  const prompt = fillCallText(cfg.voice.text.prompt, { datum: 'sutra', sat: '10 sati', terapeut: PRACTITIONER_FALLBACK });
  const callId = await voice.createCall(to);
  db.insertCall({ callId, kind: 'test', phone: to, prompt, at: iso(new Date()) });
  return callId;
}

// ---- tijek poziva (događaji s Infobipa) ----

async function closeWith(call, text, { voice, db }) {
  db.updateCall(call.call_id, { stage: 'closing' });
  await voice.say(call.call_id, text);
}

async function onDigit(call, digit, ctx) {
  const { cfg, db, cliniko } = ctx;
  const outcome = digit === '1' ? 'confirmed' : digit === '2' ? 'change_requested' : null;
  if (!outcome) return onNoInput(call, ctx); // kriva tipka: ponovi pitanje
  db.updateCall(call.call_id, { digit, outcome });
  log.info(`Poziv ${maskPhone(call.phone)}: pritisnuto ${digit} (${outcome})`);

  if (call.kind === 'reminder' && call.reminder_key) {
    const reminder = db.get(call.reminder_key);
    if (reminder) {
      db.setReply(reminder.id, outcome, `[poziv] ${digit}`);
      if (cfg.cliniko.writeNotes && cliniko) {
        await writeNote(cliniko, reminder, outcome, 'Poziv').catch((e) => log.error('Upis napomene u Cliniko nije uspio:', e.message));
      }
    }
  }
  await closeWith(call, outcome === 'confirmed' ? cfg.voice.text.confirm : cfg.voice.text.change, ctx);
}

async function onNoInput(call, ctx) {
  const { cfg, db, voice } = ctx;
  if (call.prompts < 2) {
    db.updateCall(call.call_id, { stage: 'prompt', prompts: call.prompts + 1 });
    return voice.say(call.call_id, call.prompt, { stopOnDtmf: true });
  }
  db.updateCall(call.call_id, { outcome: 'no_input' });
  return closeWith(call, cfg.voice.text.noInput, ctx);
}

function finish(call, ev, db) {
  const outcome =
    call.outcome ||
    (call.answered_at ? 'no_input' : ev.errorName === 'NO_ANSWER' ? 'no_answer' : ev.errorName === 'BUSY' ? 'busy' : 'failed');
  const error = ['NORMAL_HANGUP', 'FINISHED', 'COMPLETED'].includes(ev.errorName) ? null : ev.errorName;
  db.updateCall(call.call_id, { state: 'finished', outcome, error, ended_at: iso(new Date()) });
  log.info(`Poziv ${maskPhone(call.phone)} završen: ${outcome}${error ? ` (${error})` : ''}`);
}

/** Jedan događaj s Infobipa. Događaji za nepoznate pozive se zanemaruju. */
export async function handleVoiceEvent(ev, ctx) {
  const { cfg, db, voice } = ctx;
  const call = db.callById(ev.callId);
  if (!call || call.state === 'finished') return;

  switch (ev.type) {
    case 'CALL_ESTABLISHED':
      db.updateCall(call.call_id, { state: 'answered', answered_at: iso(new Date()), stage: 'prompt', prompts: 1 });
      return voice.say(call.call_id, call.prompt, { stopOnDtmf: true });

    case 'SAY_FINISHED':
    case 'PLAY_FINISHED':
      if (call.stage === 'closing') return voice.hangup(call.call_id);
      if (call.outcome) return;
      if (ev.digit) return onDigit(call, ev.digit, ctx);
      db.updateCall(call.call_id, { stage: 'capture' });
      return voice.captureDtmf(call.call_id, cfg.voice.captureTimeoutMs);

    case 'CALL_FINISHED':
    case 'CALL_FAILED':
      return finish(call, ev, db);

    default:
      // DTMF_CAPTURED (prema shemi) ili DTMF_COLLECTED (prema opisu u dokumentaciji)
      if (/DTMF/.test(ev.type) && call.stage === 'capture' && !call.outcome) {
        return ev.digit ? onDigit(call, ev.digit, ctx) : onNoInput(call, ctx);
      }
  }
}

const sha = (s) => crypto.createHash('sha256').update(String(s)).digest();
const sameSecret = (a, b) => crypto.timingSafeEqual(sha(a), sha(b));

/** Webhook za Infobip događaje. Infobip se prijavljuje korisnikom i lozinkom (Basic) iz pretplate. */
export function handleVoiceRequest(req, res, rawBody, ctx) {
  const { cfg } = ctx;
  if (req.method !== 'POST') {
    res.writeHead(405);
    return res.end();
  }
  const [scheme, encoded] = String(req.headers.authorization || '').split(' ');
  const decoded = scheme === 'Basic' && encoded ? Buffer.from(encoded, 'base64').toString('utf8') : '';
  const i = decoded.indexOf(':');
  const userOk = sameSecret(decoded.slice(0, Math.max(i, 0)), cfg.voice.webhookUser);
  const passOk = sameSecret(decoded.slice(i + 1), cfg.voice.webhookPassword);
  if (!(i > 0 && userOk && passOk && cfg.voice.webhookPassword)) {
    log.warn('Infobip webhook bez ispravne prijave odbijen.');
    res.writeHead(401);
    return res.end();
  }
  let events;
  try {
    const body = JSON.parse(rawBody.toString('utf8'));
    // CALL_DEBUG: za prvi test – cijeli događaj u log (brojevi telefona skriveni)
    if (cfg.voice.debug) log.info('Infobip događaj:', JSON.stringify(body).replace(/\+?\d{8,15}/g, (m) => maskPhone(m)));
    events = normalizeEvents(body);
  } catch {
    res.writeHead(400);
    return res.end();
  }
  res.writeHead(200);
  res.end();
  for (const ev of events) {
    ctx.voicePending = (ctx.voicePending || Promise.resolve())
      .then(() => handleVoiceEvent(ev, ctx))
      .catch((e) => log.error(`Poziv – događaj ${ev.type}:`, e.message));
  }
}
