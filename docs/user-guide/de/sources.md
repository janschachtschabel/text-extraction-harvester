# Websites erschließen

English: [Harvest websites](../en/sources.md)

Diese Anleitung bringt dich von der Adresse einer Website bis zur fertigen Datei auf deinem
Computer. Wer nur seine Adressen in einer Liste hat, kommt genauso ans Ziel. Ist eine KI verbunden, kannst
du auch [im Chat sagen](chat.md), was du willst. Ist das deine allererste Website, nimm lieber
[Die erste Stunde](first-hour.md).

## Bevor du anfängst

- Der Harvester ist [installiert](install.md), und du bist angemeldet.
- Mindestens ein Worker ist verbunden. Das ist der Dienst, der die Seiten öffnet und liest.
  Verbinden kann ihn nur ein Admin, unter „Worker“. Wie das geht, steht in [Worker](workers.md).

## Eine Quelle wiederfinden

Unter „Quellen“ stehen oben die, die dich brauchen, zum Beispiel weil du noch Seiten auswählen musst.
Danach kommen die, bei denen zuletzt etwas passiert ist. Such nach dem Namen oder der Adresse, oder
lass dir nur zeigen, was dich braucht, was läuft oder was fertig ist. Auf dem Handy findest du das
unter „Filtern“.

## Eine Website lesen

### 1. Adresse eingeben

1. Öffne „Quellen“ und drücke „Neue Quelle“.
2. Gib die Adresse der Website ein, zum Beispiel `www.example.org`, und drücke „Seiten suchen“.

Der Harvester sucht jetzt alle Seiten der Website. Das dauert je nach Größe Sekunden bis Minuten.
Du musst nicht warten: Die Suche geht auch weiter, wenn du die Seite verlässt.

### 2. Seiten auswählen

Links siehst du die Bereiche der Website, rechts die Seiten darin.

- Setze Haken bei allem, was du lesen willst. Ein Haken gilt auch für alles darunter.
- Öffne einen Bereich mit dem kleinen Pfeil und nimm darin wieder heraus, was nicht passt.
- Hat die Website viele Bereiche, such einen über seinen Namen. „Weitere … anzeigen“ holt die übrigen.
- Drücke auf die Zahl hinter einem Bereich, um seine Seiten rechts zu sehen. Dort kannst du auch
  einzelne Seiten wählen oder nach einem Wort filtern.
- Unter jeder langen Liste blätterst du weiter. Oder du gibst die Seitenzahl ein und drückst die
  Eingabetaste. Daneben wählst du, ob du 25, 50 oder 100 Zeilen auf einmal siehst.
- Die Übersicht eines Bereichs, zum Beispiel `/kurse/`, ist eine Seite des Bereichs darüber. Willst du
  sie mitlesen, setze rechts den Haken bei ihr.

Ein Strich statt eines Hakens heißt: Von diesem Bereich ist nur ein Teil ausgewählt. Der Harvester
merkt sich deine Haken. Findet er später neue Seiten in einem Bereich mit Haken, sind sie dabei.
Zu Seiten in ganz neuen Bereichen fragt er dich: „Neu, bitte entscheiden“.

#### Seiten von der KI vorschlagen lassen

Ist eine KI verbunden, kann sie für dich auswählen. Sie urteilt nach den Titeln und den Adressen und öffnet
ein paar Seiten, wenn das nicht reicht.

1. Schreib unter „Vorschlag der KI“, was du haben möchtest, zum Beispiel „Alle Artikel“, und drücke „Seiten
   vorschlagen lassen“.
2. Die Karte zeigt, was dabei ist, was nicht und wo du entscheiden musst. Drücke auf die Zahl hinter einem
   Bereich, um seine Seiten zu sehen.
3. Drücke „Übernehmen“. Vorher ändert sich nichts, und was du von Hand angehakt hast, bleibt.

Hast du schon Seiten ausgewählt, sucht „Unpassende suchen“ darunter die, die nicht dazugehören. Daneben steht,
was das höchstens kostet und an welche Adresse die Titel gehen.

