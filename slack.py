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


def provjeri(config: dict, javi=print) -> bool:
    """Je li webhook živ - bez ijedne poruke u kanalu.

    Šalje se namjerno prazno tijelo. Slack ga odbije prije nego išta
    objavi, ali odbijenica razlikuje dva slučaja: 'invalid_payload' znači
    da je webhook ispravan i da je poruka ta koja ne valja, a 'no_service'
    ili 'no_team' da webhook više ne postoji. Tako se adresa provjeri a da
    nikoga ne ometeš."""
    adresa = (config.get("slack_webhook_url") or "").strip()
    if not adresa:
        javi("Nema upisane adrese webhooka.")
        return False
    if not adresa.startswith("https://hooks.slack.com/"):
        javi("Adresa ne izgleda kao Slackova.")
        return False
    try:
        odgovor = requests.post(adresa, data=b"", timeout=TIMEOUT)
    except requests.RequestException as e:
        javi(f"Slack nije dostupan ({type(e).__name__}).")
        return False

    tekst = odgovor.text.strip()
    if "invalid_payload" in tekst or odgovor.status_code == 400:
        javi("Webhook je živ. (Slack je odbio praznu poruku, kako i treba - "
             "u kanalu se nije pojavilo ništa.)")
        return True
    if tekst == "ok":
        javi("Slack je primio praznu poruku - neobično, ali webhook radi.")
        return True
    javi(f"Webhook ne valja: HTTP {odgovor.status_code}, {tekst[:80]!r}. "
         f"'no_service' ili 'no_team' znači da je obrisan; "
         f"'channel_not_found' da kanal više ne postoji.")
    return False


def potpis(config: dict) -> tuple:
    """Instruktor i adresa u zadnja dva retka poruke.

    Fiksno, iz postavki, a ne iz ćelije M4 te tablice: tečaj uvijek vodi
    isti instruktor, a adresa je ona koju vidi onaj tko objavljuje
    termine - nije ista kao notify_email, na koju sustav javlja tebi.
    Iz tablice bi znao doći i zapis s tipfelerom."""
    ime = ((config.get("slack_potpis_ime") or "").strip()
           or (config.get("instructor_name") or "").strip())
    mail = ((config.get("slack_potpis_mail") or "").strip()
            or (config.get("zoho_email") or "").strip())
    return ime, mail


def _tekst(prvi_red: str, config: dict, kod: str, mjesto: str,
           datumi: str) -> str:
    """Najava, pa četiri retka: tečaj, datum, instruktor, mail.

    Oblik je zadan - tako ga čita onaj tko termine objavljuje - pa se
    nijedan red ne preskače ni kad je prazan: prazan red je vidljiv znak
    da u postavkama ili tablici nešto nedostaje."""
    ime, mail = potpis(config)
    return "\n".join([prvi_red,
                      f"{kod} {mjesto}".strip(),
                      datumi or "(bez datuma)",
                      ime or "(bez instruktora)",
                      mail or "(bez adrese)"])


def najava(config, kod, mjesto, datumi) -> str:
    """Tečaj koji dosad nije bio objavljen."""
    return _tekst("Molim najavu", config, kod, mjesto, datumi)


def promjena(config, kod, mjesto, datumi) -> str:
    """Tečaj koji je objavljen, pa mu se termin promijenio."""
    return _tekst("Molim promjenu", config, kod, mjesto, datumi)


def otkazivanje(config, kod, mjesto, datumi) -> str:
    """Tečaj koji silazi s rasporeda.

    Datum je onaj koji je objavljen, a ne novi - po njemu onaj tko
    objavljuje prepoznaje koji termin miče."""
    return _tekst("Molim otkaži ovaj tečaj", config, kod, mjesto, datumi)
