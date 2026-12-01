import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseHours } from './time.js';
import { normalizePhone } from './phone.js';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

/** Učitava .env iz mape projekta (ugrađeno u Node.js, bez dotenv-a). */
export function loadEnvFile(file = process.env.ENV_FILE || path.join(ROOT, '.env')) {
  if (fs.existsSync(file)) process.loadEnvFile(file);
}

const bool = (v, def = false) =>
  v === undefined || v === '' ? def : ['1', 'true', 'da', 'yes'].includes(String(v).toLowerCase());
const int = (v, def) => (v === undefined || v === '' ? def : Number.parseInt(v, 10));
const num = (v, def) => (v === undefined || v === '' ? def : Number.parseFloat(v));

/** Što ide u {{1}}, {{2}}… predloška, redom. Mora odgovarati odobrenom predlošku kod Mete. */
export const TEMPLATE_PARAM_NAMES = ['ime', 'terapeut', 'datum', 'sat'];
const list = (v, def) => String(v || def).split(',').map((x) => x.trim().toLowerCase()).filter(Boolean);

export const DEFAULT_CALL_TEXT = {
  prompt: 'Dobar dan, ovo je automatski poziv Proprio Centra. Podsjećamo Vas na termin {datum} u {sat}. ' +
    'Za potvrdu dolaska pritisnite 1. Ako trebate promijeniti termin, pritisnite 2.',
  confirm: 'Hvala, Vaš dolazak je potvrđen. Podsjećamo, plaćanje je moguće samo gotovinom. Doviđenja.',
  change: 'Hvala. Recepcija će Vas nazvati radi dogovora novog termina. Doviđenja.',
  noInput: 'Nismo zaprimili odgovor. Ako trebate promijeniti termin, nazovite Proprio Centar. Doviđenja.',
};

const rel = (p) => (path.isAbsolute(p) || p === ':memory:' ? p : path.join(ROOT, p));

export function loadConfig(overrides = {}) {
  const env = process.env;
  const cfg = {
    cliniko: {
      apiKey: env.CLINIKO_API_KEY || '',
      userAgent: env.CLINIKO_USER_AGENT || '',
      baseUrl: env.CLINIKO_BASE_URL || '', // samo za testove
      includeGroup: bool(env.CLINIKO_INCLUDE_GROUP, true),
      writeNotes: bool(env.CLINIKO_WRITE_NOTES, false),
    },
    wa: {
      token: env.WA_TOKEN || '',
      phoneNumberId: env.WA_PHONE_NUMBER_ID || '',
      graphVersion: env.WA_GRAPH_VERSION || 'v23.0',
      appSecret: env.WA_APP_SECRET || '',
      verifyToken: env.WA_VERIFY_TOKEN || '',
      baseUrl: env.WA_BASE_URL || '', // samo za testove
      templateName: env.WA_TEMPLATE_NAME || 'podsjetnik_termin',
      templateLang: env.WA_TEMPLATE_LANG || 'hr',
      templateParams: list(env.WA_TEMPLATE_PARAMS, 'ime,terapeut,datum,sat'),
      buttonConfirm: env.WA_BUTTON_CONFIRM || 'Potvrđujem',
      buttonChange: env.WA_BUTTON_CHANGE || 'Trebam promjenu',
      replyConfirm: env.WA_REPLY_CONFIRM ?? '',
      replyChange: env.WA_REPLY_CHANGE ?? '',
    },
    consent: {
      mode: (env.CONSENT_MODE || 'allowlist').toLowerCase(),
      fieldName: env.CONSENT_FIELD_NAME || 'WhatsApp podsjetnici',
      file: rel(env.CONSENT_FILE || './consent.txt'),
    },
    // Automatski pozivi (Infobip) – rezerva za one koji ne potvrde preko WhatsAppa.
    voice: {
      enabled: bool(env.CALL_ENABLED, false),
      debug: bool(env.CALL_DEBUG, false),
      baseUrl: (env.INFOBIP_BASE_URL || '').replace(/\/$/, ''),
      apiKey: env.INFOBIP_API_KEY || '',
      configurationId: env.INFOBIP_CALLS_CONFIGURATION_ID || '',
      from: normalizePhone(env.CALL_FROM) || '',
      voiceName: env.CALL_VOICE || '',
      hours: parseHours(env.CALL_HOURS || '17,18'),
      afterHours: num(env.CALL_AFTER_HOURS, 3),
      maxAttempts: int(env.CALL_MAX_ATTEMPTS, 2),
      captureTimeoutMs: int(env.CALL_CAPTURE_TIMEOUT_MS, 8000),
      webhookPath: (env.VOICE_WEBHOOK_PATH || '/voice/events').replace(/\/$/, ''),
      webhookUser: env.VOICE_WEBHOOK_USER || 'infobip',
      webhookPassword: env.VOICE_WEBHOOK_PASSWORD || '',
      text: {
        prompt: env.CALL_TEXT || DEFAULT_CALL_TEXT.prompt,
        confirm: env.CALL_TEXT_CONFIRM || DEFAULT_CALL_TEXT.confirm,
        change: env.CALL_TEXT_CHANGE || DEFAULT_CALL_TEXT.change,
        noInput: env.CALL_TEXT_NO_INPUT || DEFAULT_CALL_TEXT.noInput,
      },
    },
    timezone: env.TIMEZONE || 'Europe/Zagreb',
    daysAhead: int(env.REMINDER_DAYS_AHEAD, 1),
    hours: parseHours(env.REMINDER_HOURS || '10-19'),
    port: int(env.PORT, 3000),
    webhookPath: (env.WEBHOOK_PATH || '/whatsapp/webhook').replace(/\/$/, ''),
    receptionPassword: env.RECEPTION_PASSWORD || '',
    dbPath: rel(env.DB_PATH || './data/proprio-whatsapp.db'),
    retentionDays: int(env.RETENTION_DAYS, 90),
    dryRun: bool(env.DRY_RUN, false),
    testPhone: env.TEST_PHONE || '',
  };
  return deepMerge(cfg, overrides);
}

