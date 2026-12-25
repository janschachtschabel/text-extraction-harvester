# Die Prüfung vor Version 1.0

English: [The check before version 1.0](../en/release-check.md)

Der Harvester ist bisher nur mit einer nachgeahmten KI und mit Test-Websites geprüft. Diese Prüfung holt das
Echte nach: eine echte KI und drei echte Websites. Erst wenn sie bestanden ist, gibt es die Version 1.0.

Du brauchst etwa eine halbe Stunde für die Schritte selbst. Dazwischen wartest du, und du kannst dabei etwas
anderes tun. Mit den Grenzen unten geben die Texte der Seiten zusammen höchstens 0,90 USD aus. Die drei Chats
kommen dazu: Jeder zeigt seine Kosten an und hält spätestens bei 0,50 USD an.

## Bevor du anfängst

- Du bist als Admin angemeldet, und unter „Worker“ steht mindestens einer auf „Bereit“.
- Du hast einen Schlüssel deines KI-Anbieters und dort eine Grenze für den Monat gesetzt, zum Beispiel 5 USD.
- Du hast eine [Sicherung](install.md#sicherung) auf deinem eigenen Computer.
- Du hast drei Websites, die du lesen darfst, am besten mit je 40 bis 300 Seiten: eine mit WordPress, eine
  Zeitschrift oder Nachrichtenseite und eine Schule oder Sammlung freier Lernmaterialien.
- Leg dir einen Zettel hin. Auf ihn kommen für jede Website sieben Zahlen: Seiten, die nicht passen, fehlende
  Gruppen, geschätzte Kosten, angesehene Ergebnisse, und wie oft darin das Fach, die Stufe und die Lizenz
  falsch sind.

Gib den Schlüssel nur auf der Seite „KI“ ein. Schick ihn niemandem, auch nicht mit dem Prüfbericht.

## 1. Die neueste Version holen (2 Minuten)

1. Stelle das Projekt im Docker Manager noch einmal bereit: [Aktualisieren](install.md#aktualisieren).
2. Melde dich an und lies die Version ganz unten auf der Seite, zum Beispiel `0.0.1 (0cc4a20)`. Schreib sie auf.
3. Öffne oben „Nutzer“ und sieh auf die Adresse im Browser.

**Das solltest du sehen:** die Liste der Nutzer, und die Adresse beginnt mit `https://`.

**Etwas anderes?** [Wenn etwas nicht klappt](install.md#wenn-etwas-nicht-klappt)

## 2. Die KI prüfen (2 Minuten)

1. Öffne oben „KI“ und [verbinde deine KI](llm.md#eine-ki-verbinden), falls noch keine da ist.
2. Drücke auf ihrer Karte „Verbindung prüfen“.
3. Drücke dort „Bearbeiten“ und öffne „Preise“. Vergleiche sie mit der Preisliste deines Anbieters.
4. Stimmen sie nicht, ändere sie, drücke „Verbindung prüfen“ und dann „Speichern“. Sonst geh über „KI“ zurück.

**Das solltest du sehen:** „Verbunden.“ und auf der Karte das Wort „Bereit“. Die Preise sind dieselben wie beim
Anbieter.

**Etwas anderes?** [Wenn die KI anhält](llm.md#wenn-die-ki-anhält)

## 3. Drei Websites auswählen lassen (3 Minuten je Website und Warten)

Mach das für jede der drei Websites, jedes Mal neu von der Startseite aus:

1. Öffne oben „Start“, schreib „Erschließe alle Artikel von …“ mit der Adresse der Website und drücke „Senden“.
   Bei der Schule nennst du statt der Artikel, was du dort willst, zum Beispiel „alle Arbeitsblätter“.
2. Prüfe die Adresse auf der Karte. Dort muss „Ganze Website“ gewählt sein. Drücke dann „Quelle anlegen“. Jetzt sucht der Harvester die Seiten. Das kann
   einige Minuten dauern. Du kannst inzwischen die nächste Website beginnen; alle Chats stehen oben unter „Chat“.
3. Es kommt eine Karte, auf der zum Beispiel „80 von 120 Seiten in 3 Bereichen“ steht. Neben dem Chat siehst du die
   Bereiche als Baum. Ist er nicht da, drücke „Im Baum ansehen und ändern“.
4. Sieh dir 20 der Seiten an, die in Bereichen mit einem Haken oder mit der Marke „Unsicher“ liegen, quer durch die
   Bereiche. Drücke dazu rechts auf die Zahl der Seiten; meist genügen dir die Titel. Schreib auf, wie viele nicht
   passen. Geh danach mit dem Zurück-Pfeil des Browsers wieder zum Baum.
5. Sieh dir die Bereiche ohne Haken an. Fehlt einer, den du haben wolltest? Schreib auf, wie viele es sind.
6. Ändere die Haken im Baum, wenn etwas nicht stimmt, auch bei den Bereichen mit „Unsicher“. Drücke dann „Auswahl
   übernehmen“.

Die Zahl kann zur Liste unter „Alle Seiten selbst durchsehen“ führen. Dort ist noch nichts ausgewählt, denn der
Vorschlag gilt erst nach „Auswahl übernehmen“. Setze dort keine Haken. Fragt dich der Chat am Ende, ob er lesen soll, antworte nicht: Das machst du
in Schritt 4 selbst.

**Das solltest du sehen:** drei Quellen unter „Quellen“, jede mit „Bereit zum Lesen“ und ausgewählten Seiten.

**Etwas anderes?** [Wenn im Chat etwas nicht klappt](chat.md#wenn-etwas-nicht-klappt)

## 4. Die Seiten lesen (2 Minuten je Website und Warten)

Zusammen sollen es ungefähr 100 Seiten werden, also etwa 35 je Website. Mach auch das dreimal:

1. Öffne oben „Quellen“ und dann die Quelle. Nimm links Haken weg, bis der Knopf „Weiter mit … Seiten“ etwa 35
   sagt. 25 oder 50 sind auch in Ordnung.
2. Drücke auf diesen Knopf. Das Set „WLO Basis“ ist meist schon gewählt; sonst wähle es.
3. Setze den Haken bei „Leere Felder mit KI füllen“ und trage bei „Höchstens ausgeben (USD)“ `0,30` ein.
4. Schreib die Zahl auf, die unter dem Haken hinter „Kostet etwa“ steht. Steht dort „unter 1 Cent“, schreib `0,01`.
5. Drücke „Weiter“ und dann „Lesen starten“. Du bist jetzt auf dem Reiter „Vorgänge“.

**Das solltest du sehen:** nach einigen Minuten oben „Gelesen“ und auf diesem Reiter bei „KI füllt leere Felder“
das Wort „Fertig“. Erst dann mach mit Schritt 5 weiter. Auf die Vorschaubilder musst du nicht warten.

**Etwas anderes?** [Es passiert nichts, oder alles wartet](help.md#lesen)

> **Alle Seiten liegen in einem einzigen Bereich?** Das ist bei WordPress oft so. Nimm links seinen Haken weg und
> drücke auf die Zahl daneben. Rechts stehen jetzt nur seine Seiten. Gib dort bei „Titel oder Adresse“ ein Wort ein,
> das in manchen Titeln steht, drücke „Filtern“ und dann „Alle … gezeigten auswählen“. Nimm weitere Wörter, bis es etwa 35 sind.
> Auf dem Handy öffnest du vorher „Filtern“ über der Liste.

## 5. Zehn Ergebnisse ansehen (6 Minuten)

1. Öffne bei der ersten Quelle den Reiter „Ergebnisse“ und drücke auf den Titel einer Seite. Sieh dir so vier
   Seiten an, bei den anderen beiden Quellen je drei.
2. Vergleiche Fach, Bildungsstufe und Lizenz mit der Seite selbst: Der Link unter der Überschrift öffnet sie. Steht
   „KI“ bei der Lizenz, bringt dich „Im Text zeigen“ zu dem Satz, aus dem sie kommt.
3. Zähle je Website drei Zahlen: wie oft das Fach falsch ist, wie oft die Stufe und wie oft die Lizenz. Ein leeres
   Feld ist nicht falsch. Mit „Zurück zu …“ kommst du wieder zur Liste.

**Das solltest du sehen:** bei jeder Lizenz einen Beleg oder „von der Seite“.

**Etwas anderes?** Notiere es. Korrigiere noch nichts, sonst zählt der Bericht deine Werte mit.

## 6. Tabelle und Aktualisierung (2 Minuten und Warten)

1. Öffne bei einer Quelle den Reiter „Ergebnisse“. Drücke über der Liste „Herunterladen“. Die Tabelle
   für Excel (CSV) ist schon gewählt, ohne den Text der Seiten. Drücke „Datei erstellen“, dann bei der Datei „Herunterladen“, und
   öffne die Datei in Excel.
2. Öffne bei derselben Quelle den Reiter „Vorgänge“, drücke oben „Aktualisieren“ und warte einige Minuten.

**Das solltest du sehen:** in Excel eine Zeile für jede Seite, mit richtigen Umlauten. Nach der Aktualisierung
oben „laut Website nichts Neues“, und unter „Letzte Aktualisierung“ bei „Felder füllen (KI)“ den Satz „war nicht
nötig“. Dann hat sie nichts gekostet.

**Etwas anderes?** Hat die Website inzwischen wirklich etwas geändert, ist das in Ordnung. Sonst notiere es. Zu
Excel hilft [Ergebnisse und Dateien](help.md#ergebnisse-und-dateien).

## 7. Nur wenn es bei dir geht

Das hier kannst du auslassen. Dann steht in der Version 1.0, dass es nicht geprüft ist.

- **Eine Suche im Netz**, wenn dein Worker suchen kann: Öffne „Quellen“, drücke „Neue Quelle“ und öffne
  unten auf der Seite „Eine Suche im Netz“. Gib ein Thema ein. Unter „Weitere Einstellungen“ schreibst du bei „Neue Treffer pro Suche,
  höchstens“ `10`. Drücke „Suchen“. Du solltest nach kurzer Zeit Treffer sehen; lesen musst du sie nicht.
- **Eine Seite mit voller Erschließung**, wenn du eine
  [Vereinbarung mit einer Website](workers.md#vereinbarungen-mit-einer-website) hast.

## 8. Den Prüfbericht schicken (5 Minuten)

Der Bericht besteht nur aus Zahlen und festen Wörtern. Adressen, Namen, Titel, Texte und Schlüssel stehen nicht darin.

1. Öffne bei der ersten Quelle den Reiter „Statistik“ und drücke unten auf „Prüfbericht“.
2. Trage die sieben Zahlen von deinem Zettel ein, auch eine 0. Bei „Gewählte Seiten, die nicht passen“ meinen wir
   die aus Schritt 3. Lass den Haken bei „Das Modell der KI nennen“, wenn das Modell im Bericht stehen darf.
3. Drücke „Bericht zeigen“, sieh ihn durch und drücke „Bericht herunterladen“.
4. Mach dasselbe für die beiden anderen Quellen, und auch für das, was du in Schritt 7 getan hast. Geh jedes Mal
   wieder über den Reiter „Statistik“ der Quelle: Sonst stehen noch die Zahlen der vorigen im Formular.
5. Schick die Dateien aus deinem Ordner für Downloads an die Leute, die dich um die Prüfung gebeten haben.
   Schreib dazu, was dir aufgefallen ist und ob Excel und die Aktualisierung geklappt haben.

## Wann ist sie bestanden?

| Was | Bestanden, wenn |
|---|---|
| Auswahl der Seiten | höchstens 3 der 60 angesehenen Seiten nicht passen |
| Gewünschte Gruppen | bei mindestens zwei der drei Websites keine fehlt |
| Lesen | mindestens 9 von 10 Seiten gelesen sind |
| Lizenz | keine falsch ist |
| Fach und Stufe | mindestens 8 der 10 Ergebnisse darin ohne Fehler sind |
| Kosten | sie höchstens doppelt so hoch sind wie geschätzt |
| Zweites Mal | die Aktualisierung nichts kostet |

Du musst das nicht selbst ausrechnen: Es geht aus den Berichten hervor. Ist etwas nicht bestanden, ist das kein
Fehler von dir. Es wird behoben, und du wiederholst nur die Schritte, die es betrifft.
