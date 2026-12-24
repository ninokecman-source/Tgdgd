# Web pregled

Stranica za mobitel s kojom se vidi što sustav radi: tečajevi i prijavljeni,
kome manjka uplata, što je zadnje poslano, proknjižene uplate i greške iz
logova. **Samo za čitanje** — ništa ne pokreće i ništa ne mijenja.

Stoji na istom serveru kao i Cliniko, ali **nije na internetu**: objavljuje
je Tailscale, privatna mreža u koju su spojeni samo server i tvoji uređaji.
Nitko izvana ne može ni pokucati na nju. Cliniko ostaje netaknut.

```
                HTTPS, samo                  127.0.0.1:8099
                 unutar mreže
   iPhone  ────────────────────►  Tailscale  ──────────────►  gunicorn
   (Tailscale                      serve                         │
    uključen)                       :443                  web/stanje.json
                                                                 ▲
                              cron, svakih 20 min: osvjezi.sh ───┘
                              (rclone iz Dropboxa + web/skupi.py)
```

Serve sluša na 443, ali **samo na Tailscale adresi** — na javnoj adresi
servera ne otvara ništa. Prije postavljanja ipak provjeri da taj port nije
već nečiji (`ss -tlnp | grep -E ':(80|443)\s'`): ako na serveru postoji web
poslužitelj koji sluša na `0.0.0.0:443`, to obuhvaća i Tailscale adresu, pa
bi se potukli — a nakon ponovnog pokretanja servera onaj drugi mogao bi
ostati bez porta. U tom slučaju uzmi 8443
(`tailscale serve --bg --https=8443 8099`); adresa tada nosi i port.

Stranica **ne čita Excel tablice**. Čita snimku koju svakih dvadeset minuta
napravi `web/skupi.py`, pod istom bravom kao i ostali poslovi. Dva razloga:
tablice se ne diraju dok u njih netko piše, a petnaest Excel datoteka se ne
otvara pri svakom osvježavanju stranice na mobitelu. Ako snimka zastari,
stranica to javi na vrhu — i to je ujedno najbrža provjera radi li cron.

## Postavljanje

Sve kao `emmett`, osim koraka koji izričito traže `root`.

### 1. Paketi

```bash
~/venv/bin/pip install -r ~/Tgdgd/web/requirements.txt
```

### 2. Lozinka

```bash
~/venv/bin/python ~/Tgdgd/web/postavi_lozinku.py
```

Traži korisničko ime i lozinku (najmanje 10 znakova). U `config.json` se
upisuje samo scrypt hash, nikad sama lozinka, plus `web_secret_key` kojim
Flask potpisuje kolačić prijave.

### 3. Prva snimka

```bash
~/Tgdgd/server/pokreni.sh web/skupi.py
```

Mora ispisati koliko je tečajeva našao.

### 4. Servis

```bash
sudo cp ~emmett/Tgdgd/web/emmett-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now emmett-web
systemctl status emmett-web
curl -I http://127.0.0.1:8099/        # mora vratiti 302 na /prijava
```

### 5. Tailscale (kao `root`)

```bash
curl -fsSL https://tailscale.com/install.sh | sh
tailscale up
```

`tailscale up` ispiše poveznicu — otvori je u pregledniku i prijavi se
(Google račun je dovoljan). Time server ulazi u tvoju privatnu mrežu.

U Tailscale konzoli (`login.tailscale.com`) preimenuj uređaj iz
`ubuntu-4gb-nbg1-1` u **`emmett`**, da adresa bude kratka.

Zatim:

```bash
tailscale serve --bg 8099
tailscale serve status
```

`status` ispiše punu adresu — nešto poput `https://emmett.tail1234.ts.net`.
To je adresa stranice.

Ako si uređaj preimenovao nakon što si već pokrenuo `serve`, u popisu ostanu
dva zapisa, stari i novi. Počisti sa `tailscale serve reset`, pa ponovi.

Prvi put će Serve tražiti da se za mrežu uključe HTTPS certifikati; ponudi
poveznicu na koju klikneš i potvrdiš. Certifikat je pravi, Safari ne
prigovara.

**Provjeri što sluša:**

```bash
ss -tlnp | grep -E ':(80|443)\s'
```

Mora se vidjeti samo `tailscaled` na Tailscale adresi. Ako ondje stoji još
nešto na `0.0.0.0:443`, vrati se na 8443.

### 5b. iPhone

