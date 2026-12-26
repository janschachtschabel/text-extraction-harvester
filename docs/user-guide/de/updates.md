# Quellen aktuell halten

English: [Keep sources up to date](../en/updates.md)

Websites ändern sich. Eine Aktualisierung holt nach, was seit dem letzten Mal passiert ist, und sagt dir
genau, was neu, geändert oder verschwunden ist. Das geht auf Knopfdruck oder von selbst nach Zeitplan.

## Jetzt aktualisieren

Öffne die Quelle und drücke „Aktualisieren“. Den Knopf gibt es, sobald etwas gelesen ist. Der Harvester
macht dann das alles nacheinander:

1. Er sucht die Seiten der Website noch einmal. Bei einer Suche im Netz sucht er nach neuen Treffern, bei
   einer Liste entfällt dieser Schritt.
2. Er liest die Seiten, die neu sind oder sich geändert haben könnten. Sagt die Website selbst, dass eine
   Seite gleich geblieben ist, öffnet er sie nicht.
3. Er füllt leere Felder mit KI, wenn das für die Quelle eingeschaltet ist. Für unveränderte Seiten
   kostet das nichts.

Du musst nicht warten. Es kann immer nur eine Aktualisierung einer Quelle laufen, und mit „Stoppen“ beendest du
sie. Was bis dahin gelesen ist, bleibt.

## Von selbst aktualisieren

Eine neue Quelle fragt im letzten Schritt „Wie oft aktualisieren?“. Später änderst du es so:

1. Drücke oben bei der Quelle auf „Aktueller Datensatz“ und dann auf „Ändern“.
2. Wähle „Täglich“, „Wöchentlich“, „Monatlich“ oder „Jährlich“, dazu den Tag und die Uhrzeit.
3. Darunter siehst du, wann es das nächste Mal so weit ist. Drücke „Zeitplan speichern“.

Mit „Nie“ schaltest du den Zeitplan wieder ab. Jede Quelle beginnt mit „Nie“. Fehlt einem Monat der
gewählte Tag, gilt sein letzter.

Füllt KI die Felder der Quelle, steht dort auch, was das im Monat höchstens kostet, oder im Jahr, wenn sie jährlich
aktualisiert wird. Die Grenze, die du
bei den Metadaten gesetzt hast, gilt für jede Aktualisierung einzeln. Wählt die KI auch neue Treffer einer
Suche aus, ist das in derselben Summe: höchstens 0,25 USD je Aktualisierung. Bei den Metadaten steht
dasselbe. Fehlen die Preise des Modells, weiß niemand, was es kostet, und das steht an beiden Stellen.

War der Server zur vereinbarten Zeit aus, holt der Harvester die Aktualisierung nach, sobald er wieder
läuft, aber nur einmal. Hat eine Quelle eine Vereinbarung, ändern nur Admins ihren Zeitplan.

## Immer der aktuelle Datensatz

Unter „Aktueller Datensatz“ oben bei der Quelle steht das alles an einem Ort:

- wann sie zuletzt aktualisiert wurde und wann es das nächste Mal so weit ist,
- der Download von dem, was jetzt da ist,
- „Festen Link erstellen“: eine Adresse, die immer die neuesten Daten liefert, zum Beispiel an ein Programm.

## Aus einem Auftrag eine Quelle machen

