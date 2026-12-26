# Worker

English: [Workers](../en/workers.md)

Ein Worker öffnet Websites und gibt ihren Text an den Harvester. Ohne ihn wird nichts gelesen. Er ist ein
eigenes Programm und heißt [text-extraction](https://github.com/janschachtschabel/text-extraction). Du
installierst ihn einmal, holst dir dort einen Schlüssel und trägst beides im Harvester ein. Das können nur
Admins.

Hat dir jemand schon eine Adresse und einen Schlüssel gegeben? Dann lies bei
[Den Worker verbinden](#den-worker-verbinden) weiter.

## Einen Worker installieren

Das sind die Schritte für einen VPS bei Hostinger. Die ganze Anleitung, auch für andere Server, steht bei
text-extraction:
[Installation](https://github.com/janschachtschabel/text-extraction/blob/main/docs/user-guide/de/installation.md).

1. Sieh nach, wie viel Arbeitsspeicher dein Server hat: Nötig sind 8 GB oder mehr. Siehe
   [Beide auf einem Server](#beide-auf-einem-server).
2. Öffne „Docker Manager“, „Compose“ und „Compose from URL“.
3. Gib diese Adresse ein: `https://github.com/janschachtschabel/text-extraction`
4. Lass den vorgeschlagenen Namen `text-extraction` stehen und stelle bereit. Das dauert einige Minuten,
   denn es werden etwa 3 GB an Modellen geladen.
5. Öffne `http://<IP-Adresse deines VPS>:8080/ui`.

Jetzt solltest du „Ersten Admin-Schlüssel anlegen“ sehen. Mach gleich mit dem nächsten Abschnitt weiter: Die
Seite ist nach jedem Start 60 Minuten offen, und wer zuerst kommt, bekommt den Schlüssel.

Hast du eine zweite Domain, trage sie in der `.env` dieses Projekts bei `DOMAIN` ein und stelle noch einmal
bereit. Dann ist die Adresse `https://<zweite Domain>`, und die Verbindung ist verschlüsselt.

## Einen Schlüssel holen

Ein Schlüssel ist ein langes geheimes Wort. Damit weist sich der Harvester beim Worker aus. Du legst zwei an:
einen für dich, um den Worker zu verwalten, und einen für den Harvester.

1. Öffne die Seite des Workers, `http://<IP-Adresse deines VPS>:8080/ui`.
2. Gib unter „Ersten Admin-Schlüssel anlegen“ einen Namen ein und drücke „Admin-Schlüssel anlegen“.
3. Kopiere den Schlüssel in deinen Passwort-Manager. Du siehst ihn nur dieses eine Mal.
4. Drücke „Jetzt anmelden“ und öffne den Reiter „Zugänge“.
5. Gib den Namen `harvester` ein und wähle die Rolle, siehe die Tabelle unten. Lass „Ratenlimit“ leer.
6. Drücke „Schlüssel anlegen“ und kopiere auch diesen Schlüssel.

Jetzt solltest du den Namen `harvester` in der Liste „Schlüssel“ sehen.

Will die Seite stattdessen einen Schlüssel haben, weil die 60 Minuten um sind? Dann lass dir den ersten in
der Webkonsole des VPS zeigen. Melde dich damit an und mach bei Schritt 4 weiter:

```bash
cd /docker/text-extraction
docker compose run --rm -T init text-extraction-init --show-admin-key
```

### Welche Rolle

| Was du willst | Rolle des Schlüssels |
|---|---|
| Websites lesen, Bildschirmfotos machen, im Netz suchen | `user` |
| Auch Websites ganz lesen, mit denen du eine Vereinbarung hast | `admin` |

Nimm `user`, wenn du unsicher bist. Ein Schlüssel mit der Rolle `admin` kann auch den Worker verwalten und
neue Schlüssel anlegen. Tauschen kannst du ihn jederzeit: Leg dort einen neuen an, und trage ihn hier mit
„Bearbeiten“ ein.

## Den Worker verbinden

1. Öffne im Harvester „Worker“ und drücke „Worker verbinden“.
2. Gib einen Namen deiner Wahl ein.
3. Gib die Adresse des Workers ohne `/ui` ein, zum Beispiel `https://extract.example` oder
   `http://<IP-Adresse deines VPS>:8080`.
4. Füge den Schlüssel ein und drücke „Verbindung prüfen“.
5. Steht da „Die Verbindung klappt“, drücke „Speichern“.

![Die Karte eines Workers: oben sein Name und das Wort Bereit, darunter die Zahlen von heute, die Einzelheiten zum Aufklappen und die Knöpfe Jetzt prüfen, Bearbeiten, Ausschalten und Entfernen](../images/de/worker.webp)

Jetzt solltest du eine Karte wie diese sehen. „In Arbeit“ zählt die Seiten, die er gerade liest.

Läuft der Harvester in Docker, geht `localhost` als Adresse nicht, auch wenn beide Programme auf demselben
Computer laufen: Für den Harvester heißt dieses Wort: er selbst. Auf einem Server nimmst du dessen IP-Adresse. Auf
deinem eigenen Computer mit Docker Desktop nimmst du `http://host.docker.internal:8080`. Startest du den Harvester
[ohne Docker](install.md#auf-dem-eigenen-computer-ohne-docker), ist `http://localhost:8080` richtig.

## Was auf der Karte steht

Der Harvester fragt jeden Worker einmal in der Minute, wie es ihm geht. „Jetzt prüfen“ fragt sofort.

| Zustand | Was er heißt | Was du tust |
|---|---|---|
| Bereit | Er arbeitet und hat Platz für mehr Seiten | Nichts |
| Voll beschäftigt | Er arbeitet, und mehr geht gerade nicht | Nichts |
| Noch nicht geprüft | Er ist gerade erst dazugekommen oder geändert | Einen Moment warten |
| Macht Pause | Er hat zu viele Anfragen bekommen | Nichts; er macht von selbst weiter |
| Gestört | Er antwortet, aber etwas stimmt nicht | Lies den Satz im Kasten und sieh in die Tabelle darunter |
| Nicht erreichbar | Er hat dreimal nicht geantwortet | Läuft der Worker? Stimmt die Adresse? |
| Ausgeschaltet | Jemand hat „Ausschalten“ gedrückt | Drücke „Einschalten“, wenn er wieder lesen soll |

Fällt ein Worker mitten im Lesen aus, verlierst du nichts. Nach einer Minute warten seine Seiten
wieder, und ein anderer Worker liest sie, oder später er selbst.

Diese Sätze können auf der Karte stehen:

| Satz | Was hilft |
|---|---|
| Der Worker nimmt diesen Schlüssel nicht an | Kopiere ihn noch einmal, ohne Leerzeichen. Oder [leg einen neuen an](#einen-schlüssel-holen) |
| Dieser Schlüssel darf beim Worker zu wenig | Leg einen Schlüssel mit der Rolle `admin` an |
| Unter dieser Adresse antwortet kein text-extraction-Dienst | Steht am Ende ein `/ui` zu viel? Muss es `https://` oder `http://` sein? |
| Der Worker nimmt keine Aufträge mit mehreren Seiten an | Setze `JOBS_ENABLED=true` in der `.env` des Workers und stelle ihn noch einmal bereit |
| Der Worker ist überlastet oder hat selbst einen Fehler | Warte ein paar Minuten. Starte dann sein Projekt neu |
| Keine volle Erschließung, mit dem Hinweis auf einen Schlüssel mit Admin-Rolle | Nichts, außer du brauchst die [volle Erschließung](#vereinbarungen-mit-einer-website) |
| Keine volle Erschließung; bei diesem Worker ist sie ausgeschaltet | Nur wenn du sie brauchst: Setze dort `BROWSER_UNBLOCK_ENABLED=true` |

## Beide auf einem Server

Harvester und Worker können auf demselben VPS laufen, als zwei Projekte im Docker Manager.

- **Adresse:** Eine Domain kann nur zu einem der beiden führen. Gib deine dem Harvester, denn dort meldest du
  dich an. Trage den Worker mit `http://<IP-Adresse deines VPS>:8080` ein, oder gib ihm eine zweite Domain.
- **Port:** Lass in der `.env` des Workers `API_PORT` auf `8080`. Mit `127.0.0.1:8080` erreicht ihn der
  Harvester nur noch über eine Domain.
- **Arbeitsspeicher:** Der Worker braucht mit allen Teilen etwa 6 GB, auch wenn er nichts zu tun hat. Der
  Harvester nimmt höchstens 1 GB. 8 GB reichen also gerade so.

Wird es mit 8 GB eng, schalte ab, was der Harvester ohnehin nicht benutzt: die Teile für Sprache, für
persönliche Daten und für KI. Das spart etwa 3 GB. Schreib diese drei Zeilen in die `.env` des Workers:

```text
ASR_ENABLED=false
PII_ENABLED=false
LLM_ENABLED=false
```

Starte ihn dann in der Webkonsole ohne diese Teile:

```bash
cd /docker/text-extraction
docker compose up -d --wait --scale asr-models=0 --scale asr-worker=0 --scale nlp-models=0 --scale nlp-worker=0 --scale llm-worker=0
```

Stellst du den Worker später im Docker Manager neu bereit, starten die Teile wieder mit. Wiederhole dann
diesen Befehl. Mit der KI des Harvesters haben sie nichts zu tun; sie arbeitet weiter.

## Wie lange 1.000 Seiten dauern

Das Tempo gibt die Website vor, nicht der Server. Wenn du nichts änderst, öffnet der Harvester von einer
Website höchstens 60 Seiten in der Minute. Die Rechnung ist einfach: Seiten geteilt durch Seiten pro Minute.

| Einstellung | 1.000 Seiten dauern mindestens |
|---|---|
| 20 Seiten pro Minute, für eine kleine Website | 50 Minuten |
| 60 Seiten pro Minute, so ist es anfangs eingestellt | 17 Minuten |
| 120 Seiten pro Minute, mehr schafft ein Worker nicht | 9 Minuten |
| 60 Seiten pro Minute mit zwei Workern auf zwei Servern | 9 Minuten |
| Die Website verlangt selbst 10 Sekunden zwischen zwei Seiten | fast 3 Stunden |

In unserem Test haben 151 Seiten bei 60 pro Minute zweieinhalb Minuten gedauert. Diese Website war schnell.
Antwortet deine langsam oder braucht sie einen Browser, dauert es länger. Vor dem Start siehst du immer die
kürzeste Zeit.

Das Tempo findest du bei der Quelle unter „Einstellungen“, „Weitere Einstellungen“, „Seiten pro Minute“.
Erhöhe es nur, wenn die Website das aushält. Bittet sie um eine Pause, wartet der Harvester von selbst.

Bildschirmfotos kommen dazu. Ein Worker schafft etwa 5 in der Minute, 1.000 brauchen also gut 3 Stunden. Das
läuft im Hintergrund, und die Ergebnisse kannst du schon vorher benutzen. Brauchst du keine, wähle bei den
[Vorschaubildern](sources.md#vorschaubilder) „Keins“.

## Mehrere Worker

Einen zweiten Worker verbindest du genauso wie den ersten. Der Harvester verteilt die Seiten von selbst.
Soll eine Quelle nur einige davon benutzen, [wähle ihre Worker aus](sources.md#worker-auswählen).

- **Er hilft**, wenn du viele Websites zur selben Zeit liest, oder wenn ein Server ab und zu ausfällt.
- **Bei einer einzelnen Website hilft er** nur, wenn er auf einem anderen Server läuft. Für Websites zählt
  die Adresse im Internet, von der aus sie besucht werden.
- **Er hilft nicht**, wenn beide auf demselben Server laufen. Dann sieht die Website nur einen Besucher und
  gibt nicht mehr Seiten pro Minute her. Das steht auch auf der Karte des Workers unter „Einzelheiten“.

Die Adresse im Internet liest der Harvester aus dem Namen des Workers ab. Manchmal stimmt das nicht, zum
Beispiel wenn zwei Server im Büro über denselben Anschluss ins Netz gehen. Drücke dann bei beiden Workern
„Bearbeiten“ und trage unter „Weitere Einstellungen“ bei „Gruppe“ dasselbe Wort ein. Ab dann zählen sie als
einer.

## Vereinbarungen mit einer Website

Manche Websites verbieten Programmen das Lesen, und der Harvester hält sich daran. Erlauben dir die Betreiber
es doch, liest die „Volle Erschließung“ sie trotzdem. Dafür brauchst du vier Dinge:

1. Die Erlaubnis, am besten schriftlich.
2. Einen Worker, dessen Schlüssel die Rolle `admin` hat: [Welche Rolle](#welche-rolle).
3. Bei diesem Worker darf `BROWSER_UNBLOCK_ENABLED` nicht auf `false` stehen. Nach einer Installation mit
   Docker Compose ist es eingeschaltet.
4. Ein Admin setzt bei der Quelle den Haken „Volle Erschließung“ und schreibt auf, wer wann zugestimmt hat:
   [Wenn eine Website keine Programme will](sources.md#wenn-eine-website-keine-programme-will).

Auf der Karte des Workers solltest du unter „Einzelheiten“ bei „Kann“ jetzt „Volle Erschließung“ sehen. Warten die Seiten
trotzdem, steht unter „Vorgänge“, was fehlt.

Endet die Vereinbarung, nimmt ein Admin den Haken wieder weg. Ab diesem Moment hält sich der Harvester wieder
an die Regeln der Website, auch bei allem, was schon begonnen hat: beim Lesen und bei der Suche nach Seiten,
bei Vorschaubildern und bei „Noch einmal versuchen“ an einem alten Vorgang. Seiten, die ein Worker gerade liest,
werden abgebrochen und nach den Regeln neu angefragt. Was schon gelesen ist, bleibt. Umgekehrt geht es auch:
Ist der Haken gesetzt, nutzt „Noch einmal versuchen“ die volle Erschließung für Seiten, die vorher verweigert
wurden.

Auch die volle Erschließung öffnet nicht alles. Sie löst keine Bilderrätsel und meldet sich nirgends an. Bitte
die Betreiber, die Adresse deines Servers durchzulassen; das hilft oft mehr.

## Im Netz suchen

Für [eine Suche im Netz](sources.md#im-ganzen-netz-suchen) fragt ein Worker Suchmaschinen. Dafür bringt er das
Programm SearXNG mit, und mit Docker Compose ist es eingeschaltet. Auf seiner Karte solltest du unter
„Einzelheiten“ „Sucht im Internet“ sehen.

- Er fragt Wikipedia und andere freie Quellen, einige davon für Wissenschaft, und dazu Bing und DuckDuckGo.
- Bing und DuckDuckGo sperren einen Server manchmal für eine Weile. Dann gibt es weniger Treffer, vor allem
  deutsche. Warte einen Tag und suche noch einmal.
- Fehlt „Sucht im Internet“, setze `SEARCH_ENABLED=true` in der `.env` des Workers und stelle ihn noch einmal
  bereit.
- Fehlt es dann immer noch, dürfen dort nur Schlüssel mit der Rolle `admin` suchen (`SEARCH_ALLOW_USERS`).

Was welche Suchmaschine findet, steht bei text-extraction:
[Suche](https://github.com/janschachtschabel/text-extraction/blob/main/docs/user-guide/de/search.md).

## Wenn etwas nicht klappt

| Was du siehst | Was hilft |
|---|---|
| Hostinger meldet, dass der Worker nicht bereitgestellt wurde | Oft ist das Herunterladen abgebrochen. Stelle ihn noch einmal bereit. Der Grund steht in der Webkonsole: `cat /docker/text-extraction/.build.log` |
| Die Seite `/ui` öffnet sich nicht | Nach dem ersten Start kann das ein paar Minuten dauern. Steht `:8080` in der Adresse? |
| `/ui` will einen Schlüssel, und du hast keinen | [Lass ihn dir zeigen](#einen-schlüssel-holen), in der Webkonsole |
| Der Schlüssel ist verloren | Leg unter „Zugänge“ einen neuen an, und trage ihn im Harvester mit „Bearbeiten“ ein |
| „Nicht erreichbar“, aber du selbst kannst die Seite öffnen | Steht `localhost` in der Adresse? Nimm die IP-Adresse oder die Domain |
| Der Worker bleibt ab und zu stehen | Der Server hat zu wenig Arbeitsspeicher: [Beide auf einem Server](#beide-auf-einem-server) |
| „Heute fertig“ wächst nicht | Sieh unter „Vorgänge“ nach: Dort steht, worauf die Seiten warten |
