# Leere Felder mit KI füllen

English: [Fill empty fields with AI](../en/llm.md)

Viele Seiten sagen nicht, zu welchem Fach sie gehören oder worum es kurz gesagt geht. Künstliche
Intelligenz (KI) liest den Text der Seite und füllt solche Felder. Sie ist zuerst ausgeschaltet: Du
schaltest sie bei jeder Quelle selbst ein, denn sie kostet etwas.

## Eine KI verbinden

Das macht ein Admin, einmal für alle. Du brauchst einen Schlüssel von OpenAI oder von einem anderen
Anbieter mit der gleichen Schnittstelle. Auch ein eigener Server geht.

1. Öffne oben „KI“ und drücke „KI verbinden“.
2. Trage den Schlüssel ein. OpenAI und eins seiner Modelle sind schon eingetragen; bei einem anderen Anbieter
   oder Modell änderst du auch Adresse, Modell und Preise. Drücke „Verbindung prüfen“.
3. Klappt die Prüfung, drücke „Speichern“.

![Die Karte einer KI: ihre Adresse, ihr Modell, wofür sie benutzt wird und was sie gekostet hat](../images/de/ai.webp)

Die Preise des Modells stehen unter „Preise“. Prüfe sie beim Anbieter: Nur mit richtigen Preisen
stimmen die Schätzung und die Grenze.

Dieselbe KI antwortet auch im [Chat](chat.md) und schlägt Seiten vor. Hast du mehrere verbunden, wählst du,
welche was macht. Den Chat dürfen alle benutzen, die sich anmelden können. Ein Chat kostet höchstens 0,50 USD
und eine Prüfung der Seiten höchstens 0,25 USD, aber jeder kann in seinem Chat mehr erlauben. Eine Grenze für
alle Chats zusammen setzt du beim Anbieter. Willst du keinen Chat, drücke „Nicht für Chat und Auswahl benutzen“.

War die KI schon vor dem Chat verbunden, benutzt er sie erst, wenn du „Für Chat und Auswahl benutzen“ drückst.

## Einschalten

1. Wähle bei der Quelle unter „Metadaten“ ein Set mit Feldern für die KI, zum Beispiel „WLO Basis“ oder
   ein eigenes. „Nur Seitendaten“ hat keine.
