"""
Poprio: dnevni promet po načinu plaćanja, iz Sola.

Solo je fiskalni izvor istine - ono što stoji u Solu je ono što je prijavljeno
Poreznoj. Zato se promet čita iz Sola, a ne iz Clinika.

Solo nudi dva dohvata (https://solo.com.hr/api-dokumentacija):
  GET /racun           - popis (id, broj_racuna, datum_racuna, bruto_suma, status)
  GET /racun?id=<id>   - pojedinačno, i SAMO tu postoji `nacin_placanja`

Zato se promet gradi u dva koraka: popis, da se nađu računi u rasponu, pa
jedan dohvat po računu za način plaćanja. Solo traži razmak između dohvata,
pa dan s dvadesetak računa traje dvadesetak sekundi.

Ponude se NE broje u promet - one nisu fiskalni dokument i ovdje se ne diraju.

Načini rada:
  python promet.py --istrazi                  ispiše stvarni oblik Solovih odgovora
  python promet.py                            promet za danas
  python promet.py --od 2026-12-01 --do 2026-12-29
  python promet.py --format json --izlaz /var/lib/poprio/promet.json
"""

import argparse
import csv
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests

from sync import CONFIG_PATH, provjeri_dozvole_configa

BASE_URL = "https://api.solo.com.hr"

# Solo u changelogu traži razmak od 1 s između dohvata računa. Držimo 1,2 s -
# jeftino, a ostavlja zraka da ne upadnemo u grešku 100.
RAZMAK_DOHVATA = 1.2
RATE_LIMIT_STATUS = 100
RATE_LIMIT_POKUSAJA = 4
RATE_LIMIT_CEKANJE = 5

# Stvarni oblici koje Solo vraća (provjereno uživo preko --istrazi):
#   popis:        "29.12.2026. 11:38:53"
#   pojedinačno:  "29.12.2026. 11:38"   i  datum_uplate "29.12.2026."
# Oblici s vremenom idu PRVI - "%d.%m.%Y." na nizu s vremenom ne uspije, pa bi
# datum tiho ispao None i izvještaj bi bio prazan.
OBLICI_DATUMA = (
    "%d.%m.%Y. %H:%M:%S",
    "%d.%m.%Y. %H:%M",
    "%d.%m.%Y %H:%M:%S",
    "%d.%m.%Y %H:%M",
    "%d.%m.%Y.",
    "%d.%m.%Y",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d",
)


# Statusi iz Solove dokumentacije (/api-dokumentacija/statusi). Kod 4 ondje
# NIJE dokumentiran, a pojavljuje se u stvarnim podacima - zato se ne pogađa
# nego ostaje izričito označen kao nepoznat; `--istrazi` dohvati primjerak.
STATUSI = {
    "1": "Otvoren",
    "2": "Poslan",
    "3": "Opomena",
    "5": "Plaćen",
    "8": "Odbačen",
}


def naziv_statusa(kod):
    return STATUSI.get(str(kod), f"nedokumentiran status {kod}")


class SoloGreska(Exception):
    def __init__(self, status, message):
        super().__init__(f"Solo API greška {status}: {message}")
        self.status = status
        self.message = message


def ucitaj_token():
    provjeri_dozvole_configa()
    if not CONFIG_PATH.exists():
        sys.exit(f"Nema {CONFIG_PATH}.")
    try:
        config = json.loads(CONFIG_PATH.read_text())
    except json.JSONDecodeError as e:
        sys.exit(f"{CONFIG_PATH} nije ispravan JSON: {e}")
    token = config.get("solo_api_token")
    if not token:
        sys.exit("U config.json nema `solo_api_token`.")
    return token


