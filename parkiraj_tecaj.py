"""
Makni tečaj iz obrade, ili ga vrati natrag.

Tečaj koji još nema datum, ili je odgođen na neodređeno, ne može stajati
među ostalima: svaki dan u 8:45 send_reminders.py pokuša pročitati njegov
datum, ne uspije i ostavi liniju u logu, a provjeri_logove.py ti je svaka
tri dana pošalje mailom. Uz to visi na web pregledu kao tečaj bez datuma.

Rješenje je podmapa. tablice.nadji() traži '*.xlsx' u samoj mapi i ne
silazi u podmape, pa tablica u 'Na cekanju' postoji, ali je sustav ne vidi
- ni podsjetnici, ni pozivi, ni potvrdnice, ni banka, ni tiskara, ni web.
To je i jedina zamka: parkiran tečaj je nevidljiv i tebi, pa se na njega
lako zaboravi.

Zapis o poslanome se ne dira. Tečaj se vrati pod istim nazivom, pa mu
podsjetnici, pozivi i potvrdnice nastave tamo gdje su stali.

Pokretanje:
    python3 parkiraj_tecaj.py --tablica "Modul 5 Split.xlsx"       # pokaži
    python3 parkiraj_tecaj.py --tablica "..." --stvarno
    python3 parkiraj_tecaj.py --tablica "..." --vrati --stvarno
"""

import argparse
import sys
from pathlib import Path

import slack
import tablice
from zoho_to_excel import load_config

import prava

MAPA = "Na cekanju"


def parkirane(output_dir: Path) -> list:
    mapa = output_dir / MAPA
    if not mapa.is_dir():
        return []
    return sorted(p for p in mapa.glob("*.xlsx") if not p.name.startswith("~$"))


def nadji_aktivnu(output_dir: Path, naziv: str) -> Path:
    for put in tablice.nadji(output_dir, javi=lambda _: None):
        if put.name == naziv:
            return put
    sys.exit(f"Nema tablice {naziv!r} među aktivnima u {output_dir}.")


def nadji_parkiranu(output_dir: Path, naziv: str) -> Path:
    for put in parkirane(output_dir):
        if put.name == naziv:
            return put
    sys.exit(f"Nema tablice {naziv!r} u podmapi {MAPA!r}.")


def zaglavlje(put: Path) -> tuple:
    """(modul, grad, datum) iz tablice; prazno ako se ne da pročitati.

    Čita se prije pomicanja, jer poslije ta putanja više ne postoji."""
    try:
        from openpyxl import load_workbook
        ws = load_workbook(put)["podaci"]
        return tuple(str(ws[c].value or "").strip() for c in ("C4", "C5", "C6"))
    except Exception:
        return (put.stem, "", "")


def parkiraj(output_dir: Path, naziv: str, stvarno: bool, config: dict = None) -> int:
    izvor = nadji_aktivnu(output_dir, naziv)
    cilj = output_dir / MAPA / naziv
    if cilj.exists():
        sys.exit(f"U {MAPA!r} već stoji {naziv!r}. Razriješi to prije nego "
                 f"parkiraš još jednu tablicu istog naziva.")

    print(f"{naziv}  ->  {MAPA}/{naziv}")
    print("  Od tog trenutka tečaj ne postoji ni za jednu skriptu: nema")
    print("  podsjetnika, poziva, potvrdnica, uparivanja uplata, narudžbe u")
    print("  tiskaru ni retka na web pregledu. Podaci ostaju netaknuti.")
    if not stvarno:
        print("\nPregled - ništa nije pomaknuto. Za stvarno dodaj --stvarno")
        return 0

    # Zaglavlje se čita prije pomicanja - poslije ta putanja ne postoji.
    kod, grad, datum = zaglavlje(izvor)
    prava.mapa(output_dir / MAPA)
    izvor.rename(cilj)
    if config and slack.ukljucen(config):
        slack.posalji(config, slack.otkazivanje(config, kod, grad, datum))
    print(f"\nGotovo: {cilj}")
    return 0


def vrati(output_dir: Path, naziv: str, stvarno: bool, config: dict = None) -> int:
    izvor = nadji_parkiranu(output_dir, naziv)
    cilj = output_dir / naziv
    if cilj.exists():
        sys.exit(f"Među aktivnima već stoji {naziv!r}. Usporedi ih pa makni "
                 f"onu koja ne treba.")

    # Tečaj bez čitljivog datuma vraćanjem opet počinje puniti log, pa se
    # na to upozori prije nego se pomakne, a ne tek sutra u 8:45.
    try:
        from openpyxl import load_workbook
        from send_reminders import parse_course_dates
        datum = str(load_workbook(izvor)["podaci"]["C6"].value or "").strip()
        pocetak, _ = parse_course_dates(datum)
    except Exception:
        datum, pocetak = "", None

    print(f"{MAPA}/{naziv}  ->  {naziv}")
    print(f"  datum u tablici: {datum or '(prazno)'}")
    if not pocetak:
        print("  [!] Taj datum se ne može pročitati. Tečaj će se vratiti u")
        print("      obradu, ali će svaki dan ostavljati grešku u logu dok")
        print("      mu ne upišeš čitljiv datum.")
    if not stvarno:
        print("\nPregled - ništa nije pomaknuto. Za stvarno dodaj --stvarno")
        return 0

    izvor.rename(cilj)
    if config and slack.ukljucen(config):
        kod, grad, _ = zaglavlje(cilj)
        slack.posalji(config, slack.najava(config, kod, grad, datum))
    print(f"\nGotovo: {cilj}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Makni tečaj iz obrade ili ga vrati.")
    p.add_argument("--tablica", required=True, help="naziv .xlsx datoteke")
    p.add_argument("--vrati", action="store_true",
                   help="vrati parkiran tečaj među aktivne")
    p.add_argument("--stvarno", action="store_true",
                   help="bez ovoga se samo ispiše što bi se dogodilo")
    a = p.parse_args()

    config = load_config()
    output_dir = Path(config["output_dir"])
    if a.vrati:
        return vrati(output_dir, a.tablica, a.stvarno, config)
    return parkiraj(output_dir, a.tablica, a.stvarno, config)


if __name__ == "__main__":
    sys.exit(main())
