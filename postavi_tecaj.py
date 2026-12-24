"""
Promijeni datum, modul ili grad postojećem tečaju - iz aplikacije.

Datum tečaja ne stoji nigdje u kodu ni u postavkama. Stoji u jednoj
jedinoj ćeliji, C6 one tablice, i iz nje ga čita sve: podsjetnici,
pozivi, potvrdnice, narudžba u tiskaru, izvještaj centrali, web pregled.
Zato je promjena datuma zapravo promjena te ćelije - a sve ostalo u ovoj
skripti su mreže ispod toga.

Tri stvari koje promjena datuma povlači:

  1. PODSJETNICI KREĆU ISPOČETKA. send_reminders.py pamti kome je poslao
     podsjetnik '10 dana prije' po nazivu tablice, bez datuma. Da se taj
     zapis ne obriše, polaznici za novi termin ne bi dobili ništa - sustav
     bi mislio da su već dobili. Vidi stanja.zaboravi_podsjetnike.

  2. ZOHO VIŠE NE PREPISUJE DATUM. Pri svakoj novoj prijavi zoho_to_excel.py
     upiše u C6 datum iz maila, a mail nosi datum koji je u tom trenutku
     stajao na web stranici. Prva prijava nakon ove promjene vratila bi
     stari datum, tiho. Zato se ovdje zapisuje da je datum postavljen
     rukom, pa ga zoho preskače i samo javi da se razlikuje.

  3. NAZIV DATOTEKE PRATI MODUL I GRAD. Naziv se gradi kao
     '<modul> <grad>.xlsx' i po njemu zoho traži postojeću tablicu. Ako se
     promijeni modul ili grad a naziv ostane star, sljedeća prijava otvori
     NOVU tablicu i tečaj se razdvoji na dvije. Zato se tablica preimenuje,
     a sav zapis o poslanome seli se na novi naziv.

Prije ijedne izmjene nastane kopija cijele tablice u podmapi 'Izmjene'.

Pokretanje:
    python3 postavi_tecaj.py --tablica "Modul 5 Split.xlsx" \\
        --datumi "20.-21.03.2027."                    # samo pokaži
    python3 postavi_tecaj.py --tablica "..." --datumi "..." --stvarno
    python3 postavi_tecaj.py --tablica "..." --kod "Modul 5" \\
        --mjesto "Zadar" --stvarno
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

import datumi
import slack
import stanja
import tablice
from send_reminders import parse_course_dates
from zoho_to_excel import load_config, sanitize_filename, with_retry

import prava

MAPA_KOPIJA = "Izmjene"


def nadji_tablicu(output_dir: Path, naziv: str) -> Path:
    for put in tablice.nadji(output_dir, javi=lambda _: None):
        if put.name == naziv:
            return put
    sys.exit(f"Nema tablice {naziv!r} u {output_dir}.")


def provjeri_datume(tekst: str) -> str:
    """Pročitaj datum i vrati ga u jedinstvenom zapisu.

    Ne provjerava se oblikom nego pokušajem: ako parse_course_dates iz
    njega ne izvuče oba dana, nijedna skripta neće - a tečaj bi tiho
    ispao iz podsjetnika, s jednom linijom u logu svaki dan. Što prođe,
    vraća se normalizirano, pa je svejedno jesi li upisao '20.-21.3.2027'
    ili '20. - 21. 03. 2027.'"""
    tekst = " ".join(str(tekst).split())
    pocetak, kraj = parse_course_dates(tekst)
    if not pocetak or not kraj:
        sys.exit(f"Datum {tekst!r} ne mogu pročitati. Oblik koji sustav "
                 f"razumije je '20.-21.03. 2027'")
    if kraj < pocetak:
        sys.exit(f"Datum {tekst!r} završava prije nego počinje.")
    return datumi.normaliziraj(pocetak, kraj)


def provjeri_kod(kod: str, config: dict) -> str:
    """Kod modula mora biti jedan od onih iz postavki.

    Po njemu se traži tekst poziva i podsjetnika, cijena, popis procedura
    i što ide u tiskaru. Izmišljen kod ne bi pao nego bi tiho ostao bez
    svega toga."""
    kod = " ".join(str(kod).split())
    poznati = config.get("course_codes") or []
    if kod not in poznati:
        sys.exit(f"Kod modula {kod!r} nije u postavkama. Poznati su: "
                 + ", ".join(repr(k) for k in poznati))
    return kod


def provjeri_mjesto(mjesto: str) -> str:
    mjesto = " ".join(str(mjesto).split())
    if not mjesto or len(mjesto) > 60:
        sys.exit(f"Grad {mjesto!r} ne valja - treba 1 do 60 znakova.")
    if sanitize_filename(mjesto) != mjesto:
        sys.exit(f"Grad {mjesto!r} ima znak koji ne smije u naziv datoteke.")
    return mjesto


def novi_naziv(kod: str, mjesto: str) -> str:
    return sanitize_filename(f"{kod} {mjesto}") + ".xlsx"


def zakljucaj(put: Path, tko: str, stvarno: bool) -> int:
    """Zapamti datum koji već stoji u tablici kao ručno postavljen.

    Za termin koji je promijenjen izvan aplikacije - rukom u Excelu.
    Takav nema zapisa u rucni_datumi.json, pa bi ga prva prijava koja
    nosi stari datum s web stranice prepisala natrag. Ovo ga zaključa, a
    tablicu ne dira."""
    wb = with_retry(lambda: load_workbook(put), retry_on=(PermissionError, OSError))
    if "podaci" not in wb.sheetnames:
        sys.exit(f"{put.name} nema list 'podaci'.")
    datum = str(wb["podaci"]["C6"].value or "").strip()
    if not datum:
        sys.exit(f"{put.name} nema upisan datum - nema se što zaključati.")

    print(f"{put.name}")
    print(f"  datum: {datum!r}")
    if stanja.datum_je_rucni(put.name, datum):
        print("  već je zaključan, ne mijenjam ništa.")
        return 0
    print("  zoho ga od sada neće prepisivati datumom iz prijave")
    if not stvarno:
        print("\nPregled - ništa nije zapisano. Za stvarno dodaj --stvarno")
        return 0
    stanja.zapamti_rucni_datum(put.name, datum, tko)
    print("\nGotovo - zapisano u rucni_datumi.json")
    return 0


def postavi(put: Path, kod: str, mjesto: str, datumi: str,
            tko: str, stvarno: bool, config: dict = None) -> int:
    wb = with_retry(lambda: load_workbook(put), retry_on=(PermissionError, OSError))
    if "podaci" not in wb.sheetnames:
        sys.exit(f"{put.name} nema list 'podaci'.")
    ws = wb["podaci"]

    stari = {"kod": str(ws["C4"].value or "").strip(),
             "mjesto": str(ws["C5"].value or "").strip(),
             "datumi": str(ws["C6"].value or "").strip()}
    novi = {"kod": kod or stari["kod"],
            "mjesto": mjesto or stari["mjesto"],
            "datumi": datumi or stari["datumi"]}

    promjene = [(sto, stari[sto], novi[sto])
                for sto in ("kod", "mjesto", "datumi") if stari[sto] != novi[sto]]
    if not promjene:
        print(f"{put.name}: sve je već tako kako tražiš, ne diram ništa.")
        return 0

    naziv_sad = put.name
    naziv_poslije = novi_naziv(novi["kod"], novi["mjesto"])
    preimenovanje = naziv_poslije != naziv_sad
    cilj = put.with_name(naziv_poslije)
    if preimenovanje and cilj.exists():
        sys.exit(f"Već postoji {naziv_poslije!r}. Dva tečaja ne mogu dijeliti "
                 f"naziv - preimenuj ili makni onaj stari pa pokušaj opet.")

    print(f"{put.name}")
    for sto, bilo, bit_ce in promjene:
        print(f"  {sto}: {bilo!r} -> {bit_ce!r}")
    if preimenovanje:
        print(f"  datoteka: {naziv_sad!r} -> {naziv_poslije!r}")

    datum_se_mijenja = stari["datumi"] != novi["datumi"]
    if datum_se_mijenja:
        koliko = len(stanja._kljucevi_za(stanja.citaj(stanja.S_ROKOM), naziv_sad))
        if koliko:
            print(f"  podsjetnici: brišem {koliko} zapisa o poslanom, "
                  f"da za novi termin krenu ispočetka")

    if not stvarno:
        print("\nPregled - ništa nije promijenjeno. Za stvarnu izmjenu dodaj --stvarno")
        return 0

    # 1. kopija cijele tablice, prije ijedne izmjene. prava.mapa i
    # prava.kopiraj, ne mkdir i copy2: u tablici su imena, adrese i
    # mobiteli polaznika, a copy2 bi kopiji prepisao prava izvora.
    kopije = prava.mapa(put.parent / MAPA_KOPIJA)
    kopija = kopije / f"{put.stem} prije izmjene {datetime.now():%Y-%m-%d %H-%M-%S}.xlsx"
    prava.kopiraj(put, kopija)
    print(f"  kopija: {kopija.name}")

    ws["C4"] = novi["kod"]
    ws["C5"] = novi["mjesto"]
    ws["C6"] = novi["datumi"]
    wb.save(put)

    if preimenovanje:
        put.rename(cilj)
        for poruka in stanja.preimenuj(naziv_sad, naziv_poslije):
            print(f"  {poruka}")
        put = cilj

    if datum_se_mijenja:
        maknuto = stanja.zaboravi_podsjetnike(naziv_sad)
        stanja.zaboravi_podsjetnike(put.name)
        if maknuto:
            print(f"  podsjetnici: obrisano {maknuto} zapisa")
        # Zapis ide pod naziv kakav tablica ima POSLIJE preimenovanja.
        stanja.zapamti_rucni_datum(put.name, novi["datumi"], tko)
        print("  zoho od sada ne prepisuje ovaj datum (zapisano u "
              "rucni_datumi.json)")
        print(f"\n  Ne zaboravi datum promijeniti i na emmett.hr - inače "
              f"sljedeća prijava stigne sa starim datumom u mailu.")

    # Slack na kraju, kad je u tablici sve već spremljeno: obavijest koja
    # ne prođe ne smije poništiti izmjenu koja jest.
    if config and slack.ukljucen(config):
        slack.posalji(config, slack.promjena(config, novi["kod"],
                                             novi["mjesto"], novi["datumi"]))

    print(f"\nGotovo: {put.name}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Promijeni datum, modul ili grad tečaja.")
    p.add_argument("--tablica", required=True, help="naziv .xlsx datoteke")
    p.add_argument("--datumi", help="npr. '20.-21.03.2027.'")
    p.add_argument("--kod", help="kod modula iz postavki, npr. 'Modul 5'")
    p.add_argument("--mjesto", help="grad, npr. 'Split'")
    p.add_argument("--tko", default="", help="tko je promjenu zatražio")
    p.add_argument("--zakljucaj", action="store_true",
                   help="zapamti datum koji već stoji u tablici kao ručno "
                        "postavljen, bez ikakve izmjene")
    p.add_argument("--stvarno", action="store_true",
                   help="bez ovoga se samo ispiše što bi se promijenilo")
    a = p.parse_args()

    if not (a.datumi or a.kod or a.mjesto or a.zakljucaj):
        p.error("zadaj barem jedno: --datumi, --kod, --mjesto ili --zakljucaj")

    config = load_config()
    output_dir = Path(config["output_dir"])
    put = nadji_tablicu(output_dir, a.tablica)

    if a.zakljucaj:
        return zakljucaj(put, a.tko, a.stvarno)

    datumi = provjeri_datume(a.datumi) if a.datumi else ""
    kod = provjeri_kod(a.kod, config) if a.kod else ""
    mjesto = provjeri_mjesto(a.mjesto) if a.mjesto else ""

    return postavi(put, kod, mjesto, datumi, a.tko, a.stvarno, config)


if __name__ == "__main__":
    sys.exit(main())
