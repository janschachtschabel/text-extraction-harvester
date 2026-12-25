# Die Prüfung vor Version 1.0

English: [The check before version 1.0](../en/release-check.md)

Der Harvester ist bisher nur mit einer nachgeahmten KI und mit Test-Websites geprüft. Diese Prüfung holt das
Echte nach: eine echte KI und drei echte Websites. Erst wenn sie bestanden ist, gibt es die Version 1.0.

Du brauchst etwa 15 Minuten für die Schritte selbst. Dazwischen wartest du, und du kannst dabei etwas anderes
tun. Mit den Grenzen unten geben die Texte der Seiten zusammen höchstens 0,90 USD aus; der Chat kommt dazu und
zeigt seine Kosten an.

## Bevor du anfängst

- Du bist als Admin angemeldet, und unter „Worker“ steht mindestens einer auf „Bereit“.
- Du hast einen Schlüssel deines KI-Anbieters und dort eine Grenze für den Monat gesetzt, zum Beispiel 5 USD.
- Du hast eine [Sicherung](install.md#sicherung) auf deinem eigenen Computer.
- Du hast drei Websites, die du lesen darfst, am besten mit je 40 bis 300 Seiten: eine mit WordPress, eine
  Zeitschrift oder Nachrichtenseite und eine Schule oder Sammlung freier Lernmaterialien.
- Leg dir einen Zettel hin. Auf ihn kommen für jede Website fünf Dinge: falsche Seiten, fehlende Gruppen,
  geschätzte Kosten, angesehene Ergebnisse und Fehler darin.

Gib den Schlüssel nur auf der Seite „KI“ ein. Schick ihn niemandem, auch nicht mit dem Prüfbericht.

## 1. Die neueste Version holen (2 Minuten)

1. Stelle das Projekt im Docker Manager noch einmal bereit: [Aktualisieren](install.md#aktualisieren).
2. Melde dich an und lies die Version ganz unten auf der Seite, zum Beispiel `0.0.1 (0cc4a20)`. Schreib sie auf.
3. Öffne oben „Nutzer“ und sieh auf die Adresse im Browser.

**Das solltest du sehen:** die Liste der Nutzer, und die Adresse beginnt mit `https://`.

**Etwas anderes?** [Wenn etwas nicht klappt](install.md#wenn-etwas-nicht-klappt)

## 2. Die KI prüfen (2 Minuten)

1. Öffne oben „KI“ und [verbinde deine KI](llm.md#eine-ki-verbinden), falls noch keine da ist.
2. Drücke „Verbindung prüfen“.
3. Vergleiche „Preise“ mit der Preisliste deines Anbieters. Stimmen sie nicht, ändere sie.

**Das solltest du sehen:** Der Test klappt, und die Preise sind dieselben wie beim Anbieter.

**Etwas anderes?** [Wenn die KI anhält](llm.md#wenn-die-ki-anhält)

## 3. Drei Websites auswählen lassen (6 Minuten und Warten)

Mach das für jede der drei Websites:

1. Schreib auf der Startseite „Erschließe alle Artikel von …“ mit der Adresse der Website.
2. Prüfe die Adresse auf der Karte und drücke „Quelle anlegen“. Warte, bis die Karte mit den Seiten kommt.
3. Sieh dir unter „Nehmen“ 20 Seiten an, quer durch die Bereiche. Drücke dazu auf die Zahl hinter einem Bereich.
   Schreib auf, wie viele keine Artikel sind.
4. Sieh unter „Weglassen“ nach, ob ein Bereich fehlt, den du haben wolltest. Schreib auf, wie viele es sind.
5. Ändere, was nicht stimmt, und drücke „Übernehmen“.

**Das solltest du sehen:** drei Quellen unter „Quellen“, jede mit ausgewählten Seiten.

**Etwas anderes?** [Wenn im Chat etwas nicht klappt](chat.md#wenn-etwas-nicht-klappt)

## 4. Die Seiten lesen (1 Minute je Website und Warten)

Zusammen sollen es ungefähr 100 Seiten werden, also etwa 35 je Website. Mach auch das dreimal:

1. Öffne die Quelle und den Reiter „Seiten“. Nimm links Haken weg, bis oben „Weiter mit … Seiten“ etwa 35 sagt.
   30 oder 50 sind auch in Ordnung.
2. Drücke auf diesen Knopf und wähle das Set „WLO Basis“.
3. Setze den Haken bei „Leere Felder mit KI füllen“ und trage bei „Höchstens ausgeben (USD)“ `0,30` ein.
4. Schreib die geschätzten Kosten auf, die daneben stehen. Drücke „Weiter“ und dann „Lesen starten“.

**Das solltest du sehen:** nach einigen Minuten „Gelesen“, und auf dem Reiter „Vorgänge“ ist auch die KI fertig.

**Etwas anderes?** [Es passiert nichts, oder alles wartet](help.md#lesen)

> **Alle Seiten liegen in einem einzigen Bereich?** Öffne über der Liste rechts „Filtern“, gib bei „Titel oder
> Adresse“ ein Wort oder ein Jahr ein und drücke „Filtern“. Mit „Keine auswählen“ nimmst du alle Treffer heraus.

## 5. Zehn Ergebnisse ansehen (3 Minuten)

1. Öffne bei der ersten Website vier „Ergebnisse“, bei den anderen je drei.
2. Vergleiche Fach, Bildungsstufe und Lizenz mit der Seite selbst. Bei der Lizenz zeigt dir „Im Text zeigen“
   den Satz, aus dem sie kommt.
3. Zähle je Website, wie oft das Fach, die Stufe oder die Lizenz falsch ist. Ein leeres Feld ist nicht falsch.

**Das solltest du sehen:** bei jeder Lizenz einen Beleg oder die Seite als Herkunft.

**Etwas anderes?** Notiere es. Korrigiere noch nichts, sonst zählt der Bericht deine Werte mit.

## 6. Tabelle und Aktualisierung (1 Minute und Warten)

1. Wähle bei einer Website unter „Ergebnisse“ die Tabelle für Excel (CSV), ohne den Text der Seiten. Drücke
   „Datei erstellen“, dann „Herunterladen“, und öffne die Datei in Excel.
2. Drücke bei derselben Quelle „Aktualisieren“ und warte, bis sie fertig ist.

**Das solltest du sehen:** in Excel eine Zeile für jede Seite, mit richtigen Umlauten. Nach der Aktualisierung
„nichts Neues“, und auf dem Reiter „Vorgänge“ keine neuen Kosten der KI.

**Etwas anderes?** Hat die Website inzwischen wirklich etwas geändert, ist das in Ordnung. Sonst notiere es. Zu
Excel hilft [Ergebnisse und Dateien](help.md#ergebnisse-und-dateien).

## 7. Nur wenn es bei dir geht

Das hier kannst du auslassen. Dann steht in der Version 1.0, dass es nicht geprüft ist.

- **Eine Suche im Netz**, wenn dein Worker suchen kann: Drücke „Neue Quelle“ und öffne „Eine Suche im Netz“. Gib
  ein Thema ein, nimm höchstens 10 neue Treffer und drücke „Suchen“.
- **Eine Seite mit voller Erschließung**, wenn du eine
  [Vereinbarung mit einer Website](workers.md#vereinbarungen-mit-einer-website) hast.

## 8. Den Prüfbericht schicken (2 Minuten)

Der Bericht besteht nur aus Zahlen und festen Wörtern. Adressen, Namen, Titel, Texte und Schlüssel stehen nicht darin.

1. Öffne bei der ersten Website den Reiter „Statistik“ und drücke unten auf „Prüfbericht für die Leute, die den
   Harvester bauen“.
2. Trage die Zahlen von deinem Zettel ein. Bei „Gewählte Seiten, die nicht passen“ meinen wir die aus Schritt 3.
3. Drücke „Bericht zeigen“, sieh ihn durch und drücke „Bericht herunterladen“.
4. Mach dasselbe für die beiden anderen Websites, und auch für das, was du in Schritt 7 getan hast.
5. Schick die Dateien an die Leute, die dich um die Prüfung gebeten haben. Schreib dazu, was dir aufgefallen
   ist und ob Excel und die Aktualisierung geklappt haben.

## Wann ist sie bestanden?

| Was | Bestanden, wenn |
|---|---|
| Auswahl der Seiten | höchstens 3 der 60 angesehenen Seiten nicht passen |
| Gewünschte Gruppen | bei mindestens zwei der drei Websites keine fehlt |
| Lesen | mindestens 9 von 10 Seiten gelesen sind |
| Lizenz | keine falsch ist |
| Fach und Stufe | mindestens 8 der 10 Ergebnisse ohne Fehler sind |
| Kosten | sie höchstens doppelt so hoch sind wie geschätzt |
| Zweites Mal | die Aktualisierung nichts kostet |

Du musst das nicht selbst ausrechnen: Es geht aus den Berichten hervor. Ist etwas nicht bestanden, ist das kein
Fehler von dir. Es wird behoben, und du wiederholst nur die Schritte, die es betrifft.