1. App Store → **Tailscale** → instaliraj.
2. Prijavi se **istim računom** kao na serveru.
3. Uključi prekidač (ostaje uključen, troši zanemarivo).
4. Otvori adresu iz `tailscale serve status` u Safariju.
5. Share → **Add to Home Screen** — dobiješ ikonu kao da je aplikacija.

Ako Tailscale na mobitelu isključiš, stranica se neće otvoriti. To nije
kvar, nego cijela poanta.

### 6. Tipke (slanje potvrdnica)

Kao `root`:

```bash
cp ~emmett/Tgdgd/server/emmett-zahtjev.path /etc/systemd/system/
cp ~emmett/Tgdgd/server/emmett-zahtjev.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now emmett-zahtjev.path
systemctl status emmett-zahtjev.path --no-pager | head -3
```

Provjera cijelog puta, kao `emmett`:

```bash
# install -d, a ne `mkdir -p -m 700`: mkdir primjenjuje -m samo na mapu koju
# stvarno stvara, pa nad postojećom mapom s 755 ne mijenja ništa - a i daje
# `-m` prednost pred umaskom, pa moze i otvoriti mapu vise nego umask dopusta.
# install -d radi i jedno i drugo kako izgleda da radi. (Na primjedbu Poprio
# tima; u mapi su adrese polaznika i tekstovi poruka.)
install -d -m 700 ~/zahtjevi
# pritisak na tipku "Pregled, bez slanja" ovo napravi sam
printf '{"posao":"pregled_certifikata","tablica":"Modul 1&2 Split.xlsx","trazio":"rucno"}' \
    > ~/zahtjevi/proba.json
sleep 20
cat ~/Tgdgd/web/zahtjevi.json
```

Mora se vidjeti ishod sa statusom `gotovo` i ispisom posla.

### 7. Cron

Nova linija je već u `server/crontab.txt` (zamjenjuje golu sinkronizaciju):

```bash
crontab ~/Tgdgd/server/crontab.txt
crontab -l | tail -3
```

## Svakodnevno

Dodirneš ikonu na početnom zaslonu. Prijava traje mjesec dana, pa lozinku
tražiš rijetko; promijeni to s `web_session_days` u `config.json`.

| Stranica | Što pokazuje |
|---|---|
| Tečajevi | tečajevi pred nama i prošli, broj prijavljenih, uplaćeno |
| Tečaj | radnje na vrhu, pa polaznici, uplate i što im je poslano |
| Uplate | kome manjka novac, proknjižene uplate iz banke |
| Termini | datumi svih tečajeva; mijenjanje, parkiranje, nova tablica |
| Stanje | zadnji prolazi cron poslova, greške iz logova |

### Slanje potvrdnica s mobitela

Na stranici tečaja, ispod "Što je poslano":

- **Pregled, bez slanja** — pokaže tko bi što dobio, ne šalje ništa.
- **Pošalji potvrdnice** — vodi na potvrdu s popisom primatelja; tek tamo
  drugi pritisak stvarno šalje.

Prije slanja se pokaže i **tekst maila**, u polju koje možeš izmijeniti.
Izmjena vrijedi samo za to slanje; trajno se tekst mijenja u dokumentu
`mail uz certifikat.docx` uz tablice. Oznake tipa `{first_name}` ovdje
ostaju — popunjavaju se za svakog polaznika posebno.

Dok posao traje, stranica se osvježava sama i pokaže ispis kad završi. Tko
je potvrdnicu jednom dobio, neće je dobiti dvaput, koliko god puta
pritisnuo — to pamti `poslani_certifikati.json`, isto kao i kod naredbe iz
terminala.

### Termini

Datum tečaja ne stoji nigdje u kodu ni u postavkama nego u ćeliji **C6**
njegove tablice, i iz nje ga čita sve: podsjetnici, pozivi, potvrdnice,
narudžba u tiskaru, izvještaj centrali, ovaj pregled. Stranica *Termini*
mijenja tu ćeliju bez otvaranja Excela.

Promjena datuma povlači tri stvari, i sve tri skripta odradi sama
(`postavi_tecaj.py`):

1. **Podsjetnici kreću ispočetka.** `sent_reminders.json` pamti kome je
   poslan podsjetnik „10 dana prije" po nazivu tablice, bez datuma. Da se
   taj zapis ne obriše, za novi termin nitko ne bi dobio podsjetnik —
   sustav bi mislio da su ga već dobili.
