// Automatski pozivi preko Infobip Calls API-ja: hrvatski robotski glas, pacijent pritišće 1 ili 2.
// Dokumentacija: https://www.infobip.com/docs/api/channels/voice/calls
import { zonedParts } from './time.js';

export class VoiceError extends Error {
  constructor(status, message) {
    super(`Infobip ${status}: ${message}`);
    this.status = status;
  }
}

export class InfobipVoice {
  constructor({ baseUrl, apiKey, configurationId, from, voiceName = '' }) {
    this.base = String(baseUrl || '').replace(/\/$/, '');
    this.apiKey = apiKey;
    this.configurationId = configurationId;
    this.from = from;
    this.voiceName = voiceName;
  }

  async request(path, body, method = 'POST') {
    let res;
    try {
      res = await fetch(this.base + path, {
        method,
        headers: { Authorization: `App ${this.apiKey}`, 'Content-Type': 'application/json', Accept: 'application/json' },
        body: method === 'GET' ? undefined : JSON.stringify(body ?? {}),
        signal: AbortSignal.timeout(15_000),
      });
    } catch (e) {
      throw new VoiceError(0, e.message);
    }
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = {};
    }
    if (!res.ok) {
      const msg = data?.requestError?.serviceException?.text || data?.errorMessage || data?.message || text.slice(0, 200);
      throw new VoiceError(res.status, msg || res.statusText);
    }
    return data;
  }

  /** Provjera ključa i konfiguracije poziva (npm run check). */
  getConfiguration() {
    return this.request(`/calls/1/configurations/${encodeURIComponent(this.configurationId)}`, null, 'GET');
  }

  /** Pokreće poziv; daljnji tijek javlja Infobip događajima na webhook. Vraća ID poziva. */
  async createCall(to, { maxDuration = 150, customData } = {}) {
    const data = await this.request('/calls/1/calls', {
      endpoint: { type: 'PHONE', phoneNumber: to },
      from: this.from,
      connectTimeout: 30,
      maxDuration,
      callsConfigurationId: this.configurationId,
      ...(customData ? { customData } : {}),
    });
    if (!data.id) throw new VoiceError(0, 'odgovor bez ID-a poziva');
    return data.id;
  }

  /** Čita tekst hrvatskim glasom; uz stopOnDtmf pritisak tipke prekida čitanje i javlja se u SAY_FINISHED. */
  say(callId, text, { stopOnDtmf = false } = {}) {
    return this.request(`/calls/1/calls/${encodeURIComponent(callId)}/say`, {
      text,
      language: 'hr',
      preferences: this.voiceName ? { voiceName: this.voiceName } : { voiceGender: 'FEMALE' },
      ...(stopOnDtmf ? { stopOn: { type: 'DTMF', terminator: '#' } } : {}),
    });
  }

  /** Čeka jednu tipku nakon što je tekst pročitan. */
  captureDtmf(callId, timeoutMs) {
    return this.request(`/calls/1/calls/${encodeURIComponent(callId)}/capture/dtmf`, { maxLength: 1, timeout: timeoutMs });
  }

  hangup(callId) {
    return this.request(`/calls/1/calls/${encodeURIComponent(callId)}/hangup`, { errorCode: 'NORMAL_HANGUP' });
  }
}

/** Pritisnuta tipka iz događaja. Infobip je ne zove svugdje isto (dtmf, capturedDtmf...), pa se traži po imenu polja. */
function findDigit(obj, depth = 0) {
  if (!obj || typeof obj !== 'object' || depth > 2) return null;
  for (const [k, v] of Object.entries(obj)) {
    if (typeof v === 'string' && /dtmf|digit/i.test(k) && /^[0-9*#]+$/.test(v.trim())) return v.trim()[0];
  }
  for (const v of Object.values(obj)) {
    const d = findDigit(v, depth + 1);
    if (d) return d;
  }
  return null;
}

/**
 * Pretvara ono što Infobip pošalje na webhook u popis jednostavnih događaja
 * { type, callId, digit, errorName }. Prima jedan događaj, polje ili { results: [...] }.
 */
export function normalizeEvents(body) {
  const list = Array.isArray(body) ? body : Array.isArray(body?.results) ? body.results : Array.isArray(body?.events) ? body.events : [body];
  return list
    .filter((e) => e && typeof e === 'object' && e.type)
    .map((e) => {
      const p = e.properties || {};
      return {
        type: String(e.type),
        callId: e.callId || p.call?.id || p.callId || null,
        digit: findDigit(p) || findDigit({ dtmf: e.dtmf, capturedDtmf: e.capturedDtmf }),
        errorName: p.callLog?.errorCode?.name || p.errorCode?.name || p.call?.state || null,
      };
    })
    .filter((e) => e.callId);
}

/** "9 sati", "21 sat", "22 sata", "9 i 30" – kako se sat izgovara. */
export function spokenTime(utcIso, zone) {
  const { hour: h, minute: m } = zonedParts(new Date(utcIso), zone);
  if (m) return `${h} i ${m}`;
  const last = h % 10;
  const word = last === 1 && h !== 11 ? 'sat' : [2, 3, 4].includes(last) && ![12, 13, 14].includes(h) ? 'sata' : 'sati';
  return `${h} ${word}`;
}

/** Popunjava {datum}, {sat} i {terapeut} u tekstu poziva. */
export const fillCallText = (template, { datum, sat, terapeut = '' }) =>
  template.replaceAll('{datum}', datum).replaceAll('{sat}', sat).replaceAll('{terapeut}', terapeut);
