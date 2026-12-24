"""
Upiši Slack postavke u config.json - i odmah probaj javlja li.

Zašto skripta, a ne nano: u config.json je i zoho lozinka i sve ostalo.
Jedan zarez viška i cijeli sustav ostane bez postavki - svaka skripta
pada na 'Nedostaje config.json', a ti to vidiš tek sutra ujutro kad ne
stigne nijedan podsjetnik. Ovako se datoteka pročita, dopuni i zapiše u
cijelosti, sve ostalo ostaje netaknuto.

Adresa webhooka je tajna: tko je ima, može pisati u taj kanal. Zato se
pri upisu ne ispisuje na ekran i ne ostaje u povijesti ljuske, a skripta
je nigdje ne ispisuje ni poslije - ni u potvrdi, ni uz grešku.

Nova datoteka nastaje uz staru pa se preimenuje preko nje, s istim
pravima: tako ni u jednom trenutku ne postoji polovična config.json, a
prava se ne prošire.

Pokretanje (ne kroz pokreni.sh - pita te, a ne bi bilo dobro da pritom
drži bravu nad Dropboxom):

    ~/venv/bin/python ~/Tgdgd/postavi_slack.py
    ~/venv/bin/python ~/Tgdgd/postavi_slack.py --proba   # samo probna poruka
"""

import argparse
import json
import os
import sys
from getpass import getpass
from pathlib import Path

import slack
from zoho_to_excel import CONFIG_PATH, load_config

import prava

POCETAK = "https://hooks.slack.com/"


def upisi(config: dict) -> None:
    """Zapiši config.json preko privremene datoteke, s istim pravima."""
    privremeno = CONFIG_PATH.with_suffix(".json.pisem")
    with open(privremeno, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
        f.write("\n")
    try:
        os.chmod(privremeno, os.stat(CONFIG_PATH).st_mode & 0o777)
    except OSError:
        prava.zakljucaj(privremeno)
    privremeno.replace(CONFIG_PATH)


def pitaj(pitanje: str, dosad: str) -> str:
    odgovor = input(f"{pitanje}{f' [{dosad}]' if dosad else ''}: ").strip()
    return odgovor or dosad


def proba(config: dict) -> int:
    if not slack.ukljucen(config):
        print("Nema upisane adrese webhooka - nema se kamo poslati.")
        return 1
    ime, mail = slack.potpis(config)
    print(f"Potpis: {ime or '(prazno)'} · {mail or '(prazno)'}")
    poruka = ("Proba iz Emmett aplikacije - javljanje termina radi. "
              "Ovo nije zamolba, slobodno zanemari.")
    if slack.posalji(config, poruka):
        print("Poruka je otišla. Pogledaj kanal.")
        return 0
    print("Poruka nije otišla - razlog piše iznad.")
    return 1


def main() -> int:
    p = argparse.ArgumentParser(description="Slack postavke za javljanje termina.")
    p.add_argument("--proba", action="store_true",
                   help="ne pitaj ništa, samo pošalji probnu poruku")
    p.add_argument("--provjeri", action="store_true",
                   help="provjeri je li webhook živ, bez poruke u kanalu")
    a = p.parse_args()

    config = load_config()
    if a.provjeri:
        ime, mail = slack.potpis(config)
        print(f"Potpis: {ime or '(prazno)'} · {mail or '(prazno)'}")
        print("\nOvako će izgledati poruka kad pomakneš termin:\n")
        print(slack.promjena(config, "Modul 1&2", "Split", "03.-04.10. 2026"))
        print()
        return 0 if slack.provjeri(config) else 1
    if a.proba:
        return proba(config)

    print("Adresu webhooka dobiješ na api.slack.com: Create New App -> From")
    print("scratch -> Incoming Webhooks -> Add New Webhook to Workspace.")
    print("Pri upisu se ne vidi na ekranu. Enter bez upisa ostavlja staru.\n")

    sada = (config.get("slack_webhook_url") or "").strip()
    if sada:
        print(f"Adresa je već upisana (…{sada[-6:]}).")
    adresa = getpass("Adresa webhooka: ").strip() or sada
    if not adresa:
        print("Bez adrese nema se što upisati.")
        return 1
    if not adresa.startswith(POCETAK):
        print(f"To ne izgleda kao Slackova adresa - treba početi s {POCETAK}")
        return 1

    ime = pitaj("Ime u poruci", (config.get("slack_potpis_ime")
                                 or config.get("instructor_name") or ""))
    mail = pitaj("Mail u poruci", (config.get("slack_potpis_mail")
                                   or config.get("zoho_email") or ""))

    config["slack_webhook_url"] = adresa
    config["slack_potpis_ime"] = ime
    config["slack_potpis_mail"] = mail
    upisi(config)
    print(f"\nUpisano u {CONFIG_PATH}")
    print("Ovako će izgledati poruka kad pomakneš termin:\n")
    print(slack.promjena(config, "Modul 1&2", "Split", "03.-04.10. 2026"))

    if input("\nPoslati probnu poruku u kanal? [D/n] ").strip().lower() in ("", "d", "da"):
        return proba(config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
