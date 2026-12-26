# text-extraction-harvester

English: [README.md](README.md)

Eine Web-App, die ganze Websites erschließt: Wähle die richtigen Seiten aus, lass sie lesen, beschreibe sie
mit Metadaten, lade das Ergebnis herunter und halte es aktuell. Die Seiten selbst liest einer oder lesen
mehrere [text-extraction](https://github.com/janschachtschabel/text-extraction)-Dienste. Im Harvester heißen sie
Worker.

## Funktionen

- **Von der Liste zu den Texten in vier Schritten.** Gib eine Datei mit Adressen ab, drücke „Lesen“ und lade je Seite eine
  Markdown- oder Textdatei herunter, alles in einer Datei, eine Tabelle oder JSON. Ohne KI, ohne Metadaten, ohne Chat.
- **Einmal lesen oder aktuell halten.** Ein Auftrag wird einmal gelesen. Eine Quelle wird immer wieder gelesen, und aus
  einem Auftrag wird mit einem Klick eine.
- **Erst das Ziel, dann die Suche.** Nimm eine ganze Website, einen Bereich davon, einzelne Seiten zu einem Thema oder
  eine Liste mit Adressen (Excel, CSV, TXT, JSON). Der Harvester liest nur so viel, wie dafür nötig ist. Auch im ganzen
  Netz kann er suchen.
- **Auswählen im Baum.** Ein Haken gilt für alles darunter. Wähle alles, nichts oder nur diesen einen Bereich.
- **Mit oder ohne Chat.** Schreib „Erschließe alle Artikel von www.example.org“. Eine KI schlägt die Seiten vor, hilft
  beim Aussortieren und ändert nichts, bevor du zustimmst. Der Chat bleibt auf jeder Seite neben deiner Arbeit stehen.
  Jeder Schritt geht auch von Hand.
- **Metadaten, wie du sie brauchst.** Titel, Beschreibung, Schlagwörter, Fach, Bildungsstufe, Autor, Lizenz, Vorschaubild
  und mehr. Vorlagen für Lernmaterial, Veranstaltungen, Organisationen und anderes sind dabei. Im Editor änderst du sie,
  ordnest die Felder in Gruppen und bearbeitest die Werte einer Liste gleich beim Feld. Schemas aus dem Schemata-Editor
  und Listen von SkoHub lassen sich übernehmen.
- **Jeder Wert zeigt seine Herkunft:** die Seite selbst, deine Liste, ein fester Wert, die KI oder ein Mensch. Für eine
  Lizenz und einen Autor muss die KI die Seite zitieren.
- **Jede KI mit einer Schnittstelle wie der von OpenAI.** Adresse und Modell sind frei, voreingestellt ist `gpt-6-luna`.
  Du siehst vor dem Start die geschätzten Kosten und setzt eine Grenze. Ohne KI geht alles andere trotzdem.
- **Immer aktuell.** Lies eine Quelle neu, per Klick, täglich, wöchentlich, monatlich oder jährlich. Du siehst, was neu, geändert oder
  verschwunden ist. Suchaufträge sammeln neue Seiten zu einem Thema aus dem ganzen Web.
- **Daten für Menschen und Programme.** Eine Tabelle für Excel, JSON, JSONL oder ein ZIP mit einer Text- oder Markdown-Datei
  je Seite. Feste Links liefern immer die neuesten Daten.
- **Alle Vorgänge an einem Ort.** Du siehst, was läuft, wartet oder nicht geklappt hat, und hältst es gleich dort an oder
  stoppst es.
- **Mehrere Worker.** Der Harvester verteilt die Seiten auf sie und versucht es noch einmal, wenn etwas nicht klappt. Ein
  Admin kann einer Quelle eigene Worker geben. Grenzen je Website halten die Last klein. Die robots.txt gilt, außer du
  hast eine Vereinbarung mit der Website.
- **Leicht zu betreiben.** Ein Container, alle Daten in einem Volume, Nutzer mit zwei Rollen, HTTPS über Traefik, Sicherungen
  vor Aktualisierungen, Seiten auf Deutsch und Englisch.

## Bilder

**Eine Liste einmal lesen.** Gib Adressen ab und lade die Texte herunter.

![Die Seite Neuer Auftrag: links ein Feld mit vier eingefügten Adressen und die Wahl einer Datei, rechts das Format der Texte und was du brauchst, darunter der Knopf Lesen](docs/user-guide/images/de/new-order.webp)

**Sagen, was du willst.** Dann wird nur gesucht, was dafür nötig ist.

![Die Seite Neue Quelle: vier Möglichkeiten von der ganzen Website bis zur Liste mit Adressen; gewählt sind einzelne Seiten zu einem Thema, mit Feldern für die Adresse, das Thema und was du brauchst](docs/user-guide/images/de/new-source.webp)

**Seiten auswählen.** Links die Bereiche der Website, rechts die einzelnen Seiten.

![Die Seiten einer erfundenen Website: links ihre Bereiche, zwei davon angehakt, rechts die einzelnen Seiten, oben der Knopf Weiter mit 7 Seiten](docs/user-guide/images/de/tree.webp)

**Oder im Chat sagen.** Die KI schlägt vor, du bestätigst. Der Chat bleibt neben den Seiten stehen.

![Links der Chat mit dem Wunsch nach allen Rezepten und einer Karte mit dem Knopf Auswahl übernehmen, rechts die vorgeschlagenen Seiten als Baum mit Haken und Gründen](docs/user-guide/images/de/chat.webp)

**Das Ergebnis einer Seite.** Neben jedem Wert steht, woher er kommt.

![Die Metadaten einer Seite über Tomatensuppe: jeder Wert mit seiner Herkunft, etwa von der Seite oder KI, und dem Link Korrigieren](docs/user-guide/images/de/record.webp)

**Alle Ergebnisse.** Filtern, Spalten wählen und herunterladen.

![Die Ergebnisse einer erfundenen Website: sieben Seiten mit einigen ihrer Metadaten, darüber die Filter und der Knopf Herunterladen](docs/user-guide/images/de/results.webp)

**Die Vorgänge.** Was läuft, was wartet und was zu Ende ist, mit den Knöpfen zum Anhalten und Stoppen.

![Die Seite Vorgänge: oben drei laufende mit ihrem Fortschritt und den Knöpfen Anhalten und Stoppen, darunter vier beendete mit dem Knopf Löschen](docs/user-guide/images/de/jobs.webp)

## Installation

Du brauchst zwei Programme: den Harvester und mindestens einen Worker. Die Reihenfolge ist egal, und sie können auf demselben
Server laufen oder auf verschiedenen.

### Mit Docker

Für einen Server oder deinen eigenen Computer (Linux, macOS oder Windows mit Docker Desktop und Git Bash):

```bash
mkdir text-extraction-harvester && cd text-extraction-harvester
curl -fsSLO https://raw.githubusercontent.com/janschachtschabel/text-extraction-harvester/main/docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/janschachtschabel/text-extraction-harvester/main/.env.example -o .env
docker compose up -d --wait
```

Öffne dann gleich http://localhost:8090 (auf einem Server dessen Adresse statt `localhost`): Wer zuerst kommt, wird
Hauptadmin. Port, Domain und alle anderen Einstellungen stehen in der Datei `.env`.

Auf einem VPS bei Hostinger brauchst du keine Befehlszeile: „Docker Manager“, „Compose from URL“ und die Adresse dieses
Repositorys. Die [Installationsanleitung](docs/user-guide/de/install.md) geht das Schritt für Schritt durch, mit Domain,
HTTPS, Aktualisierungen und Sicherungen.

### Lokal, ohne Docker

Für Linux, macOS und Windows mit WSL. Du brauchst [git](https://git-scm.com) und
[uv](https://docs.astral.sh/uv/), das auch das passende Python mitbringt.

```bash
git clone https://github.com/janschachtschabel/text-extraction-harvester
cd text-extraction-harvester
uv sync --no-dev
PUBLIC_HOST=127.0.0.1 PUBLIC_PORT=8090 INTERNAL_HOST=127.0.0.1 uv run --no-dev harvester
```

Öffne dann http://localhost:8090. Die Daten liegen im Ordner `data`. `Strg+C` beendet das Programm.

### Der Worker

Der Worker ist ein eigener Dienst:
[text-extraction](https://github.com/janschachtschabel/text-extraction). Wie du ihn installierst, steht in seiner README. Die
Anleitung [Worker](docs/user-guide/de/workers.md) zeigt, wie du dort einen Schlüssel bekommst und ihn verbindest. Sein Server
sollte mindestens 8 GB Arbeitsspeicher haben.

## Nutzung

1. **Worker verbinden.** Öffne „Worker“, drücke „Worker verbinden“ und gib Adresse und Schlüssel ein.
2. **Wenn du willst, eine KI verbinden.** Öffne „KI“ und gib Adresse, Modell und deinen Schlüssel ein. Das brauchst du nur für
   den Chat, für Vorschläge zur Auswahl der Seiten und zum Füllen leerer Felder.
3. **Sagen, was gelesen wird.** Für eine Liste, die nur einmal gelesen wird, drücke auf der Startseite „Liste einmal lesen“.
   Für Daten, die aktuell bleiben, drücke „Neue Quelle“ und wähle: eine ganze Website, einen Bereich, einzelne Seiten zu
   einem Thema oder eine eigene Liste. Oder schreib es im Chat.
4. **Seiten auswählen,** und zwar im Baum. Drücke dann „Weiter mit … Seiten“.
5. **Metadaten auswählen,** oder nur die Texte. Die Metadaten kommen von den Seiten selbst, über Regeln für diese Website
   oder von der KI. Bei der KI siehst du vorher, was sie ungefähr kostet, und setzt eine Grenze.
6. **Lesen starten.** Unter „Vorgänge“ siehst du den Fortschritt; dort kannst du auch anhalten und stoppen. Den Browser
   kannst du solange schließen.
7. **Prüfen und herunterladen.** Korrigiere Werte, wo es nötig ist, und erstelle eine Tabelle, JSON oder ein ZIP.
8. **Aktuell halten.** Stell bei der Quelle einen Zeitplan ein oder drücke „Aktualisieren“.

[Die erste Stunde](docs/user-guide/de/first-hour.md) führt dich mit einer kleinen Website durch diese Schritte und sagt nach
jedem, was du sehen solltest.

## Anleitungen

- [Alle Anleitungen](docs/user-guide/de/index.md) auf einen Blick
- [Installation](docs/user-guide/de/install.md) mit allen Einstellungen, Aktualisierungen und Sicherungen
- [Die erste Stunde](docs/user-guide/de/first-hour.md): vom leeren Server zur Tabelle in Excel
- [Worker](docs/user-guide/de/workers.md): installieren, verbinden und verstehen, was ihre Karte sagt
- [Websites erschließen](docs/user-guide/de/sources.md), von der Adresse bis zur Datei
- [Der Chat](docs/user-guide/de/chat.md): sagen, was du willst, und bestätigen
- [Metadaten](docs/user-guide/de/metadata.md): Sets, Listen, Korrekturen und woher ein Wert kommt
- [Leere Felder mit KI füllen](docs/user-guide/de/llm.md): was es kostet und was sie darf
- [Quellen aktuell halten](docs/user-guide/de/updates.md), auf Knopfdruck oder nach Zeitplan
- [Hilfe](docs/user-guide/de/help.md), wenn etwas nicht klappt

## Stand

Alle Funktionen oben sind gebaut und mit echten Workern, nachgeahmten KI-Modellen und Test-Websites geprüft. Die
[Prüfung mit echter KI und echten Websites](docs/user-guide/de/release-check.md) steht noch aus, danach folgt Version 1.0.
Bis dahin nutzt du den neuesten Stand. Was sich geändert hat, steht in den [Änderungen](CHANGELOG.md) (Englisch).

## Entwicklung

Python 3.13, FastAPI, Jinja, htmx und SQLite. Regeln und Befehle stehen in [CLAUDE.md](CLAUDE.md), wie und warum es so
funktioniert im [Entwurf](docs/superpowers/specs/2026-12-24-harvester-design.md), und was geprüft ist, bei den
[Paketen](docs/packages.md) (alle Englisch).

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

## Lizenz

[Apache-2.0](LICENSE)
