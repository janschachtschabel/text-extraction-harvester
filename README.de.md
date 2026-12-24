# text-extraction-harvester

English: [README.md](README.md)

Eine Web-App, die mit Hilfe von
[text-extraction](https://github.com/janschachtschabel/text-extraction) ganze Websites erschließt:
die richtigen Seiten auswählen, lesen, mit Metadaten beschreiben, die Daten behalten und später
auffrischen. Ein Container, alle Daten in einem Volume, Seiten auf Deutsch und Englisch.

## Stand

In Entwicklung: Paket 1 von 8. Du kannst den Harvester installieren, den Hauptadmin anlegen, dich
anmelden und Nutzer verwalten. **Websites erschließt er noch nicht.** Die
[Pakete](docs/packages.md) (Englisch) zeigen, was als Nächstes kommt.

## Starten

Du brauchst Docker mit Compose. In einem Checkout dieses Repositorys:

```bash
docker compose up -d --wait
```

Öffne dann gleich http://localhost:8090: Wer zuerst kommt, wird Hauptadmin.

Für einen Server, HTTPS, Aktualisierungen und Sicherungen gibt es die
[Installationsanleitung](docs/user-guide/de/install.md). Sie erklärt auch Hostinger Schritt für
Schritt.

## Mehr

- [Installationsanleitung](docs/user-guide/de/install.md) mit allen Einstellungen
- [Änderungen](CHANGELOG.md) (Englisch)
- [Pakete](docs/packages.md) und [Entwurf](docs/superpowers/specs/2026-12-24-harvester-design.md) (Englisch)
- [Am Code arbeiten](CLAUDE.md) (Englisch)
- Lizenz: [Apache-2.0](LICENSE)
