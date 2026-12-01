"""Tanki klijent za Solo API - izrada fiskaliziranog računa ili ponude.

Payload format je usklađen s ponašanjem Solo API-ja potvrđenim na živom
Solo računu (vidi poprio/README.md, "Poznata svojstva Solo API-ja"):
- "usluga" mora ići kao ponovljeno polje (jedan po stavci računa),
  ne samo implicitno kroz indeksirane opis_usluge_N ključeve
- cijena_N, popust_N i kolicina_N moraju koristiti zarez kao decimalni
  separator (hrvatski format, npr. "76,00", "2,5"), ne točku
- popust_N je obavezan po stavci čak i kad je 0, i izražen je u POSTOTKU
  (ne u eurima); prihvaća 4 decimale
- tip_kupca mora biti broj (1 = B2C), ne string
- tip_usluge (ID tipa usluge iz Solo računa) je obavezan
"""

import sys
import time

import requests

BASE_URL = "https://api.solo.com.hr"
# Solo je u prosincu 2026. podigao traženi razmak s 5 na 10 sekundi. Držimo
# maržu iznad toga, jer je mjereno s naše strane, a mrežno kašnjenje ide u
# našu korist samo u jednom smjeru.
MIN_SECONDS_BETWEEN_REQUESTS = 12
# Koliko puta unutar jednog poziva pričekati i pokušati ponovno kad Solo
# odbije zbog razmaka. Bez ovoga svaka takva greška troši pokušaj računa,
# pa račun može zaglaviti zbog zastoja koji traje sekundu.
RATE_LIMIT_STATUS = 100
RATE_LIMIT_POKUSAJA = 4
RATE_LIMIT_CEKANJE = 15
# Iskorišten mjesečni limit paketa. Ponavljanje tu ne pomaže - dok se
# paket ne podigne, nijedan račun neće proći.
LICENCE_LIMIT_STATUS = 102


class SoloAPIError(Exception):
    """Solo je odbio zahtjev.

    Namjerno NE nosi poslani payload: u njemu je API token, a nitko ga nije
    čitao - stajao bi samo kao tajna koja može ispasti u nekom budućem ispisu
    greške."""

    def __init__(self, status, message):
        super().__init__(f"Solo API greška {status}: {message}")
        self.status = status
        self.message = message


class SoloLicenceLimit(SoloAPIError):
    """Mjesečni limit paketa je iskorišten.

    Odvojeno od ostalih grešaka jer se ponavljanjem ne rješava: dok se paket
    ne podigne, pada svaki račun. Da se broji kao običan neuspjeh, svaki bi
    račun potrošio svih pet pokušaja na nečemu što nije do njega, i ostao
    zaglavljen i nakon što se limit podigne."""


