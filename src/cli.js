#!/usr/bin/env node
// Naredbe (pokretati iz mape projekta):
//   npm run check                                  – provjera veze s Clinikoom i WhatsAppom
//   npm run preview                                – što bi se poslalo sutra (NIŠTA ne šalje)
//   npm run preview -- --date=2026-10-01           – isto, za određeni dan
//   npm run send                                   – ručno slanje podsjetnika za sutra
//   npm run status -- --date=2026-10-01            – pregled zapisa za dan
//   npm run calls -- --dry-run                     – koga bi automatski poziv zvao (NIKOGA ne zove)
//   npm run calls                                  – odmah pokreni pozive (server mora raditi zbog događaja)
//   npm run call-test -- --to=0981234567           – testni poziv na vlastiti broj
import { loadEnvFile, loadConfig, assertConfig } from './config.js';
import { openDb } from './db.js';
import { ClinikoClient } from './cliniko.js';
import { WhatsAppClient } from './whatsapp.js';
import { runReminders, targetDate } from './reminders.js';
import { statusRows } from './status.js';
import { InfobipVoice } from './voice.js';
import { runCalls, startTestCall } from './calls.js';
import { normalizePhone } from './phone.js';

const [cmd, ...rest] = process.argv.slice(2);
const flags = Object.fromEntries(rest.map((a) => a.replace(/^--/, '').split('=')).map(([k, v]) => [k, v ?? true]));

async function check(cfg) {
  assertConfig(cfg, ['cliniko']);
  const cliniko = new ClinikoClient(cfg.cliniko);
  const user = await cliniko.currentUser();
  console.log(`✔ Cliniko: spojeno kao ${user.first_name ?? ''} ${user.last_name ?? ''} (${cliniko.baseUrl})`);

  try {
    assertConfig(cfg, ['whatsapp']);
  } catch (e) {
    console.log('✘ WhatsApp:', e.message);
    return;
  }
  const url = `https://graph.facebook.com/${cfg.wa.graphVersion}/${cfg.wa.phoneNumberId}?fields=display_phone_number,verified_name,quality_rating,platform_type`;
  const data = await (await fetch(url, { headers: { Authorization: `Bearer ${cfg.wa.token}` } })).json();
  if (data.error) console.log(`✘ WhatsApp: ${data.error.code} ${data.error.message}`);
  else console.log(`✔ WhatsApp: ${data.verified_name} ${data.display_phone_number}, kvaliteta: ${data.quality_rating}, platforma: ${data.platform_type}`);

  if (!cfg.voice.enabled) return console.log('– Automatski pozivi: isključeni (CALL_ENABLED=false)');
  try {
    assertConfig(cfg, ['voice']);
    const conf = await new InfobipVoice(cfg.voice).getConfiguration();
    console.log(`✔ Infobip pozivi: konfiguracija "${conf.name || conf.id || cfg.voice.configurationId}", zove se s ${cfg.voice.from}`);
  } catch (e) {
    console.log('✘ Infobip pozivi:', e.message);
  }
}

async function main() {
  loadEnvFile();
  const cfg = loadConfig();
  switch (cmd) {
    case 'check':
      return check(cfg);

    case 'reminders': {
      const dryRun = Boolean(flags['dry-run']) || cfg.dryRun;
      assertConfig(cfg, dryRun ? ['cliniko'] : ['cliniko', 'whatsapp']);
      const db = openDb(cfg.dbPath);
      const s = await runReminders({
        cfg, db, dryRun,
        cliniko: new ClinikoClient(cfg.cliniko),
        wa: dryRun ? null : new WhatsAppClient(cfg.wa),
        date: typeof flags.date === 'string' ? flags.date : undefined,
      });
      console.log(`\nDatum: ${s.date} | termina: ${s.appointments} | pacijenata: ${s.patients}`);
      if (dryRun) {
        console.log('\nPROBNI PRIKAZ – ništa nije poslano:\n');
        for (const p of s.preview) {
          if (p.skip) console.log(`  – ${p.patient}: preskočeno (${p.skip})`);
          else console.log(`  ${p.alreadySent ? '(već poslano) ' : ''}${p.patient} -> ${p.to}: ${cfg.wa.templateParams.map((k, i) => `{{${i + 1}}} ${k}="${p.params[i]}"`).join(', ')}`);
        }
      } else {
        console.log(`Poslano: ${s.sent} | već poslano ranije: ${s.alreadySent} | greške pacijenta: ${s.failed} | odgođeno: ${s.deferred}`);
        if (s.accountError) {
          console.log(`\n✘ Greška računa/postavki (nije do pacijenata, ponovit će se): ${s.accountError}`);
          process.exitCode = 1;
        }
      }
      console.log(`Bez mobitela: ${s.noPhone} | bez privole: ${s.noConsent}`);
      return;
    }

    case 'status': {
      const db = openDb(cfg.dbPath);
      const date = typeof flags.date === 'string' ? flags.date : targetDate(cfg.timezone, 0);
      console.table(statusRows(db, cfg.timezone, [date]).map(({ problem, datum, ...r }) => r));
      return;
    }

    case 'calls': {
      const dryRun = Boolean(flags['dry-run']);
      assertConfig(cfg, dryRun ? ['cliniko'] : ['cliniko', 'voice']);
      const db = openDb(cfg.dbPath);
      const s = await runCalls({
        cfg, db, dryRun,
        cliniko: new ClinikoClient(cfg.cliniko),
        voice: dryRun ? null : new InfobipVoice(cfg.voice),
        date: typeof flags.date === 'string' ? flags.date : undefined,
      });
      console.log(`\nDatum: ${s.date} | za poziv: ${s.candidates}`);
      if (dryRun) {
        console.log('\nPROBNI PRIKAZ – nikoga se ne zove:\n');
        for (const p of s.preview) console.log(`  ${p.patient} -> ${p.to} (pokušaj ${p.attempt}): "${p.prompt}"`);
      } else {
        console.log(`Pokrenuto: ${s.started} | neuspjelo: ${s.failed}`);
        if (s.error) process.exitCode = 1;
      }
      const k = s.skipped;
      console.log(`Već odgovorili: ${k.answered} | čeka odgovor na WhatsApp: ${k.waiting} | poziv u tijeku: ${k.inProgress} | ` +
        `iscrpljeni pokušaji: ${k.attempts} | bez broja: ${k.noPhone} | bez privole: ${k.noConsent}`);
      return;
    }

    case 'call-test': {
      assertConfig(cfg, ['voice']);
      const to = normalizePhone(typeof flags.to === 'string' ? flags.to : '');
      if (!to) throw new Error('Upiši broj: npm run call-test -- --to=0981234567');
      const callId = await startTestCall({ cfg, db: openDb(cfg.dbPath), voice: new InfobipVoice(cfg.voice), to });
      console.log(`Poziv pokrenut (${callId}). Javi se, poslušaj i pritisni 1 ili 2; ishod piše u logu servera.`);
      return;
    }

    default:
      console.log('Naredbe: check | reminders [--dry-run] [--date=YYYY-MM-DD] | status [--date=YYYY-MM-DD] | ' +
        'calls [--dry-run] [--date=YYYY-MM-DD] | call-test --to=BROJ');
  }
}

main().catch((e) => {
  console.error('GREŠKA:', e.message);
  process.exit(1);
});
