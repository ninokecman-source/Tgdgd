"""
Pregleda logove ostalih skripti i pošalje mail ako nađe problem.

Namijenjeno pokretanju iz crona (npr. svaka 3 dana). Pamti dokle je zadnji
put pročitala svaki log, pa javlja samo ono što je novo - inače bi ti svaki
put slala iste stare greške.

Javlja dvije vrste problema:

  1. GREŠKE u logu - tracebackovi, poruke koje počinju s [!] ili [GREŠKA],
     izvodi koji se ne poklapaju sa saldom, neuspjela slanja.
  2. TIŠINU - ako u nekom logu od zadnje provjere nema baš nikakvog novog
     retka, znači da se ta skripta uopće nije pokrenula (ugašen cron,
     ugašeno računalo, pobrisana skripta).

Ako nema ni jednog ni drugog, ne šalje ništa - nema smisla puniti ti
sandučić porukama "sve je u redu".

Pokretanje:
    python3 provjeri_logove.py           # tiho, javlja samo probleme
    python3 provjeri_logove.py --test    # pošalje mail bez obzira na sve
    python3 provjeri_logove.py --ispis   # ispiše nalaz umjesto slanja maila
"""

import argparse
import json
import re
import sys
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

from zoho_to_excel import load_config, with_retry

import posta
import predlosci

import prava

STATE_PATH = Path(__file__).with_name("log_check_state.json")

# Logovi koji se prate, ako u config.json nije navedeno drugačije.
DEFAULT_LOGS = {
    "prijave i podsjetnici": str(Path(__file__).with_name("log.txt")),
    "izvodi i Solo": str(Path.home() / "Tgdgd-bank-solo" / "bank_solo" / "sync.log"),
}

# Zaglavlje koje pokreni.sh upiše prije svakog pokretanja. Po njemu se zna
# u kojem je prolazu kojeg posla greška nastala - a bez toga se ne može
# reći je li je kasniji prolaz istog posla prešao. web/skupi.py uvozi ovaj
# isti uzorak, da oblik zaglavlja bude zapisan na jednom mjestu.
ZAGLAVLJE = re.compile(r"^=== (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (.+?)\s*===$")

# Redak se smatra problemom ako sadrži nešto od ovoga.
PROBLEM_UZORCI = [
    re.compile(r"Traceback \(most recent call last\)"),
    re.compile(r"\[!\]"),
    re.compile(r"\[GREŠKA\]", re.IGNORECASE),
    re.compile(r"\[UPOZORENJE\]", re.IGNORECASE),
    re.compile(r"NE VALJA"),
    re.compile(r"nije poslan", re.IGNORECASE),
    re.compile(r"ne mogu", re.IGNORECASE),
    re.compile(r"Errno"),
    re.compile(r"Error:", re.IGNORECASE),
]


def load_state() -> dict:
    if STATE_PATH.exists():
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(state: dict) -> None:
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)


def procitaj_novo(path: Path, zadnja_pozicija: int) -> tuple:
    """Vrati (novi_tekst, nova_pozicija). Ako je log kraći nego prošli put
    (obrisan ili skraćen), čita se ispočetka."""
    velicina = path.stat().st_size
    if zadnja_pozicija > velicina:
        zadnja_pozicija = 0

    # Pozicija je broj bajtova (iz stat), pa se i čita u bajtovima; tekstualni
    # seek očekuje svoju oznaku, ne bajt, i zna se izgubiti na kvačicama.
    with open(path, "rb") as f:
        f.seek(zadnja_pozicija)
        podaci = f.read()
    return podaci.decode("utf-8", errors="replace"), velicina


# Boje terminala (rclone ih pise i kad ne gleda covjek) i tudi HTML. rclone
# ispise tijelo tudeg HTTP odgovora kakvo jest, pa kad Dropbox umjesto podatka
# vrati stranicu s greskom, u log padne komad HTML-a. Na stranici se to 11.11.
# vidjelo kao tri retka <img src="...target-miss.svg" alt="Error: 504"/>:
# tocno, ali neupotrebljivo - ni sto je palo ni je li vazno.
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
HTML_OZNAKA = re.compile(
    r"<\s*/?\s*(?:!doctype|html|head|body|title|img|div|span|p|a|br|meta"
    r"|link|script|style)\b", re.IGNORECASE)