class SoloClient:
    def __init__(self, api_token):
        self.api_token = api_token
        self.session = requests.Session()
        self._last_request_time = None

    def create_invoice(self, tip_racuna, tip_kupca, tip_usluge, nacin_placanja, kupac_naziv,
                        stavke, kupac_oib=None, kupac_adresa=None, napomene=None, status=None):
        """
        stavke: lista dictova {"opis": str, "cijena": float, "kolicina": float, "porez_stopa": int}
        status: 1=Otvoreno, 2=Poslano, 3=Opomena, 5=Plaćeno (default u Solo-u je Otvoreno)
        Vraća parsirani 'racun' dio odgovora (id, broj_racuna, jir, zki, pdf, ...).
        """
        payload = [
            ("token", self.api_token),
            ("tip_racuna", tip_racuna),
            ("tip_kupca", tip_kupca),
            ("tip_usluge", tip_usluge),
            ("nacin_placanja", nacin_placanja),
            ("kupac_naziv", kupac_naziv),
        ]
        if kupac_oib:
            payload.append(("kupac_oib", kupac_oib))
        if kupac_adresa:
            payload.append(("kupac_adresa", kupac_adresa))
        if napomene:
            payload.append(("napomene", napomene))
        if status is not None:
            payload.append(("status", status))

        self._append_stavke(payload, stavke)
        return self._post("racun", payload)

    def create_ponuda(self, tip_kupca, tip_usluge, nacin_placanja, kupac_naziv,
                       stavke, kupac_oib=None, kupac_adresa=None, napomene=None):
        """
        Isto kao create_invoice, ali kao 'ponuda' (quote) - NE fiskalizira se
        (nema JIR/ZKI), korisno za testiranje prijenosa podataka dok Solo
        račun nema postavljenu fiskalizaciju.
        """
        payload = [
            ("token", self.api_token),
            ("tip_kupca", tip_kupca),
            ("tip_usluge", tip_usluge),
            ("nacin_placanja", nacin_placanja),
            ("kupac_naziv", kupac_naziv),
        ]
        if kupac_oib:
            payload.append(("kupac_oib", kupac_oib))
        if kupac_adresa:
            payload.append(("kupac_adresa", kupac_adresa))
        if napomene:
            payload.append(("napomene", napomene))

        self._append_stavke(payload, stavke)
        return self._post("ponuda", payload, result_key="ponuda")

    @staticmethod
    def _kolicina(value):
        """Količina u hrvatskom zapisu - zarezom, bez suvišnih nula.

        Solo odbija točku i u količini, ne samo u cijeni: provjereno na živom
        API-ju, '1.0' i '2.5' vraćaju grešku 111 ("Količina nije poslana ili u
        neispravnom formatu"), dok '1' i '2,5' prolaze. Cliniko količinu daje
        kao broj, pa bi bez ovoga svaki račun sa stvarnim stavkama pao."""
        s = f"{float(value):.3f}".rstrip("0").rstrip(".")
        return s.replace(".", ",")

    @staticmethod
    def _popust(value):
        """Popust je POSTOTAK, ne iznos - provjereno na živom API-ju: cijena
        200,00 uz popust 10 daje sumu 180,00.

        Solo prihvaća do 4 decimale i sam izračuna redak, pa se i popust koji
        je u Clinku upisan u eurima može prikazati točno (55,00 uz 18,1818
        daje 45,00)."""
        s = f"{float(value):.4f}".rstrip("0").rstrip(".")
        return (s or "0").replace(".", ",")

    @classmethod
    def _append_stavke(cls, payload, stavke):
        for i, stavka in enumerate(stavke, start=1):
            payload.append(("usluga", i))
            payload.append((f"opis_usluge_{i}", stavka["opis"]))
            payload.append((f"cijena_{i}", f"{stavka['cijena']:.2f}".replace(".", ",")))
            payload.append((f"popust_{i}", cls._popust(stavka.get("popust", 0))))
            payload.append((f"kolicina_{i}", cls._kolicina(stavka.get("kolicina", 1))))
            payload.append((f"porez_stopa_{i}", stavka["porez_stopa"]))

    def _wait_for_rate_limit(self):
        if self._last_request_time is None:
            return
        elapsed = time.monotonic() - self._last_request_time
        remaining = MIN_SECONDS_BETWEEN_REQUESTS - elapsed
        if remaining > 0:
            time.sleep(remaining)

    def _post(self, endpoint, payload, result_key="racun"):
        """Šalje zahtjev, uz vlastito ponavljanje kad Solo traži veći razmak.

        Greška 100 ("Pričekaj barem N sekundi") nije kvar računa nego tempo,
        pa se rješava ovdje. Da ide van, potrošila bi jedan od pet pokušaja
        računa - i račun bi mogao zaglaviti zbog zastoja od par sekundi."""
        for pokusaj in range(RATE_LIMIT_POKUSAJA):
            data = self._posalji(endpoint, payload)
            if data.get("status") != RATE_LIMIT_STATUS:
                break
            print(f"[ČEKAM] Solo traži veći razmak, pokušavam ponovno za "
                  f"{RATE_LIMIT_CEKANJE}s ({pokusaj + 1}/{RATE_LIMIT_POKUSAJA}).",
                  file=sys.stderr)
            time.sleep(RATE_LIMIT_CEKANJE)

        if data.get("status") == LICENCE_LIMIT_STATUS:
            raise SoloLicenceLimit(data.get("status"), data.get("message"))
        if data.get("status") != 0:
            raise SoloAPIError(data.get("status"), data.get("message"))
        return data[result_key]

    def _posalji(self, endpoint, payload):
        self._wait_for_rate_limit()
        try:
            resp = self.session.post(f"{BASE_URL}/{endpoint}", data=payload, timeout=30)
        finally:
            # Mjeri se od završetka ovog poziva, ne od njegovog početka - Solo
            # traži barem 5s od kad je PRETHODNI zahtjev gotov (obrađen), ne od
            # kad je poslan. Ponuda/racun kreiranje traje par sekundi (PDF), pa
            # bi mjerenje od početka podcijenilo stvarni razmak.
            self._last_request_time = time.monotonic()
        resp.raise_for_status()
        return resp.json()