2. **Zoho prestaje prepisivati taj datum.** Pri svakoj novoj prijavi
   `zoho_to_excel.py` upiše u C6 datum iz maila, a mail nosi datum koji je
   u trenutku prijave stajao na emmett.hr. Prva prijava nakon izmjene
   vratila bi stari datum, tiho. Zato se izmjena zapiše u
   `rucni_datumi.json`, pa je zoho preskače i samo javi razliku u logu.
   Zapis vrijedi dok u C6 stoji baš taj datum — promijeniš li ga rukom u
   Excelu, zaštita se sama ugasi.
3. **Datum treba promijeniti i na emmett.hr.** Dok se ne promijeni, svaka
   nova prijava stiže sa starim datumom i to vidiš u logu.

Modul i grad se mijenjaju na istom mjestu, ali povlače i **preimenovanje
datoteke**: naziv se gradi kao `<modul> <grad>.xlsx` i po njemu zoho traži
postojeću tablicu. Ostane li naziv star, sljedeća prijava otvori drugu
tablicu i tečaj se razdvoji na dvije. Zapis o poslanome seli se na novi
naziv. Prije svake izmjene cijela tablica se kopira u podmapu `Izmjene`.

**Makni iz obrade** premjesti tablicu u podmapu `Na cekanju`. Ondje je
`tablice.nadji()` ne vidi (ne silazi u podmape), pa tečaj za sustav ne
postoji: nema podsjetnika, poziva, potvrdnica, uparivanja uplata ni
narudžbe u tiskaru, i ne vidi se na pregledu. Za tečaj koji još nema
datum to je bolje nego ostaviti ga među aktivnima — inače svaki dan u 8:45
ostavlja grešku u logu. Jedina zamka: parkiran tečaj nevidljiv je i tebi,
pa se na njega lako zaboravi. Zato stoje izlistani na dnu stranice.

**Otvori tablicu** napravi praznu tablicu tečaja iz `template_admin_sheet.xlsx`,
istu kakvu bi napravila prva prijava. Smisao je da tečaj postoji prije
prve prijave: vidi se na pregledu i možeš na njega pozvati ljude s
prethodnog modula.

#### Javljanje na Slack

Promjena termina može otići i u Slack kanal, kao zamolba onome tko
termine objavljuje. Poruka ima zadan oblik — najava, pa četiri retka:

```
Molim promjenu
Modul 1&2 Split
03.-04.10. 2026
Nino Kecman
nino.k@emmett-hr.com
```

Prvi red kaže što se traži:

| Što si napravio | Prvi red |
|---|---|
| pomaknuo termin, promijenio modul ili grad | `Molim promjenu` |
| otvorio novi tečaj | `Molim najavu` |
| vratio tečaj u raspored | `Molim najavu` |
| maknuo tečaj iz rasporeda | `Molim otkaži ovaj tečaj` |

Kod micanja ide datum koji je **objavljen**, a ne novi — po njemu onaj tko
objavljuje prepoznaje koji termin miče.

Instruktor i adresa su fiksni, iz `config.json` (`slack_potpis_ime`,
`slack_potpis_mail`), a ne iz tablice: tečaj uvijek vodi isti instruktor,
pa iz tablice može doći samo tipfeler.

**Imena polaznika ne idu u Slack** — samo modul, grad i datum; Slack je
zajednički prostor i ne zna se tko sve u njega gleda.

#### Jedinstven zapis datuma

Datum koji prođe kroz aplikaciju svodi se na jedan oblik — `20.-21.03. 2027`
— pa je svejedno upišeš li `20.-21.3.2027` ili `20. - 21. 03. 2027.`. To
nije kozmetika: isti niz znakova ide polazniku u mail kao `{dates}`, na
potvrdnicu, u narudžbu tiskari i u izvještaj centrali.

Zoho se više ne prepire oko zapisa: uspoređuje datume, a ne slova, pa
prijava koja nosi `20.-21.03.2027.` ne dira tablicu u kojoj stoji
`20.-21.03. 2027`. Promijeni li se termin stvarno, upiše ga — isto
normalizirano.

Termin koji si promijenio **izvan aplikacije** — rukom u Excelu — nema
zapisa da je ručni, pa bi ga prva prijava sa starim datumom s web
stranice prepisala natrag. Zaključaš ga bez diranja tablice:

```
~/Tgdgd/server/pokreni.sh postavi_tecaj.py --tablica "Modul 5 Split.xlsx" --zakljucaj --stvarno
```

