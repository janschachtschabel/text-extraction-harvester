# Im Chat sagen, was du willst

English: [Say what you want in the chat](../en/chat.md)

Im Chat schreibst du in einem Satz, was du haben möchtest. Künstliche Intelligenz (KI) sieht sich die
Website an und schlägt den nächsten Schritt vor. Du drückst auf einen Knopf, und es ist erledigt. Alles
geht auch ohne den Chat; er spart dir nur den Weg durch die Seiten.

Dafür braucht der Harvester eine KI. Ein Admin [verbindet sie](llm.md#eine-ki-verbinden), einmal für alle.
Solange es keine gibt, siehst du den Chat nicht; Admins sehen auf der Startseite „Chat einrichten“.

Zum Lesen braucht er auch einen [Worker](workers.md). Geht etwas nicht weiter, sieh in die [Hilfe](help.md).

## Vom Satz zu den Texten

1. Schreib auf der Startseite, was du willst, zum Beispiel „Erschließe alle Artikel von www.example.org“.
2. Eine Karte mit der Adresse erscheint. Ist es die richtige? Dann drücke „Quelle anlegen“.
3. Der Harvester sucht die Seiten, und die KI prüft, welche davon passen. Das kann ein paar Minuten dauern.
   Du musst nicht warten: Es geht auch weiter, wenn du die Seite verlässt.
4. Eine Karte zeigt, welche Bereiche der Website dabei sind und welche nicht. Ändere, was nicht stimmt, und
   drücke „Übernehmen“.
5. Schreib „Fang an“. Du bekommst eine Karte, die das Lesen startet. Die Quelle hat das Standard-Set für die
   Metadaten; willst du ein anderes, nenne es, zum Beispiel „Nimm das Set Rezepte und fang an“. Dann kommt zuerst eine
   Karte für die Metadaten.
6. Ist alles gelesen, sagt es der Chat. Drücke „Ergebnisse ansehen“. Dort findest du die Texte und kannst sie als
   Datei herunterladen. Hast du vorher gesagt, welche Datei du willst, etwa „und danach als Tabelle für Excel“?
   Dann steht gleich ein Knopf da, der sie erstellt. Es gibt Tabellen (CSV), Daten für Programme (JSON) und eine
   Textdatei pro Seite (ZIP), aber kein Word und kein PDF.

## Karten

Die KI kann selbst nichts ändern. Sie macht einen Vorschlag, und eine Karte zeigt ihn dir. Nur dein Druck
auf den Knopf zählt. „Verwerfen“ nimmt einen Vorschlag weg.

| Karte | Was der Knopf macht |
|---|---|
| Seiten | Er setzt die Haken so, wie die Karte sie zeigt. Was du vorher von Hand entschieden hast, bleibt |
| Neue Quelle | Er legt die Quelle an und sucht ihre Seiten. Gelesen wird noch nichts |
| Metadaten | Er ändert das Set, die Inhaltsart oder die Grenze für die KI |
| Neues Metadaten-Set | Er legt das Set an. Danach kannst du es im Editor anpassen |
| Einstellungen | Er ändert zum Beispiel den Zeitplan oder das Tempo |
| Lesen | Er startet das Lesen. Auf der Karte steht, wie lange es dauert und was es kostet |

Jede Karte hat einen Link zu der Seite, auf der du dasselbe selbst machen kannst. Hat sich in der
Zwischenzeit etwas geändert, kann eine Karte veraltet sein. Dann steht das da, und bei manchen hilft
„Auf den neuen Stand bringen“.

Steht auf einer Karte, dass die Adresse nicht von dir kommt, sieh sie dir genau an. Vielleicht hat die KI
sie auf irgendeiner Website gelesen.

## Zehn Beispiele

Schreib, wie du magst. Diese Sätze zeigen, was geht:

- „Erschließe alle Artikel von www.example.org“
- „Suche im Netz nach Arbeitsblättern zur Bruchrechnung“
- „Nur die Rezepte, keine Übersichten“
- „Welche Bereiche hat diese Website?“
- „Finde unpassende Seiten in der Auswahl“
- „Erstelle ein Metadaten-Set für Rezepte mit Kochzeit und Schwierigkeit“
- „Lass die KI leere Felder füllen, für höchstens 2 Dollar“
- „Aktualisiere die Quelle jeden Montag um 3 Uhr“
- „Warum sind Seiten fehlgeschlagen?“
- „Welche Quellen brauchen etwas von mir?“

## Neben den Seiten

Jede Quelle hat den Reiter „Chat“. Auf einem breiten Bildschirm stehen links die Seiten und rechts der
Chat: Du siehst gleich, was eine Karte ändert. Auf dem Handy steht der Chat allein, und ein Link führt zu den Seiten.

Eine Quelle öffnet den Chat, den du zuletzt benutzt hast. „Neuer Chat“ beginnt einen anderen, und die
älteren stehen darunter. Alle deine Chats findest du oben unter „Chat“.

## Was der Chat nicht kann

- Er löscht nichts und setzt nichts zurück.
- Er ändert keine Nutzer, Worker, Vereinbarungen, festen Links und nicht die Verbindung zur KI.
- Er korrigiert keine einzelnen Werte. Das machst du beim Ergebnis.
- Er kann keine Auswahllisten anlegen, zum Beispiel eine Liste von Fächern.

Bittest du ihn trotzdem darum, sagt er dir, auf welcher Seite es geht. Die KI kann sich irren. Sieh dir
darum die Karte an, bevor du drückst, vor allem die Zahlen.

## Was an die KI geht

Unter dem Chat steht, an welche Adresse die Texte gehen. Dorthin gehen:

- deine Nachrichten und die bisherigen Antworten,
- Titel, Adressen und kurze Auszüge von Seiten, und der Anfang einer Seite, wenn die KI sie sich ansieht,
- Namen und Zahlen deiner Quellen und Metadaten-Sets.

Schreib nichts, was dort nicht hin darf, zum Beispiel Passwörter oder Daten über Menschen. Sucht die KI im
Netz, gehen die Suchwörter an Suchmaschinen. Bei einer Quelle mit einer Vereinbarung macht sie das nicht.

Nur du siehst deine Chats, auch Admins sehen sie nicht. „Löschen“ entfernt einen Chat mit seinen offenen
Vorschlägen. Was du übernommen hast, bleibt. In einer [Sicherung](install.md#sicherung) stecken die Chats
von allen. Wer die Datei hat, kann sie also lesen.

## Kosten

Unter dem Chat steht, was er bisher gekostet hat. Ein Chat darf 0,50 USD kosten. Danach hält er an und
fragt: Mit „Weitere 0,50 USD erlauben“ geht es weiter. Einmal alle Seiten zu prüfen, kostet davon höchstens
0,25 USD, meist unter 0,01 USD. Reicht die Grenze des Chats nicht für alle Seiten, erlaube mehr und drücke
„Weiter prüfen“.

Fehlen unter „KI“ die Preise des Modells, kennt der Harvester die Kosten nicht. Dann zählt er Tokens, also
Wortstücke: höchstens 1.000.000 für einen Chat und 500.000 für eine Prüfung.

Das Füllen der Felder kostet extra und hat eine [eigene Grenze](llm.md#kosten-und-grenze).

## Wenn etwas nicht klappt

| Was du siehst | Was du tun kannst |
|---|---|
| Es ist noch eine Antwort unterwegs | Warte kurz, oder drücke „Anhalten“ |
| Das waren schon viele Schritte | Drücke „Weitermachen“, oder sag genauer, was du willst |
| Zu einigen Seiten kam der Harvester nicht | Die Website war mit anderen Seiten beschäftigt. Drücke später „Weiter prüfen“, oder entscheide selbst |
| Es sind noch nicht alle Seiten geprüft | Drücke „Weiter prüfen“, oder entscheide den Rest selbst |
| Die Karte gilt nicht mehr | Seitdem hat sich etwas geändert. Bitte um einen neuen Vorschlag |
| Die Website war nicht erreichbar | Vielleicht antwortet sie nur unter http://. Drücke „Mit http:// suchen“; der Chat geht dann von selbst weiter |
| Statt des Feldes steht dort ein Satz | Die KI ist ausgeschaltet oder geht nicht. Deine alten Chats bleiben. Der Satz sagt, wer helfen kann |

## Für Admins: Ist mein Modell gut genug?

Modelle sind verschieden, und der Harvester ist bisher nur mit einem nachgeahmten geprüft. Miss deins darum,
bevor sich andere darauf verlassen, auch nach einem Wechsel. Du brauchst den [Quelltext](https://github.com/janschachtschabel/text-extraction-harvester)
und uv, und dein eigener Computer genügt:

```bash
LLM_KEY=... uv run python scripts/evaluate_selection.py --base-url https://api.openai.com/v1 --model gpt-6-luna --runs 3
LLM_KEY=... uv run python scripts/evaluate_selection.py --base-url https://api.openai.com/v1 --model gpt-6-luna --runs 1 --chat
```

Der erste Befehl lässt das Modell Seiten von erfundenen Websites auswählen und sagt, wie viele davon richtig
waren. Der zweite sagt dem Chat zwölf Sätze, auf Deutsch und auf Englisch, und zeigt, ob aus jedem die richtige
Karte wurde. Beide schicken nur erfundene Texte, aber der Anbieter berechnet sie.
