"""
Web pregled Emmett sustava - samo za čitanje.

Pokazuje ono što se inače gleda po terminalu i mailovima: tečajeve i
prijavljene, kome manjka uplata, što je zadnje poslano, proknjižene uplate i
greške iz logova. Ništa ne pokreće i ništa ne mijenja - tipke dolaze kasnije.

Podaci se NE čitaju iz Excel tablica, nego iz snimke koju napravi
web/skupi.py (vidi objašnjenje u toj datoteci). Ako snimka zastari, to se
vidi na vrhu svake stranice.

Pokretanje za probu:

    ~/venv/bin/python ~/Tgdgd/web/app.py          # http://127.0.0.1:8099

U pogonu ga vodi gunicorn pod systemd-om (web/emmett-web.service), a nginx
ga objavljuje preko HTTPS-a (web/nginx-emmett.conf).
"""

import fcntl
import hmac
import json
import os
import re
import secrets
import sys
import time
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path

from flask import (
    Flask, abort, redirect, render_template, request, send_file, session, url_for,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import lozinka

import prava

KORIJEN = Path(__file__).resolve().parent.parent
CONFIG = KORIJEN / "config.json"
SNIMKA = Path(__file__).resolve().parent / "stanje.json"

# Tipke na stranici ne rade posao, nego ovdje ostave zahtjev. Posao odradi
# server/izvrsi.py, kojeg systemd pokrene čim se datoteka pojavi. Jedina mapa
# u koju web smije pisati - vidi komentar u web/emmett-web.service.
ZAHTJEVI = Path(os.environ.get("EMMETT_ZAHTJEVI", Path.home() / "zahtjevi"))
ISHODI = Path(__file__).resolve().parent / "zahtjevi.json"

# Snimka starija od ovoga znači da skupi.py nije prošao - cron stoji,
# sinkronizacija je pukla ili je posao ostao zaglavljen na bravi.
ZASTARJELO_MIN = 90

# Zaštita od pogađanja lozinke: nakon toliko promašaja s iste adrese slijedi
# pauza.
MAX_PROMASAJA = 5
PAUZA_SEK = 15 * 60

# Promašaji stoje u datoteci, ne u memoriji procesa. Gunicorn ima dva radnika,
# pa bi svaki vodio svoj račun i dopuštenih pokušaja bilo bi dvostruko.
#
# Nastavak NIJE .json: tu mapu systemd prati po `*.json` (emmett-zahtjev.path)
# i izvrsi.py bi svaku takvu datoteku pokušao pročitati kao zahtjev. Mapa je
# ujedno jedina u koju web smije pisati - vidi emmett-web.service.
PROMASAJI_PUT = ZAHTJEVI / "promasaji.txt"

app = Flask(__name__)


def ucitaj_config() -> dict:
    if not CONFIG.exists():
        sys.exit(f"Nedostaje {CONFIG}.")
    with open(CONFIG, encoding="utf-8") as f:
        return json.load(f)


config = ucitaj_config()
if not config.get("web_password_hash") or not config.get("web_secret_key"):
    sys.exit("Lozinka za web pregled nije postavljena. Pokreni:\n"
             "    ~/venv/bin/python ~/Tgdgd/web/postavi_lozinku.py")

app.secret_key = config["web_secret_key"]
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # Kolačić samo preko HTTPS-a. Za probu na 127.0.0.1 (bez posrednika)
    # stavi EMMETT_WEB_HTTP=1 u okolinu.
    SESSION_COOKIE_SECURE=not os.environ.get("EMMETT_WEB_HTTP"),
    # Prijava traje mjesec dana. Stranici ionako može prići samo uređaj u
    # Tailscale mreži, pa nema smisla tražiti lozinku svaki put na mobitelu.
    PERMANENT_SESSION_LIFETIME=timedelta(days=config.get("web_session_days", 30)),
)

# --- Prijava ---------------------------------------------------------------


def token() -> str:
    """Tajna koja mora doći natrag uz svaki obrazac. Kolačić je SameSite=Lax,
    pa tuđa stranica ionako ne može poslati obrazac u tvoje ime - ovo je
    druga brava na istim vratima."""
    if "token" not in session:
        session["token"] = secrets.token_urlsafe(32)
    return session["token"]


def token_valja() -> bool:
    poslano = request.form.get("token", "")
    return bool(poslano) and secrets.compare_digest(poslano, session.get("token", ""))


def treba_prijava(f):
    @wraps(f)
    def omot(*args, **kwargs):
        if not session.get("prijavljen"):
            return redirect(url_for("prijava", dalje=request.path))
        return f(*args, **kwargs)
    return omot


def tko_kuca() -> str:
    """Po čemu se broje promašaji prijave.

    Iza Tailscalea su svi zahtjevi s 127.0.0.1, pa adresa ništa ne razlikuje;
    zato se prvo gleda 'Tailscale-User-Login', koji Tailscale postavlja sam i
    odbacuje ako ga klijent pošalje. Iza nginxa vrijedi X-Real-IP, iz istog
    razloga: nginx ga prepisuje. X-Forwarded-For se namjerno NE koristi -
    njemu klijent može dopisati prvi član i tako bježati od pauze."""
    return (request.headers.get("Tailscale-User-Login")
            or request.headers.get("X-Real-IP")
            or request.remote_addr or "?")


def sigurno_dalje(putanja: str) -> str:
    """Samo putanja unutar ove stranice. '//tudje.com' i '/\\tudje.com'
    pregledniku su vanjske adrese, pa prolazi jedino običan put."""
    if re.fullmatch(r"/[A-Za-z0-9/_.-]*", putanja or "") and not putanja.startswith("//"):
        return putanja
    return url_for("pregled")


