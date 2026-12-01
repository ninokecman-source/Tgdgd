"""SQLite baza koja pamti koji su Cliniko računi već poslani u Solo (zaštita od dupliciranja).

Račun se ne upisuje tek nakon uspješnog slanja nego se **zauzima prije**
poziva prema Solu (status `pending`), pa se tek onda označi kao `done`.
Razlog: između provjere "je li već poslan" i upisa "poslan je" prođe cijeli
Solo poziv od nekoliko sekundi - dovoljno da drugi proces prođe kroz istu
provjeru i pošalje isti račun drugi put. Zauzimanje je jedan atomaran upis
(INSERT OR IGNORE nad primarnim ključem), pa kroz njega može proći samo
jedan.

Ako slanje ne uspije, zauzimanje se otpušta i račun se pokušava ponovno.
Ako proces bude ubijen usred slanja, zapis ostaje `pending` - to je stanje
u kojem se stvarno ne zna je li dokument u Solu nastao ili nije, pa se ne
pokušava ponovno automatski (to bi mogao biti duplikat) nego se javlja
operateru.
"""

import sqlite3
from pathlib import Path

from datoteke import privatna_mapa

SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_invoices (
    cliniko_invoice_id TEXT PRIMARY KEY,
    solo_invoice_id     TEXT,
    solo_broj_racuna    TEXT,
    jir                 TEXT,
    zki                 TEXT,
    pdf_url             TEXT,
    processed_at        TEXT NOT NULL DEFAULT (datetime('now')),
    status              TEXT NOT NULL DEFAULT 'done',
    attempts            INTEGER NOT NULL DEFAULT 0,
    last_error          TEXT,
    cliniko_number      TEXT,
    solo_attempted      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sync_state (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS alerts (
    alert_key    TEXT PRIMARY KEY,
    last_sent_at TEXT NOT NULL
);
"""


class StateStore:
    def __init__(self, db_path):
        privatna_mapa(Path(db_path).parent)
        # timeout: dva procesa mogu nakratko čekati jedan drugoga na upisu
        self.conn = sqlite3.connect(db_path, timeout=10)
        self.conn.executescript(SCHEMA)
        self._add_missing_columns()
        self.conn.commit()

    def _add_missing_columns(self):
        """Baze nastale prije uvođenja ovih stupaca nemaju ih. Postojeći zapisi
        su svi uspješno poslani, pa im zadani 'done' i odgovara."""
        existing = {row[1] for row in self.conn.execute("PRAGMA table_info(processed_invoices)")}
        for name, definition in (
            ("status", "TEXT NOT NULL DEFAULT 'done'"),
            ("attempts", "INTEGER NOT NULL DEFAULT 0"),
            ("last_error", "TEXT"),
            ("cliniko_number", "TEXT"),
            # Zatečeni `pending` zapisi nastali su prije nego se pratilo je li
            # se do Sola uopće stiglo. Dobivaju 1 (= možda jest): pretpostavka
            # koja u najgorem slučaju traži pogled u Solo, dok bi obrnuta mogla
            # stvoriti duplikat fiskalnog računa.
            ("solo_attempted", "INTEGER NOT NULL DEFAULT 1"),
        ):
            if name not in existing:
                self.conn.execute(f"ALTER TABLE processed_invoices ADD COLUMN {name} {definition}")

    def claim(self, cliniko_invoice_id):
        """Pokušava zauzeti račun za slanje. Vraća True samo ako ga je stvarno
        zauzeo ovaj poziv - ako je već zauzet ili obrađen, vraća False."""
        with self.conn:
            cur = self.conn.execute(
                """INSERT OR IGNORE INTO processed_invoices (cliniko_invoice_id, status, solo_attempted)
                   VALUES (?, 'pending', 0)""",
                (str(cliniko_invoice_id),),
            )
        return cur.rowcount == 1

    def mark_done(self, cliniko_invoice_id, solo_racun):
        with self.conn:
            self.conn.execute(
                """UPDATE processed_invoices
                   SET solo_invoice_id = ?, solo_broj_racuna = ?, jir = ?, zki = ?,
                       pdf_url = ?, processed_at = datetime('now'), status = 'done'
                   WHERE cliniko_invoice_id = ?""",
                (
                    str(solo_racun.get("id")),
                    solo_racun.get("broj_racuna") or solo_racun.get("broj_ponude"),
                    solo_racun.get("jir"),
                    solo_racun.get("zki"),
                    solo_racun.get("pdf"),
                    str(cliniko_invoice_id),
                ),
            )

    def claim_retry(self, cliniko_invoice_id):
        """Zauzima račun koji čeka ponovni pokušaj - bilo da je ranije pao, bilo
        da čeka oznaku načina plaćanja. Kao i `claim`, kroz ovo može proći samo
        jedan proces."""
        with self.conn:
            cur = self.conn.execute(
                """UPDATE processed_invoices
                   SET status = 'pending', solo_attempted = 0,
                       processed_at = datetime('now')
                   WHERE cliniko_invoice_id = ? AND status IN ('failed', 'waiting')""",
                (str(cliniko_invoice_id),),
            )
        return cur.rowcount == 1

    def mark_waiting(self, cliniko_invoice_id, cliniko_number, reason):
        """Račun koji se NE smije fiskalizirati dok ga netko ne ispravi u Clinku
        (nema oznaku načina plaćanja).

        Za razliku od neuspjeha, ovo ne troši pokušaje: ispravak radi čovjek i
        može potrajati danima, a čim se oznaka doda račun prolazi sam."""
        with self.conn:
            self.conn.execute(
                """UPDATE processed_invoices
                   SET status = 'waiting', last_error = ?, cliniko_number = ?,
                       processed_at = datetime('now')
                   WHERE cliniko_invoice_id = ?""",
                (str(reason)[:500], str(cliniko_number), str(cliniko_invoice_id)),
            )

    def waiting_invoices(self):
        """Računi koji čekaju ispravak u Clinku, najstariji prvi."""
        return list(
            self.conn.execute(
                """SELECT cliniko_invoice_id, cliniko_number, processed_at
                   FROM processed_invoices WHERE status = 'waiting'
                   ORDER BY processed_at"""
            )
        )

    def mark_failed(self, cliniko_invoice_id, error, trosi_pokusaj=True):
        """Bilježi neuspjeh i broji pokušaje. Zapis OSTAJE u bazi - tako račun
        ne ovisi o tome je li još unutar vremenskog prozora upita prema Clinku,
        nego se ponavlja po ID-u dok ne uspije ili dok ne potroši pokušaje.
        Vraća ukupan broj dosadašnjih pokušaja."""
        with self.conn:
            self.conn.execute(
                """UPDATE processed_invoices
                   SET status = 'failed', attempts = attempts + ?, last_error = ?,
                       processed_at = datetime('now')
                   WHERE cliniko_invoice_id = ?""",
                (1 if trosi_pokusaj else 0, str(error)[:500], str(cliniko_invoice_id)),
            )
        row = self.conn.execute(
            "SELECT attempts FROM processed_invoices WHERE cliniko_invoice_id = ?",
            (str(cliniko_invoice_id),),
        ).fetchone()
        return row[0] if row else 0

    def mark_deleted(self, cliniko_invoice_id, reason):
        """Račun koji je u Clinku obrisan.

        Nema ga više što čekati ni ponavljati, a nije ni greška - osoblje ga je
        maknulo, obično zato što je pogrešno izdan. Zatvara se kao zasebno
        stanje, da se vidi zašto je nestao iz obrade i da ne troši pokušaje."""
        with self.conn:
            self.conn.execute(
                """UPDATE processed_invoices
                   SET status = 'deleted', last_error = ?, processed_at = datetime('now')
                   WHERE cliniko_invoice_id = ?""",
                (str(reason)[:500], str(cliniko_invoice_id)),
            )

    def mark_skipped(self, cliniko_invoice_id, reason, cliniko_number=None):
        """Račun na kojem nema ničega za fiskalizirati (npr. sadrži samo oznaku
        načina plaćanja od 0 EUR). Nije greška, ali ni dokument ne nastaje - pa
        se ne ponavlja, a ostaje vidljiv u bazi."""
        with self.conn:
            self.conn.execute(
                """UPDATE processed_invoices
                   SET status = 'skipped', last_error = ?, cliniko_number = ?,
                       processed_at = datetime('now')
                   WHERE cliniko_invoice_id = ?""",
                (str(reason)[:500], str(cliniko_number) if cliniko_number else None,
                 str(cliniko_invoice_id)),
            )

    def failed_for_retry(self, max_attempts):
        """Računi za ponovni pokušaj: oni koji su pali i još imaju pokušaja, te
        oni koji čekaju oznaku (njih se pokušava neograničeno)."""
        return [
            row[0]
            for row in self.conn.execute(
                """SELECT cliniko_invoice_id FROM processed_invoices
                   WHERE (status = 'failed' AND attempts < ?) OR status = 'waiting'
                   ORDER BY processed_at""",
                (max_attempts,),
            )
        ]

    def exhausted_failures(self, max_attempts):
        """Računi koji su potrošili sve pokušaje - dalje traže ljudsku pažnju."""
        return list(
            self.conn.execute(
                """SELECT cliniko_invoice_id, attempts, last_error FROM processed_invoices
                   WHERE status = 'failed' AND attempts >= ?
                   ORDER BY processed_at""",
                (max_attempts,),
            )
        )

    def mark_sending(self, cliniko_invoice_id, cliniko_number=None):
        """Bilježi da zahtjev prema Solu kreće. Od ovog trenutka prekid procesa
        znači da se ne zna je li dokument nastao; prije njega se zna da nije.

        Uz to sprema broj računa: ako proces stane baš tu, to je jedini podatak
        po kojem se dokument može prepoznati u Solu."""
        with self.conn:
            self.conn.execute(
                """UPDATE processed_invoices
                   SET solo_attempted = 1,
                       cliniko_number = COALESCE(?, cliniko_number)
                   WHERE cliniko_invoice_id = ?""",
                (str(cliniko_number) if cliniko_number else None, str(cliniko_invoice_id)),
            )

    def recover_unsent_claims(self, older_than_minutes=None):
        """Vraća u red račune zaustavljene u `pending` PRIJE nego je išta otišlo
        u Solo, i vraća njihove ID-eve.

        Takav zapis nije dvojben: dokument sigurno nije nastao, pa ga nema
        razloga ostavljati čovjeku. Nastaje redovito - `retry_failed` svakih
        nekoliko sekundi nakratko zauzme svaki račun koji čeka oznaku, pa
        prekid procesa lako padne baš u taj prozor.

        `older_than_minutes` odvaja zaglavljene od onih koji su upravo sada u
        obradi. Pri pokretanju se izostavlja - ništa još nije u letu, pa se
        kupi sve. Tijekom rada se postavlja, jer obrada jednog računa traje
        sekunde: zapis stariji od nekoliko minuta sigurno nije živ.

        Broj pokušaja se NE dira: račun koji stvarno pada i dalje ih troši i
        ne može se vrtjeti unedogled."""
        uvjet = "status = 'pending' AND solo_attempted = 0"
        params = ()
        if older_than_minutes is not None:
            uvjet += " AND processed_at < datetime('now', ?)"
            params = (f"-{int(older_than_minutes)} minutes",)

        ids = [
            row[0]
            for row in self.conn.execute(
                f"SELECT cliniko_invoice_id FROM processed_invoices WHERE {uvjet}", params
            )
        ]
        if ids:
            with self.conn:
                self.conn.execute(
                    f"UPDATE processed_invoices SET status = 'failed' WHERE {uvjet}", params
                )
        return ids

    def pending_claims(self):
        """Računi zaustavljeni usred slanja u Solo - ne zna se je li dokument
        nastao, pa ih razrješava čovjek.

        Samo oni kod kojih je zahtjev prema Solu stvarno krenuo; ostale je
        `recover_unsent_claims` već vratio u red."""
        return list(
            self.conn.execute(
                "SELECT cliniko_invoice_id, cliniko_number, processed_at "
                "FROM processed_invoices WHERE status = 'pending' AND solo_attempted = 1"
            )
        )

    def alert_due(self, alert_key, min_interval_hours):
        """True ako za taj problem još nije poslana obavijest ili je prošlo
        dovoljno vremena od zadnje. Odmah bilježi slanje, pa isti kvar koji se
        ponavlja svakih 15 sekundi ne pošalje stotine mailova."""
        row = self.conn.execute(
            "SELECT last_sent_at FROM alerts WHERE alert_key = ?", (alert_key,)
        ).fetchone()
        if row:
            due = self.conn.execute(
                "SELECT ? < datetime('now', ?)", (row[0], f"-{int(min_interval_hours)} hours")
            ).fetchone()[0]
            if not due:
                return False
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO alerts (alert_key, last_sent_at) VALUES (?, datetime('now'))",
                (alert_key,),
            )
        return True

    def alert_was_sent(self, alert_key):
        return self.conn.execute(
            "SELECT 1 FROM alerts WHERE alert_key = ?", (alert_key,)
        ).fetchone() is not None

    def clear_alert(self, alert_key):
        with self.conn:
            self.conn.execute("DELETE FROM alerts WHERE alert_key = ?", (alert_key,))

    def get_int(self, key, default=0):
        row = self.conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
        return int(row[0]) if row else default

    def set_int(self, key, value):
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO sync_state (key, value) VALUES (?, ?)", (key, str(value))
            )

    def get_watermark(self):
        cur = self.conn.execute("SELECT value FROM sync_state WHERE key = 'last_updated_at'")
        row = cur.fetchone()
        return row[0] if row else None

    def set_watermark(self, iso_timestamp):
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO sync_state (key, value) VALUES ('last_updated_at', ?)",
                (iso_timestamp,),
            )

    def close(self):
        self.conn.close()