class SoloCitac:
    """Samo čitanje. Ovaj alat ne smije ništa kreirati ni brisati u Solu."""

    def __init__(self, token):
        self.token = token
        self.session = requests.Session()
        self._zadnji = 0.0

    def _cekaj(self):
        proteklo = time.monotonic() - self._zadnji
        if proteklo < RAZMAK_DOHVATA:
            time.sleep(RAZMAK_DOHVATA - proteklo)

    def dohvati(self, **params):
        params["token"] = self.token
        for pokusaj in range(1, RATE_LIMIT_POKUSAJA + 1):
            self._cekaj()
            try:
                resp = self.session.get(f"{BASE_URL}/racun", params=params, timeout=30)
            finally:
                self._zadnji = time.monotonic()
            resp.raise_for_status()
            data = resp.json()
            status = data.get("status")
            if status == RATE_LIMIT_STATUS and pokusaj < RATE_LIMIT_POKUSAJA:
                time.sleep(RATE_LIMIT_CEKANJE)
                continue
            if status not in (0, 200, None):
                raise SoloGreska(status, data.get("message", ""))
            return data
        raise SoloGreska(RATE_LIMIT_STATUS, "Solo i dalje traži razmak između zahtjeva")


def _popis_iz(data):
    """Ključ pod kojim Solo vraća popis nije dokumentiran, pa ga nalazimo po
    obliku: prva vrijednost koja je lista rječnika."""
    for vrijednost in data.values():
        if isinstance(vrijednost, list) and vrijednost and isinstance(vrijednost[0], dict):
            return vrijednost
    return []


def _zapis_iz(data):
    """Isto za pojedinačni račun: prvi rječnik među vrijednostima."""
    for kljuc in ("racun", "racuni"):
        if isinstance(data.get(kljuc), dict):
            return data[kljuc]
    for vrijednost in data.values():
        if isinstance(vrijednost, dict):
            return vrijednost
    return data


def parsiraj_datum(vrijednost):
    if not vrijednost:
        return None
    tekst = str(vrijednost).strip()
    for oblik in OBLICI_DATUMA:
        try:
            return datetime.strptime(tekst, oblik).date()
        except ValueError:
            continue
    return None


def parsiraj_iznos(vrijednost):
    """Solo zna vratiti '80,00', '80.0' ili '1.234,56'. Kad su prisutna oba
    znaka, točka je razdjelnik tisuća a zarez decimalni."""
    if vrijednost in (None, ""):
        return Decimal(0)
    tekst = str(vrijednost).strip().replace(" ", "")
    if "," in tekst and "." in tekst:
        tekst = tekst.replace(".", "").replace(",", ".")
    elif "," in tekst:
        tekst = tekst.replace(",", ".")
    try:
        return Decimal(tekst)
    except InvalidOperation:
        return Decimal(0)


def svi_racuni(citac, najvise_stranica=50):
    """Prolazi kroz popis. Solo vraća zadnjih 1000 po stranici."""
    stranica = 1
    while stranica <= najvise_stranica:
        data = citac.dohvati(stranica=stranica) if stranica > 1 else citac.dohvati()
        popis = _popis_iz(data)
        if not popis:
            return
        for zapis in popis:
            yield zapis
        if len(popis) < 1000:
            return
        stranica += 1


