"""
Datoteke stanja koje pamte što je kojem tečaju već poslano - i dvije
radnje nad njima koje trebaju tečaju kojem se mijenja datum ili naziv.

Svaka od tih datoteka je {naziv tablice: ...}, osim sent_reminders.json
koja ključ gradi kao 'naziv tablice::10' (jedan po roku podsjetnika).
Dok se tablica ne dira, to je u redu. Ali čim joj se promijeni modul ili
grad, mijenja se i naziv datoteke - a sav zapis o poslanome ostane visjeti
pod starim nazivom. Sustav bi onda mislio da nikome ništa nije poslano i
sve bi poslao ponovno.

Druga strana iste medalje je datum. Podsjetnik '10 dana prije' pamti se
kao poslan za tu tablicu, bez datuma tečaja. Kad se tečaj pomakne na
kasniji termin, taj zapis i dalje stoji, pa polaznici za novi termin NE bi
dobili podsjetnik - sustav bi smatrao da su ga već dobili. Zato se pri
promjeni datuma zapisi o vremenskim podsjetnicima brišu.

Ne dira se zapis o potvrdnicama, pozivima, printu ni tablici centrali:
oni se tiču onoga što je stvarno otišlo i ostaju vrijediti i nakon
pomicanja termina.
"""

import json
from pathlib import Path

# Sve datoteke stanja koje za ključ uzimaju naziv tablice. Kad se tablica
# preimenuje, ključ se seli u svima.
DATOTEKE_STANJA = (
    "sent_reminders.json",
    "sent_reports.json",
    "poslani_certifikati.json",
    "napravljeni_certifikati.json",
    "poslani_pozivi.json",
    "poslani_printovi.json",
)

# Zapis o datumima postavljenima iz aplikacije. Vidi `datum_je_rucni`.
RUCNI_DATUMI = "rucni_datumi.json"

# Jedina datoteka sa složenim ključem: 'naziv.xlsx::10'.
S_ROKOM = "sent_reminders.json"


def _put(naziv: str) -> Path:
    return Path(__file__).with_name(naziv)


def citaj(naziv: str) -> dict:
    put = _put(naziv)
    if not put.exists():
        return {}
    try:
        with open(put, encoding="utf-8") as f:
            podaci = json.load(f)
        return podaci if isinstance(podaci, dict) else {}
    except (ValueError, OSError):
        return {}


def pisi(naziv: str, podaci: dict) -> None:
    with open(_put(naziv), "w", encoding="utf-8") as f:
        json.dump(podaci, f, ensure_ascii=False, indent=2, sort_keys=True)


def _kljucevi_za(podaci: dict, tablica: str) -> list:
    """Ključevi koji se tiču te tablice - i goli naziv i 'naziv::rok'."""
    return [k for k in podaci
            if k == tablica or k.startswith(f"{tablica}::")]


def preimenuj(stari: str, novi: str) -> list:
    """Prebaci sve zapise sa starog naziva tablice na novi.

    Vraća popis rečenica o tome što je prebačeno, za ispis. Ako na novom
    nazivu već nešto stoji, ne prepisuje se - nova tablica ima prednost,
    a stari zapis se tiho makne, jer tablice pod starim nazivom više nema."""
    poruke = []
    # I zapis o ručnom datumu: ostane li pod starim nazivom, zaštita od
    # zohoova prepisivanja tiho prestane vrijediti čim se tablica preimenuje.
    for datoteka in DATOTEKE_STANJA + (RUCNI_DATUMI,):
        podaci = citaj(datoteka)
        kljucevi = _kljucevi_za(podaci, stari)
        if not kljucevi:
            continue
        preseljeno = 0
        for stari_kljuc in kljucevi:
            novi_kljuc = novi + stari_kljuc[len(stari):]
            vrijednost = podaci.pop(stari_kljuc)
            if novi_kljuc not in podaci:
                podaci[novi_kljuc] = vrijednost
                preseljeno += 1
        pisi(datoteka, podaci)
        poruke.append(f"{datoteka}: preseljeno zapisa - {preseljeno} "
                      f"od {len(kljucevi)}")
    return poruke


def zaboravi_podsjetnike(tablica: str) -> int:
    """Makni zapis o vremenskim podsjetnicima za tu tablicu.

    Zove se kad se tečaju promijeni datum: za novi termin podsjetnici
    moraju krenuti ispočetka. Vraća koliko je zapisa maknuto."""
    podaci = citaj(S_ROKOM)
    kljucevi = _kljucevi_za(podaci, tablica)
    for kljuc in kljucevi:
        podaci.pop(kljuc, None)
    if kljucevi:
        pisi(S_ROKOM, podaci)
    return len(kljucevi)


def zapamti_rucni_datum(tablica: str, datumi: str, tko: str = "") -> None:
    """Zapamti da je datum postavljen rukom, iz aplikacije.

    Bez toga bi ga zoho_to_excel.py vratio na stari: on pri svakoj novoj
    prijavi upiše u C6 datum koji piše u mailu s prijave, a mail nosi
    datum koji je u trenutku prijave stajao na web stranici."""
    from datetime import datetime
    podaci = citaj(RUCNI_DATUMI)
    podaci[tablica] = {"datumi": datumi,
                       "kada": datetime.now().isoformat(timespec="seconds"),
                       "tko": tko or "?"}
    pisi(RUCNI_DATUMI, podaci)


def preoblikuj_rucni_datum(tablica: str, novi_zapis: str) -> bool:
    """Isti termin, drukčije zapisan: osvježi zapis, ne diraj ostalo.

    `datum_je_rucni` vrijedi samo dok se zapis slaže sa C6, pa bi
    usklađivanje zapisa (uskladi_datume.py) tiho isključilo zaštitu baš
    onim tablicama koje je imaju. Zato se ovdje mijenja samo tekst
    datuma; 'kada' i 'tko' ostaju, jer termin nije postavio nitko nov."""
    podaci = citaj(RUCNI_DATUMI)
    zapis = podaci.get(tablica)
    if not isinstance(zapis, dict):
        return False
    zapis["datumi"] = novi_zapis
    pisi(RUCNI_DATUMI, podaci)
    return True


def zaboravi_rucni_datum(tablica: str) -> None:
    podaci = citaj(RUCNI_DATUMI)
    if podaci.pop(tablica, None) is not None:
        pisi(RUCNI_DATUMI, podaci)


def datum_je_rucni(tablica: str, datum_u_tablici) -> bool:
    """Stoji li u toj tablici datum koji je postavljen iz aplikacije?

    Uspoređuje se sa zapisom, ne samo gleda postoji li zapis: ako je
    netko u međuvremenu promijenio C6 rukom u Excelu, zapis je zastario i
    ne vrijedi više. Tako se zaštita sama ugasi kad izgubi smisao."""
    zapis = citaj(RUCNI_DATUMI).get(tablica)
    if not isinstance(zapis, dict):
        return False
    return str(zapis.get("datumi", "")).strip() == str(datum_u_tablici or "").strip()
