#!/bin/bash
# Povuci svjeze tablice iz Dropboxa i osvjezi snimku za web pregled.
#
# Zamjena za golu sinkronizaciju u cronu: isti posao kao prije, plus jedan
# prolaz kroz web/skupi.py, da stranica pokazuje stanje od zadnjih 20 minuta.
#
# Pokrece se pod bravom, ali NEBLOKIRAJUCE (flock -n u crontabu): ako upravo
# radi neki drugi posao, ovaj se preskoci. Sljedeci otkucaj je za 20 minuta,
# nema se sto cekati ni nagomilavati.
#
# Uspjesan prolaz namjerno ne pise u log - dokaz da je prosao je vrijeme
# datoteke web/stanje.json, a to web pregled pokazuje na svojoj prvoj
# stranici. Greske idu na stderr, pa ih cron sprema u log.
#
# ZAGLAVLJE UZ GRESKE. Ovaj posao ne ide kroz pokreni.sh, pa u log ne pise
# zaglavlje "=== vrijeme posao ===" kakvo pisu ostali. Bez njega su njegove
# greske u logu bezimene, a i provjera logova i web pregled ih onda pripisu
# poslu cije je zaglavlje zadnje - u praksi zoho_to_excel.py, koji se vrti
# svakih pola sata. Posljedica nije kozmeticka: oba mjesta gresku smatraju
# rijesenom cim isti posao kasnije prodje cisto, pa bi trajan kvar ovdje
# nestao s popisa pri prvom sljedecem urednom citanju prijava. Zato se
# zaglavlje ispise kad ima sto javiti - uredan prolaz i dalje suti.
set -euo pipefail

KORIJEN="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$KORIJEN/server/postavke.sh"

greske="$(mktemp)"
trap 'rm -f "$greske"' EXIT

# Greske se skupljaju pa ispisuju odjednom, iza zaglavlja. Bez `|| status=$?`
# bi `set -e` prekinuo skriptu prije ispisa, pa bi greska ostala u datoteci
# koju trap upravo brise.
#
# Koraci su vezani s `&&`, a ne napisani jedan ispod drugog: `|| status=$?`
# gasi `set -e` za cijelu grupu, pa bi inace pala sinkronizacija samo
# procurila dalje - snimka bi se napravila od starih tablica, a skripta bi
# javila da je sve proslo.
status=0
{
    "$KORIJEN/server/sinkroniziraj.sh" >/dev/null \
        && cd "$KORIJEN" \
        && "$PYTHON" web/skupi.py
} 2>"$greske" || status=$?

if [ -s "$greske" ]; then
    echo "=== $(date '+%Y-%m-%d %H:%M:%S') server/osvjezi.sh ===" >&2
    cat "$greske" >&2
fi

exit "$status"