def istrazi(citac):
    """Ne pogađaj oblik podataka - ispiši ga."""
    print("=== GET /racun (popis) ===")
    data = citac.dohvati()
    print("  ključevi odgovora:", ", ".join(sorted(data.keys())))
    popis = _popis_iz(data)
    print(f"  zapisa na prvoj stranici: {len(popis)}")
    if not popis:
        print("  !! popis je prazan - provjeri token")
        return
    print("  ključevi zapisa:", ", ".join(sorted(popis[0].keys())))
    print("  prvi zapis:", json.dumps(popis[0], ensure_ascii=False))

    statusi = Counter(str(z.get("status")) for z in popis)
    print("\n  vrijednosti `status` na ovoj stranici:")
    for vrijednost, koliko in statusi.most_common():
        print(f"    {vrijednost!r}: {koliko:<5} {naziv_statusa(vrijednost)}")

    uzorci = [z.get("datum_racuna") for z in popis[:5]]
    print("\n  uzorci `datum_racuna`:", uzorci)
    print("  parsirano:", [str(parsiraj_datum(u)) for u in uzorci])
    print("  uzorci `bruto_suma`:", [z.get("bruto_suma") for z in popis[:5]])
    print("  parsirano:", [str(parsiraj_iznos(z.get("bruto_suma"))) for z in popis[:5]])

    print("\n=== GET /racun?id=... (pojedinačno, zbog nacin_placanja) ===")
    for zapis in popis[:3]:
        pojedinacno = _zapis_iz(citac.dohvati(id=zapis.get("id")))
        print(f"\n  račun {zapis.get('broj_racuna')} (id {zapis.get('id')}):")
        print("    ključevi:", ", ".join(sorted(pojedinacno.keys())))
        print(f"    nacin_placanja = {pojedinacno.get('nacin_placanja')!r}")
        print(f"    bruto_suma = {pojedinacno.get('bruto_suma')!r}"
              f"   neto_suma = {pojedinacno.get('neto_suma')!r}")
        print(f"    datum_racuna = {pojedinacno.get('datum_racuna')!r}"
              f"   datum_uplate = {pojedinacno.get('datum_uplate')!r}")
        print(f"    jir = {pojedinacno.get('jir')!r}   zki = {pojedinacno.get('zki')!r}")

    # Po jedan primjerak svakog statusa - jedini način da se vidi što je npr.
    # nedokumentirani status 4, bez pogađanja.
    print("\n=== primjerak po svakom statusu ===")
    for kod in sorted(statusi):
        uzorak = next((z for z in popis if str(z.get("status")) == kod), None)
        if uzorak is None:
            continue
        pojedinacno = _zapis_iz(citac.dohvati(id=uzorak.get("id")))
        print(f"\n  status {kod} ({naziv_statusa(kod)}) - {statusi[kod]} kom, "
              f"primjer {uzorak.get('broj_racuna')}:")
        for polje in ("bruto_suma", "nacin_placanja", "datum_racuna", "datum_uplate",
                      "tip_racuna", "kupac_naziv", "jir", "zki", "napomene"):
            print(f"    {polje} = {pojedinacno.get(polje)!r}")


def prikazi_racun(citac, broj):
    """Dohvat po broju računa. Solo traži `id`, a broj računa nije isto, pa se
    id nađe u popisu pa onda dohvati pojedinačno."""
    print(f"Tražim račun {broj} u popisu...")
    for zapis in svi_racuni(citac):
        if str(zapis.get("broj_racuna")) != str(broj):
            continue
        pojedinacno = _zapis_iz(citac.dohvati(id=zapis.get("id")))
        print(f"\nRačun {broj}  (status {zapis.get('status')} = "
              f"{naziv_statusa(zapis.get('status'))})\n")
        for polje in ("broj_racuna", "datum_racuna", "datum_uplate", "bruto_suma",
                      "neto_suma", "nacin_placanja", "tip_racuna", "tip_kupca",
                      "kupac_naziv", "kupac_oib", "jir", "zki", "napomene"):
            print(f"  {polje:<16} = {pojedinacno.get(polje)!r}")
        usluge = pojedinacno.get("usluge")
        if isinstance(usluge, list):
            print(f"  usluge           = {len(usluge)} stavki")
            for u in usluge[:5]:
                print(f"      {u}")
        return
    print(f"Račun {broj} nije nađen u popisu.")