Ein [Auftrag](sources.md#einmal-oder-immer-wieder) wird einmal gelesen und hat kein „Aktualisieren“. Sollen seine Daten
aktuell bleiben, drücke oben „Aktuell halten“ und wähle, wie oft. Ab dann steht er unter „Quellen“. Was gelesen ist,
bleibt. „Nicht mehr aktuell halten“ in den Einstellungen der Quelle macht daraus wieder einen Auftrag. Dann endet ihr
Zeitplan, und ihre festen Links ruhen.

## Was hat sich geändert?

Oben bei der Quelle steht das letzte Ergebnis in einer Zeile, zum Beispiel „Heute 6:00: 3 neu, 2 geändert,
1 verschwunden“. Drücke auf eine Zahl, um genau diese Seiten zu sehen. Auf dem Reiter „Vorgänge“ findest du
die früheren Aktualisierungen und das, was die letzte Suche nach Seiten gefunden hat.

| Was du siehst | Was es heißt |
|---|---|
| neu | Die Seite wurde zum ersten Mal gelesen |
| geändert | Der Text oder die Angaben der Seite sind anders als vorher |
| verschwunden | Die Seite gibt es nicht mehr, oder die Suche hat sie zweimal nacheinander nicht gefunden. Ihr Ergebnis bleibt erhalten |
| nicht gelesen | Das Lesen hat nicht geklappt. Der frühere Text ist noch da |
| zu entscheiden | Neue Seiten, die zu keinem deiner Haken passen. Du sagst, ob sie gelesen werden |

Bei jeder Seite steht unter „Verlauf“, was sich wann geändert hat, mit dem Wert vorher und danach. Unter
„Ergebnisse“ findest du bei „Weitere Filter“ alles, was sich seit einem Tag geändert hat. Werte, die du selbst korrigiert hast,
überschreibt keine Aktualisierung.

Die [Regeln](metadata.md#regeln-für-eine-website) einer Quelle gelten auch bei Aktualisierungen, ohne KI. Tauchen neue Wörter auf,
die in keiner Liste sind, oder findet eine Regel nichts mehr, steht das bei der Quelle.

## Neue Seiten, bei denen du entscheidest

Findet der Harvester neue Seiten in einem Bereich mit Haken, liest er sie gleich mit. Passt eine neue Seite
zu keinem deiner Haken, fragt er dich: „Neu, bitte entscheiden“. Das steht bei der Quelle und auf der
Startseite.

1. Drücke auf „Ansehen“.
2. Setze Haken bei dem, was du willst. „Alle … gezeigten auswählen“ und „Alle … gezeigten abwählen“ gelten für die
   ganze Liste.
3. Drücke „Lesen starten“, oder warte auf die nächste Aktualisierung.

Ist eine KI verbunden, geht „Seiten vorschlagen lassen“ auch bei diesen Seiten. Bei einer Suche im Netz kann die KI
die passenden neuen Treffer von selbst auswählen, siehe [Im ganzen Netz suchen](sources.md#im-ganzen-netz-suchen).

Was du abwählst, fragt der Harvester nicht noch einmal. Seiten, die schon bei der ersten Suche da waren und
keinen Haken bekommen haben, gelten nicht als neu.

## Die Startseite

Oben steht ein Feld. Ist eine KI verbunden, schreib hinein, was du willst, und im [Chat](chat.md) geht es weiter.
Daneben stehen zwei Wege ohne Chat: „Liste einmal lesen“ und „Quelle anlegen“. Ohne KI gibt es nur diese beiden.

Darunter antwortet die Startseite auf vier Fragen: Was läuft gerade? Was braucht dich? Was hat sich geändert? Was
kommt als Nächstes? Jeder Teil zeigt höchstens fünf Zeilen, auch bei sehr vielen Quellen. Was läuft, kannst du gleich
dort anhalten oder stoppen.

## Seltener gebraucht

Unter „Mehr“ oben bei der Quelle:

- „Alles neu lesen“ öffnet jede Seite, auch wenn die Website sagt, dass sich nichts geändert hat. Das hilft,
  wenn ihre Angaben nicht stimmen.
- „Nur neue Seiten suchen“ liest noch nichts. Du siehst zuerst, was dazugekommen ist.

## Wenn etwas nicht klappt

| Was du siehst | Was du tun kannst |
|---|---|
| Die letzte Aktualisierung hat nicht geklappt | Der Satz daneben sagt, warum. Deine Ergebnisse sind noch da. Drücke „Aktualisieren“, oder warte auf das nächste Mal |
| Die Aktualisierung wartet | Es laufen schon andere, oder die Quelle wird gerade gelesen. Sie beginnt von selbst |
| Die KI ist angehalten | Der Grund steht auf dem Reiter „Vorgänge“, meist ist es die Kostengrenze |
| Eine Seite gilt als geändert, sieht aber gleich aus | Sieh unter „Verlauf“ nach. Oft ist es ein Datum oder eine Zahl im Text |
