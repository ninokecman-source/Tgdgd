"""
Jednokratni prolaz: svedi datume u svim tablicama na isti zapis.

Od sada svaki datum koji prođe kroz aplikaciju sjeda u jedinstvenom
obliku (vidi datumi.py). Tablice napravljene prije toga nose što su
nosile - negdje '14.-15.11.2026.', negdje '22-23.08. 2026'. Ovo ih
izjednači, jednom.

Što ovo NE radi, i zašto:

  - NE MIJENJA NIJEDAN TERMIN. Mijenja se samo zapis; dan, mjesec i
    godina ostaju isti. Svaka izmjena se prije upisa provjeri tako da se
    novi zapis pročita natrag i usporedi s onim što je bilo. Ne poklopi
    li se, tablica se preskače.
  - NE BRIŠE ZAPIS O PODSJETNICIMA. Termin se ne mijenja, pa onaj tko je
    dobio podsjetnik '10 dana prije' ne smije ga dobiti ponovno.
  - NE JAVLJA NA SLACK. Nitko izvan sustava ne treba znati da je točka
    premještena - a dvadesetak poruka odjednom bilo bi i nepristojno.
  - NE ZAPISUJE RUČNI DATUM. Termin nije postavljen rukom, pa zoho i
    dalje smije upisati pravu promjenu kad stigne prijava s novim
    datumom.

Obrađuju se i tablice parkirane u 'Na cekanju' - i one se jednom vraćaju
u raspored.

Prije svake izmjene nastane kopija cijele tablice u podmapi 'Izmjene'.

Pokretanje (bez --stvarno samo ispiše što bi promijenio):
    ~/Tgdgd/server/pokreni.sh uskladi_datume.py
    ~/Tgdgd/server/pokreni.sh uskladi_datume.py --stvarno
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

import datumi
import stanja
import tablice
from parkiraj_tecaj import parkirane
from postavi_tecaj import MAPA_KOPIJA
from send_reminders import parse_course_dates
from zoho_to_excel import load_config, with_retry

import prava


def sve_tablice(output_dir: Path) -> list:
    """Aktivne i parkirane, bez duplikata."""
    return list(tablice.nadji(output_dir, javi=print)) + parkirane(output_dir)


def uskladi(put: Path, stvarno: bool) -> str:
    """Vrati 'promijenjeno', 'vec dobro' ili 'preskoceno'."""
    try:
        wb = with_retry(lambda: load_workbook(put), retry_on=(PermissionError, OSError))
    except Exception as e:
        print(f"  [!] {put.name}: ne mogu otvoriti ({e}), preskačem.")
        return "preskoceno"
    if "podaci" not in wb.sheetnames:
        print(f"  [!] {put.name}: nema list 'podaci', preskačem.")
        return "preskoceno"

    ws = wb["podaci"]
    stari = str(ws["C6"].value or "").strip()
    pocetak, kraj = parse_course_dates(stari)
    if not pocetak or not kraj:
        print(f"  [!] {put.name}: datum {stari or '(prazno)'!r} se ne da "
              f"pročitati, preskačem - ispravi ga rukom ili na stranici Termini.")
        return "preskoceno"

    novi = datumi.normaliziraj(pocetak, kraj)
    if novi == stari:
        return "vec dobro"

    # Pojas i tregeri: novi zapis se pročita natrag i mora dati iste dane.
    if parse_course_dates(novi) != (pocetak, kraj):
        print(f"  [!] {put.name}: {stari!r} -> {novi!r} ne bi dalo isti "
              f"termin, preskačem.")
        return "preskoceno"

    print(f"  {put.name}: {stari!r} -> {novi!r}")
    if not stvarno:
        return "promijenjeno"

    kopije = prava.mapa(put.parent / MAPA_KOPIJA)
    prava.kopiraj(put, kopije /
                  f"{put.stem} prije uskladjivanja "
                  f"{datetime.now():%Y-%m-%d %H-%M-%S}.xlsx")
    ws["C6"] = novi
    wb.save(put)

    # Tablici kojoj je datum postavljen iz aplikacije zapis se mora
    # osvježiti: vrijedi samo dok se slaže sa C6, pa bi je inače ovo
    # usklađivanje tiho ostavilo bez zaštite od zohoova prepisivanja.
    if stanja.datum_je_rucni(put.name, stari):
        stanja.preoblikuj_rucni_datum(put.name, novi)
        print(f"       (osvježen i zapis u rucni_datumi.json)")
    return "promijenjeno"


def main() -> int:
    p = argparse.ArgumentParser(
        description="Svedi datume u svim tablicama na isti zapis.")
    p.add_argument("--stvarno", action="store_true",
                   help="bez ovoga se samo ispiše što bi se promijenilo")
    a = p.parse_args()

    output_dir = Path(load_config()["output_dir"])
    nadjene = sve_tablice(output_dir)
    if not nadjene:
        print(f"Nema nijedne tablice u {output_dir}.")
        return 0

    print(f"Tablica: {len(nadjene)}\n")
    brojac = {"promijenjeno": 0, "vec dobro": 0, "preskoceno": 0}
    for put in nadjene:
        brojac[uskladi(put, a.stvarno)] += 1

    print(f"\nVeć u redu: {brojac['vec dobro']}"
          f" · za promjenu: {brojac['promijenjeno']}"
          f" · preskočeno: {brojac['preskoceno']}")
    if brojac["promijenjeno"] and not a.stvarno:
        print("\nPregled - nijedna tablica nije dirana. "
              "Za stvarnu izmjenu dodaj --stvarno")
    return 0


if __name__ == "__main__":
    sys.exit(main())