def skupi_promet(citac, od, do, preskoci_statuse=frozenset(), samo_statuse=frozenset()):
    """Vraća (po_danu, preskoceni, pregledano, redovi) - `redovi` je popis
    pojedinačnih računa, za detaljni izlaz i za usklađivanje."""
    u_rasponu = []
    pregledano = 0
    prethodni = None
    # Je li popis poredan od najnovijeg prema starijem? Solo to ne dokumentira,
    # pa se ne pretpostavlja nego utvrdi iz prva dva različita datuma. O tome
    # ovisi smijemo li prestati listati čim ispadnemo ispod početka raspona:
    # na krivoj pretpostavci izvještaj bi tiho ispao prazan.
    silazno = None
    for zapis in svi_racuni(citac):
        pregledano += 1
        datum = parsiraj_datum(zapis.get("datum_racuna"))
        if datum is None:
            continue
        if prethodni is not None and silazno is None and datum != prethodni:
            silazno = datum < prethodni
        prethodni = datum
        if od <= datum <= do:
            u_rasponu.append((datum, zapis))
        elif datum < od and silazno:
            break

    po_danu = defaultdict(lambda: defaultdict(lambda: {"iznos": Decimal(0), "broj": 0}))
    preskoceni = Counter()
    redovi = []

    for datum, zapis in u_rasponu:
        status = str(zapis.get("status"))
        if status in preskoci_statuse or (samo_statuse and status not in samo_statuse):
            preskoceni[status] += 1
            continue
        pojedinacno = _zapis_iz(citac.dohvati(id=zapis.get("id")))
        nacin = str(pojedinacno.get("nacin_placanja") or "nepoznato")
        iznos = parsiraj_iznos(pojedinacno.get("bruto_suma") or zapis.get("bruto_suma"))
        stavka = po_danu[datum][nacin]
        stavka["iznos"] += iznos
        stavka["broj"] += 1
        redovi.append({
            "datum": str(datum),
            "broj_racuna": zapis.get("broj_racuna"),
            "nacin_placanja": nacin,
            "iznos": float(iznos),
            "status": status,
            "status_naziv": naziv_statusa(status),
            "jir": pojedinacno.get("jir"),
            "zki": pojedinacno.get("zki"),
            "datum_uplate": pojedinacno.get("datum_uplate"),
        })

    return po_danu, preskoceni, pregledano, redovi


def ispisi_tablicu(po_danu, od, do):
    if not po_danu:
        print(f"Nema računa u Solu između {od} i {do}.")
        return
    nacini = sorted({n for dan in po_danu.values() for n in dan})
    sirina = max([len(n) for n in nacini] + [10])
    print(f"\nPromet po danu, {od} - {do}   (izvor: Solo)\n")
    print("  datum       " + "".join(f"{n:>{sirina + 2}}" for n in nacini) + f"{'UKUPNO':>{sirina + 2}}")
    ukupno_po_nacinu = defaultdict(Decimal)
    sveukupno = Decimal(0)
    for datum in sorted(po_danu):
        red = f"  {datum}  "
        dnevno = Decimal(0)
        for nacin in nacini:
            iznos = po_danu[datum].get(nacin, {}).get("iznos", Decimal(0))
            red += f"{iznos:>{sirina + 2}.2f}" if iznos else f"{'-':>{sirina + 2}}"
            ukupno_po_nacinu[nacin] += iznos
            dnevno += iznos
        red += f"{dnevno:>{sirina + 2}.2f}"
        sveukupno += dnevno
        print(red)
    print("  " + "-" * (12 + (sirina + 2) * (len(nacini) + 1)))
    red = "  UKUPNO      "
    for nacin in nacini:
        red += f"{ukupno_po_nacinu[nacin]:>{sirina + 2}.2f}"
    red += f"{sveukupno:>{sirina + 2}.2f}"
    print(red)


def kao_json(po_danu, od, do):
    dani = []
    for datum in sorted(po_danu):
        po_nacinu = {n: float(v["iznos"]) for n, v in sorted(po_danu[datum].items())}
        dani.append({
            "datum": str(datum),
            "ukupno": float(sum(v["iznos"] for v in po_danu[datum].values())),
            "broj_racuna": sum(v["broj"] for v in po_danu[datum].values()),
            "po_nacinu_placanja": po_nacinu,
        })
    return {
        "izvor": "solo",
        "od": str(od),
        "do": str(do),
        "generirano": datetime.now().isoformat(timespec="seconds"),
        "ukupno": float(sum(d["ukupno"] for d in dani)),
        "dani": dani,
    }


def kao_csv(po_danu, izlaz):
    pisac = csv.writer(izlaz)
    pisac.writerow(["datum", "nacin_placanja", "iznos", "broj_racuna"])
    for datum in sorted(po_danu):
        for nacin, v in sorted(po_danu[datum].items()):
            pisac.writerow([datum, nacin, f"{v['iznos']:.2f}", v["broj"]])


