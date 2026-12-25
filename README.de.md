# text-extraction-harvester

English: [README.md](README.md)

Eine Web-App, die ganze Websites erschließt: Wähle die richtigen Seiten aus, lass sie lesen, beschreibe sie
mit Metadaten, lade das Ergebnis herunter und halte es aktuell. Die Seiten selbst liest einer oder lesen
mehrere [text-extraction](https://github.com/janschachtschabel/text-extraction)-Dienste. Im Harvester heißen sie
Worker.

## Funktionen

- **Von der Adresse zur Tabelle.** Gib eine Website, eine Liste mit Adressen (Excel, CSV, TXT, JSON) oder eine Suche
  im Web an. Der Harvester findet die Seiten und zeigt sie als Baum: Ein Haken gilt für alles darunter.
- **Mit oder ohne Chat.** Schreib „Erschließe alle Artikel von www.example.org“. Eine KI schlägt die Seiten vor, hilft
  beim Aussortieren und ändert nichts, bevor du zustimmst. Jeder Schritt geht auch von Hand.
- **Metadaten, wie du sie brauchst.** Titel, Beschreibung, Schlagwörter, Fach, Bildungsstufe, Autor, Lizenz, Vorschaubild
  und mehr. Vorlagen für Lernmaterial, Veranstaltungen, Organisationen und anderes sind dabei. Eigene Felder und
  Wertelisten legst du selbst an.
- **Jeder Wert zeigt seine Herkunft:** die Seite selbst, deine Liste, ein fester Wert, die KI oder ein Mensch. Für eine
  Lizenz und einen Autor muss die KI die Seite zitieren.
- **Jede KI mit einer Schnittstelle wie der von OpenAI.** Adresse und Modell sind frei, voreingestellt ist `gpt-6-luna`.
  Du siehst vor dem Start die geschätzten Kosten und setzt eine Grenze. Ohne KI geht alles andere trotzdem.
- **Immer aktuell.** Lies eine Quelle neu, per Klick, täglich, wöchentlich oder monatlich. Du siehst, was neu, geändert oder
  verschwunden ist. Suchaufträge sammeln neue Seiten zu einem Thema aus dem ganzen Web.
- **Daten für Menschen und Programme.** Eine Tabelle für Excel, JSON, JSONL oder ein ZIP mit einer Text- oder Markdown-Datei
  je Seite. Feste Links liefern immer die neuesten Daten.
- **Mehrere Worker.** Die Warteschlange verteilt die Seiten, versucht es noch einmal und zeigt, was läuft, wartet oder scheitert.
  Grenzen je Website halten die Last klein. Die robots.txt gilt, außer du hast eine Vereinbarung mit der Website.
- **Leicht zu betreiben.** Ein Container, alle Daten in einem Volume, Nutzer mit zwei Rollen, HTTPS über Traefik, Sicherungen
  vor Aktualisierungen, Seiten auf Deutsch und Englisch.

## Bilder

**Seiten auswählen.** Links die Bereiche der Website, rechts die einzelnen Seiten.

![Die Seiten einer erfundenen Website: links ihre Bereiche, zwei davon angehakt, rechts die einzelnen Seiten, oben der Knopf Weiter mit 7 Seiten](docs/user-guide/images/de/tree.webp)

**Oder im Chat sagen.** Die KI schlägt vor, du bestätigst.

![Ein Chat: der Wunsch nach allen Rezepten und darunter eine Karte mit den vorgeschlagenen Seiten und den Knöpfen zum Übernehmen oder Ändern](docs/user-guide/images/de/chat.webp)

**Das Ergebnis einer Seite.** Neben jedem Wert steht, woher er kommt.

![Die Metadaten einer Seite über Tomatensuppe: jeder Wert mit seiner Herkunft, etwa von der Seite oder KI, und dem Link Korrigieren](docs/user-guide/images/de/record.webp)

**Alle Ergebnisse.** Filtern, Spalten wählen und herunterladen.

![Die Ergebnisse einer erfundenen Website: sieben Seiten mit ihrer Wortzahl und das Herunterladen mit der Wahl des Formats](docs/user-guide/images/de/results.webp)

**Die Warteschlange.** Was läuft, was wartet und was schiefging.

![Die Warteschlange: ein Vorgang mit Fortschrittsbalken und der Zahl der fertigen Seiten, darunter die einzelnen Seiten mit ihrem Stand](docs/user-guide/images/de/queue.webp)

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
3. **Quelle anlegen.** Drücke „Neue Quelle“ und gib die Adresse einer Website ein oder lade eine Liste hoch. Oder schreib im
   Chat, was du willst.
4. **Seiten auswählen,** und zwar im Baum. Drücke dann „Weiter“.
5. **Metadaten auswählen,** dazu das Format der Texte, und ob die KI ergänzen darf, was fehlt. Du siehst vorher, was das
   ungefähr kostet, und setzt eine Grenze.
6. **Lesen starten.** Die Warteschlange zeigt den Fortschritt. Den Browser kannst du solange schließen.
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