2. Wähle „KI liest jede Seite“. Oder wähle „Regeln für diese Website“ und setze den Haken „KI füllt, was leer bleibt“:
   Dann füllt die KI nur, was die [Regeln](metadata.md#regeln-für-eine-website) nicht finden. Daneben steht, was es etwa kostet und an welche
   Adresse die Texte der Seiten gehen.
3. Trage ein, was du höchstens ausgeben willst. Vorgegeben sind 5 USD. Ein leeres Feld heißt: Es gibt
   keine Grenze.

Beim Start siehst du Kosten und Grenze noch einmal. Sind die Seiten schon gelesen, drücke „Auch bei
den schon gelesenen“ oder später „Neu berechnen“.

## Was die KI darf

- Sie füllt nur leere Felder. Was deine Liste, die Seite oder du selbst sagst, geht vor.
- Bei Feldern mit einer Liste wählt sie nur daraus.
- Lizenz und Autor übernimmt der Harvester nur mit einem Beleg: dem Satz der Seite, in dem es steht.
  Drücke bei der Seite „Im Text zeigen“, um ihn zu lesen.

Wenn sie für die Felder liest, kann sie auch prüfen, ob eine Seite zu dem passt, was du willst. Setze dafür auf
der Karte mit den vorgeschlagenen Seiten den Haken bei „Beim Lesen prüfen, ob jede Seite passt“, bevor du
„Auswahl übernehmen“ drückst. Was vielleicht nicht passt, zeigt sie dir, und es fehlt in den Ergebnissen, bis du
entscheidest. Sie prüft Seiten, die neu sind oder sich geändert haben, aber nicht die, die du einzeln
genommen hast. Änderst du, was du haben willst, verschwinden ihre Zweifel.

KI kann sich irren. Alle ihre Werte haben die Herkunft „KI“, und du findest sie unter „Ergebnisse“ mit
„Weitere Filter“. Sieh dir einige an und korrigiere, was nicht stimmt.

## Kosten und Grenze

Auf dem Reiter „Vorgänge“ der Quelle siehst du, wie weit die KI ist, was sie bisher gekostet hat und wie
viele Felder sie im Schnitt füllt. Unter „Genaue Zahlen“ stehen auch die Kosten für 1.000 Seiten. Lies zuerst etwa 100
Seiten: Dann weißt du, was der Rest kostet und ob dir das Ergebnis gefällt.

Die Schätzung vor dem Start ist ungefähr. Nach den ersten Antworten rechnet sie mit deinen echten
Zahlen.

- Die Grenze gilt jedes Mal, wenn du lesen oder neu berechnen lässt.
- Gibt es für die Quelle eine Vereinbarung mit der Website, erhöhen nur Admins die Grenze. Alle anderen
  können neu berechnen lassen, aber höchstens bis zur Grenze der Quelle. Hat die Quelle keine, müssen
  sie selbst eine eintragen.
- „Dauer mit Pausen“ zählt vom Start an, auch die Zeit, in der die KI angehalten war.
- Eine unveränderte Seite fragt der Harvester mit denselben Einstellungen kein zweites Mal.
- Was ein Anbieter berechnet, steht am Ende auf seiner Rechnung. Bricht eine Verbindung ab oder dauert
  eine Antwort zu lange, kann er sie trotzdem berechnen. Der Harvester erfährt davon nichts und zählt
  sie nicht mit. Setze deshalb auch beim Anbieter eine Grenze.

## Wenn die KI anhält

Sie sagt immer, warum, bei der Quelle und auf der Startseite. Unter „Quellen“ steht die Quelle dann bei
denen, die dich brauchen. Was die KI schon gefüllt hat, bleibt.

| Grund | Was hilft |
|---|---|
| Deine Grenze ist erreicht | Trage auf dem Reiter „Vorgänge“ der Quelle eine höhere ein und drücke „Weiter“. Oder drücke „Stoppen“ |
| Das Guthaben ist aufgebraucht | Ein Admin lädt es beim Anbieter auf. Drücke dann „Weiter“ |
| Der Schlüssel wird nicht angenommen | Ein Admin trägt ihn unter „KI“ neu ein |
| Der Anbieter hat einen Fehler oder ist nicht zu erreichen | Warte ein paar Minuten und drücke „Weiter“ |
| Viele Antworten waren unbrauchbar | Ein Admin wählt unter „KI“ ein anderes Modell |

## Neu berechnen

Hast du ein Set oder die Einstellungen geändert, wählst du unter „Neu berechnen“:

- **Leere Felder:** KI liest nur Seiten, bei denen etwas fehlt.
- **Alles neu:** KI liest alle Seiten, die sie mit den jetzigen Einstellungen noch nicht gelesen hat.
- **Nur ohne KI:** Das kostet nichts.

Vorher siehst du, wie viele Anfragen es sind und was sie etwa kosten. Für eine einzelne Seite gibt es
beim Ergebnis „Mit KI neu lesen“.

## Datenschutz

Hilft dir KI bei den [Regeln](metadata.md#regeln-für-eine-website), geht nur das an sie, was auf den Beispielseiten an den Stellen stand,
oder die Wörter und deine Liste. Beim Füllen der Felder ist es mehr:

Der Text und die Angaben jeder Seite gehen an die Adresse, die beim Haken steht, und nirgends sonst
hin. Schalte KI nicht ein, wenn die Seiten nicht dorthin dürfen, etwa weil sie persönliche Daten
enthalten. Der Schlüssel ist verschlüsselt gespeichert und erscheint auf keiner Seite und in keiner
Datei. Was der Chat verschickt, steht in [seiner Anleitung](chat.md#was-an-die-ki-geht).