def detaljno_csv(redovi, izlaz):
    polja = ["datum", "broj_racuna", "nacin_placanja", "iznos", "status",
             "status_naziv", "jir", "zki", "datum_uplate"]
    pisac = csv.DictWriter(izlaz, fieldnames=polja)
    pisac.writeheader()
    for red in sorted(redovi, key=lambda r: (r["datum"], r["broj_racuna"] or "")):
        pisac.writerow(red)


def main():
    p = argparse.ArgumentParser(description="Dnevni promet po načinu plaćanja, iz Sola.")
    p.add_argument("--istrazi", action="store_true",
                   help="ispiši stvarni oblik Solovih odgovora i izađi")
    p.add_argument("--racun", help="ispiši jedan račun po broju (npr. 4583-2-1) i izađi")
    p.add_argument("--od", help="početni datum (YYYY-MM-DD), zadano: danas")
    p.add_argument("--do", help="završni datum (YYYY-MM-DD), zadano: isto što i --od")
    p.add_argument("--jucer", action="store_true", help="promet za jučer")
    p.add_argument("--format", choices=("tablica", "json", "csv"), default="tablica")
    p.add_argument("--izlaz", help="zapiši u datoteku umjesto na ekran")
    p.add_argument("--preskoci-status", default="",
                   help="zarezom odvojeni statusi koji se NE broje")
    p.add_argument("--samo-status", default="",
                   help="broji SAMO ove statuse (5 = plaćeno)")
    p.add_argument("--detaljno", action="store_true",
                   help="ispiši pojedinačne račune (s JIR-om i ZKI-jem) umjesto zbroja po danu")
    args = p.parse_args()

    citac = SoloCitac(ucitaj_token())

    if args.istrazi:
        istrazi(citac)
        return

    if args.racun:
        prikazi_racun(citac, args.racun)
        return

    if args.jucer:
        od = do = date.today() - timedelta(days=1)
    else:
        od = datetime.strptime(args.od, "%Y-%m-%d").date() if args.od else date.today()
        do = datetime.strptime(args.do, "%Y-%m-%d").date() if args.do else od
    if do < od:
        sys.exit("--do je prije --od")

    preskoci = {s.strip() for s in args.preskoci_status.split(",") if s.strip()}
    samo = {s.strip() for s in args.samo_status.split(",") if s.strip()}
    po_danu, preskoceni, pregledano, redovi = skupi_promet(citac, od, do, preskoci, samo)

    if preskoceni:
        print("Nije brojano (po statusu): "
              + ", ".join(f"{s}/{naziv_statusa(s)}={n}" for s, n in preskoceni.most_common()),
              file=sys.stderr)

    if args.detaljno:
        if args.format == "json":
            tekst = json.dumps(redovi, ensure_ascii=False, indent=2)
            if args.izlaz:
                Path(args.izlaz).write_text(tekst + "\n")
                print(f"Zapisano u {args.izlaz}")
            else:
                print(tekst)
        elif args.izlaz:
            with open(args.izlaz, "w", newline="") as f:
                detaljno_csv(redovi, f)
            print(f"Zapisano u {args.izlaz}")
        else:
            detaljno_csv(redovi, sys.stdout)
        return

    if args.format == "tablica":
        ispisi_tablicu(po_danu, od, do)
        return

    if args.format == "json":
        tekst = json.dumps(kao_json(po_danu, od, do), ensure_ascii=False, indent=2)
        if args.izlaz:
            Path(args.izlaz).write_text(tekst + "\n")
            print(f"Zapisano u {args.izlaz}")
        else:
            print(tekst)
        return

    if args.izlaz:
        with open(args.izlaz, "w", newline="") as f:
            kao_csv(po_danu, f)
        print(f"Zapisano u {args.izlaz}")
    else:
        kao_csv(po_danu, sys.stdout)


if __name__ == "__main__":
    main()