Promjena kroz stranicu *Termini* zaključava sama od sebe, pa ovo treba
samo za ono što je upisano mimo nje. Otkad zoho svaku promjenu termina po
prijavi ostavlja u logu, takav slučaj se barem vidi — dotad je prolazio
nijemo.

Tablice napravljene prije toga izjednačiš jednom:

```
~/Tgdgd/server/pokreni.sh uskladi_datume.py            # samo pokaži
~/Tgdgd/server/pokreni.sh uskladi_datume.py --stvarno
```

Prolaz ne mijenja nijedan termin, nego samo njegov zapis, i svaku izmjenu
prije upisa pročita natrag da provjeri da daje iste dane. Ne briše zapis
o poslanim podsjetnicima (termin se ne mijenja, pa nitko ne smije dobiti
podsjetnik dvaput) i ne javlja na Slack. Tablicu s datumom koji se ne da
pročitati preskače i kaže koju. Obrađuje i parkirane.

Podešava se jednom:

1. Na <https://api.slack.com/apps> napravi aplikaciju (*Create New App →
   From scratch*), odaberi svoj workspace.
2. *Incoming Webhooks* → uključi → *Add New Webhook to Workspace* →
   odaberi kanal. Kanal je zapisan u samoj adresi; za drugi kanal treba
   druga adresa.
3. Dobivenu adresu upiši skriptom, ne rukom:

```
~/venv/bin/python ~/Tgdgd/postavi_slack.py
```

   Pita za adresu (pri upisu se ne vidi i ne ostaje u povijesti ljuske),
   pa za ime i mail koji idu u zadnja dva retka poruke, pokaže kako će
   poruka izgledati i ponudi da pošalje probnu. `config.json` se pritom
   pročita i zapiše u cijelosti, preko privremene datoteke i s istim
   pravima — u njemu je i zoho lozinka, pa ga ne valja uređivati rukom.

   Kasnije se samo proba pokreće s `postavi_slack.py --proba`, a
   `--provjeri` kaže je li webhook živ **bez ijedne poruke u kanalu**:
   pošalje prazno tijelo, koje Slack odbije prije nego išta objavi, pa se
   iz odbijenice vidi je li adresa dobra.

   Postavke koje upisuje: `slack_webhook_url`, `slack_potpis_ime`,
   `slack_potpis_mail`.

Ta je adresa **tajna** — tko je ima, može pisati u kanal. Zato stoji samo
u `config.json`, koji je izvan gita, i nigdje se ne ispisuje, ni u logu
ni uz grešku. Ostavi li se prazna, ništa se ne šalje i sve radi kao i
dosad.

Slack nikad ne obara posao: tablica se spremi prije nego se poruka
pošalje, pa nedostupan Slack ostavi samo liniju u logu, koju ti
`provjeri_logove.py` javi mailom.

Provjera da radi — promijeni datum nekom tečaju na stranici *Termini* i
pogledaj kanal. Ako poruke nema, ispis zahtjeva na dnu stranice kaže
zašto (`no_service` znači da je webhook obrisan, `channel_not_found` da
je kanal arhiviran).

### Nepovezane uplate

Uplata se ne prepozna kad u opisu plaćanja ne piše ime polaznika — netko
plati za drugoga, upiše samo "tečaj", ili iskrivi ime. Takve stoje na
stranici **Uplate**, svaka s iznosom, datumom, uplatiteljem, opisom i
razlogom zašto nije prepoznata.

Tipka **Poveži** otvara popis polaznika po tečajevima. Kad odabereš, iznos
se pribroji tom polazniku u koloni "Payment Received" i uplata nestane iz
nepovezanih.

**Solo ponuda se pritom ne izdaje.** Uplate koje sustav prepozna sam
dobivaju ponudu automatski, ali ovu je trebalo razriješiti rukom, pa se i
račun izdaje rukom. Podaci za njega — kupac, adresa, iznos, tečaj — ispišu
se nakon povezivanja, pod "Zadnji poslovi".

Prije ovoga je takva uplata bila izgubljena za sustav: javljala se mailom,
ali se pamtila samo njezina oznaka, a izvod se čita samo jednom. Sad čeka
u bazi dok joj ne kažeš čija je.

Na popisu su samo polaznici s upisanom adresom — po adresi se uplata
povezuje, jer je ona jedina jedinstvena.

### Poziv polaznicima prethodnog modula

Tko je završio Modul 1&2 prirodni je kandidat za Modul 3, tko je završio
Modul 3 za Modul 4, i tako redom. Na stranici tečaja, pod **Radnje**, stoji
koliko ih ima i tipka **Pozovi ih**.