### 3. Metadaten wählen

1. Drücke „Weiter mit … Seiten“.
2. Wähle ein Set. Es legt fest, was du über jede Seite erfährst. Das mit der Marke „Standard“ ist
   schon gewählt und reicht für den Anfang.
3. Drücke „Weiter“. Alles Übrige auf dieser Seite kannst du auslassen und später nachholen.

Mehr dazu steht in der Anleitung [Metadaten](metadata.md).

### 4. Lesen starten

1. Wähle, wie der Text aussehen soll. Im Zweifel lässt du alles, wie es ist.
2. Darunter steht, wie lange es mindestens dauert. Drücke „Lesen starten“.

Der Harvester liest langsam, damit die Website nicht überlastet wird. Auf dem Reiter
„Vorgänge“ der Quelle siehst du, wie weit er ist. Dort kannst du auch anhalten, fortsetzen und abbrechen.
Die Vorgänge aller Quellen stehen im Menü unter „Warteschlange“.

### 5. Datei herunterladen

1. Öffne „Ergebnisse“. Wähle unter der Liste bei „Herunterladen“ ein Format.
2. Drücke „Datei erstellen“. Bei vielen Seiten dauert das einen Moment.
3. Drücke „Herunterladen“.

| Format | Wofür |
|---|---|
| Tabelle für Excel (CSV) | Zum Ansehen, Sortieren und Weitergeben |
| Daten für Programme (JSON) | Alles in einer Datei, für eigene Programme |
| Daten, eine Zeile pro Seite (JSONL) | Dasselbe für sehr viele Seiten |
| Eine Textdatei pro Seite (ZIP) | Zum Lesen der Texte, mit einer Datei für alle Angaben |

In der Tabelle für Excel stehen von jeder Seite die Adresse, der Titel und die Metadaten, und am Ende, wann sie
gelesen wurde und was sich geändert hat. Die Texte fehlen, weil lange in Excel nicht in ein Feld passen; setz den
Haken bei „Auch der Text der Seiten“, wenn du sie trotzdem willst. Ein anderes Programm wählt unter „Weitere
Einstellungen“ „Technische Namen“: Dann hat die Tabelle alle Spalten. Die anderen Formate enthalten die Texte,
solange der Haken bei „Mit dem Text der Seiten“ gesetzt ist.

Fertige Dateien werden nach 30 Tagen gelöscht. Die Ergebnisse bleiben, du kannst also jederzeit eine neue Datei
erstellen. Erstellst du eine, während noch gelesen wird, steht es dabei: Diese Seiten fehlen darin.

In einer Tabelle hat jede Spalte einen eigenen Namen. Hätten zwei denselben, bekommt die zweite eine
Nummer: Heißt mit technischen Namen ein Feld „title“ wie eine Spalte des Harvesters, steht es in der Spalte „title 2“.

Werden gerade noch Metadaten berechnet, wartet die Datei darauf, höchstens 10 Minuten. Dauert es
länger, entsteht sie trotzdem, und daneben steht, wie viele Seiten noch nicht fertig waren.

