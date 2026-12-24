"""
Otvori novu tablicu tečaja - prazan Emmettov obrazac s upisanim modulom,
gradom i datumom.

Tablicu inače otvori zoho_to_excel.py sam, kad stigne prva prijava za
tečaj koji još nema svoju. Ovo je isti posao, samo unaprijed: tečaj
postoji na webu prije nego se itko prijavio, pa ga vidiš, možeš na njega
pozvati ljude s prethodnog modula i pratiti prijave od prve.

Koristi se isti predložak (template_admin_sheet.xlsx) i ista funkcija
(build_course_workbook), pa je tablica u svemu jednaka onoj koju bi
napravio zoho - fontovi, obrubi, formule u bloku s iznosima. Da se radi
drukčije, dvije bi se vrste tablica s vremenom razišle.

Naziv datoteke se ne bira: gradi se kao '<modul> <grad>.xlsx', jer po tom
nazivu zoho traži postojeću tablicu kad stigne prijava. Naziv po svome bi
značio da prva prijava otvori još jednu tablicu za isti tečaj.

Pokretanje:
    python3 novi_tecaj.py --kod "Modul 5" --mjesto "Zadar" \\
        --datumi "20.-21.03.2027."                     # samo pokaži
    python3 novi_tecaj.py --kod "..." --mjesto "..." --datumi "..." --stvarno
"""

import argparse
import sys
from pathlib import Path

import slack
import tablice
from postavi_tecaj import provjeri_datume, provjeri_kod, provjeri_mjesto
from zoho_to_excel import (
    TEMPLATE_PATH,
    build_course_workbook,
    load_config,
    sanitize_filename,
)

import prava


def main() -> int:
    p = argparse.ArgumentParser(description="Otvori novu tablicu tečaja.")
    p.add_argument("--kod", required=True, help="kod modula iz postavki")
    p.add_argument("--mjesto", required=True, help="grad")
    p.add_argument("--datumi", required=True, help="npr. '20.-21.03.2027.'")
    p.add_argument("--instruktor", default="", help="ime instruktora")
    p.add_argument("--stvarno", action="store_true",
                   help="bez ovoga se samo ispiše što bi nastalo")
    a = p.parse_args()

    config = load_config()
    output_dir = Path(config["output_dir"])
    if not TEMPLATE_PATH.exists():
        sys.exit(f"Nema predloška {TEMPLATE_PATH}. Bez njega ne mogu otvoriti "
                 f"tablicu u pravom obliku.")

    kod = provjeri_kod(a.kod, config)
    mjesto = provjeri_mjesto(a.mjesto)
    datumi = provjeri_datume(a.datumi)
    instruktor = " ".join((a.instruktor or config.get("instructor_name", "")).split())

    naziv = sanitize_filename(f"{kod} {mjesto}") + ".xlsx"
    if naziv == tablice.PREDLOZAK:
        sys.exit("Taj naziv je rezerviran za predložak.")

    put = output_dir / naziv
    if put.exists():
        sys.exit(f"Tablica {naziv!r} već postoji. Ako joj treba novi datum, "
                 f"promijeni ga umjesto da otvaraš drugu.")
    parkirana = output_dir / "Na cekanju" / naziv
    if parkirana.exists():
        sys.exit(f"Tablica {naziv!r} stoji parkirana u 'Na cekanju'. Vrati "
                 f"nju umjesto da otvaraš novu - u njoj su već upisani "
                 f"polaznici.")

    print(f"nova tablica: {naziv}")
    print(f"  modul:  {kod}")
    print(f"  grad:   {mjesto}")
    print(f"  datum:  {datumi}")
    print(f"  instruktor: {instruktor}")
    print(f"  mapa:   {output_dir}")
    if not a.stvarno:
        print("\nPregled - ništa nije napravljeno. Za stvarno dodaj --stvarno")
        return 0

    wb = build_course_workbook(kod, mjesto, datumi, instruktor)
    wb.save(put)
    # Tablica nastaje s pravima iz umaska; zakljucaj je izričito, jer u nju
    # od prve prijave idu imena, adrese i mobiteli polaznika.
    prava.zakljucaj(put)
    if slack.ukljucen(config):
        slack.posalji(config, slack.najava(config, kod, mjesto, datumi))

    print(f"\nGotovo: {put}")
    print("Tečaj se na web pregledu pojavi nakon sljedećeg osvježavanja.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
