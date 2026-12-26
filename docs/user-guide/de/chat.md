# Im Chat sagen, was du willst

English: [Say what you want in the chat](../en/chat.md)

Im Chat schreibst du in einem Satz, was du haben möchtest. Künstliche Intelligenz (KI) sieht sich die
Website an und schlägt den nächsten Schritt vor. Du drückst auf einen Knopf, und es ist erledigt. Dafür musst
du den Chat nicht verlassen: Er bleibt neben deiner Arbeit stehen. Alles geht auch ohne ihn.

Dafür braucht der Harvester eine KI. Ein Admin [verbindet sie](llm.md#eine-ki-verbinden), einmal für alle.
Solange es keine gibt, siehst du den Chat nicht; Admins sehen auf der Startseite „Chat einrichten“.

Zum Lesen braucht er auch einen [Worker](workers.md). Geht etwas nicht weiter, sieh in die [Hilfe](help.md).

## Vom Satz zu den Texten

1. Schreib auf der Startseite, was du willst, zum Beispiel „Erschließe alle Artikel von www.example.org“.
2. Eine Karte mit der Adresse erscheint. Darauf steht auch, wie viel von der Website du bekommst: alles, einen
   Bereich oder einzelne Seiten zu einem Thema. Das kannst du auf der Karte ändern. Hast du nur eine Adresse
   genannt, fragt dich die KI einmal, was du möchtest. Der Knopf macht nur eine Liste der Adressen, gelesen wird noch
   nichts. Stimmt alles? Dann drücke „Quelle anlegen“.
3. Der Harvester sucht die Seiten, und die KI prüft, welche davon passen. Das kann ein paar Minuten dauern.
   Du musst nicht warten: Es geht auch weiter, wenn du die Seite verlässt. Seiten zu einem Thema sind gleich
   ausgewählt, dann fällt Schritt 4 weg.
4. Eine Karte sagt, wie viele Seiten passen. Neben dem Chat siehst du sie als Baum mit Haken und Gründen, und was
   unsicher ist, steht oben. Ändere, was nicht stimmt, und drücke „Auswahl übernehmen“.
5. Schreib „Fang an“. Du bekommst eine Karte, die das Lesen startet. Die Quelle hat das Standard-Set für die
   Metadaten; willst du ein anderes, nenne es, zum Beispiel „Nimm das Set Rezepte und fang an“. Dann kommt zuerst eine
   Karte für die Metadaten.
6. Ist alles gelesen, sagt es der Chat. Drücke „Ergebnisse ansehen“. Dort findest du die Texte und kannst sie als
   Datei herunterladen. Hast du vorher gesagt, welche Datei du willst, etwa „und danach als Tabelle für Excel“?
   Dann entsteht sie von selbst, sobald auch die KI die Felder gefüllt hat, und du drückst auf der Karte
   „Herunterladen“. Es gibt Tabellen (CSV), Daten für Programme (JSON), eine Textdatei pro Seite (ZIP) und alle Texte in einer Datei, aber kein
   Word und kein PDF.

![Links der Chat mit dem Wunsch nach allen Rezepten und einer Karte mit dem Knopf Auswahl übernehmen, rechts die vorgeschlagenen Seiten als Baum mit Haken und Gründen](../images/de/chat.webp)

## Karten

Die KI kann selbst nichts ändern. Sie macht einen Vorschlag, und eine Karte zeigt ihn dir. Nur dein Druck
auf den Knopf zählt. „Verwerfen“ nimmt einen Vorschlag weg.

| Karte | Was der Knopf macht |
|---|---|
| Seiten | Er setzt die Haken so, wie die Karte sie zeigt. Was du vorher von Hand entschieden hast, bleibt |
| Neue Quelle oder neuer Auftrag | Er legt die Quelle oder den [Auftrag](sources.md#einmal-oder-immer-wieder) an und sucht ihre Seiten, so viel, wie auf der Karte steht. Gelesen wird noch nichts |
| Metadaten | Er ändert das Set, die Inhaltsart oder die Grenze für die KI |
| Neues Metadaten-Set | Er legt das Set an. Danach kannst du es im Chat oder im Editor anpassen |
| Metadaten-Set ändern | Er fügt die Felder hinzu, die auf der Karte stehen, ändert oder entfernt sie. Auf der Karte steht, wie viele Quellen das Set benutzen. Eine Vorlage bleibt, wie sie ist, und du bekommst ein eigenes Set |
| Einstellungen | Er ändert zum Beispiel den Zeitplan oder das Tempo |
| Seiten lesen | Er startet das Lesen. Auf der Karte steht, wie lange es dauert und was es kostet |
| Stoppen oder Anhalten | Er stoppt, was für eine Quelle läuft, oder hält es an. Was schon gelesen ist, bleibt |
| Datei zum Herunterladen | Er erstellt die Datei. Ist sie fertig, steht „Herunterladen“ auf derselben Karte |

Jede Karte hat einen Link zu der Seite, auf der du dasselbe selbst machen kannst. Hat sich in der
Zwischenzeit etwas geändert, kann eine Karte veraltet sein. Dann steht das da, und bei manchen hilft
„Auf den neuen Stand bringen“.

Steht auf einer Karte, dass die Adresse nicht von dir kommt, sieh sie dir genau an. Vielleicht hat die KI
sie auf irgendeiner Website gelesen.

## Einmal oder aktuell

Schreibst du „Ich brauche die Texte von www.example.org“, schlägt der Chat einen Auftrag vor, der einmal gelesen wird.
Schreibst du „immer das Neueste“ oder „jede Woche“, schlägt er eine Quelle vor. Er fragt nur, wenn er es nicht erkennen
kann. Willst du nur Texte, sag es; dann geht es nicht um Metadaten. Hast du eine Liste mit Adressen, öffne „Aufträge“
und drücke „Neuer Auftrag“.

## Beispiele

Schreib, wie du magst. Diese Sätze zeigen, was geht:

- „Erschließe alle Artikel von www.example.org“
- „Suche im Netz nach Arbeitsblättern zur Bruchrechnung“
- „Nur die Rezepte, keine Übersichten“
- „Welche Bereiche hat diese Website?“
- „Finde unpassende Seiten in der Auswahl“
- „Hol die Seiten zu Optik und Linsen von www.example.org“
- „Erstelle ein Metadaten-Set für Rezepte mit Kochzeit und Schwierigkeit“
- „Nimm in das Set Rezepte ein Feld für die Zahl der Portionen auf“
- „Lass die KI leere Felder füllen, für höchstens 2 Dollar“
- „Aktualisiere die Quelle jeden Montag um 3 Uhr“
- „Stoppe das Lesen“
- „Mach daraus eine Tabelle für Excel“
- „Warum sind Seiten fehlgeschlagen?“
- „Welche Quellen brauchen etwas von mir?“

## Der Chat bleibt neben deiner Arbeit

Auf einem breiten Bildschirm steht der offene Chat als Spalte links, auf jeder Seite. Rechts arbeitest du weiter:
Du öffnest Quellen, wählst Seiten aus oder änderst ein Set. Der Chat bleibt, wo er ist, auch was du getippt und
noch nicht gesendet hast. Legt eine Karte eine Quelle oder ein Metadaten-Set an, öffnet sich daneben die Seite dazu.

- **Öffnen:** Drücke bei einer Quelle oben rechts auf „Chat“, am Handy unter „Mehr“. Der Chat dazu,
  den du zuletzt benutzt hast, geht auf.
  Alle deine Chats findest du im Menü unter „Chat“.
- **Einen anderen beginnen:** Drücke „Neuer Chat“. Unter „⋯“ gibt es auch „Neuer Chat zu dieser Quelle“.
- **Schließen:** Drücke auf das Kreuz oben am Chat. Du findest ihn im Menü unter „Chat“ wieder.

Auf dem Handy oder in einem schmalen Fenster hat der Chat eine eigene Seite. Solange einer offen ist, führt dich
„Zum Chat“ von jeder Seite dorthin und „Zurück“ wieder zurück.

## Was gerade läuft

Sucht oder liest der Harvester gerade Seiten für die Quelle des Chats, siehst du das im Chat, mit dem Fortschritt.
Steht die Seite dieser Quelle neben dem Chat, reicht dort eine Zeile.
„Stoppen“ beendet den Vorgang selbst. Das Lesen kannst du auch anhalten und später fortsetzen.

„Weiter chatten, Suche läuft weiter“ ist etwas anderes: Nur der Chat wartet dann nicht mehr, die Suche geht weiter. Alle Vorgänge
stehen im Menü unter „Vorgänge“: [Vorgänge ansehen, anhalten und stoppen](sources.md#vorgänge-ansehen-anhalten-und-stoppen).

Du musst nicht warten, bis die Suche fertig ist. Schreib schon jetzt, welche Seiten du willst: Die KI prüft sie, sobald
die Suche zu Ende ist. Das geht auch, wenn kein Worker im Internet suchen kann. Brauchst du die Suche im Internet doch,
sagt dir der Chat, woran es liegt, und Admins, [wie man sie einschaltet](workers.md#im-netz-suchen).

## Was der Chat nicht kann

- Er löscht keine Quellen, Sets oder Ergebnisse und setzt nichts zurück.
- Er ändert keine Nutzer, Worker, Vereinbarungen, festen Links und nicht die Verbindung zur KI.
- Er korrigiert keine einzelnen Werte. Das machst du beim Ergebnis.
- Er kann keine Auswahllisten anlegen, zum Beispiel eine Liste von Fächern.

Bittest du ihn trotzdem darum, sagt er dir, auf welcher Seite es geht, und bleibt daneben stehen. Die KI kann sich irren. Sieh dir
darum die Karte an, bevor du drückst, vor allem die Zahlen.

## Was an die KI geht

Unter dem Chat steht, an welche Adresse die Texte gehen. Dorthin gehen:

- deine Nachrichten und die bisherigen Antworten,
- Titel, Adressen und kurze Auszüge von Seiten, und der Anfang einer Seite, wenn die KI sie sich ansieht,
- Namen und Zahlen deiner Quellen und Metadaten-Sets.

Schreib nichts, was dort nicht hin darf, zum Beispiel Passwörter oder Daten über Menschen. Sucht die KI im
Netz, gehen die Suchwörter an Suchmaschinen. Bei einer Quelle mit einer Vereinbarung macht sie das nicht.

Nur du siehst deine Chats, auch Admins sehen sie nicht. In einer [Sicherung](install.md#sicherung) stecken die Chats
von allen. Wer die Datei hat, kann sie also lesen.

## Einen Chat löschen

Drücke in der Liste unter „Chat“ bei einem Chat „Löschen“, oder im offenen Chat unter „⋯“ „Chat löschen“. Der Chat ist
dann weg, mit seinen offenen Vorschlägen. Was du übernommen hast, bleibt, auch die Quelle.

Läuft für die Quelle des Chats noch etwas, wirst du danach gefragt. Der Haken bei „Laufende Vorgänge auch stoppen“ ist
schon gesetzt. Nimm ihn weg, wenn sie weiterlaufen sollen.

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
| Es ist noch eine Antwort unterwegs | Warte kurz, oder drücke darunter „Antwort abbrechen“ |
| Der Chat ist weg | Vielleicht ist er geschlossen. Öffne ihn im Menü unter „Chat“ |
| „Der Chat hat hier etwas geändert“ | Du hast auf der Seite neben dem Chat etwas eingegeben und nicht gespeichert. Speichere es, oder drücke „Neu laden, ohne sie zu speichern“ |
| Das waren schon viele Schritte | Drücke „Weitermachen“, oder sag genauer, was du willst |
| Zu einigen Seiten kam der Harvester nicht | Die Website war mit anderen Seiten beschäftigt. Drücke später „Weiter prüfen“, oder entscheide selbst |
| Es sind noch nicht alle Seiten geprüft | Drücke „Weiter prüfen“, oder entscheide den Rest selbst |
| Die Karte gilt nicht mehr | Seitdem hat sich etwas geändert. Bitte um einen neuen Vorschlag |
| Die Website war nicht erreichbar | Vielleicht antwortet sie nur unter http://. Drücke bei der Quelle „Mit http:// suchen“; der Chat geht dann von selbst weiter |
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
waren. Der zweite sagt dem Chat vierzehn Sätze, auf Deutsch und auf Englisch, und zeigt, ob aus jedem die richtige
Karte wurde. Beide schicken nur erfundene Texte, aber der Anbieter berechnet sie.