Popis dolazi grupiran po tečaju s kojeg ljudi dolaze, sa svima označenima —
odznačiš koga ne želiš zvati. **Mjesto se ne gleda:** tko je M1&2 radio u
Splitu može doći na M3 u Zagreb, a to skripta ne može znati umjesto tebe.

Iz popisa su već izbačeni:

- oni koji su na taj tečaj već prijavljeni
- oni kojima je poziv za taj tečaj već poslan (`poslani_pozivi.json`)
- oni bez upisane adrese

Tekst se uređuje kao i kod potvrdnica, s istim pregledom ispod polja.
Trajno se mijenja u dokumentu `poziv na tecaj.docx` uz tablice.

Redoslijed modula stoji u `config.json` pod `module_order`; tečaj koji nije
na tom popisu (npr. ponavljanje) nema prethodnika, pa ni kandidata.

### Uz svakog polaznika

Na stranici tečaja, ispod svakog imena:

- **Podsjetnik za plaćanje** — pojavljuje se samo kod onih kojima nedostaje
  novca i koji imaju adresu. Otvara tekst poruke **već popunjen** imenom,
  iznosima i rokom; izmijeni ga kako hoćeš, šalje se točno ono što ostane na
  ekranu. Podaci za uplatu dolaze iz istog odlomka kao i redovni
  podsjetnici, pa se IBAN upisuje na jednom mjestu.
- **Otkazao** — izbacuje polaznika iz tablice. Ide preko potvrde, koja
  posebno upozori ako je osoba nešto uplatila. Prije izmjene nastane kopija
  cijele tablice u podmapi `Otkazani`, a otkaz se zapiše u `otkazani.json`
  — ako pogriješiš, iz kopije se sve vraća.

**Kako radi iznutra.** Stranica sama ne šalje ništa. Tipka ostavi datoteku
sa zahtjevom u `~/zahtjevi`, systemd to primijeti (`emmett-zahtjev.path`) i
pokrene `server/izvrsi.py`, koji posao odradi kroz `pokreni.sh` — dakle pod
istom bravom i s istim pravima kao cron.

Razlog je jednostavan: web je jedini proces ovdje koji sluša izvana. Ovako
smije pisati samo u tu jednu mapu, a `izvrsi.py` prihvaća samo poslove sa
svog kratkog popisa i samo tablice koje stvarno postoje. Ni da mu netko
preotme vlast, web ne može poslati mail polazniku ni promijeniti tablicu.

## Izgled

Boje, tipografija, razmaci i zaobljenja dolaze iz **Emmett Design Systema**
(`claude.ai/artifact/UFrd6R7sG5HNYoe488C2nW`), uzeti doslovno iz njegovih
`tokens/colors.css`, `typography.css` i `spacing.css`: navy `#182A93` za
naslove, azure `#39B4E5` za naglaske, sky `#93E2FA` za zaglavlje, bijele
kartice s mekom navy sjenom, tipke kao pilule, gradijentni pojas u podnožju.

Četiri odstupanja, svako zapisano u `static/style.css` da se poslije zna
zašto:

| Odstupanje | Razlog |
|---|---|
| Tekst je navy, ne azure | Marka zadaje azure za tekst, ali na bijelom to daje 2,4:1. Na rollupu je taj tekst 19px i veći; ovdje je popis od 14px na mobitelu. |
| Jantar i crvena potamnjeni | `#C98A10` na `#FBF0D6` daje 2,6:1. Potamnjene inačice (`#8A5D00`, `#B32F28`) daju 5,1:1. |
| Podnožje uzima samo gornji dio gradijenta | Bijeli tekst na punom gradijentu pada na 4,2:1 u sredini i 2,4:1 pri dnu. |
| Dodana tamna tema | Marka je nema — bijela je ploha za čitanje. Izvedena je iz iste plave obitelji, da stranica noću ne zasljepljuje. |

Sve boje teksta provjerene su na 4,5:1 u obje teme.

### Pravi font i wordmark

Brandon Grotesque je komercijalan font (HVD Fonts), a wordmark su njegova
slova u obrisu — i ovaj repozitorij je javan. Zato nijedno ne stoji u gitu,
nego u mapi **`Marka`** uz tablice, koju Dropbox sinkronizira na server kao
i sve ostalo:

