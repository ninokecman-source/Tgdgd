"""
Javi na Slack kad se promijeni raspored tečajeva.

Ide preko Incoming Webhooka: na api.slack.com napraviš aplikaciju, dodaš
joj Incoming Webhook za jedan kanal i dobiješ adresu oblika
https://hooks.slack.com/services/T.../B.../... Ta adresa ide u
config.json pod 'slack_webhook_url'. Kanal je u njoj zapisan, pa se
nigdje ne zadaje posebno - da poruke idu drugdje, treba druga adresa.

Ta adresa JE tajna: tko je ima, može pisati u taj kanal. Zato stoji samo
u config.json, koji je izvan gita, i nikad se ne ispisuje - ni u logu, ni
uz grešku.

Dvije stvari koje ovo namjerno NE radi:

  1. NE RUŠI POSAO. Slack je usputna obavijest, a ne razlog da promjena
     datuma padne. Tablica je u tom trenutku već spremljena. Zato svaka
     greška izlazi kao poruka u logu, a posao se nastavlja - vidjet ćeš
     je u mailu koji svaka tri dana šalje provjeri_logove.py.

  2. NE ŠALJE IMENA. U kanal idu samo modul, grad i datum. Tko je na
     tečaju, koliko je platio i kako mu je adresa ostaje u tablici -
     Slack je zajednički prostor i ne zna se tko sve u njega gleda.
"""

import json

import requests

# Slack webhook odgovori su brzi; dulje čekanje znači da nešto ne valja,
# a posao koji ga je pozvao drži bravu nad cijelim Dropboxom.
TIMEOUT = 10


def ukljucen(config: dict) -> bool:
    return bool((config.get("slack_webhook_url") or "").strip())


def posalji(config: dict, tekst: str, javi=print) -> bool:
    """Pošalji poruku u kanal. Vrati je li otišla.

    `tekst` je Slackov mrkdwn: *podebljano*, _ukošeno_, `kod`."""
    adresa = (config.get("slack_webhook_url") or "").strip()
    if not adresa:
        return False
    if not adresa.startswith("https://hooks.slack.com/"):
        javi("[!] slack_webhook_url ne izgleda kao Slackova adresa "
             "(treba početi s https://hooks.slack.com/). Ne šaljem ništa.")
        return False

    try:
        odgovor = requests.post(
            adresa,
            data=json.dumps({"text": tekst}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            timeout=TIMEOUT,
        )
    except requests.RequestException as e:
        # Bez adrese u poruci - završila bi u logu, a log se šalje mailom.
        javi(f"[!] Slack nije dostupan ({type(e).__name__}), poruka nije "
             f"poslana. Promjena u tablici je svejedno spremljena.")
        return False

    if odgovor.status_code != 200 or odgovor.text.strip() != "ok":
        # Slack na grešku vrati kratak tekst: 'no_service', 'invalid_payload',
        # 'channel_not_found'. Koristan je, a tajnu ne sadrži.
        javi(f"[!] Slack je odbio poruku (HTTP {odgovor.status_code}: "
             f"{odgovor.text.strip()[:80]}). Promjena u tablici je svejedno "
             f"spremljena.")
        return False

    javi("  javljeno na Slack")
    return True


def red_tecaja(kod: str, mjesto: str, datumi: str) -> str:
    return f"*{kod} · {mjesto}* — {datumi}"


def promjena_datuma(kod, mjesto, stari, novi) -> str:
    return (f":calendar: Novi termin\n"
            f"{red_tecaja(kod, mjesto, novi)}\n"
            f"_staro: {stari or 'bez datuma'}_")


def novi_tecaj(kod, mjesto, datumi) -> str:
    return (f":new: Otvoren tečaj\n"
            f"{red_tecaja(kod, mjesto, datumi)}")


def preimenovan(stari_kod, staro_mjesto, kod, mjesto, datumi) -> str:
    return (f":pencil2: Izmijenjen tečaj\n"
            f"{red_tecaja(kod, mjesto, datumi)}\n"
            f"_bio: {stari_kod} · {staro_mjesto}_")


def parkiran(kod, mjesto, datumi) -> str:
    return (f":pause_button: Tečaj je maknut iz rasporeda\n"
            f"{red_tecaja(kod, mjesto, datumi or 'bez datuma')}")


def vracen(kod, mjesto, datumi) -> str:
    return (f":arrow_forward: Tečaj je vraćen u raspored\n"
            f"{red_tecaja(kod, mjesto, datumi or 'bez datuma')}")