def _promasaji(promijeni=None) -> dict:
    """Popis promašaja {adresa: [broj, do_kada]}, pod bravom.

    Istekli zapisi otpadaju pri svakom čitanju, pa popis ne raste bez kraja i
    pauza se sama resetira. `promijeni` je funkcija koja smije dirati popis;
    bez nje se samo čita."""
    try:
        prava.mapa_iz_postavki(ZAHTJEVI)
        with open(PROMASAJI_PUT, "a+", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            try:
                popis = json.loads(f.read() or "{}")
            except ValueError:
                popis = {}
            if not isinstance(popis, dict):
                popis = {}
            sada = time.time()
            popis = {k: v for k, v in popis.items()
                     if isinstance(v, list) and len(v) == 2 and v[1] > sada}
            if promijeni is not None:
                promijeni(popis)
                f.seek(0)
                f.truncate()
                f.write(json.dumps(popis))
            return popis
    except OSError:
        # Bez datoteke nema ni pauze, ali prijava mora raditi - stranica je
        # ionako samo u Tailscale mreži.
        return {}


def zapisi_promasaj(ip: str) -> None:
    def dodaj(popis):
        broj = popis.get(ip, [0, 0])[0]
        popis[ip] = [broj + 1, time.time() + PAUZA_SEK]
    _promasaji(dodaj)


def pauziran(ip: str) -> int:
    """Koliko sekundi još traje pauza za tu adresu (0 ako ne traje)."""
    broj, do_kada = _promasaji().get(ip, (0, 0))
    return max(0, int(do_kada - time.time())) if broj >= MAX_PROMASAJA else 0


@app.route("/prijava", methods=["GET", "POST"])
def prijava():
    ip = tko_kuca()
    ostalo = pauziran(ip)
    if ostalo:
        return render_template("prijava.html",
                              greska=f"Previše neuspjelih pokušaja. Pokušaj za "
                                     f"{ostalo // 60 + 1} min."), 429

    if request.method == "POST":
        korisnik = request.form.get("korisnik", "")
        tajna = request.form.get("lozinka", "")
        # Oboje se uvijek izvrti do kraja. Da stoji `and`, kod pogrešnog
        # imena scrypt se ne bi ni pokrenuo, odgovor bi stigao za milisekundu
        # umjesto za stotinjak, i po tome bi se razlikovalo "ime ne postoji"
        # od "lozinka ne valja".
        # U bajtovima, ne u stringovima: compare_digest sa stringom diže
        # TypeError na prvom znaku koji nije ASCII, a u polje se može upisati
        # bilo što - i onda bi prijava pala s 500 umjesto s "pogrešno ime".
        ime_dobro = hmac.compare_digest(
            korisnik.encode("utf-8"),
            str(config.get("web_user", "")).encode("utf-8"))
        tajna_dobra = lozinka.provjeri(config["web_password_hash"], tajna)
        dobro = ime_dobro and tajna_dobra
        if dobro:
            _promasaji(lambda popis: popis.pop(ip, None))
            session.clear()
            session["prijavljen"] = True
            session.permanent = True
            return redirect(sigurno_dalje(request.form.get("dalje")))

        zapisi_promasaj(ip)
        return render_template("prijava.html", greska="Pogrešno ime ili lozinka.",
                               dalje=request.form.get("dalje", "")), 401

    return render_template("prijava.html", dalje=request.args.get("dalje", ""))


@app.route("/odjava", methods=["POST"])
def odjava():
    """Samo POST i samo s tokenom - inače te tuđa stranica može odjaviti
    slikom koja pokazuje ovamo. Smetnja, ne šteta, ali besplatno je riješiti."""
    if not token_valja():
        return redirect(url_for("pregled"))
    session.clear()
    return redirect(url_for("prijava"))


# --- Podaci ----------------------------------------------------------------


def snimka() -> dict:
    """Snimku čita svaki zahtjev - datoteka je mala, a tako se nova vidi
    odmah, bez restarta."""
    if not SNIMKA.exists():
        return {"nema_snimke": True, "tecajevi": [], "greske": [], "prolazi": [],
                "logovi": [], "upozorenja": [], "slanja": {}, "uplate": {}}
    with open(SNIMKA, encoding="utf-8") as f:
        podaci = json.load(f)
    podaci["nema_snimke"] = False
    podaci["starost_min"] = starost_minuta(podaci.get("snimljeno"))
    podaci["zastarjelo"] = (podaci["starost_min"] is None
                            or podaci["starost_min"] > ZASTARJELO_MIN)
    return podaci


def starost_minuta(kada: str):
    if not kada:
        return None
    try:
        return int((datetime.now() - datetime.fromisoformat(kada)).total_seconds() // 60)
    except ValueError:
        return None


@app.after_request
def sigurnosna_zaglavlja(odgovor):
    """Zaglavlja koja stranicu drže zatvorenom.

    U web/nginx-emmett.conf ih ima, ali taj vhost nije u pogonu - stranicu
    objavljuje Tailscale Serve, a on ne dodaje nijedno. Flask sam ne šalje
    ništa od ovoga, pa idu odavde.

    Cache-Control je tu najvažniji: bez njega stranice s imenima, mailovima i
    mobitelima polaznika ostanu u cacheu Safarija na mobitelu i vrate se
    tipkom natrag i nakon odjave.

    'unsafe-inline' za skripte je zbog dvaju ugrađenih blokova (pregled
    poruke u posalji.html i poziv.html). Podatke uzimaju kroz `| tojson`,
    koji Flask ispravno izbjegne, pa su bezopasni."""
    odgovor.headers.setdefault("X-Frame-Options", "DENY")
    odgovor.headers.setdefault("X-Content-Type-Options", "nosniff")
    odgovor.headers.setdefault("Referrer-Policy", "no-referrer")
    odgovor.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
    odgovor.headers.setdefault("Cache-Control", "no-store")
    odgovor.headers.setdefault("Content-Security-Policy", "; ".join([
        "default-src 'self'",
        "style-src 'self' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com",
        "img-src 'self' data:",
        "script-src 'self' 'unsafe-inline'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'self'",
    ]))
    return odgovor


@app.context_processor
def ugradi_token():
    marka = mapa_marke()
    return {"token": token() if session.get("prijavljen") else "",
            "ima_wordmark": (marka / "wordmark-navy.svg").is_file(),
            "ima_znak": (marka / "znak.svg").is_file(),
            "ima_znak_png": (marka / "znak-180.png").is_file(),
            "ima_kameleon": (marka / "kameleon.svg").is_file()}


@app.template_filter("mnozina")
def filtar_mnozina(koliko, jedan, dva, pet):
    """{{ 3|mnozina('osoba', 'osobe', 'osoba') }} -> '3 osobe'.

    Hrvatski broji na tri načina, pa '2 osoba duguje' u popisu bode oči.
    Pravilo je isto ono iz predlosci.broj_rijecima, da se ne razilaze."""
    import predlosci
    return predlosci.broj_rijecima(koliko, jedan, dva, pet)


@app.template_filter("inicijali")
def filtar_inicijali(ime):
    """'Ana Marija Plazibat' -> 'AP'. Prvo slovo imena i prvo slovo prezimena.

    Služi samo za kvadratić uz polaznika, da dugačak popis dobije ritam i da
    oko lakše nađe red. Za jednu riječ vraća jedno slovo, za prazno ništa."""
    dijelovi = [d for d in str(ime or "").split() if d]
    if not dijelovi:
        return ""
    if len(dijelovi) == 1:
        return dijelovi[0][0].upper()
    return (dijelovi[0][0] + dijelovi[-1][0]).upper()


@app.template_filter("vrijeme")
def filtar_vrijeme(vrijednost):
    """ISO zapis u '14.10.2026. 13:40'."""
    if not vrijednost:
        return "-"
    try:
        return datetime.fromisoformat(str(vrijednost).replace(" ", "T")).strftime("%d.%m.%Y. %H:%M")
    except ValueError:
        return str(vrijednost)


@app.template_filter("datum")
def filtar_datum(vrijednost):
    if not vrijednost:
        return "-"
    try:
        return datetime.fromisoformat(str(vrijednost)).strftime("%d.%m.%Y.")
    except ValueError:
        return str(vrijednost)


@app.template_filter("eur")
def filtar_eur(vrijednost):
    try:
        return f"{float(vrijednost):,.2f} €".replace(",", " ").replace(".", ",", 1)
    except (TypeError, ValueError):
        return "-"


# --- Zahtjevi (tipke) ------------------------------------------------------


def ucitaj_ishode() -> list:
    """Ishodi poslova koje je upisao server/izvrsi.py. Web ih samo čita."""
    if not ISHODI.exists():
        return []
    try:
        with open(ISHODI, encoding="utf-8") as f:
            podaci = json.load(f)
        return podaci if isinstance(podaci, list) else []
    except (ValueError, OSError):
        return []


def zadnji_ishod(tablica: str):
    nasi = [i for i in ucitaj_ishode() if i.get("tablica") == tablica]
    if not nasi:
        return None
    ishod = max(nasi, key=lambda i: i.get("trazeno", ""))
    ishod["u_tijeku"] = ishod.get("status") == "u tijeku"
    return ishod


def ceka_zahtjev(tablica: str) -> bool:
    """Postoji li zahtjev koji još nije ni pokrenut."""
    if not ZAHTJEVI.is_dir():
        return False
    for put in ZAHTJEVI.glob("*.json"):
        try:
            with open(put, encoding="utf-8") as f:
                if json.load(f).get("tablica") == tablica:
                    return True
        except (ValueError, OSError):
            continue
    return False


def zatrazi(posao: str, tablica: str, **dodatno) -> None:
    """Ostavi zahtjev; posao odradi server/izvrsi.py. `dodatno` su polja koja
    taj posao treba - adresa, ime, naslov i tijelo poruke."""
    prava.mapa_iz_postavki(ZAHTJEVI)
    zahtjev = {"posao": posao, "tablica": tablica,
               "trazio": config.get("web_user", "?"),
               "kada": datetime.now().isoformat(timespec="seconds"),
               **{k: v for k, v in dodatno.items() if v}}
    naziv = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(4)}.json"
    # piši pod drugim nazivom pa preimenuj: systemd prati *.json, ne smije
    # uloviti datoteku koja se još piše
    privremeno = ZAHTJEVI / (naziv + ".pisem")
    with open(privremeno, "w", encoding="utf-8") as f:
        json.dump(zahtjev, f, ensure_ascii=False)
    privremeno.replace(ZAHTJEVI / naziv)


def nedobili(tecaj: dict, poslani) -> list:
    """Polaznici s adresom kojima potvrdnica još nije poslana."""
    vec = {a.lower() for a in (poslani or {}).get("poslano", [])}
    return [p for p in tecaj["polaznici"]
            if p["email"] and p["email"].lower() not in vec]


def mapa_tablica() -> Path:
    return Path(config["output_dir"])


# Pravi Brandon Grotesque i pravi wordmark ne mogu u repozitorij: font je
# komercijalan, a wordmark su njegova slova u obrisu, i repozitorij je javan.
# Zato stoje u mapi 'Marka' uz tablice, koju Dropbox sinkronizira na server
# kao i sve ostalo. Nema ih - stranica radi s Figtreejem i ispisanim EMMETT.
MARKA = {
    "wordmark-navy.svg": "image/svg+xml",
    "wordmark-white.svg": "image/svg+xml",
    # Okrugli znak, za ikonu stranice. PNG je uz SVG jer Safari za ikonu na
    # Docku i početnom zaslonu uzima samo apple-touch-icon, a taj mora biti
    # PNG - SVG ondje jednostavno ne radi.
    "znak.svg": "image/svg+xml",
    "znak-180.png": "image/png",
    # Sam kameleon, bez podloge, za vodeni žig u dnu stranice. Koristi se
    # kao CSS maska, pa jedna datoteka posluži i svijetloj i tamnoj temi.
    "kameleon.svg": "image/svg+xml",
    "BrandonGrotesque-Regular.otf": "font/otf",
    "BrandonGrotesque-Medium.otf": "font/otf",
    "BrandonGrotesque-Bold.otf": "font/otf",
}


def mapa_marke() -> Path:
    return mapa_tablica() / "Marka"


@app.route("/marka/<naziv>")
def marka(naziv):
    """Datoteke marke. Namjerno bez prijave, da i sama stranica za prijavu
    bude u Emmettovu ruhu; naziv mora biti s popisa, pa se ovuda ne može doći
    ni do čega drugog u mapi s tablicama."""
    if naziv not in MARKA:
        abort(404)
    put = mapa_marke() / naziv
    if not put.is_file():
        abort(404)
    return send_file(put, mimetype=MARKA[naziv], max_age=86400)


def zadani_podsjetnik(tecaj: dict, polaznik: dict):
    """Tekst podsjetnika za uplatu, s već popunjenim imenom i iznosima."""
    import poruke
    return poruke.podsjetnik_uplata(mapa_tablica(), config, tecaj, polaznik)


def zadani_poziv(kod: str = ""):
    """Tekst poziva na tečaj. Oznake ostaju - poruka ide većem broju ljudi,
    svakome sa svojim imenom.

    Tekst pisan za taj modul ('poziv na tecaj modul 3.docx') ima prednost
    pred općim: svaki modul nosi svoje gradivo, pa i poziv na njega govori
    o njemu, a ne o tečaju općenito."""
    import poruke
    import predlosci
    naslov, tijelo, izvor = predlosci.dohvati(
        mapa_tablica(), predlosci.nazivi_teksta("poziv na tecaj", kod),
        config=config,
        kljuc_naslov="invite_subject", kljuc_tijela="invite_body",
        zadani_naslov=poruke.POZIV_NASLOV, zadano_tijelo=poruke.POZIV_TIJELO)
    return naslov, tijelo, izvor


def zadani_certifikat():
    """Tekst maila uz potvrdnicu. Ovdje oznake {first_name} OSTAJU - poruka
    ide svakom polazniku sa svojim imenom, pa se popunjavaju pri slanju."""
    import predlosci
    from posalji_certifikate import ZADANI_NASLOV, ZADANI_TEKST
    naslov, tijelo, izvor = predlosci.dohvati(
        mapa_tablica(), "mail uz certifikat", config=config,
        kljuc_naslov="certificate_mail_subject",
        kljuc_tijela="certificate_mail_body",
        zadani_naslov=ZADANI_NASLOV, zadano_tijelo=ZADANI_TEKST)
    return naslov, tijelo, izvor


def primjer_varijabli(tecaj: dict, cekaju: list) -> dict:
    """Čime se oznake popune za prvog primatelja. Služi pregledu na stranici:
    ime se povlači iz popisa samo, pa neka se to i vidi, umjesto da se vjeruje
    na riječ."""
    from send_reminders import datumi_rijecima

    prvi = cekaju[0] if cekaju else {"ime": ""}
    dijelovi = (prvi.get("ime") or "").split()
    return {
        "first_name": dijelovi[0] if dijelovi else "",
        "last_name": " ".join(dijelovi[1:]),
        "course_code": tecaj["kod"],
        "location": tecaj["mjesto"],
        "dates": tecaj["datumi"],
        "datumi_rijecima": datumi_rijecima(tecaj["datumi"]),
        "instructor_name": tecaj.get("instruktor") or config.get("instructor_name", ""),
        "link_termini": config.get("course_dates_url", ""),
    }


def nadji_polaznika(tecaj: dict, broj: int) -> dict:
    """Polaznik po mjestu u popisu. Mjesto služi samo za put do stranice -
    u zahtjev ide adresa odnosno ime, pa i ako se tablica u međuvremenu
    promijenila, posao se radi nad pravom osobom ili nad nikim."""
    if broj < 0 or broj >= len(tecaj["polaznici"]):
        abort(404)
    return tecaj["polaznici"][broj]


def nadji_tecaj(oznaka: str):
    podaci = snimka()
    nadjen = next((t for t in podaci["tecajevi"] if t["oznaka"] == oznaka), None)
    if nadjen is None:
        abort(404)
    return podaci, nadjen


# --- Stranice --------------------------------------------------------------


@app.route("/")
@treba_prijava
def pregled():
    podaci = snimka()
    tecajevi = podaci["tecajevi"]
    dolazi = [t for t in tecajevi if t["stanje"] in ("dolazi", "u toku")]
    dolazi.sort(key=lambda t: t["pocetak"] or "9999")
    prosli = [t for t in tecajevi if t["stanje"] == "prosao"]
    return render_template("pregled.html", podaci=podaci, dolazi=dolazi,
                           prosli=prosli,
                           duznika=sum(t["duznika"] for t in dolazi),
                           prijavljenih=sum(t["polaznika"] for t in dolazi))


def oznaci_nastavak(tecaj: dict, dalje: dict) -> int:
    """Uz svakog polaznika upiši je li već prešao na sljedeći modul; vrati
    koliko ih nije.

    Prešao je onaj koji je u tablici sljedećeg tečaja - a upisuje ga ondje
    tipka 'Nastavlja dalje' ili vlastita prijava. Uspoređuje se po adresi,
    jer je ime u dvije tablice znalo biti napisano različito.

    Polaznik bez adrese ostaje None: ne može se provjeriti, pa se niti
    označava niti broji - bolje prazno nego krivo."""
    if not dalje:
        for p in tecaj["polaznici"]:
            p["nastavio"] = None
        return 0
    nastavili = {p["email"].strip().lower()
                 for p in dalje.get("polaznici", []) if p.get("email")}
    nije = 0
    for p in tecaj["polaznici"]:
        adresa = (p.get("email") or "").strip().lower()
        p["nastavio"] = adresa in nastavili if adresa else None
        if p["nastavio"] is False:
            nije += 1
    return nije


@app.route("/tecaj/<oznaka>")
@treba_prijava
def tecaj(oznaka):
    podaci, nadjen = nadji_tecaj(oznaka)
    slanja = podaci.get("slanja", {})
    datoteka = nadjen["datoteka"]
    poslani = slanja.get("certifikati_poslani", {}).get(datoteka)
    ishod = zadnji_ishod(datoteka)
    ceka = ceka_zahtjev(datoteka)
    dalje_tecaj = sljedeci_tecaj(podaci, nadjen)
    return render_template(
        "tecaj.html", podaci=podaci, tecaj=nadjen,
        nije_nastavilo=oznaci_nastavak(nadjen, dalje_tecaj),
        podsjetnici=slanja.get("podsjetnici", {}).get(datoteka, []),
        tablica=slanja.get("tablice", {}).get(datoteka),
        napravljeni=slanja.get("certifikati_napravljeni", {}).get(datoteka),
        poslani=poslani,
        cekaju=nedobili(nadjen, poslani),
        za_poziv=sum(len(s["ljudi"]) for s in (nadjen.get("pozvati") or [])),
        ishod=ishod,
        izvjesce_ide=izvjesce_ide(nadjen),
        dalje_tecaj=dalje_tecaj,
        radi=ceka or bool(ishod and ishod.get("u_tijeku")))


@app.route("/tecaj/<oznaka>/posalji", methods=["GET", "POST"])
@treba_prijava
def posalji(oznaka):
    """Slanje potvrdnica - jedina tipka koja nešto šalje van, pa ide preko
    zasebne potvrde s popisom primatelja."""
    podaci, tecaj = nadji_tecaj(oznaka)
    poslani = podaci.get("slanja", {}).get("certifikati_poslani", {}).get(tecaj["datoteka"])
    cekaju = nedobili(tecaj, poslani)

    if request.method == "POST":
        if not token_valja():
            abort(400)
        naslov = request.form.get("naslov", "").strip()
        tijelo = request.form.get("tijelo", "").strip()
        if cekaju and naslov and tijelo and not ceka_zahtjev(tecaj["datoteka"]):
            zatrazi("posalji_certifikate", tecaj["datoteka"],
                    naslov=naslov, tijelo=tijelo)
        return redirect(url_for("tecaj", oznaka=oznaka))

    naslov = tijelo = izvor = ""
    greska = ""
    try:
        naslov, tijelo, izvor = zadani_certifikat()
    except Exception as e:
        greska = str(e)

    return render_template("posalji.html", podaci=podaci, tecaj=tecaj,
                           cekaju=cekaju, samo=None,
                           naslov=naslov, tijelo=tijelo,
                           izvor=izvor, greska=greska,
                           primjer=primjer_varijabli(tecaj, cekaju))


@app.route("/tecaj/<oznaka>/napravi", methods=["POST"])
@treba_prijava
def napravi_potvrdnice(oznaka):
    """Izradi potvrdnice, bez slanja. Nikome ništa ne odlazi, pa tipka ne
    treba zasebnu potvrdu kao slanje.

    Napravi se ona koje nema. Naziv PDF-a nastaje iz imena, pa ispravak
    imena u tablici ovuda dođe do potvrdnice: za novo ime potvrdnice nema,
    nova nastane, a stara se makne u podmapu 'Stare'."""
    _, tecaj = nadji_tecaj(oznaka)
    if not token_valja():
        abort(400)
    if not ceka_zahtjev(tecaj["datoteka"]):
        zatrazi("napravi_certifikate", tecaj["datoteka"])
    return redirect(url_for("tecaj", oznaka=oznaka))


@app.route("/tecaj/<oznaka>/polaznik/<int:broj>/potvrdnica",
           methods=["GET", "POST"])
@treba_prijava
def potvrdnica(oznaka, broj):
    """Potvrdnica jednom polazniku. Ide preko iste potvrde kao slanje cijelom
    tečaju - i ovo je mail koji odlazi van, pa se prije toga vidi kome i s
    kojim tekstom.

    Za razliku od slanja cijelom tečaju, ovo šalje i onome tko je potvrdnicu
    već dobio: tipka uz ime se pritišće kad netko javi da mu mail nije
    stigao."""
    podaci, tecaj = nadji_tecaj(oznaka)
    polaznik = nadji_polaznika(tecaj, broj)

    if request.method == "POST":
        if not token_valja():
            abort(400)
        naslov = request.form.get("naslov", "").strip()
        tijelo = request.form.get("tijelo", "").strip()
        if (polaznik["email"] and naslov and tijelo
                and not ceka_zahtjev(tecaj["datoteka"])):
            zatrazi("posalji_certifikat", tecaj["datoteka"],
                    email=polaznik["email"], ime=polaznik["ime"],
                    naslov=naslov, tijelo=tijelo)
        return redirect(url_for("tecaj", oznaka=oznaka))

    naslov = tijelo = izvor = ""
    greska = ""
    try:
        naslov, tijelo, izvor = zadani_certifikat()
    except Exception as e:
        greska = str(e)

    return render_template("posalji.html", podaci=podaci, tecaj=tecaj,
                           cekaju=[polaznik], samo=polaznik,
                           naslov=naslov, tijelo=tijelo,
                           izvor=izvor, greska=greska,
                           primjer=primjer_varijabli(tecaj, [polaznik]))


@app.route("/tecaj/<oznaka>/pregled", methods=["POST"])
@treba_prijava
def pregled_slanja(oznaka):
    """Pregled: pokaže kome bi se slalo, bez slanja."""
    _, tecaj = nadji_tecaj(oznaka)
    if not token_valja():
        abort(400)
    if not ceka_zahtjev(tecaj["datoteka"]):
        zatrazi("pregled_certifikata", tecaj["datoteka"])
    return redirect(url_for("tecaj", oznaka=oznaka))


def izvjesce_ide(tecaj: dict) -> bool:
    import predlosci

    """Izvješće se piše fakultetu u Splitu, pa tipka stoji samo uz njegove
    tečajeve. Popis mjesta je u config.json, da se drugdje ne mora dirati
    kod ako se program proširi."""
    mjesta = config.get("izvjesce_mjesta", ["Split"])
    nase = predlosci.bez_dijakritika(tecaj.get("mjesto", "")).lower()
    return any(predlosci.bez_dijakritika(m).lower() in nase for m in mjesta)


@app.route("/tecaj/<oznaka>/izvjesce", methods=["POST"])
@treba_prijava
def izvjesce(oznaka):
    """Izvješće fakultetu nakon modula. Obrazac je fakultetov i popunjava se
    sam iz tablice - nema se što upisivati, pa tipka ide ravno u posao."""
    _, tecaj = nadji_tecaj(oznaka)
    if not izvjesce_ide(tecaj):
        abort(404)
    if not token_valja():
        abort(400)
    if not ceka_zahtjev(tecaj["datoteka"]):
        zatrazi("izvjesce_fakultetu", tecaj["datoteka"])
    return redirect(url_for("tecaj", oznaka=oznaka))


@app.route("/tecaj/<oznaka>/print", methods=["POST"])
@treba_prijava
def na_print(oznaka):
    """Skripta tečaja ide tiskari, s uputama i brojem kompleta."""
    _, tecaj = nadji_tecaj(oznaka)
    if not token_valja():
        abort(400)
    if not ceka_zahtjev(tecaj["datoteka"]):
        zatrazi("posalji_na_print", tecaj["datoteka"])
    return redirect(url_for("tecaj", oznaka=oznaka))


@app.route("/tecaj/<oznaka>/centrala", methods=["POST"])
@treba_prijava
def tablica_centrali(oznaka):
    """Popunjena tablica tečaja ide Emmett centrali.

    Prije je išla sama, dan nakon tečaja. U njoj su imena, adrese, mailovi i
    telefoni svih polaznika, a ide ljudima izvan kuće, pa odlazi kad ti to
    kažeš. Nepotpunu tablicu skripta i dalje odbije poslati i javi što u njoj
    nedostaje."""
    _, tecaj = nadji_tecaj(oznaka)
    if not token_valja():
        abort(400)
    if not ceka_zahtjev(tecaj["datoteka"]):
        zatrazi("tablica_centrali", tecaj["datoteka"])
    return redirect(url_for("tecaj", oznaka=oznaka))


@app.route("/tecaj/<oznaka>/popis", methods=["POST"])
@treba_prijava
def popis_polaznika(oznaka):
    """PDF s popisom polaznika - samo imena, bez adresa i iznosa. Završi uz
    tablice, u mapi Popisi, pa ga Dropbox odnese i na mobitel."""
    _, tecaj = nadji_tecaj(oznaka)
    if not token_valja():
        abort(400)
    if not ceka_zahtjev(tecaj["datoteka"]):
        zatrazi("popis_polaznika", tecaj["datoteka"])
    return redirect(url_for("tecaj", oznaka=oznaka))


@app.route("/tecaj/<oznaka>/poziv", methods=["GET", "POST"])
@treba_prijava
def poziv(oznaka):
    """Poziv polaznicima prethodnog modula. Tko je već na ovom tečaju ili je
    već pozvan nije ni na popisu - to je odlučeno u snimci (pozivi.py)."""
    import pozivi

    podaci, tecaj = nadji_tecaj(oznaka)
    skupine = tecaj.get("pozvati") or []
    svi = {o["email"]: o for s in skupine for o in s["ljudi"]}

    if request.method == "POST":
        if not token_valja():
            abort(400)
        naslov = request.form.get("naslov", "").strip()
        tijelo = request.form.get("tijelo", "").strip()
        # ime se uzima iz snimke, ne iz obrasca - obrascu se vjeruje samo
        # koga si odabrao, ne i kako se zove
        odabrani = [svi[a] for a in request.form.getlist("kome") if a in svi]
        if odabrani and naslov and tijelo and not ceka_zahtjev(tecaj["datoteka"]):
            zatrazi("posalji_poziv", tecaj["datoteka"], naslov=naslov,
                    tijelo=tijelo, primatelji=odabrani)
        return redirect(url_for("tecaj", oznaka=oznaka))

    naslov = tijelo = izvor = ""
    greska = ""
    try:
        naslov, tijelo, izvor = zadani_poziv(tecaj["kod"])
    except Exception as e:
        greska = str(e)

    prvi = next((o for s in skupine for o in s["ljudi"]), {"ime": ""})
    dijelovi = (prvi.get("ime") or "").split()
    primjer = {
        "first_name": dijelovi[0] if dijelovi else "",
        "last_name": " ".join(dijelovi[1:]),
        "course_code": tecaj["kod"],
        "location": tecaj["mjesto"],
        "dates": tecaj["datumi"],
        "prethodni_modul": pozivi.naziv_prethodnog(config, tecaj["kod"]) or "prethodni modul",
        "instructor_name": tecaj.get("instruktor") or config.get("instructor_name", ""),
        "link_termini": config.get("course_dates_url", ""),
        "procedure": pozivi.odlomak_procedura(config, tecaj["kod"]),
    }

    return render_template("poziv.html", podaci=podaci, tecaj=tecaj,
                           skupine=skupine, koliko=len(svi),
                           naslov=naslov, tijelo=tijelo, izvor=izvor,
                           greska=greska, primjer=primjer,
                           prethodni=primjer["prethodni_modul"])


@app.route("/tecaj/<oznaka>/polaznik/<int:broj>/podsjetnik", methods=["GET", "POST"])
@treba_prijava
def podsjetnik(oznaka, broj):
    """Podsjetnik za uplatu jednom polazniku. Tekst se prije slanja pokaže
    popunjen i može se izmijeniti - šalje se točno ono što ostane na ekranu."""
    podaci, tecaj = nadji_tecaj(oznaka)
    polaznik = nadji_polaznika(tecaj, broj)

    if request.method == "POST":
        if not token_valja():
            abort(400)
        naslov = request.form.get("naslov", "").strip()
        tijelo = request.form.get("tijelo", "").strip()
        if polaznik["email"] and naslov and tijelo:
            zatrazi("podsjetnik_uplata", tecaj["datoteka"],
                    email=polaznik["email"], ime=polaznik["ime"],
                    naslov=naslov, tijelo=tijelo)
        return redirect(url_for("tecaj", oznaka=oznaka))

    naslov = tijelo = ""
    greska = ""
    if polaznik["email"]:
        try:
            naslov, tijelo = zadani_podsjetnik(tecaj, polaznik)
        except Exception as e:
            greska = str(e)
    return render_template("poruka.html", podaci=podaci, tecaj=tecaj,
                           polaznik=polaznik, naslov=naslov, tijelo=tijelo,
                           greska=greska, oznake=None,
                           kome=polaznik["email"],
                           naslov_stranice="Podsjetnik za uplatu",
                           gumb="Pošalji podsjetnik",
                           natrag=url_for("tecaj", oznaka=oznaka))


def sljedeci_tecaj(podaci: dict, tecaj: dict):
    """Tečaj sljedećeg modula na koji se polaznika može odmah upisati, ili
    None. Traži se u istom mjestu i među onima koji tek dolaze; od više
    takvih uzima se najbliži.

    Gleda se samo ono što u snimci postoji, dakle tablice koje stvarno
    stoje uz ostale. Tablica sljedećeg tečaja nastaje s prvom prijavom na
    njega, pa dok nje nema, nema ni tipke."""
    import pozivi
    import predlosci

    sljedeci = pozivi.sljedeci_modul(config, tecaj.get("kod", ""))
    if sljedeci is None:
        return None
    moguci = [t for t in podaci["tecajevi"]
              if predlosci.kljuc_tecaja(t.get("kod", "")) == sljedeci
              and t.get("mjesto") == tecaj.get("mjesto")
              and t.get("stanje") in ("dolazi", "u toku")]
    moguci.sort(key=lambda t: t.get("pocetak") or "9999")
    return moguci[0] if moguci else None


@app.route("/tecaj/<oznaka>/polaznik/<int:broj>/uplatio", methods=["POST"])
@treba_prijava
def uplatio(oznaka, broj):
    """Uplata koja nije prošla kroz banku - gotovina ili kompenzacija (netko
    ustupi prostor umjesto da plati).

    Bez ovoga takav polaznik zauvijek stoji kao dužnik: izvod ga nikad neće
    pokriti, podsjetnik mu odlazi bez razloga, a iznos visi na Uplatama.

    Jedan pritisak, bez pitanja: upiše se točno koliko mu nedostaje. Koliko
    to jest računa skripta iz tablice, ne stranica - snimka koju stranica
    čita je stara do dvadeset minuta, pa bi iznos iz nje mogao biti kriv."""
    _, tecaj = nadji_tecaj(oznaka)
    polaznik = nadji_polaznika(tecaj, broj)
    if not token_valja():
        abort(400)
    if not ceka_zahtjev(tecaj["datoteka"]):
        zatrazi("uplatio", tecaj["datoteka"],
                email=polaznik["email"], ime=polaznik["ime"])
    dalje = request.form.get("dalje")
    return redirect(sigurno_dalje(dalje) if dalje
                    else url_for("tecaj", oznaka=oznaka))


@app.route("/tecaj/<oznaka>/polaznik/<int:broj>/nastavlja", methods=["POST"])
@treba_prijava
def nastavlja(oznaka, broj):
    """Polaznik ide dalje na sljedeći modul: upisuje se u njegovu tablicu i
    dobiva istu potvrdu kao da se prijavio preko obrasca."""
    podaci, tecaj = nadji_tecaj(oznaka)
    polaznik = nadji_polaznika(tecaj, broj)
    if not token_valja():
        abort(400)
    cilj = sljedeci_tecaj(podaci, tecaj)
    if cilj is None or not polaznik["email"]:
        abort(404)
    if not ceka_zahtjev(tecaj["datoteka"]):
        zatrazi("nastavlja_dalje", tecaj["datoteka"], email=polaznik["email"],
                ime=polaznik["ime"], cilj=cilj["datoteka"])
    return redirect(url_for("tecaj", oznaka=oznaka))


@app.route("/tecaj/<oznaka>/polaznik/<int:broj>/otkazi", methods=["GET", "POST"])
@treba_prijava
def otkazi(oznaka, broj):
    """Polaznik je otkazao - briše se iz tablice. Jedina radnja koja trajno
    uklanja podatak, pa ide preko potvrde."""
    podaci, tecaj = nadji_tecaj(oznaka)
    polaznik = nadji_polaznika(tecaj, broj)

    if request.method == "POST":
        if not token_valja():
            abort(400)
        if not ceka_zahtjev(tecaj["datoteka"]):
            zatrazi("otkazi_polaznika", tecaj["datoteka"],
                    email=polaznik["email"], ime=polaznik["ime"])
        return redirect(url_for("tecaj", oznaka=oznaka))

    return render_template("otkazi.html", podaci=podaci, tecaj=tecaj,
                           polaznik=polaznik)


@app.route("/uplate")
@treba_prijava
def uplate():
    """Tko nije platio, složeno po tečaju.

    Prije je ovdje bio ravan popis svih dužnika, svaki na jantarnoj plohi.
    Na dvadesetak ljudi to je bio zid jedne boje - kad je sve označeno,
    ništa nije - a tečaj i datum su se ponavljali uz svako ime. Sada je
    tečaj naslov, a bojom se izdvaja samo ono što stvarno kasni: tečaj
    kojem je rok uplate prošao."""
    podaci = snimka()
    danas = date.today().isoformat()
    skupine = []
    for t in podaci["tecajevi"]:
        if t["stanje"] == "prosao":
            continue
        duzni = [(i, p) for i, p in enumerate(t["polaznici"]) if p["manjka"] > 0]
        if not duzni:
            continue
        skupine.append({
            "tecaj": t,
            "ljudi": duzni,
            "manjka": round(sum(p["manjka"] for _, p in duzni), 2),
            "kasni": bool(t.get("rok") and t["rok"] < danas),
        })
    return render_template("uplate.html", podaci=podaci, skupine=skupine,
                           duznika=sum(len(s["ljudi"]) for s in skupine),
                           ishodi=ucitaj_ishode()[-5:][::-1])


def nepovezane(podaci: dict) -> list:
    return podaci.get("uplate", {}).get("nepovezane", []) or []


def polaznici_za_izbor(podaci: dict) -> list:
    """[(tečaj, [polaznici s adresom])] - ponuda u izborniku pri povezivanju
    uplate. Bez adrese se ne može povezati: uplata se knjiži po adresi, jer
    je ona jedina jedinstvena."""
    izbor = []
    for t in podaci["tecajevi"]:
        s_adresom = [p for p in t["polaznici"] if p["email"]]
        if s_adresom:
            izbor.append((t, s_adresom))
    return izbor


def nadji_uplatu(podaci: dict, broj: int, ref: str) -> dict:
    """Nepovezana uplata po mjestu na popisu, uz provjeru oznake.

    Mjesto dolazi iz snimke, a snimka se osvježava svakih 20 minuta - da se
    popis pomaknuo između prikaza obrasca i potvrde, `broj` bi pokazivao na
    tuđu uplatu. Zato obrazac vraća i oznaku, pa se radi samo s onom koja je
    i bila na ekranu."""
    popis = nepovezane(podaci)
    if broj < 0 or broj >= len(popis):
        abort(404)
    uplata = popis[broj]
    if ref and ref != uplata["ref"]:
        abort(409)
    return uplata


@app.route("/uplata/<int:broj>/povezi", methods=["GET", "POST"])
@treba_prijava
def povezi_uplatu(broj):
    """Nepovezana uplata - reci čija je. Iznos ide u tablicu tog tečaja;
    Solo ponudu izdaje čovjek, s podacima koje skripta ispiše."""
    podaci = snimka()

    if request.method == "POST":
        if not token_valja():
            abort(400)
        uplata = nadji_uplatu(podaci, broj, request.form.get("ref", ""))
        # Izbornik vraća i tablicu i adresu: ista adresa stoji na svakom
        # modulu koji polaznik sluša, pa sama adresa ne kaže na koji tečaj
        # uplata ide. Prije se tablica pogađala kao prvi tečaj u kojem se ta
        # adresa nađe, a skripta bi onda stala na "više tečajeva".
        tablica, _, email = request.form.get("polaznik", "").partition("|")
        tablica, email = tablica.strip(), email.strip()
        u_tablici = {p["email"].lower()
                     for t in podaci["tecajevi"] if t["datoteka"] == tablica
                     for p in t["polaznici"] if p["email"]}

        if not email or not tablica:
            greska = "Nisi odabrao polaznika."
        elif not u_tablici:
            greska = (f"Tablicu {tablica!r} ne poznajem - snimka se u "
                      f"međuvremenu promijenila. Osvježi stranicu.")
        elif email.lower() not in u_tablici:
            greska = f"U tablici {tablica} nema polaznika s adresom {email}."
        elif ceka_zahtjev(tablica):
            greska = (f"Za {tablica} već čeka jedan posao. Pričekaj da završi "
                      f"pa pokušaj ponovno.")
        else:
            zatrazi("rijesi_uplatu", tablica, email=email, ref=uplata["ref"])
            return redirect(url_for("uplate"))

        return render_template("povezi.html", podaci=podaci, uplata=uplata,
                               izbor=polaznici_za_izbor(podaci),
                               broj=broj, greska=greska), 400

    return render_template("povezi.html", podaci=podaci,
                           uplata=nadji_uplatu(podaci, broj, ""),
                           izbor=polaznici_za_izbor(podaci), broj=broj)


@app.route("/uplata/<int:broj>/zanemari", methods=["POST"])
@treba_prijava
def zanemari_uplatu(broj):
    """Uplata koja nije kotizacija - skloni je s popisa, bez knjiženja.

    Vlastiti prijenosi, povrati, novac koji nema polaznika. Ne upisuje se u
    nijednu tablicu i ne ulazi u ukupan iznos, ali se pamti kao preskočena -
    da se ne proknjiži ako izvod jednom stigne ponovno."""
    if not token_valja():
        abort(400)
    podaci = snimka()
    uplata = nadji_uplatu(podaci, broj, request.form.get("ref", ""))
    zatrazi("zanemari_uplatu", "", ref=uplata["ref"])
    return redirect(url_for("uplate"))


@app.route("/stanje")
@treba_prijava
def stanje():
    return render_template("stanje.html", podaci=snimka())


@app.route("/greske/potvrdi", methods=["POST"])
@treba_prijava
def potvrdi_greske():
    """Kreni ispočetka s brojanjem grešaka: zapamti dokle su logovi
    pročitani. Logovi ostaju netaknuti - briše se samo brojač."""
    if not token_valja():
        abort(400)
    # Zahtjev bez tablice je samo ovaj posao, pa je i provjera ista kao
    # drugdje: ne šalji drugi dok prvi još čeka.
    if not ceka_zahtjev(""):
        zatrazi("potvrdi_greske", "")
    return redirect(url_for("stanje") + "#greske")


# --- Termini ---------------------------------------------------------------


@app.route("/termini")
@treba_prijava
def termini():
    """Datumi svih tečajeva na jednom mjestu.

    Datum tečaja stoji u jednoj ćeliji njegove tablice (C6) i iz nje ga
    čita sve ostalo. Dosad se mijenjao samo otvaranjem Excela; ovdje se
    mijenja s telefona, a skripta usput počisti ono što promjena povlači
    (vidi postavi_tecaj.py)."""
    podaci = snimka()
    tecajevi = sorted(podaci["tecajevi"], key=lambda t: t["pocetak"] or "9999")

    # Snimka je stara do dvadeset minuta, pa bi stranica odmah nakon izmjene
    # još uvijek pokazivala stari datum - kao da se ništa nije dogodilo.
    # Zato svaki tečaj nosi i je li njegov zahtjev još u poslu, isto kao na
    # stranici tečaja.
    radi = False
    for t in tecajevi:
        ishod = zadnji_ishod(t["datoteka"])
        t["ishod"] = ishod
        t["radi"] = ceka_zahtjev(t["datoteka"]) or bool(ishod and ishod["u_tijeku"])
        radi = radi or t["radi"]

    # Novi tečaj i povratak parkiranog ne pripadaju nijednoj tablici.
    ishod_opce = zadnji_ishod("")
    radi_opce = ceka_zahtjev("") or bool(ishod_opce and ishod_opce["u_tijeku"])

    # Prošli tečajevi se ne miješaju s onima pred nama - njima se datum
    # mijenja jednom u sto godina, a popis bi s vremenom samo rastao.
    # Nisu izbačeni nego sklopljeni, jer datum prošlog tečaja ponekad
    # treba ispraviti (upisan krivo, pa stoji na potvrdnici).
    parkirani = podaci.get("parkirani") or []
    prosli = [t for t in tecajevi if t["stanje"] == "prosao"]
    tecajevi = [t for t in tecajevi if t["stanje"] != "prosao"]

    # Gradovi koji se dosad pojavljuju - ponude se uz prazno polje, da se
    # 'Split' ne upisuje svaki put rukom i da ne nastane 'split' ili
    # 'Spit', što bi dalo drugu datoteku i drugi tečaj.
    gradovi = sorted({t["mjesto"] for t in podaci["tecajevi"] if t["mjesto"]}
                     | {p["mjesto"] for p in parkirani if p.get("mjesto")})

    return render_template("termini.html", podaci=podaci, tecajevi=tecajevi,
                           prosli=prosli, parkirani=parkirani,
                           kodovi=podaci.get("kodovi") or [], gradovi=gradovi,
                           ishod_opce=ishod_opce, radi_opce=radi_opce,
                           radi=radi or radi_opce)


@app.route("/termini/<oznaka>/izmijeni", methods=["POST"])
@treba_prijava
def izmijeni_tecaj(oznaka):
    """Novi datum, modul ili grad postojećem tečaju.

    Šalje se samo ono što se stvarno mijenja: tako se iz zahtjeva vidi
    što je traženo, a skripta ne dira ćelije koje nitko nije dirao."""
    _, tecaj = nadji_tecaj(oznaka)
    if not token_valja():
        abort(400)
    polja = {}
    for ime, sada in (("datumi", tecaj["datumi"]),
                      ("kod", tecaj["kod"]),
                      ("mjesto", tecaj["mjesto"])):
        novo = " ".join(request.form.get(ime, "").split())
        if novo and novo != (sada or "").strip():
            polja[ime] = novo
    if polja and not ceka_zahtjev(tecaj["datoteka"]):
        zatrazi("postavi_tecaj", tecaj["datoteka"], **polja)
    return redirect(url_for("termini"))


@app.route("/termini/<oznaka>/parkiraj", methods=["POST"])
@treba_prijava
def parkiraj(oznaka):
    """Makni tečaj iz obrade - za onaj bez datuma ili odgođen na neodređeno."""
    _, tecaj = nadji_tecaj(oznaka)
    if not token_valja():
        abort(400)
    if not ceka_zahtjev(tecaj["datoteka"]):
        zatrazi("parkiraj_tecaj", tecaj["datoteka"])
    return redirect(url_for("termini"))


@app.route("/termini/vrati", methods=["POST"])
@treba_prijava
def vrati_tecaj():
    """Parkiran tečaj natrag među aktivne.

    Tablica je u podmapi, pa je nijedna stranica ne zna kao tečaj -
    zahtjev zato nosi naziv datoteke, a izvrsi.py ga traži među
    parkiranima."""
    if not token_valja():
        abort(400)
    naziv = request.form.get("parkirana", "").strip()
    poznate = {p["datoteka"] for p in (snimka().get("parkirani") or [])}
    if naziv not in poznate:
        abort(404)
    if not ceka_zahtjev(""):
        zatrazi("vrati_tecaj", "", parkirana=naziv)
    return redirect(url_for("termini"))


@app.route("/termini/novi", methods=["POST"])
@treba_prijava
def novi_tecaj():
    """Otvori tablicu za tečaj na koji se još nitko nije prijavio.

    Inače je otvori prva prijava. Unaprijed otvorena znači da tečaj vidiš
    na pregledu i da na njega možeš pozvati ljude s prethodnog modula
    prije nego što je i jedna prijava stigla."""
    if not token_valja():
        abort(400)
    polja = {ime: " ".join(request.form.get(ime, "").split())
             for ime in ("kod", "mjesto", "datumi")}
    if all(polja.values()) and not ceka_zahtjev(""):
        zatrazi("novi_tecaj", "", **polja)
    return redirect(url_for("termini"))


@app.errorhandler(404)
def nema(_):
    return render_template("nema.html"), 404


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8099, debug=False)
