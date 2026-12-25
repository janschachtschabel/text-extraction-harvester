# text-extraction-harvester

English: [README.md](README.md)

Eine Web-App, die mit Hilfe von
[text-extraction](https://github.com/janschachtschabel/text-extraction) ganze Websites erschließt:
die richtigen Seiten auswählen, lesen, mit Metadaten beschreiben, die Daten behalten und später
auffrischen. Ein Container, alle Daten in einem Volume, Seiten auf Deutsch und Englisch.

## Stand

Fertig gebaut und mit simulierten Modellen und Test-Websites geprüft. Die
[Prüfung](docs/user-guide/de/release-check.md) mit einem echten Modell und echten Websites steht noch aus,
danach folgt Version 1.0. Du gibst die Adresse einer Website oder eine Liste ein oder
lässt das Web nach einem Thema durchsuchen und wählst die Seiten aus, oder du sagst im Chat, welche
du willst. Sie werden gelesen und mit Metadaten beschrieben, auf Wunsch durch KI, und du lädst das
Ergebnis als Tabelle, JSON oder ZIP herunter. Nach Zeitplan holt der Harvester nach, was neu,
geändert oder verschwunden ist, und andere Programme holen die neuesten Daten über einen festen
Link. Die [Pakete](docs/packages.md) (Englisch) zeigen, was bisher geprüft ist und was als Nächstes
kommt.

## Starten

Du brauchst Docker mit Compose. In einem Checkout dieses Repositorys:

```bash
docker compose up -d --wait
```

Öffne dann gleich http://localhost:8090: Wer zuerst kommt, wird Hauptadmin.

Für einen Server, HTTPS, Aktualisierungen und Sicherungen gibt es die
[Installationsanleitung](docs/user-guide/de/install.md). Sie erklärt auch Hostinger Schritt für
Schritt.

Zum Lesen brauchst du einen laufenden Dienst
[text-extraction](https://github.com/janschachtschabel/text-extraction). Wie du ihn installierst und
verbindest, steht in [Worker](docs/user-guide/de/workers.md).

## Mehr

- [Alle Anleitungen](docs/user-guide/de/index.md) auf einen Blick
- [Die erste Stunde](docs/user-guide/de/first-hour.md): vom leeren Server zur Tabelle in Excel
- [Websites erschließen](docs/user-guide/de/sources.md), von der Adresse bis zur Datei
- [Im Chat sagen, was du willst](docs/user-guide/de/chat.md): Eine KI schlägt vor, du bestätigst
- [Quellen aktuell halten](docs/user-guide/de/updates.md): auf Knopfdruck oder nach Zeitplan
- [Metadaten](docs/user-guide/de/metadata.md): Sets, Listen, Korrekturen und woher ein Wert kommt
- [Leere Felder mit KI füllen](docs/user-guide/de/llm.md): was es kostet und was sie darf
- [Worker](docs/user-guide/de/workers.md): installieren, verbinden und verstehen, was auf der Karte steht
- [Hilfe](docs/user-guide/de/help.md), wenn etwas nicht geht
- [Installationsanleitung](docs/user-guide/de/install.md) mit allen Einstellungen
- [Änderungen](CHANGELOG.md) (Englisch)
- [Pakete](docs/packages.md) und [Entwurf](docs/superpowers/specs/2026-12-24-harvester-design.md) (Englisch)
- [Am Code arbeiten](CLAUDE.md) (Englisch)
- Lizenz: [Apache-2.0](LICENSE)