# Broj se prihvaca samo uz rijec koja ga objasnjava ("Error: 504",
# "<title>502", "504 Gateway Time-out"); goli trocifreni broj u HTML-u je
# cesce sirina slike nego status.
HTTP_KOD = [
    re.compile(r"(?:error|http|status|code)\D{0,3}\b([45]\d\d)\b", re.I),
    re.compile(r"<title>\s*([45]\d\d)\b", re.I),
    re.compile(r"\b([45]\d\d)\s+[A-Z][a-z]"),
]


def citljiv(redak: str) -> str:
    """Redak loga spreman za citanje: bez boja terminala i bez tude HTML
    stranice. Uzorci za prepoznavanje greske gledaju sirovi redak, a ne ovaj,
    pa ovo ne moze sakriti nijednu gresku - mijenja samo kako pise."""
    redak = ANSI.sub("", redak).strip()
    m = HTML_OZNAKA.search(redak)
    if not m:
        return redak
    prije = redak[:m.start()].strip().rstrip(":").strip()
    html = redak[m.start():]
    kod = next((u.search(html).group(1) for u in HTTP_KOD if u.search(html)), "")
    opis = (f"poslužitelj je vratio stranicu s greškom {kod}" if kod
            else "poslužitelj je vratio HTML stranicu umjesto odgovora")
    return f"{prije}: {opis}" if prije else opis[0].upper() + opis[1:]


def nadji_probleme(tekst: str) -> list:
    """Problemi iz loga, svaki sa svojim prolazom i oznakom je li prešao.

    Vraća [{'tekst', 'posao', 'kada', 'proslo'}]. Kod tracebacka se hvata
    cijeli blok, jer je zadnji redak (sama greška) ono što je zanimljivo.

    'proslo' nosi vrijeme kasnijeg prolaza ISTOG posla koji je prošao bez
    ijedne greške. Takva greška ne čeka nikoga: prijave se čitaju svakih
    pola sata, pa Dropboxov 500 u 01:40 sam nestane u 02:00. Trajan kvar
    nema čistog prolaza iza sebe, pa ostaje otvoren koliko god se puta
    ponovio.

    Greška prije prvog zaglavlja nema poznat prolaz (log je pročitan od
    sredine prethodnog) i nikad se ne proglašava prijeđenom - bolje javiti
    višak nego prešutjeti kvar."""
    redci = tekst.splitlines()
    problemi = []
    prolazi = {}         # posao -> svi sati pokretanja, redom
    s_greskom = set()    # (posao, sat) - prolazi u kojima je nešto palo
    kada, posao = "", ""
    i = 0

    def dodaj(redak):
        if posao:
            s_greskom.add((posao, kada))
        problemi.append({"tekst": citljiv(redak), "posao": posao,
                         "kada": kada, "proslo": None})

    while i < len(redci):
        redak = redci[i]

        zaglavlje = ZAGLAVLJE.match(redak.strip())
        if zaglavlje:
            kada, posao = zaglavlje.group(1), zaglavlje.group(2)
            prolazi.setdefault(posao, []).append(kada)
            i += 1
            continue

        if "Traceback (most recent call last)" in redak:
            blok = [redak]
            i += 1
            # traceback traje dok su redci uvučeni; prvi neuvučeni je greška
            while i < len(redci):
                blok.append(redci[i])
                if redci[i].strip() and not redci[i].startswith(" "):
                    break
                i += 1
            dodaj("\n".join(blok))
            i += 1
            continue

        if any(u.search(redak) for u in PROBLEM_UZORCI):
            dodaj(redak)

        i += 1

    for p in problemi:
        if not p["posao"]:
            continue
        cisti = [k for k in prolazi.get(p["posao"], [])
                 if k > p["kada"] and (p["posao"], k) not in s_greskom]
        if cisti:
            p["proslo"] = min(cisti)

    return problemi


def broj_problema(n: int) -> str:
    """1 problem, 2-4 problema, 5+ problema - da mail ne zvuči nepismeno."""
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} problem"
    return f"{n} problema"


def sazmi(problemi: list, limit: int = 20) -> str:
    """Ponovljene iste greške saberi u jedan redak - log zna imati stotine
    identičnih zapisa, a njih nema smisla slati sve."""
    brojac = {}
    for p in problemi:
        brojac[p["tekst"]] = brojac.get(p["tekst"], 0) + 1

    redci = []
    for tekst, koliko in list(brojac.items())[:limit]:
        redci.append(f"{tekst}\n   (ponovljeno {koliko}x)" if koliko > 1 else tekst)

    if len(brojac) > limit:
        redci.append(f"... i još {len(brojac) - limit} različitih problema u logu")
    return "\n\n".join(redci)


