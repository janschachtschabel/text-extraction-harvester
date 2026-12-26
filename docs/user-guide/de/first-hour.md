# Die erste Stunde

English: [The first hour](../en/first-hour.md)

Diese Anleitung bringt dich von der frischen Installation zu einer Tabelle, die du in Excel öffnest. Es
sind neun Schritte. Nach jedem steht, was du jetzt sehen solltest. Siehst du etwas anderes, folge dem Link
dort.

Die Zeiten sind grob. Insgesamt brauchst du etwa eine Stunde, und vieles davon ist Warten.

## Bevor du anfängst

- Der Harvester ist bereitgestellt, und deine Domain ist eingetragen:
  [Den Harvester installieren](install.md), Schritte 1 und 2.
- Dein Server hat mindestens 8 GB Arbeitsspeicher. Das meiste davon braucht der Dienst, der die Seiten liest.
- Du kennst eine kleine Website zum Ausprobieren, mit etwa 10 bis 100 Seiten. Am besten deine eigene oder
  die eines Vereins, in dem du bist.

## 1. Dein Konto anlegen (2 Minuten)

1. Öffne im Browser `https://<deine Domain>`.
2. Gib einen Namen und zweimal ein Passwort mit mindestens 10 Zeichen ein. Drücke „Konto anlegen“.

**Das solltest du sehen:** die Seite „Start“ mit deinem Namen oben und darauf „Verbinde deinen ersten Worker“.

