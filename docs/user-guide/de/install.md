# Den Harvester installieren

English: [Installation](../en/install.md)

Diese Anleitung bringt dich vom leeren Server bis zur ersten Anmeldung. Programmieren musst du
dafür nicht. Es dauert etwa zehn Minuten.

## Bevor du anfängst

- Ein Server mit Docker, zum Beispiel ein VPS bei Hostinger mit dem „Docker Manager“. Der andere
  Weg, mit einer Befehlszeile, steht [weiter unten](#auf-einem-anderen-server-installieren).
- Wenn du magst, eine Domain. Ohne eigene kannst du den Namen deines VPS nehmen, zum Beispiel
  `srv123456.hstgr.cloud`.

**Wer zuerst kommt, wird Hauptadmin.** Nach der Installation hat der Harvester noch kein Konto. Wer
die Seite als Erstes öffnet, legt den Hauptadmin an und bestimmt ab dann. Öffne die Seite deshalb
gleich nach der Installation, oder lege einen `SETUP_CODE` fest, den nur du kennst (Schritt 2).

## Bei Hostinger installieren

### 1. Bereitstellen

1. Öffne bei Hostinger deinen VPS, dann „Docker Manager“, „Compose“ und „Compose from URL“.
2. Gib als URL diese Adresse ein: `https://github.com/janschachtschabel/text-extraction-harvester`
3. Lass den vorgeschlagenen Namen `text-extraction-harvester` stehen und stelle bereit.

Der Harvester startet ohne weitere Angaben. Nach ein, zwei Minuten erreichst du ihn unter
`http://<IP-Adresse deines VPS>:8090`.

### 2. Deine Domain eintragen

Mit einer Domain ist die Verbindung verschlüsselt (HTTPS). Ohne sie gehen Passwörter ungeschützt
durchs Internet. Mach diesen Schritt deshalb, bevor du dein Konto anlegst.

1. Wenn du eine eigene Domain nimmst: Lege bei deinem Domain-Anbieter einen A-Eintrag an, der auf
   die IP-Adresse deines VPS zeigt. Für den VPS-Namen `srv….hstgr.cloud` ist nichts nötig.
2. Bearbeite das Projekt im Docker Manager. Trage in den Umgebungsvariablen (`.env`) bei `DOMAIN`
   deine Domain ein, ohne `https://` und ohne Schrägstrich, zum Beispiel `srv123456.hstgr.cloud`.
3. Wenn du magst, trage bei `SETUP_CODE` einen selbst gewählten Code aus Buchstaben und Ziffern ein.
   Die erste Seite fragt dann danach, und niemand kann dir den Hauptadmin wegnehmen.
4. Stelle noch einmal bereit.

Das Zertifikat für HTTPS kommt von selbst. Das kann eine Minute dauern.

### 3. Den Hauptadmin anlegen

1. Öffne jetzt `https://<deine Domain>`. Du siehst „Willkommen!“.
2. Gib einen Namen und zweimal dein Passwort ein. Wenn du einen `SETUP_CODE` festgelegt hast, gib
   ihn bei „Einrichtungscode“ ein.
3. Drücke „Konto anlegen“. Du bist angemeldet.

![Die erste Seite: unter Willkommen! stehen Felder für den Namen und zweimal das Passwort und der Knopf Konto anlegen](../images/de/first-account.webp)

Jetzt solltest du die Seite „Start“ sehen und oben deinen Namen.

Diese Seite ist nach jedem Start 60 Minuten lang offen. Ist die Zeit abgelaufen, starte das Projekt
im Docker Manager neu.

Siehst du „Anmelden“ statt „Willkommen!“, obwohl du kein Konto angelegt hast, war jemand schneller.
Lösche dann das Projekt samt seinen Daten (dem Volume), stelle es neu bereit und lege diesmal einen
`SETUP_CODE` fest.

### 4. Weitere Nutzer anlegen

1. Öffne „Nutzer“ und gib unter „Neuen Nutzer anlegen“ einen Namen ein. Wähle die Rolle: Ein Admin
   kann Nutzer verwalten.
2. Drücke „Nutzer anlegen“. Du siehst ein Startpasswort. Es wird nur jetzt angezeigt, also kopiere
   es.
3. Gib es weiter. Bei der ersten Anmeldung wird es durch ein eigenes Passwort ersetzt.

Wer aufhört, wird dort zuerst deaktiviert. Danach kannst du das Konto auch löschen: Die Chats gehen
mit, und Quellen, Zeitpläne und Ergebnisse bleiben. Es bleiben auch die
[festen Links](sources.md#feste-links-für-andere-programme), die keine Anmeldung brauchen: Schalte
die ab, die diese Person kennt, und erstelle neue.

Der Harvester merkt sich 90 Tage lang, von welchen IP-Adressen sich jemand angemeldet hat. So können
fremde Fehlversuche niemanden aussperren, der von dort schon angemeldet war.

### 5. Wie es weitergeht

Damit der Harvester Seiten lesen kann, braucht er mindestens einen Worker. Das ist der Dienst
[text-extraction](https://github.com/janschachtschabel/text-extraction), der die Seiten öffnet. Wie du ihn
installierst und verbindest, steht in [Worker](workers.md).

Am besten machst du mit [Die erste Stunde](first-hour.md) weiter. Sie bringt dich Schritt für Schritt bis zu
einer Tabelle in Excel, mitsamt dem Worker. Alle anderen Anleitungen stehen in der [Übersicht](index.md).

### 6. Den Port schließen

Mach diesen Schritt, sobald deine Domain funktioniert. Port 8090 ist ein zweiter Zugang aus dem Internet,
ohne Verschlüsselung. Der Harvester stoppt eine Adresse, die zu viele Passwörter ausprobiert, aber an diesem
Port kann Docker die echte Adresse verdecken. Dann kann sich ein Fremder jedes Mal als anderer Computer
ausgeben und weiter raten. Setze `HARVESTER_PORT` in der `.env` auf `127.0.0.1:8090` und stelle noch einmal
bereit. Dann bleibt nur `https://<deine Domain>`.

## Auf einem anderen Server installieren

Du brauchst Docker mit Compose. Hole die beiden Dateien und starte:

```bash
mkdir text-extraction-harvester && cd text-extraction-harvester
curl -fsSLO https://raw.githubusercontent.com/janschachtschabel/text-extraction-harvester/main/docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/janschachtschabel/text-extraction-harvester/main/.env.example -o .env
docker compose up -d --wait
```

Öffne dann `http://<Server>:8090` und lege den Hauptadmin an wie in Schritt 3. Auf deinem eigenen
Computer ist das `http://localhost:8090`.

Für HTTPS bringt die Datei Einstellungen für den Proxy Traefik mit. Wenn du einen anderen Proxy
nutzt, lass ihn deine Domain an Port 8090 weiterleiten. Er muss die Header `Host`,
`X-Forwarded-For` und `X-Forwarded-Proto` weitergeben.

Sobald deine Domain funktioniert, schließe Port 8090 nach außen, wie in
[Schritt 6](#6-den-port-schließen). Ein Proxy, der auf demselben Server und nicht in einem Container
läuft, erreicht ihn weiterhin. Läuft deiner auf einem anderen Server, lass in der Firewall deines Anbieters
nur diesen durch. Sonst können Fremde dort öfter Passwörter
ausprobieren, als der Harvester erlauben will.

## Auf dem eigenen Computer ohne Docker

So probierst du ihn aus oder arbeitest am Code. Das geht mit Linux, macOS und unter Windows in WSL. Du brauchst
[git](https://git-scm.com) und [uv](https://docs.astral.sh/uv/), das auch das passende Python mitbringt.

```bash
git clone https://github.com/janschachtschabel/text-extraction-harvester
cd text-extraction-harvester
uv sync --no-dev
PUBLIC_HOST=127.0.0.1 PUBLIC_PORT=8090 INTERNAL_HOST=127.0.0.1 uv run --no-dev harvester
```

Öffne dann `http://localhost:8090` und lege den Hauptadmin an wie in Schritt 3. Nur dieser Computer erreicht den
Harvester. Alle Daten liegen im Ordner `data`. `Strg+C` beendet ihn, und der letzte der vier Befehle startet ihn wieder.
Einstellungen stehen vor dem Befehl, so wie hier die Ports. Eine Datei `.env` liest er nicht.

Zum Aktualisieren beende ihn, führe diese Befehle in seinem Ordner aus und starte ihn wieder:

```bash
git pull
uv sync --no-dev
```

## Einstellungen

Du kannst alles lassen, wie es ist. Um eine Einstellung zu ändern, trage sie als `NAME=Wert` in die
`.env` ein und stelle noch einmal bereit (auf der Befehlszeile: `docker compose up -d`).

### In der Datei .env

| Name | Standard | Was sie bewirkt |
|---|---|---|
| `DOMAIN` | leer | Deine Domain für HTTPS, nur der Name, ohne `https://`, Schrägstrich und Port. Mit etwas anderem startet der Harvester nicht |
| `HARVESTER_PORT` | `8090` | Der Port auf dem Server; `127.0.0.1:8090` schließt ihn nach außen |
| `HARVESTER_VERSION` | `latest` | `latest` für die neueste Version. Oder die Nummer eines [Release](https://github.com/janschachtschabel/text-extraction-harvester/releases), ohne das „v“; solange dort keines steht, siehe [Zurück zur Version von vorher](#zurück-zur-version-von-vorher) |
| `SETUP_CODE` | leer | Geheim. Der Code, nach dem die erste Seite fragt |
| `SETUP_WINDOW_MINUTES` | `60` | Wie viele Minuten nach einem Start sich der Hauptadmin anlegen lässt (1 bis 1440) |
| `SESSION_DAYS` | `14` | Wie viele Tage eine Anmeldung gilt (1 bis 90) |
| `EXPORT_DAYS` | `30` | Wie viele Tage eine Datei zum Herunterladen auf dem Server bleibt (1 bis 365) |
| `KEEP_TASKS_DAYS` | `90` | Wie viele Tage die Liste der Seiten eines fertigen Vorgangs bleibt, ebenso die erledigten Vorschläge der KI (0 bis 3650, 0 für immer). Zahlen, Kosten und deine Ergebnisse bleiben in jedem Fall. Unter 30 reicht die Statistik pro Tag und pro Worker nur so weit zurück |
| `KEEP_CHANGES_DAYS` | `365` | Wie viele Tage der Verlauf der Ergebnisse bleibt: was eine Aktualisierung geändert hat (0 bis 3650, 0 für immer) |
| `HARVESTER_MEMORY` | `1g` | Wie viel Arbeitsspeicher der Harvester nehmen darf, etwa `2g`. Braucht er mehr, startet nur er neu, und die anderen Programme auf dem Server laufen weiter |
| `TIME_ZONE` | `Europe/Berlin` | Die Zeitzone der Uhrzeiten, zu denen Quellen aktualisiert werden, und der Tage bei „Geändert seit einem bestimmten Tag“, etwa `Europe/Vienna` |
| `UI_DEFAULT_LANGUAGE` | `de` | `de` oder `en`, für Browser, die keins von beiden wünschen |
| `LOG_LEVEL` | `INFO` | Wie viel im Log steht: `DEBUG`, `INFO`, `WARNING`, `ERROR` oder `CRITICAL` |
| `LOG_FORMAT` | `json` | `json` oder `text` |
| `TRAEFIK_ENTRYPOINT` | `websecure` | Nur für ein eigenes Traefik: sein Eingang für HTTPS |
| `TRAEFIK_CERTRESOLVER` | `letsencrypt` | Nur für ein eigenes Traefik: woher es Zertifikate holt |
| `TRAEFIK_ROUTER` | `text-extraction-harvester` | Nur für einen zweiten Harvester auf demselben Server: ein eigener Name |
| `TRAEFIK_NETWORK` | `text-extraction-harvester-web` | Das Docker-Netz, das Traefik nutzt |

### Ohne Docker Compose

Diese Einstellungen stehen in der Compose-Datei fest. Sie sind nur wichtig, wenn du den Harvester
auf andere Weise startest.

| Name | Standard | Was sie bewirkt |
|---|---|---|
| `DATA_DIR` | `data` | Der Ordner für alle Daten; im Container ist es `/data` |
| `PUBLIC_HOST` | `0.0.0.0` | Die Adresse, unter der die Seiten erreichbar sind |
| `PUBLIC_PORT` | `8080` | Der Port der Seiten |
| `INTERNAL_HOST` | `0.0.0.0` | Die Adresse für Zustandsprüfung und Messwerte |
| `INTERNAL_PORT` | `9090` | Der Port für Zustandsprüfung und Messwerte; gib ihn nie nach außen frei |
| `SHUTDOWN_DRAIN_SECONDS` | `0` | Wie viele Sekunden er nach dem Befehl zum Beenden noch Seiten ausliefert |

## Aktualisieren

Stelle das Projekt im Docker Manager noch einmal bereit. Dabei wird die neueste Version geholt, und
deine Daten bleiben. Wenn die neue Version die Datenbank ändert, schreibt der Harvester vorher von
selbst eine Sicherung namens `before-update-DATE.tar.gz` und behält die letzten drei davon. [Kopiere
sie trotzdem auf deinen eigenen Computer](#sicherung), denn der Server könnte ausfallen. Fehlt der
Platz dafür, wird nichts aktualisiert, und im Log steht, wie viel fehlt.

Melde dich nach einer Aktualisierung an und sieh dir die Startseite an. Ganz unten steht die
Version, zum Beispiel `0.0.1 (0cc4a20)`. Notiere sie dir vor jeder Aktualisierung: Mit dem Teil in Klammern
findest du [zur Version von vorher](#zurück-zur-version-von-vorher) zurück.

Auf der Befehlszeile:

```bash
docker compose pull && docker compose up -d --wait
```

Hostinger behält die `docker-compose.yml` deiner ersten Installation. Wenn in der
[Liste der Änderungen](../../../CHANGELOG.md) (Englisch) steht, dass sich diese Datei geändert hat,
ersetze ihren Text im Docker Manager durch den [aktuellen](../../../docker-compose.yml).

### Zurück zur Version von vorher

Geht seit einer Aktualisierung etwas nicht mehr? Dann kannst du zurück. Was seit der Aktualisierung
dazugekommen ist, geht dabei verloren. Eine ältere Version kann die Daten einer neueren nicht benutzen, deshalb
gehört die Sicherung von vor der Aktualisierung dazu.

1. Such die alte Version. Hast du dir `0.0.1 (0cc4a20)` notiert, heißt sie `sha-0cc4a20`. Sonst steht sie auf
   der Seite der [Releases](https://github.com/janschachtschabel/text-extraction-harvester/releases) oder,
   solange dort keines steht, in der
   [Liste der Images](https://github.com/janschachtschabel/text-extraction-harvester/pkgs/container/text-extraction-harvester).
2. Trage sie in der `.env` bei `HARVESTER_VERSION` ein und stelle noch einmal bereit. Vielleicht startet der
   Harvester jetzt nicht, und im Log steht `database_from_newer_version` oder, bei älteren Versionen,
   `database_start_failed`. Das ist in Ordnung.
3. Öffne die Webkonsole und lass dir die Sicherungen zeigen:

```bash
cd /docker/text-extraction-harvester
docker compose stop
docker compose run --rm harvester ls -lh /data/backups
```

Steht dort eine Datei `before-update-DATE.tar.gz` mit dem Tag der Aktualisierung? Dann setze ihren Namen in
den zweiten Befehl ein. Gibt es keine, hat die Aktualisierung die Datenbank nicht geändert, und du lässt
diesen Befehl weg:

```bash
cd /docker/text-extraction-harvester
docker compose run --rm harvester harvester-admin restore /data/backups/before-update-DATE.tar.gz
docker compose up -d --wait
```

Jetzt solltest du dich wieder anmelden können und alles so finden, wie es vor der Aktualisierung war. Die
alte Version bleibt, bis du wieder `latest` einträgst.

## Sicherung

Die Sicherung vor einer Aktualisierung kommt von selbst. Sie liegt aber auf demselben Server, und sie ist nur
so neu wie die letzte Aktualisierung. Schreib deshalb einmal in der Woche eine eigene und
[lade sie herunter](#eine-sicherung-herunterladen). Ein Eintrag im Kalender hilft.

Alle Daten liegen in einem Docker-Volume. Jeder feste Link einer Quelle hat dort eine eigene Datei, so
groß wie ein Download aller ihrer Seiten, und nach jeder Erneuerung eine Minute lang eine zweite. Eine
Quelle kann 10 haben. Wer das Projekt samt Volume löscht, löscht die Daten. Eine
Sicherung ist eine einzige Datei, in der alles steckt, außer den Dateien zum Herunterladen und den
Bildschirmfotos der Seiten: Beides kannst du jederzeit neu erstellen. Die folgenden Befehle laufen im
Ordner des Projekts. Öffne bei Hostinger die Webkonsole des VPS und wechsle zuerst dorthin:

```bash
cd /docker/text-extraction-harvester
```

### Eine Sicherung schreiben

Das geht auch, während der Harvester benutzt wird. Der erste Befehl zeigt den Namen der neuen Datei.
Der zweite kopiert alle Sicherungen aus dem Volume in den Ordner `backups` im Ordner des Projekts:

```bash
docker compose exec harvester harvester-admin backup
docker compose cp harvester:/data/backups .
```

### Eine Sicherung herunterladen

Lade die Datei auf deinen eigenen Computer, denn mit dem Server wäre auch die Sicherung weg. Öffne
dort eine Befehlszeile (bei Windows „PowerShell“). Setze für `SERVER` die IP-Adresse deines Servers
ein und für `harvester-DATE.tar.gz` den Namen der Datei:

```bash
scp root@SERVER:/docker/text-extraction-harvester/backups/harvester-DATE.tar.gz .
```

Bewahre die Datei sicher auf und gib sie nicht weiter. Sie enthält die Namen aller Nutzer, die
Prüfwerte (Hashes) ihrer Passwörter und die Schlüssel, die du im Harvester gespeichert hast.

### Eine Sicherung zurückspielen

Das ersetzt die jetzigen Daten durch eine Sicherung, die noch im Volume liegt. Setze den Namen
deiner Sicherung für `harvester-DATE.tar.gz` ein:

```bash
docker compose stop
docker compose run --rm harvester harvester-admin restore /data/backups/harvester-DATE.tar.gz
docker compose up -d --wait
```

Der Harvester muss dafür angehalten sein, sonst weigert sich der Befehl. Er bewahrt die ersetzten
Dateien auf und zeigt ihre Namen. Ist alles in Ordnung, lösche sie, um Platz zu sparen:

```bash
docker compose exec harvester harvester-admin delete-replaced --yes
```

Alle müssen sich neu anmelden. Nutzer, Rollen, Passwörter und feste Links sind die vom Tag der
Sicherung: Prüfe „Nutzer“ und die festen Links, und schalte ab, was seitdem beendet wurde.

Fehlen danach Vorschaubilder, öffne bei der Quelle „Ergebnisse“ und drücke „Fehlende
Vorschaubilder erstellen“. Das gilt auch auf einem neuen Server.

### Auf einem neuen Server weitermachen

Installiere den Harvester dort zuerst wie oben; ein Konto brauchst du nicht anzulegen. Kopiere dann
die Sicherung von deinem Computer auf den neuen Server:

```bash
scp harvester-DATE.tar.gz root@SERVER:/docker/text-extraction-harvester/
```

Die nächsten Befehle laufen auf dem neuen Server, im Ordner des Projekts. Das `-` steht für die Datei
hinter dem `<`; sie muss nicht im Volume liegen:

```bash
docker compose stop
docker compose run --rm -T harvester harvester-admin restore - < harvester-DATE.tar.gz
docker compose up -d --wait
```

Melde dich mit deinem bisherigen Namen und Passwort an. Lösche danach die Kopie der Sicherung im
Ordner des Projekts.

## Passwort vergessen

Ein anderer Admin kann helfen: „Nutzer“, dann „Neues Startpasswort“ neben dem Namen.

Bist du der einzige Admin, setze in der Webkonsole ein neues Startpasswort. Setze deinen Namen für
`NAME` ein:

```bash
cd /docker/text-extraction-harvester
docker compose exec harvester harvester-admin reset-password NAME
```

Der Befehl zeigt das Startpasswort. Melde dich damit an und wähle ein eigenes. Nach vielen
Fehlversuchen musst du vorher vielleicht bis zu einer Stunde warten oder das Projekt neu starten.

## Geheimer Schlüssel verloren

Die Datei `secret.key` im Volume verschlüsselt die Schlüssel deiner Worker und Sprachmodelle. Ist sie
verloren oder beschädigt und hast du keine Sicherung, lösche die gespeicherten Schlüssel, damit der
Harvester wieder startet:

```bash
cd /docker/text-extraction-harvester
docker compose stop
docker compose run --rm harvester harvester-admin forget-worker-keys --yes
docker compose up -d --wait
```

Alles andere bleibt. Gib danach den Schlüssel jedes Workers und jedes Sprachmodells neu ein.

## Wie viel Speicher er braucht

| Was | Für 1.000 Seiten, grob |
|---|---|
| Texte und Angaben von Seiten mit je etwa 900 Wörtern | 10 MB |
| Bildschirmfotos einfacher Seiten | 40 MB |
| Eine fertige Datei mit den Texten | 6 MB |

Das haben wir mit etwa 170 Seiten und 30 Bildschirmfotos von uns gemessen. Seiten mit langen Texten oder vielen Bildern brauchen mehr. Jeder
[feste Link](sources.md#feste-links-für-andere-programme) und jede Sicherung kommt dazu. Der Worker braucht viel
mehr als der Harvester: Allein seine Modelle haben etwa 3 GB.

## Platz schaffen

Wenn der Speicher knapp wird, sehen Admins auf der Startseite, was ihn belegt. Unter 100 MB wird
nichts mehr gelesen und keine Datei gebaut, bis wieder Platz ist. Dann geht alles von allein weiter.
Diese Befehle zeigen die Sicherungen und löschen eine davon, sobald du sie
[auf deinem eigenen Computer](#eine-sicherung-herunterladen) hast:

```bash
cd /docker/text-extraction-harvester
docker compose run --rm harvester ls -lh /data/backups
docker compose run --rm harvester rm /data/backups/harvester-DATE.tar.gz
```

Alte Images von Docker können viel mehr belegen: `docker image prune` löscht die, die nichts benutzt.

## Wenn etwas nicht klappt

| Was du siehst | Was hilft |
|---|---|
| Hostinger meldet nur „Bereitstellung fehlgeschlagen“ | Der wahre Grund steht in der Webkonsole: `cat /docker/text-extraction-harvester/.build.log` |
| `404 page not found` unter deiner Domain | Steht bei `DOMAIN` genau dieser Name? Stelle nach einer Änderung noch einmal bereit |
| Der Harvester startet immer wieder neu, und im Log steht `DOMAIN` | `DOMAIN` muss der reine Name sein, zum Beispiel `srv123456.hstgr.cloud`, ohne `https://`, Schrägstrich, Port und Leerzeichen |
| Der Harvester startet immer wieder neu, und im Log steht `secret.key` | Diese Datei fehlt oder ist beschädigt, und ohne sie sind die gespeicherten Schlüssel nicht lesbar. [Spiele eine Sicherung zurück](#eine-sicherung-zurückspielen) oder [gib die gespeicherten Schlüssel auf](#geheimer-schlüssel-verloren) |
| Der Harvester startet immer wieder neu, und im Log steht `restore_unfinished` | Das Zurückspielen einer Sicherung wurde unterbrochen. Halte den Harvester an und [spiele die Sicherung](#eine-sicherung-zurückspielen) noch einmal zurück |
| Der Harvester startet immer wieder neu, und im Log steht `data_folder_in_use` | Ein zweiter Harvester benutzt dieselben Daten. Halte einen der beiden an |
| Der Harvester startet immer wieder neu, und im Log steht `backup_before_update_failed` | Für die Sicherung vor einer Aktualisierung fehlt der Platz. Im Log steht, wie viel. Geändert wurde nichts: [Schaffe Platz](#platz-schaffen), dann geht es von allein weiter |
| „Der Speicher ist voll“ oder ein Hinweis dazu auf der Startseite | [Schaffe Platz](#platz-schaffen). Danach geht alles von allein weiter |
| Der Harvester startet ab und zu mitten in der Arbeit neu | Vielleicht braucht er mehr Arbeitsspeicher, als er darf: Trage bei `HARVESTER_MEMORY` den Wert `2g` ein, wenn der Server so viel hat |
| Eine Warnung zum Zertifikat | Warte eine Minute. Zeigt der A-Eintrag deiner Domain auf den VPS? |
| Unter `http://<deine Domain>:8090` kommt nach dem Anmelden wieder die Anmeldeseite | Du warst dort schon einmal über HTTPS angemeldet, und der Browser behält das sichere Cookie. Nimm `https://<deine Domain>` |
| Der Harvester startet immer wieder neu, und im Log steht `database_from_newer_version` | Eine ältere Version hat die Daten einer neueren. Geändert wurde nichts: Trage wieder die neuere ein, oder geh ganz [zurück zur Version von vorher](#zurück-zur-version-von-vorher) |
| Der Harvester startet immer wieder neu, und im Log steht `database_start_failed` | Die Datenbank lässt sich nicht öffnen. [Spiele eine Sicherung zurück](#eine-sicherung-zurückspielen). Bei einer Version, die du gerade zurückgeholt hast, ist es wie in der Zeile darüber |
| „Die Zeit zum Einrichten ist abgelaufen“ | Starte das Projekt neu und lege das Konto innerhalb von 60 Minuten an |
| Die Seite öffnet sich gar nicht | Die Webkonsole zeigt die Meldungen: `cd /docker/text-extraction-harvester && docker compose logs --tail 50` |