def posalji_mail(config: dict, naslov: str, tijelo: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = naslov
    msg["From"] = config["zoho_email"]
    msg["To"] = config.get("notify_email", config["zoho_email"])
    msg.set_content(tijelo)

    def _posalji():
        posta.posalji(config, msg)

    with_retry(_posalji)


def main():
    parser = argparse.ArgumentParser(description="Provjeri logove i javi greške mailom.")
    parser.add_argument("--test", action="store_true",
                        help="Pošalji mail i kad nema problema (provjera da slanje radi)")
    parser.add_argument("--ispis", action="store_true",
                        help="Ispiši nalaz u terminal umjesto slanja maila")
    args = parser.parse_args()

    config = load_config()
    state = load_state()
    logovi = config.get("watch_logs", DEFAULT_LOGS)

    prva_provjera = not state
    dijelovi = []
    ima_problema = False

    for naziv, put in logovi.items():
        path = Path(put)
        if not path.exists():
            dijelovi.append(f"### {naziv}\nLog ne postoji: {path}")
            ima_problema = True
            continue

        novi_tekst, nova_pozicija = procitaj_novo(path, state.get(str(path), 0))
        state[str(path)] = nova_pozicija

        if not novi_tekst.strip():
            if not prva_provjera:
                dijelovi.append(
                    f"### {naziv}\nNema nijednog novog retka od zadnje provjere - "
                    f"skripta se vjerojatno uopće nije pokrenula.\n({path})")
                ima_problema = True
            continue

        problemi = nadji_probleme(novi_tekst)
        otvoreni = [x for x in problemi if not x["proslo"]]
        presli = [x for x in problemi if x["proslo"]]
        # Mail se šalje zbog otvorenih. Prijeđene i dalje piše, ali tiho,
        # na dnu: nisu razlog da te netko budi, a prešutjeti ih ne treba.
        if presli:
            koliko = predlosci.broj_rijecima(len(presli), "grešku", "greške", "grešaka")
            rep = (f"\n\nJoš {koliko} je kasniji prolaz istog posla prešao "
                   f"bez problema - ne čekaju tebe:\n\n{sazmi(presli)}")
        else:
            rep = ""

        if otvoreni:
            ima_problema = True
            dijelovi.append(f"### {naziv} - {broj_problema(len(otvoreni))}"
                            f"\n\n{sazmi(otvoreni)}{rep}")
        else:
            dijelovi.append(f"### {naziv}\nSve uredno "
                            f"({len(novi_tekst.splitlines())} novih redaka, "
                            f"bez otvorenih grešaka).{rep}")

    kad = datetime.now().strftime("%d.%m.%Y. %H:%M")
    tijelo = f"Provjera logova, {kad}\n\n" + "\n\n".join(dijelovi)

    if args.ispis:
        print(tijelo)   # samo gledanje - pozicija se ne pomiče
        return

    if prva_provjera and not args.test:
        save_state(state)
        print("Prva provjera - zapamtio sam dokle su logovi pročitani, mail ne šaljem.")
        print("Za provjeru da slanje radi, pokreni s --test.")
        return

    # Dokle je log pročitan pamti se TEK kad poruka ode. Inače bi neuspjelo
    # slanje pomaknulo poziciju, pa te greške više nikad ne bi bile prijavljene.
    try:
        if ima_problema:
            posalji_mail(config, f"⚠️ Emmett skripte - problem u logovima ({kad})", tijelo)
            print(f"Poslan mail o problemima na "
                  f"{config.get('notify_email', config['zoho_email'])}.")
        elif args.test:
            posalji_mail(config, f"✅ Emmett skripte - sve uredno ({kad})", tijelo)
            print("Poslan probni mail.")
        else:
            print("Nema problema - mail se ne šalje.")
    except Exception as e:
        print(f"[GREŠKA] Mail o logovima nije poslan: {e}", file=sys.stderr)
        print("Pozicija u logovima nije pomaknuta - isti nalaz ide u sljedećoj provjeri.")
        return

    save_state(state)


if __name__ == "__main__":
    main()
