# Hilfe

English: [Help](../en/help.md)

Such nach dem, was du siehst. Daneben steht, was hilft und wo du mehr liest. Das meiste geht von selbst
weiter, sobald die Ursache weg ist, und was gelesen ist, bleibt.

## Anmelden

| Was du siehst | Was hilft |
|---|---|
| Der Name oder das Passwort stimmt nicht | Ein anderer Admin gibt dir ein neues Startpasswort. Bist du der einzige: [Passwort vergessen](install.md#passwort-vergessen) |
| Zu viele Versuche | Warte so lange, wie die Seite sagt. Ein Admin kann auch den Harvester neu starten |
| Du wirst ständig abgemeldet | Eine Anmeldung gilt 14 Tage. Ist es weniger, nimm immer dieselbe Adresse, mit `https://` |
| „Willkommen!“, obwohl es schon ein Konto gab | Die Daten sind weg, oder das ist eine andere Installation. Leg kein Konto an, sondern sieh zuerst bei [Eine Sicherung zurückspielen](install.md#eine-sicherung-zurückspielen) nach |
| Die Seite öffnet sich nicht | [Wenn etwas nicht klappt](install.md#wenn-etwas-nicht-klappt), letzte Zeile |

## Lesen

| Was du siehst | Was hilft |
|---|---|
| Es passiert nichts | Öffne „Vorgänge“. Dort steht bei jedem Vorgang, worauf er wartet |
| „Kein Worker ist bereit“, oder es gibt keinen | Ein Admin öffnet „Worker“ und [liest die Karte](workers.md#was-auf-der-karte-steht) |
| „Die Website hat um eine Pause gebeten“ | Nichts, es geht von selbst weiter. Unter „Vorgänge“ steht die Seite, bei der es passiert ist. Passiert das oft, [senke das Tempo](workers.md#wie-lange-1000-seiten-dauern) |
| „Angehalten“ | Jemand hat „Anhalten“ gedrückt. Drücke „Weiter“ |
| Die Liste der Vorgänge ist voll | Drücke „Beendete löschen“. Gelesene Seiten bleiben |
| Du willst etwas beenden | Drücke unter „Vorgänge“ „Stoppen“: [Vorgänge ansehen, anhalten und stoppen](sources.md#vorgänge-ansehen-anhalten-und-stoppen) |
| „Keiner der Worker, die für diese Quelle ausgewählt sind, kann das gerade übernehmen“ | Ein Admin [wählt andere aus](sources.md#worker-auswählen) oder bringt den ausgewählten in Ordnung |
| Es dauert sehr lange | Meist liegt das am Tempo für die Website: [Wie lange 1.000 Seiten dauern](workers.md#wie-lange-1000-seiten-dauern) |
| Es fehlen Seiten | Suche noch einmal mit Übersichtsseiten, oder lies eine Liste: [Websites erschließen](sources.md#wenn-etwas-nicht-klappt) |
| Seiten wurden nicht gelesen | Wähle bei der Quelle unter „Zeigen“ „Lesen nicht geklappt“. Bei jeder Seite steht der Grund: [Websites erschließen](sources.md#wenn-etwas-nicht-klappt) |
| „Die Website möchte nicht, dass Programme diese Seite lesen“ | Frag die Betreiber: [Vereinbarungen mit einer Website](workers.md#vereinbarungen-mit-einer-website) |
| Seiten haben kaum Text | Wähle in den Einstellungen der Quelle „Immer im Browser“ und lies sie noch einmal |
| Die Suche im Netz findet wenig | [Im Netz suchen](workers.md#im-netz-suchen) |
| Eine Aktualisierung hat nicht geklappt | Die alten Ergebnisse sind noch da. Der Satz daneben sagt, warum: [Quellen aktuell halten](updates.md#wenn-etwas-nicht-klappt) |

## Felder und KI

| Was du siehst | Was hilft |
|---|---|
| Viele Felder sind leer | Mehr sagt die Seite nicht. Fülle sie [mit KI](llm.md) oder [von Hand](metadata.md#einen-wert-korrigieren) |
| „Das kennt die Liste nicht“ | Sag einmal für die Quelle, was das Wort bedeutet: [Welche Wörter bedeuten was?](metadata.md#welche-wörter-bedeuten-was) Oder nimm es für alle Quellen in die Liste auf: [Eigene Listen](metadata.md#eigene-listen) |
| „Eine Regel findet nichts mehr“ | Die Website hat sich wohl geändert: [Wenn sich die Website ändert](metadata.md#wenn-sich-die-website-ändert) |
| Du hast ein Set geändert, und die Ergebnisse sind die alten | Drücke „Neu berechnen“: [Wenn sich etwas ändert](metadata.md#wenn-sich-etwas-ändert) |
| Die KI hat angehalten | Bei der Quelle steht der Grund: [Wenn die KI anhält](llm.md#wenn-die-ki-anhält) |
| Der Chat antwortet nicht | [Wenn etwas nicht klappt](chat.md#wenn-etwas-nicht-klappt) in der Anleitung zum Chat |
| Der Chat ist weg | Vielleicht ist er geschlossen. Öffne ihn im Menü unter „Chat“: [Der Chat bleibt neben deiner Arbeit](chat.md#der-chat-bleibt-neben-deiner-arbeit) |
| Es gibt keinen Chat | Ein Admin muss eine KI verbinden: [Eine KI verbinden](llm.md#eine-ki-verbinden) |

## Ergebnisse und Dateien

| Was du siehst | Was hilft |
|---|---|
| In Excel steht alles in einer Spalte | Ein deutsches Excel braucht das Semikolon, ein englisches das Komma. Wähle es unter „Weitere Einstellungen“ bei „Trennzeichen“ und erstelle die Datei neu |
| Umlaute sehen seltsam aus | Öffne die Datei mit einem Doppelklick. Fragt Excel nach, wähle „UTF-8“ |
| Zeilen sind riesig, oder Texte hören mittendrin auf | In ein Feld von Excel passen 32.767 Zeichen. Erstelle die Datei ohne den Text der Seiten, oder nimm das ZIP |
| In der Datei sind nur wenige Seiten | Wähle unter „Weitere Einstellungen“ „Alle Seiten“ und nicht nur Änderungen |
| Eine Seite fehlt in der Datei | Sie ist nicht gelesen oder nicht mehr ausgewählt. Such sie bei der Quelle unter „Seiten“ |
| Eine Datei ist weg | Fertige Dateien werden nach 30 Tagen gelöscht. Erstelle sie neu |
| Ein anderes Programm bekommt über einen festen Link keine Daten | Ist der Link ausgeschaltet? Sieh unter „Feste Links“ nach: [Websites erschließen](sources.md#feste-links-für-andere-programme) |

## Der Server

| Was du siehst | Was hilft |
|---|---|
| „Der Speicher ist voll“ oder „Der Speicher wird knapp“ | [Platz schaffen](install.md#platz-schaffen) |
| Der Harvester startet nach einer Aktualisierung nicht | [Wenn etwas nicht klappt](install.md#wenn-etwas-nicht-klappt). Hilft nichts davon, [geh zurück zur Version von vorher](install.md#zurück-zur-version-von-vorher) |
| Er startet mitten in der Arbeit neu | Vielleicht braucht er mehr Arbeitsspeicher: `HARVESTER_MEMORY` in den [Einstellungen](install.md#einstellungen) |
| „Da ist etwas schiefgegangen“ | Versuch es noch einmal. Kommt es wieder, [bitte um Hilfe](#um-hilfe-bitten) |

## Version und Log

Die Version des Harvesters steht ganz unten auf jeder Seite, sobald du angemeldet bist. Die Version eines
Workers steht auf seiner Karte unter „Worker“.

Das Log ist das Tagebuch des Programms. Die letzten 24 Stunden bekommt ein Admin so, in der Webkonsole des
VPS:

```bash
cd /docker/text-extraction-harvester
docker compose logs --no-log-prefix --since 24h harvester | grep -v '"event": "request"' > harvester-log.txt
```

Der zweite Teil lässt die Zeilen weg, die nur sagen, dass jemand eine Seite geöffnet hat. Die Datei
`harvester-log.txt` liegt jetzt im Ordner des Projekts. Herunterladen kannst du sie auf deinem eigenen
Computer; setze für `SERVER` die IP-Adresse deines Servers ein:

```bash
scp root@SERVER:/docker/text-extraction-harvester/harvester-log.txt .
```

## Um Hilfe bitten

Frag zuerst, wer euren Harvester betreibt. Fehler im Programm meldest du bei
[GitHub](https://github.com/janschachtschabel/text-extraction-harvester/issues). Dort können alle mitlesen.

Das schickst du mit:

- die Version des Harvesters, und die des Workers, wenn es ums Lesen geht,
- was du getan hast und was du erwartet hast,
- den genauen Wortlaut der Meldung oder ein Bild der Seite,
- den Tag und die Uhrzeit,
- das Log, wenn du es hast.

Das schickst du nie:

- Passwörter, Schlüssel und die Datei `.env`,
- eine Sicherung: Darin stecken alle deine Schlüssel,
- die Adresse eines festen Links: Wer sie hat, kann deine Daten lesen.

Im Log stehen keine Passwörter und keine Schlüssel. Namen von Websites können aber darin stehen. Lies es
durch, bevor du es weitergibst, und mach auf Bildern unkenntlich, was niemanden etwas angeht.