/** Provjera da su postavljene varijable potrebne za određeni dio sustava. */
export function assertConfig(cfg, parts) {
  const missing = [];
  if (parts.includes('cliniko')) {
    if (!cfg.cliniko.apiKey) missing.push('CLINIKO_API_KEY');
    if (!/\(.+@.+\)/.test(cfg.cliniko.userAgent)) missing.push('CLINIKO_USER_AGENT (mora sadržavati e-mail u zagradama)');
  }
  if (parts.includes('whatsapp')) {
    if (!cfg.wa.token) missing.push('WA_TOKEN');
    if (!cfg.wa.phoneNumberId) missing.push('WA_PHONE_NUMBER_ID');
    const p = cfg.wa.templateParams;
    if (!p.length || p.some((x) => !TEMPLATE_PARAM_NAMES.includes(x))) {
      missing.push(`WA_TEMPLATE_PARAMS (redom, odvojeno zarezom: ${TEMPLATE_PARAM_NAMES.join(', ')})`);
    }
  }
  if (parts.includes('webhook')) {
    // Bez App Secreta ne može se provjeriti potpis, pa bi bilo tko mogao lažirati odgovore pacijenata.
    if (!cfg.wa.appSecret) missing.push('WA_APP_SECRET');
    if (cfg.wa.verifyToken.length < 16) missing.push('WA_VERIFY_TOKEN (dugi nasumični niz, npr. rezultat naredbe "openssl rand -hex 16")');
  }
  if (parts.includes('voice')) {
    const v = cfg.voice;
    if (!/^https:\/\//.test(v.baseUrl)) missing.push('INFOBIP_BASE_URL (https://… iz Infobip portala)');
    if (!v.apiKey) missing.push('INFOBIP_API_KEY');
    if (!v.configurationId) missing.push('INFOBIP_CALLS_CONFIGURATION_ID');
    if (!v.from) missing.push('CALL_FROM (broj s kojeg se zove, od Infobipa)');
    if (v.webhookPassword.length < 16) missing.push('VOICE_WEBHOOK_PASSWORD (dugi nasumični niz, isti kao u Infobip pretplati)');
    if (!v.text.prompt.includes('{sat}')) missing.push('CALL_TEXT (mora sadržavati {sat})');
  }
  if (!['custom_field', 'allowlist', 'all'].includes(cfg.consent.mode)) {
    missing.push('CONSENT_MODE (custom_field, allowlist ili all)');
  }
  if (missing.length) {
    throw new Error('Nedostaju ili su neispravne postavke u .env:\n  - ' + missing.join('\n  - '));
  }
}

function deepMerge(target, src) {
  for (const [k, v] of Object.entries(src || {})) {
    if (v && typeof v === 'object' && !Array.isArray(v) && !(v instanceof Set)) target[k] = deepMerge(target[k] || {}, v);
    else target[k] = v;
  }
  return target;
}