```
Prijave/Marka/
    wordmark-navy.svg              EMMETT, navy  - svijetla tema
    wordmark-white.svg             EMMETT, bijeli - tamna tema
    znak.svg                       okrugli znak - ikona u kartici preglednika
    znak-180.png                   isti znak, 180x180 - ikona na Docku
    BrandonGrotesque-Regular.otf   400
    BrandonGrotesque-Medium.otf    500
    BrandonGrotesque-Bold.otf      700
```

Znak je dvaput jer Safari za ikonu na Docku i početnom zaslonu uzima samo
`apple-touch-icon`, a taj mora biti PNG. Neka PNG bude kvadrat s punom
pozadinom, ne krug na prozirnom: macOS i iOS sami zaobljuju kut, pa krug na
prozirnom ispadne manji krug s prazninom oko sebe.

Nazivi moraju biti točno takvi — stranica ih poslužuje s popisa, pa se kroz
`/marka/` ne može doći ni do čega drugog u mapi s tablicama.

**Ako ih nema, ništa ne puca:** `/marka/` vrati 404, preglednik ostane na
Figtreeju, a u zaglavlju piše EMMETT složen slovima. Stranica tako radi i
prije nego datoteke stignu, i ako ih ikad makneš.

Mapa `Marka` ne smeta obradi tablica — one se traže samo u vrhu foldera,
podmape se ne gledaju (isto kao `Certifikati` i `Otkazani`).

## Sigurnost

Kroz stranicu idu imena, adrese, mailovi i telefoni polaznika, pa:

- **Stranica nije na internetu.** Dohvatljiva je jedino s uređaja u tvojoj
  Tailscale mreži. Tko ne uđe u mrežu, ne može ni probati lozinku.
- Gunicorn sluša samo na `127.0.0.1`.
- **Bez HTTPS-a se ne koristi.** Kolačić prijave ima `Secure`, što znači da
  preko običnog `http://` prijava neće ni raditi.
- Lozinka se čuva kao scrypt hash. Promjena: ponovno `postavi_lozinku.py`,
  pa `systemctl restart emmett-web`.
- Pet promašenih prijava znači petnaest minuta pauze.
- Stranica je označena s `noindex, nofollow` — ionako je nijedna tražilica
  ne može vidjeti.
- Systemd servisu su oduzeta prava koja mu ne trebaju: ne smije pisati po
  disku (`ProtectSystem=strict`, `ProtectHome=read-only`) ni dobiti nova
  ovlaštenja (`NoNewPrivileges`).
- Lozinka je i dalje tu iako je mreža privatna: da izgubljen, otključan
  telefon ne znači i otvorenu kartoteku polaznika.
- Tipke ne rade posao same, nego ga traže od zasebnog procesa (vidi gore).
  Obrasci nose tajnu iz prijave, pa ih tuđa stranica ne može poslati umjesto
  tebe.

## Kad nešto ne radi

| Što se vidi | Gdje gledati |
|---|---|
| "Nema snimke podataka" | `~/Tgdgd/server/pokreni.sh web/skupi.py` i pročitaj grešku |
| "Podaci su stari N min" | `crontab -l`, pa `tail ~/Tgdgd/log.txt` |
| 502 Bad Gateway | `systemctl status emmett-web`, `journalctl -u emmett-web -n 50` |
| Stranica se uopće ne otvara | je li Tailscale na mobitelu uključen? Pa `tailscale status` na serveru |
| Tipka ništa ne napravi | `systemctl status emmett-zahtjev.path`, pa `ls ~/zahtjevi` — stoji li zahtjev neodrađen |
| Prijava ne prolazi, a lozinka je dobra | ide li preko `https://`? Kolačić je `Secure`. |
| Tečaj nedostaje | "Upozorenja iz tablica" na prvoj stranici — vjerojatno kopija ili sukob sinkronizacije |

## Proba bez Tailscalea

```bash
EMMETT_WEB_HTTP=1 ~/venv/bin/python ~/Tgdgd/web/app.py
```

Sluša na `127.0.0.1:8099`, bez `Secure` kolačića. Služi samo za probu preko
SSH tunela (`ssh -L 8099:localhost:8099 emmett`), ne za pogon.

## Ako jednom zatrebaš javnu adresu

U repozitoriju stoji i `web/nginx-emmett.conf` — gotov vhost za slučaj da
dobiješ subdomenu i poželiš stranicu na internetu, s certifikatom od
`certbot --nginx`. Tada Tailscale Serve nije potreban:
`tailscale serve --https=443 off`. Dok god je ovako, taj se vhost ne
koristi.