**Etwas anderes?** [Den Hauptadmin anlegen](install.md#3-den-hauptadmin-anlegen)

## 2. Den Worker installieren (20 Minuten)

Der Harvester öffnet selbst keine Website. Das macht ein zweites Programm, der Worker.

1. Folge dem Abschnitt [Einen Worker installieren](workers.md#einen-worker-installieren). Auf demselben
   Server ist das ein weiteres Projekt im Docker Manager.
2. Warte, bis er läuft. Beim ersten Start lädt er mehrere Gigabyte herunter.

**Das solltest du sehen:** die Seite „Ersten Admin-Schlüssel anlegen“ unter
`http://<IP-Adresse deines VPS>:8080/ui`.

**Etwas anderes?** [Wenn der Worker nicht startet](workers.md#wenn-etwas-nicht-klappt)

## 3. Einen Schlüssel holen (5 Minuten)

1. Gib auf dieser Seite einen Namen ein, drücke „Admin-Schlüssel anlegen“ und kopiere den Schlüssel in
   deinen Passwort-Manager.
2. Drücke „Jetzt anmelden“ und öffne dann den Reiter „Zugänge“.
3. Gib den Namen `harvester` ein, lass die Rolle bei `user` und drücke „Schlüssel anlegen“.
4. Kopiere diesen zweiten Schlüssel. Du siehst ihn nur dieses eine Mal.

**Das solltest du sehen:** „Schlüssel „harvester“ angelegt.“

**Etwas anderes?** [Einen Schlüssel holen](workers.md#einen-schlüssel-holen)

## 4. Den Worker verbinden (3 Minuten)

1. Geh zurück zum Harvester, öffne „Worker“ und drücke „Worker verbinden“.
2. Gib einen Namen ein, zum Beispiel `Worker 1`.
3. Gib die Adresse des Workers ein, ohne `/ui` am Ende: `http://<IP-Adresse deines VPS>:8080`.
4. Füge den Schlüssel aus Schritt 3 ein und drücke „Verbindung prüfen“.
5. Klappt die Verbindung, drücke „Speichern“.

**Das solltest du sehen:** eine Karte mit dem Namen des Workers und dem Wort „Bereit“. Dass mit diesem
Schlüssel keine volle Erschließung geht, ist in Ordnung: Du brauchst sie nicht.

**Etwas anderes?** [Was auf der Karte steht](workers.md#was-auf-der-karte-steht)

## 5. Eine Website eingeben (3 Minuten)

1. Öffne „Quellen“ und drücke „Neue Quelle“.
2. Wähle „Ganze Website“.
3. Gib die Adresse deiner kleinen Website ein, zum Beispiel `www.example.org`, und drücke „Seiten suchen“.
4. Warte, bis die Suche fertig ist.

**Das solltest du sehen:** oben „Gefunden“ mit der Zahl der Seiten und darunter die Bereiche der Website.

**Etwas anderes?** Bei einer alten Website hilft oft „Mit http:// suchen“. Alles andere steht in
[Websites erschließen](sources.md#wenn-etwas-nicht-klappt).

## 6. Seiten auswählen (3 Minuten)

1. Setze links Haken bei den Bereichen, die du willst. Für alle Seiten drückst du darüber „Alle auswählen“.
2. Drücke „Weiter mit … Seiten“.

![Die Seiten einer erfundenen Website: links ihre Bereiche, zwei davon mit Haken, rechts die einzelnen Seiten, oben der Knopf Weiter mit 7 Seiten](../images/de/tree.webp)

**Das solltest du sehen:** die Frage „Was willst du über die Seiten wissen?“

**Etwas anderes?** [Seiten auswählen](sources.md#2-seiten-auswählen)

## 7. Die Angaben wählen (1 Minute)

1. Lass die Auswahl, wie sie ist. Das Set mit der Marke „Standard“ ist schon gewählt.
2. Drücke „Weiter“.

**Das solltest du sehen:** die Frage „Wie soll gelesen werden?“

**Etwas anderes?** [Ein Set wählen](metadata.md#ein-set-wählen)

## 8. Die Seiten lesen (5 Minuten)

1. Lass alles, wie es ist, und drücke „Lesen starten“.
2. Schau zu, oder hol dir einen Kaffee. Der Harvester liest höchstens etwa 60 Seiten in der Minute, damit
   die Website nicht überlastet wird.

**Das solltest du sehen:** zuerst „Wird gelesen“, am Ende „Gelesen“ und den Knopf „Ergebnisse ansehen“.

**Etwas anderes?** [Es passiert nichts, oder alles wartet](help.md#lesen)

## 9. Die Tabelle in Excel öffnen (3 Minuten)

1. Drücke „Ergebnisse ansehen“.
2. Drücke über der Liste „Herunterladen“. Lass die Tabelle für Excel, wie sie ist, ohne den Text der Seiten.
3. Hat dein Excel eine andere Sprache als diese Seite, öffne „Weitere Einstellungen“ und sieh bei
   „Trennzeichen“ nach. Ein deutsches Excel nimmt das Semikolon, ein englisches das Komma.
4. Drücke „Datei erstellen“, warte einen Moment und drücke bei der Datei „Herunterladen“.
5. Öffne die Datei mit einem Doppelklick.

![Die Ergebnisse einer erfundenen Website: sieben Seiten mit einigen ihrer Metadaten, darüber die Filter und der Knopf Herunterladen](../images/de/results.webp)

**Das solltest du sehen:** eine Tabelle mit einer Zeile für jede Seite. Viele Felder sind leer, denn die
meisten Websites sagen wenig über ihre Seiten.

**Etwas anderes?** [Alles steht in einer Spalte](help.md#ergebnisse-und-dateien)

## Wie es weitergeht

- Fülle die leeren Felder: [mit KI](llm.md) oder [von Hand](metadata.md#einen-wert-korrigieren).
- Lass die Website jede Woche neu lesen: [Quellen aktuell halten](updates.md).
- Schreib eine Sicherung und kopiere sie auf deinen eigenen Computer: [Sicherung](install.md#sicherung).

> **Der Weg über den Chat.** Ist eine [KI verbunden](llm.md#eine-ki-verbinden), ersetzt ein Satz die
> Schritte 5 bis 8. Schreib auf der Startseite zum Beispiel „Erschließe alle Artikel von www.example.org“.
> Danach drückst du nur noch die Knöpfe auf den Karten, und der Chat bleibt neben den Seiten stehen. Wie das geht, steht in der
> [Anleitung zum Chat](chat.md). Ein Chat hält bei
> 0,50 USD an und fragt, bevor er mehr kostet.
