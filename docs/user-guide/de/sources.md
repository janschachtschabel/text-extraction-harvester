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

## Einmal oder immer wieder?

- **Ein Auftrag** wird einmal gelesen. Du lädst die Texte herunter, und das war es. Aufträge findest du unter
  „Aufträge“.
- **Eine Quelle** ist eine Website oder eine Liste, die du immer wieder liest und [aktuell hältst](updates.md). Du findest
  sie unter „Quellen“.

Du musst dir nicht sicher sein. Aus einem Auftrag wird später mit „Aktuell halten“ eine Quelle. In den Einstellungen
einer Quelle machst du daraus wieder einen Auftrag.

## Eine Liste einmal lesen

Du hast eine Datei mit Adressen und willst die Texte dieser Seiten.

1. Drücke auf der Startseite „Liste einmal lesen“.
2. Wähle die Datei: Excel (xlsx), CSV, TXT oder JSON. Oder füge die Adressen ein, eine pro Zeile.
3. Drücke „Lesen“. Die Spalte mit den Adressen findet der Harvester selbst und fragt nur, wenn er sie nicht wissen kann.
4. Drücke unter „Herunterladen“, was du willst. Das geht auch schon, während noch Seiten gelesen werden.

![Die Seite Neuer Auftrag: links ein Feld mit vier eingefügten Adressen und die Wahl einer Datei, rechts das Format der Texte und was du brauchst, darunter der Knopf Lesen](../images/de/new-order.webp)

| Knopf | Was du bekommst |
|---|---|
| Eine Datei je Seite (ZIP) | Ein Ordner mit einer Textdatei für jede Seite |
| Alles in einer Datei | Alle Texte untereinander |
| Tabelle (CSV) | Eine Tabelle für Excel, eine Zeile je Seite, mit dem Text |
| JSON | Dasselbe für Programme |