Öffne eine Tabelle für Excel nur mit dem Trennzeichen, das du unter „Weitere Einstellungen“ gewählt
hast. Nur damit ist sicher, dass Excel nichts aus fremden Seiten als Formel ausführt. Ein englisches Excel
braucht das Komma, ein deutsches das Semikolon; das zur Sprache deiner Seiten ist schon gewählt. Steht alles in einer Spalte oder sehen Umlaute seltsam aus, hilft
[Hilfe](help.md#ergebnisse-und-dateien).

Die Website ändert sich später? Dann drücke „Aktualisieren“, oder lass das den Harvester von selbst
machen: [Quellen aktuell halten](updates.md).

### Nur was sich geändert hat

Hast du schon eine Datei, brauchst du oft nur das Neue. Öffne „Weitere Einstellungen“ und wähle bei
„Alle Seiten oder nur Änderungen?“ entweder „Geändert seit der letzten Datei“ oder „Geändert seit einem
bestimmten Tag“. In der Datei stehen dann die Seiten, die seitdem neu oder geändert sind oder deren
Metadaten sich geändert haben. Der Tag beginnt um Mitternacht in der Zeitzone des Harvesters
(`TIME_ZONE`, ohne Einstellung die von Berlin).

Auch in einer Datei mit allen Seiten fehlen die, die es nicht mehr gibt, außer du verlangst sie.

Setze den Haken bei „Mit Seiten, die es nicht mehr gibt“, wenn ein anderes Programm auch diese löschen
soll. Sie haben in der Datei den Status `gone`. In einer Datei mit Änderungen stehen dann auch die
Seiten, die du abgewählt hast, mit dem Status `deselected` und ohne ihren Text. Eine Tabelle ohne technische
Namen sagt es in Worten: „Nicht mehr auf der Website“ und „Nicht ausgewählt“.

### Feste Links für andere Programme

Eine Suche oder eine andere Website kann sich die Daten selbst holen, immer unter derselben Adresse.

1. Öffne bei der Quelle „Ergebnisse“ und dann „Feste Links“.
2. Sag, für wen der Link ist, wähle das Format und drücke „Link erstellen“.
3. Kopiere die Adresse sofort. Du siehst sie nur dieses eine Mal.

Wer die Adresse hat, kann die Daten ohne Anmeldung lesen. Behandle sie darum wie ein Passwort. Ist sie in
falsche Hände geraten, drücke beim Link „Abschalten“: Ab dann geht die Adresse nicht mehr. Wird eine
Quelle mit einer Vereinbarung gelesen, erstellen nur Admins ihre Links und schalten sie ab. Links von
vorher gehen nicht mehr, sobald die Vereinbarung eingetragen ist. Ein Admin schaltet sie unter „Feste
Links“ wieder ein, wenn der Empfänger die Texte haben darf.

Steht vor dem Harvester ein Server wie Traefik, schreibt er die aufgerufenen Adressen vielleicht in sein
eigenes Protokoll. Im Protokoll des Harvesters stehen sie nicht.

Für alle, die das Programm schreiben:

- Die Daten erneuern sich von selbst, höchstens alle 10 Minuten. Solange die erste Datei entsteht, ist die
  Antwort 503 mit `Retry-After`.
- Nur Änderungen: Hänge `?since=2026-12-01` an die Adresse an, oder einen Zeitpunkt wie
  `?since=2026-12-01T08:00:00Z`. Nimm für das nächste Mal den Zeitpunkt aus dem Header `Last-Modified`
  dieser Antwort, nicht deine eigene Uhr.
- In den Änderungen sagt `status`, was zu tun ist. `gone` (die Seite gibt es nicht mehr) und `deselected`
  (sie wurde abgewählt): Lösche sie. `new` und `changed`: Speichere sie. Auch eine Seite, die wieder da
  ist oder wieder ausgewählt wurde, ist `changed`. So stimmen deine Daten, ohne dass du alles neu holst.
- Ein Tag in `since` beginnt um Mitternacht UTC.
- Schicke `If-None-Match` oder `If-Modified-Since` mit, dann kommen unveränderte Daten nicht noch einmal
  (304). Erlaubt sind 60 Abrufe pro Minute und Link.

## Zahlen einer Quelle

Der Reiter „Statistik“ einer Quelle zeigt, wie viele Seiten gelesen wurden und warum manche nicht, wie oft
jedes Feld gefüllt ist und von wem, und was die KI gekostet hat. Unter „Was in den Feldern steht“ siehst
du die häufigsten Werte jedes Felds mit einer Auswahlliste, etwa der Fächer. Ein Klick auf ein Feld klappt
sie auf. Dasselbe für alles findest du unter
„Quellen“, „Statistik aller Quellen“. Bei sehr vielen Seiten dauert das Zählen einen Moment. Solche Zahlen
bleiben 10 Minuten stehen, und darunter steht, wann gezählt wurde. Die Seiten pro Tag und pro Worker sind
die der letzten 30 Tage. Löscht dein Harvester die Listen alter Vorgänge früher (`KEEP_TASKS_DAYS`), steht
dort, ab welchem Tag er zählt.

## Vorschaubilder

Viele Seiten nennen selbst ein Bild, das zu ihnen passt. Nennt eine Seite keins, macht ein Worker ein
Bildschirmfoto von ihr. Dafür öffnet er die Seite noch einmal. Lesen geht vor: Solange Seiten darauf
warten, gibt es nur wenige Bildschirmfotos oder keine. Was du willst, wählst du beim Start oder in den
Einstellungen der Quelle unter „Weitere Einstellungen“:

- Das Bild der Seite, sonst ein Bildschirmfoto: für neue Quellen schon gewählt.
- Immer ein Bildschirmfoto: Jede Seite wird zweimal geöffnet, darum dauert es länger.
- Nur das Bild der Seite: Seiten ohne Bild bleiben ohne.
- Keins.

Unter „Ergebnisse“ stehen kleine Bilder in der Liste. Ein Bild der Seite liegt auf einer fremden
Website, darum siehst du dort nur ein Zeichen, das zum Bild führt. Ganz unten steht, wie viel Platz die
Bildschirmfotos brauchen und ob welche fehlen. „Fehlende Vorschaubilder erstellen“ holt sie nach,
zum Beispiel wenn du die Einstellung nach dem Lesen geändert hast.

Willst du keine mehr, kannst du dort auch die alten löschen. Ihre Adressen in Dateien, die du
weitergegeben hast, zeigen dann nichts mehr. Macht die Quelle später wieder Bildschirmfotos, bekommen
die neuen dieselben Adressen.

In deinen Dateien steht die Adresse des Bildes. Bildschirmfotos kann dort jeder öffnen, der die Adresse
kennt. Nimm den Haken bei „Bildschirmfotos sind ohne Anmeldung zu sehen“ heraus, wenn du das nicht
willst. Wer eins schon geöffnet hat, sieht es vielleicht noch bis zu einem Tag lang, denn so lange
heben Browser Bilder auf. Die ZIP-Datei enthält die Bildschirmfotos selbst.

## Eine Liste lesen

Hast du die Adressen schon, brauchst du keine Suche.

1. Öffne „Quellen“, „Neue Quelle“ und dann „Eine Liste“.
2. Füge die Adressen ein, eine pro Zeile, oder Zeilen, die du aus Excel kopiert hast. Oder wähle eine
   Datei: Excel (xlsx), CSV, TXT oder JSON.
3. Prüfe auf der nächsten Seite, in welcher Spalte die Adressen stehen, und drücke „Seiten
   übernehmen“.
4. Weiter geht es wie oben mit „Metadaten wählen“. Dort sagst du auch, welche Spalte in welches Feld
   gehört. Heißt eine Spalte wie ein Feld, ist das schon erledigt.

Alle Seiten der Liste sind gleich ausgewählt. Andere Spalten, zum Beispiel ein Fach, stehen am Ende
auch in der fertigen Datei. Hast du später eine neue Fassung, drücke bei der Quelle „Neue Liste
hochladen“.

Zeilen ohne gültige Adresse fehlen. Der Harvester nennt dann die Nummern der ersten zehn. Zeigt eine Zelle in
Excel ein Wort und führt zu einer Seite, zählt die Adresse dieser Seite. In einer JSON-Datei muss die Liste
ganz oben stehen oder eine Ebene darunter, zum Beispiel in `{"seiten": [ … ]}`.

## Im ganzen Netz suchen

Willst du zu einem Thema Seiten von vielen Websites sammeln, leg eine Suche an. Dafür braucht
mindestens ein Worker eine Suchmaschine. Fehlt sie, steht das da, wo du die Suche anlegen würdest. Ein Admin findet
dann Hilfe unter [Im Netz suchen](workers.md#im-netz-suchen).

1. Öffne „Quellen“, „Neue Quelle“ und dann „Eine Suche im Netz“.
2. Schreibe, wonach du suchst, eine Suche pro Zeile, und drücke „Suchen“.
3. Sieh dir die Treffer an und setze Haken bei denen, die du lesen willst. Weiter geht es wie oben mit
   „Metadaten wählen“.

Sind Treffer gelesen, drücke später auf „Aktualisieren“, oder richte einen
[Zeitplan](updates.md) ein: Dann kommen nur Treffer dazu, die du noch nicht hast. Was du abgewählt hast,
kommt nicht wieder. Eine Suche bringt höchstens 50 neue Treffer.

- Bringt eine Website nur Unpassendes, drücke auf ihren Namen und dann auf „Diese Domain nie“. In den
  Einstellungen kannst du das zurücknehmen. Die Treffer von vorher bleiben dabei abgewählt.
- Bringt sie immer wieder Gutes, drücke auf ihren Namen und dann auf „Als eigene Quelle anlegen“. So
  bekommst du alle ihre Seiten.
- Unter „Weitere Einstellungen“ legst du fest, wie neu die Treffer sein sollen, in welcher Sprache und
  wie viele es höchstens sind. Dort lässt du auch alle neuen Treffer gleich auswählen, oder nur die, die
  nach Meinung der KI passen. Die übrigen bleiben offen, und du entscheidest.

Viele Treffer haben kein Datum. Wählst du einen Zeitraum, können darum auch ältere Seiten dabei sein.

## Wenn etwas nicht klappt

| Was du siehst | Was du tun kannst |
|---|---|
| Die Suche hat nicht geklappt | Der Satz daneben sagt, warum. Oft hilft eine Liste mit den Adressen |
| Vielleicht antwortet die Website nur unter http:// | Drücke „Mit http:// suchen“ |
| Die Website hat vielleicht noch mehr Seiten | Lege die fehlenden Seiten als Liste an, oder erhöhe die Obergrenze in den Einstellungen der Quelle. Auch der Worker hat eine; die ändert, wer ihn betreibt (`SITE_MAX_PAGES`) |
| Es fehlen Seiten | Trage in den Einstellungen Übersichtsseiten ein, also Seiten mit vielen Links, und suche noch einmal |
| Seiten wurden nicht gelesen | Wähle rechts unter „Zeigen“ „Lesen nicht geklappt“: Bei jeder Seite steht der Grund. Der Knopf oben versucht sie noch einmal |
| Nicht aktuell | Das letzte Lesen dieser Seite hat nicht geklappt. Der frühere Text ist noch da |
| Alles wartet | Kein Worker ist bereit. Sag einem Admin Bescheid: [Was auf der Karte steht](workers.md#was-auf-der-karte-steht) |

## Wenn eine Website keine Programme will

Viele Websites legen fest, was Programme lesen dürfen. Daran hält sich der Harvester. Hast du eine
Vereinbarung mit den Betreibern, kann ein Admin in den Einstellungen der Quelle unter „Weitere
Einstellungen“ die „Volle Erschließung“ einschalten. Dabei schreibt er auf, wer wann zugestimmt hat. Was der
Worker dafür braucht, steht in [Vereinbarungen mit einer Website](workers.md#vereinbarungen-mit-einer-website).

Danach können nur noch Admins diese Quelle ändern oder löschen und eine neue Liste hochladen. Alle
anderen können weiter suchen, Seiten auswählen und das Lesen starten.

Schaltet ein Admin sie wieder aus, hält sich alles, was noch offen ist, sofort an die Regeln der Website.

## Eine Quelle löschen

Öffne die Quelle, dann „Einstellungen“, und drücke „Quelle löschen“. Alle Seiten, Ergebnisse und
Dateien dieser Quelle sind dann weg. Lade vorher herunter, was du noch brauchst.
