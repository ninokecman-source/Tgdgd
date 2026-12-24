"""
Jedan jedini zapis datuma tečaja.

Isti termin dosad je znao stajati kao '03.-04.10. 2026' u jednoj tablici
i '03.-04.10.2026.' u drugoj: upisivan je rukom, a zoho_to_excel.py je u
C6 prepisivao ono što piše u mailu s prijave. Taj isti niz znakova odlazi
polazniku u mail kao {dates}, na potvrdnicu, u narudžbu tiskari i u
izvještaj centrali - pa dvije varijante znače da isti tečaj izgleda kao
dva.

Zasebna datoteka, a ne funkcija u send_reminders.py, zato što je treba i
zoho_to_excel.py, a send_reminders njega već uvozi - obrnuto bi bio krug.
Ovdje nema nijednog uvoza iz projekta, pa se može uvesti odakle god.
"""

from datetime import date


def normaliziraj(pocetak: date, kraj: date) -> str:
    """Zapis datuma kakav ide u C6 i svugdje dalje.

        jedan dan        03.10. 2026
        isti mjesec      03.-04.10. 2026
        prelazi mjesec   31.10.-01.11. 2026
        prelazi godinu   31.12.-01.01. 2027

    Kod prijelaza godine upisana godina pripada zadnjem danu; prvi se
    izvede iz toga što mu je mjesec veći, pa se zapis vraća u ista dva
    datuma. Tako radi i parse_course_dates."""
    if pocetak == kraj:
        return f"{pocetak:%d.%m.} {pocetak:%Y}"
    if (pocetak.month, pocetak.year) == (kraj.month, kraj.year):
        return f"{pocetak:%d.}-{kraj:%d.%m.} {kraj:%Y}"
    return f"{pocetak:%d.%m.}-{kraj:%d.%m.} {kraj:%Y}"