Vor dem Lesen wählst du zwischen Markdown, das Überschriften, Listen und Links behält, und nur Text. Hast du Markdown
gelesen, kannst du trotzdem nur Text herunterladen. „Nur die Texte“ ist schon gewählt. Willst du auch Angaben wie Titel,
Autor oder Lizenz, nimm „Auch Metadaten“; dann [wählst du ein Set](metadata.md#ein-set-wählen), bevor das Lesen
beginnt.

Auch eine ganze Website oder einen Bereich kannst du einmal lesen: Drücke bei „Neuer Auftrag“ den Link unter dem
Formular, und weiter geht es wie bei [Eine Website lesen](#eine-website-lesen).

## Eine Quelle wiederfinden

Unter „Quellen“ stehen oben die, die dich brauchen, zum Beispiel weil du noch Seiten auswählen musst.
Danach kommen die, bei denen zuletzt etwas passiert ist. Such nach dem Namen oder der Adresse, oder
lass dir nur zeigen, was dich braucht, was läuft oder was fertig ist. Auf dem Handy findest du das
unter „Filtern“.

## Eine Website lesen

### 1. Sagen, was du haben möchtest

1. Öffne „Quellen“ und drücke „Neue Quelle“.
2. Wähle unter „Was möchtest du haben?“ eine der vier Antworten.
3. Gib die Adresse der Website ein, zum Beispiel `www.example.org`, und drücke „Seiten suchen“.

![Die Seite Neue Quelle: vier Möglichkeiten von der ganzen Website bis zur Liste mit Adressen; gewählt sind einzelne Seiten zu einem Thema, mit Feldern für die Adresse, das Thema und was du brauchst](../images/de/new-source.webp)

| Auswahl | Was passiert |
|---|---|
| Ganze Website | Der Harvester sucht alle Seiten, und dann wählst du aus |
| Ein Bereich | Er nimmt nur, was unter der Adresse liegt, zum Beispiel `www.example.org/blog/` |
| Einzelne Seiten zu einem Thema | Er sucht auf dieser Website nach deinen Stichwörtern und geht nicht alles durch |
| Ich habe die Adressen | Du fügst sie ein oder lädst eine Datei hoch: [Eine Liste lesen](#eine-liste-lesen) |

Ist eine KI verbunden, gibt es auch das Feld „Was brauchst du?“. Du kannst es leer lassen. Die KI richtet sich danach,
wenn sie dir beim Auswählen hilft.

Je nach Größe der Website dauert die Suche Sekunden bis Minuten. Du musst nicht warten: Sie geht auch weiter, wenn du
die Seite verlässt. Du kannst schon auswählen, während sie läuft, oder „Stoppen“ drücken. Was gefunden ist, bleibt.

#### Einzelne Seiten zu einem Thema

Das ist gut, wenn du von einer großen Website nur wenige Seiten brauchst. Schreib unter „Zu welchem Thema?“ ein oder
mehrere Stichwörter, mit Komma dazwischen. Dafür muss mindestens ein Worker im Internet suchen können. Kann es keiner,
steht das dort, und ein Admin liest auch, [wie man es einschaltet](workers.md#im-netz-suchen).

Was sie findet, ist gleich ausgewählt, und du kannst mit dem Lesen anfangen. Nimm wieder heraus, was nicht passt. Wird
die Quelle später aktualisiert, werden auch neue Seiten zum Thema ohne Frage gelesen.

Ist zu wenig dabei? Unter den Seiten stehen die Stichwörter. Ändere sie und drücke „Suchen“, oder drücke „Doch die ganze
Website“. Dann entsteht eine neue Quelle mit allen Seiten, und die mit dem Thema bleibt. Eine Suchmaschine kennt nicht
jede Seite. Brauchst du alle, nimm die ganze Website oder einen Bereich.

### 2. Seiten auswählen

Links siehst du die Bereiche der Website, rechts die Seiten darin.

- Setze Haken bei allem, was du lesen willst. Ein Haken gilt auch für alles darunter.
- „Alle auswählen“ und „Alle abwählen“ stehen über den Bereichen. Daneben siehst du, wie viele Seiten ausgewählt
  sind.
- „Nur diese“ bei einem Bereich wählt diesen Bereich aus und lässt alles andere weg.
- Öffne einen Bereich mit dem kleinen Pfeil und nimm darin wieder heraus, was nicht passt.
- Hat die Website viele Bereiche, such einen über seinen Namen. „Gezeigte auswählen“ gilt dann nur für das, was
  du siehst. „Weitere … anzeigen“ holt die übrigen.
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

1. Drücke „Die KI Seiten vorschlagen lassen“, schreib, was du haben möchtest, zum Beispiel „Alle Artikel“, und
   drücke „Seiten vorschlagen lassen“.
2. Du siehst die Bereiche der Website mit Haken und bei jedem den Grund. Wo die KI unsicher ist, steht ein
   Fragezeichen, und zwar ganz oben.
   Drücke auf die Zahl hinter einem Bereich, um seine Seiten zu sehen.
3. Ändere die Haken, wie du magst. „Alle auswählen“, „Alle abwählen“ und „Nur diese“ gibt es auch hier.
4. Drücke oben „Auswahl übernehmen“. Vorher ändert sich nichts, und was du von Hand angehakt hast, bleibt.

Solange der Vorschlag offen ist, stehen die übrigen Seiten darunter, unter „Alle Seiten selbst durchsehen“.

Hast du schon Seiten ausgewählt, sucht „Unpassende suchen“ darunter die, die nicht dazugehören. Daneben steht,
was das höchstens kostet und an welche Adresse die Titel gehen.

### 3. Metadaten wählen

1. Drücke „Weiter mit … Seiten“. Brauchst du nur die Texte, wähle „Nur die Texte“ und drücke „Weiter“; das war alles.
2. Wähle ein Set. Es legt fest, was du über jede Seite erfährst. Das mit der Marke „Standard“ ist
   schon gewählt und reicht für den Anfang.
3. Wähle, woher die Angaben kommen: nur von den Seiten, über Regeln für diese Website oder von einer KI.
4. Drücke „Weiter“. Alles Übrige auf dieser Seite kannst du auslassen und später nachholen.

Mehr dazu steht in der Anleitung [Metadaten](metadata.md).

### 4. Lesen starten

1. Wähle, wie der Text aussehen soll. Im Zweifel lässt du alles, wie es ist.
2. Wähle, wie oft die Quelle aktualisiert wird, oder lass es bei nie.
3. Darunter steht, wie lange es mindestens dauert. Drücke „Lesen starten“.

Der Harvester liest langsam, damit die Website nicht überlastet wird. Oben bei der Quelle siehst du, wie weit er ist,
mit den Knöpfen „Anhalten“ und „Stoppen“. Mehr steht in
[Vorgänge ansehen, anhalten und stoppen](#vorgänge-ansehen-anhalten-und-stoppen).

### 5. Datei herunterladen

1. Öffne „Ergebnisse“, drücke über der Liste „Herunterladen“ und wähle ein Format.
2. Drücke „Datei erstellen“. Bei vielen Seiten dauert das einen Moment.
3. Drücke bei der Datei „Herunterladen“.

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

## Vorgänge ansehen, anhalten und stoppen

Alles, was der Harvester für dich tut, ist ein Vorgang: Seiten suchen, lesen, aktualisieren, mit KI Seiten auswählen und
mit KI Metadaten füllen. Im Menü unter „Vorgänge“ stehen die von allen Quellen in zwei Teilen: oben, was läuft oder
wartet, darunter, was zu Ende ist. Jeder Teil sagt, wie viele es sind, und hat seine eigenen Knöpfe. Die Startseite zeigt, was gerade läuft, und der Reiter „Vorgänge“ einer Quelle nur ihre eigenen.

![Die Seite Vorgänge: oben drei laufende mit ihrem Fortschritt und den Knöpfen Anhalten und Stoppen, darunter vier beendete mit dem Knopf Löschen](../images/de/jobs.webp)

- **Anhalten:** Das Lesen und das Füllen der Metadaten warten, bis jemand „Weiter“ drückt.
- **Stoppen:** Der Vorgang ist zu Ende. Was schon gefunden und gelesen ist, bleibt. Den Rest kannst du später lesen.
- **Alle stoppen:** Das steht am oberen Teil, wenn mehr als ein Vorgang läuft oder wartet. Es beendet auch
  Vorgänge, die andere begonnen haben, darum fragt es vorher nach.
- **Löschen:** Das steht bei jedem Vorgang, der zu Ende ist, und fragt vorher nach. Es nimmt nur den Eintrag aus der Liste, für alle. Gelesene
  Seiten bleiben, ebenso Metadaten, Berichte, Statistik und Kosten. Versucht jemand Seiten daraus noch einmal, steht der
  Vorgang wieder da.
- **Beendete löschen:** Das steht am unteren Teil, wenn mehr als ein Vorgang zu Ende ist. Es fragt vorher nach und sagt,
  wie viele es sind. Was läuft oder wartet, bleibt immer stehen.
- **Einzelheiten:** Du siehst, wie viele Seiten gelesen sind und warum manche nicht, und kannst diese noch einmal
  versuchen.

Wartet ein Vorgang, steht der Grund dabei. Suchst du eine bestimmte Seite, drücke am Ende der Liste „Einzelne Seiten
suchen“.

### Worker auswählen

Sind mehrere Worker verbunden, arbeiten alle für jede Quelle. Ein Admin kann für eine Quelle einige davon auswählen: beim
Vorgang in der Spalte „Worker“ oder in den Einstellungen der Quelle unter „Worker für diese Quelle“. Das gilt sofort, auch
für laufende Vorgänge. Kann keiner der ausgewählten Worker, wartet der Vorgang und sagt es.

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

So entsteht eine Quelle, die du später aktualisieren kannst. Für ein einziges Mal nimm
[Eine Liste einmal lesen](#eine-liste-einmal-lesen).

1. Öffne „Quellen“, drücke „Neue Quelle“ und wähle „Ich habe die Adressen“.
2. Füge die Adressen ein, eine pro Zeile, oder Zeilen, die du aus Excel kopiert hast. Oder wähle eine
   Datei: Excel (xlsx), CSV, TXT oder JSON. Drücke „Weiter“.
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

Willst du zu einem Thema Seiten von vielen Websites sammeln, leg eine Suche an. Für die Seiten einer einzigen Website
nimm [Einzelne Seiten zu einem Thema](#einzelne-seiten-zu-einem-thema). Dafür braucht
mindestens ein Worker eine Suchmaschine. Fehlt sie, steht das da, wo du die Suche anlegen würdest. Ein Admin findet
dann Hilfe unter [Im Netz suchen](workers.md#im-netz-suchen).

1. Öffne „Quellen“, drücke „Neue Quelle“ und öffne unten auf der Seite „Eine Suche im Netz“.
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

Öffne die Quelle, dann „Einstellungen“, und drücke ganz unten „Quelle löschen“. Alle Seiten, Ergebnisse und
Dateien dieser Quelle sind dann weg. Lade vorher herunter, was du noch brauchst.
