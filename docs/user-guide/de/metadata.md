# Metadaten

English: [Metadata](../en/metadata.md)

Metadaten sind die Angaben über eine Seite: Titel, Fach, Bildungsstufe, Lizenz und mehr. Diese
Anleitung zeigt, wie du festlegst, welche du bekommst, und wie du sie prüfst und verbesserst.

## Ein Set wählen

Brauchst du nur die Texte, wähle unter „Was brauchst du?“ „Nur die Texte“. Dann gibt es keine Metadaten, kein Set und
keine KI, und deine Dateien haben keine leeren Spalten. Das kannst du später ändern.

Ein Set ist eine Sammlung von Feldern. Du wählst es im dritten Schritt einer neuen Quelle und später
bei der Quelle unter „Metadaten“. Der Harvester bringt drei Vorlagen mit; deine eigenen Sets stehen in der
Auswahl davor.

| Set | Wofür |
|---|---|
| Nur Seitendaten | Was eine Seite selbst angibt, etwa Titel, Beschreibung und Lizenz |
| WLO Basis | Dazu Fach, Inhaltsart und mehr, wie WirLernenOnline sie braucht. Gut für Lernmaterial |
| WLO Basis mit Erweiterungen | Dazu eigene Felder für Veranstaltungen, Personen, Organisationen und mehr |

Eine neue Quelle hat schon das Standard-Set, und du kannst ein anderes wählen. Am Anfang ist „WLO Basis“ der
Standard. Ein Admin [kann das ändern](#was-admins-entscheiden).

## Woher die Angaben kommen

Neben dem Set, auf dem Handy darunter, wählst du einen von drei Wegen. Du kannst ihn jederzeit ändern.

| Weg | Wofür er gut ist | Was er kostet |
|---|---|---|
| Nur von den Seiten selbst | Was Websites über sich angeben, etwa Titel, Autor und Datum. Was eine Seite nicht angibt, bleibt leer | Nichts |
| Regeln für diese Website | Websites, auf denen jede Seite gleich aufgebaut ist. Du legst einmal fest, wo etwas steht | Nichts. Nur wenn dir KI beim Einrichten hilft, kostet das einmal ein wenig |
| KI liest jede Seite | Felder, die auf keiner Seite ausdrücklich stehen, etwa das Fach | Etwas für jede Seite, auch bei Aktualisierungen: [Leere Felder mit KI füllen](llm.md) |

Bei den Regeln kannst du zusätzlich „KI füllt, was leer bleibt“ ankreuzen. Am Anfang ist das aus.

## Mehr Felder füllen

Alles hier ist freiwillig. Du findest es bei der Quelle unter „Metadaten“.

- **Spalten deiner Liste:** Hast du eine Liste hochgeladen, sagst du, welche Spalte in welches Feld
  gehört. Heißt eine Spalte wie ein Feld, zum Beispiel „Titel“, ist sie schon zugeordnet.
- **Gleich für alle Seiten:** ein Wert, der für jede Seite der Quelle stimmt, etwa der Herausgeber.

Bei „WLO Basis mit Erweiterungen“ wählst du auch die Art der Inhalte. Sind alle Seiten
Veranstaltungen, wähle das aus. Sonst entscheidet das Feld „Inhaltsart“ jeder Seite.

## Regeln für eine Website

Regeln sagen, wo auf den Seiten einer Website etwas steht und was die Wörter dort bedeuten. Das legst du einmal fest.
Danach läuft jedes Lesen und jede Aktualisierung von selbst, ohne KI. Wähle „Regeln für diese Website“ und speichere;
dann öffnet sich die Seite mit den Regeln.

### Wo steht was?

1. Drücke „Stellen suchen“. Der Harvester sieht sich einige Seiten der Quelle an. Willst du andere, trage sie unter
   „Beispielseiten“ ein. Ist eine KI verbunden, ordnet sie die Stellen den Feldern zu; nimm den Haken weg, wenn du das
   nicht willst. Du kannst die Seite verlassen und später wiederkommen.
2. Sieh die Tabelle durch. In jeder Zeile steht ein Feld, die Stelle, was dort auf den Beispielseiten steht und was daraus wird.
3. Passt etwas nicht, wähle im Menü eine andere Stelle. Es zeigt, was dort steht. Bei „Keine Stelle“ gilt für das Feld, was
   die Seite über sich angibt.
4. Sieh unter „Felder ohne Stelle“ nach, ob sich noch eines lohnt.
5. Drücke „Speichern und weiter“. Es folgt der letzte Schritt vor dem Lesen. Bei einer Quelle, die du schon hast, heißt der
   Knopf „Stellen speichern“.

![Die Regeln einer erfundenen Website: je eine Zeile für Titel, Fach, Bildungsstufe und Autor, mit der Stelle in einem Menü und daneben, was dort auf vier Beispielseiten steht](../images/de/rules.webp)

Was eine Regel findet, gilt vor dem, was die Seite über sich angibt. So kannst du auch einen falschen Wert der Seite
ersetzen, etwa den Titel. Findet sie auf einer Seite nichts, gilt dort die Angabe der Seite. Deine Liste und Werte, die
für alle Seiten gleich sind, gehen den Regeln vor.

Sind schon Seiten gelesen, fehlen ihnen diese Werte noch. Drücke „Noch einmal lesen“, um sie zu holen.

Kennst du dich mit CSS-Selektoren aus, öffne „Selbst angeben“ unter einer Stelle und trage einen eigenen ein, zum Beispiel
`.autor` oder `h1 + p`. Für ein Attribut statt des Textes schreibe es dahinter: `a.lizenz @href`.

### Welche Wörter bedeuten was?

Websites haben eigene Wörter: „Mathe LK“, wo in deiner Liste „Mathematik“ steht. Welche das sind, weiß der Harvester erst nach
dem Lesen. Dann stehen sie auf derselben Seite weiter unten, die häufigsten zuerst.

1. Wähle zu jedem Wort einen Eintrag der Liste. „KI Vorschläge machen lassen“ trägt ein, was sie findet; sie bekommt nur
   die Wörter und deine Liste, nie die Seiten. Du siehst vorher, was es kostet.
2. Setze bei Wörtern, die dir nichts nützen, den Haken „weglassen“.
3. Drücke „Speichern“. „Speichern und den Rest weglassen“ erledigt auch alle Wörter, die hier noch offen sind.

Die Ergebnisse werden dafür neu berechnet, ohne die Seiten zu lesen. Die Zuordnungen gelten für diese Quelle, auch bei
Aktualisierungen. Werte der KI und was du von Hand eingetragen hast, bleiben, wie sie sind.

### Wenn sich die Website ändert

Bringt eine Aktualisierung neue Wörter, siehst du das bei der Quelle und auf der Startseite unter „Braucht dich“. Dort steht auch,
wenn eine Regel auf vielen Seiten nichts mehr findet. Dann hat sich die Website wohl geändert: Drücke „Stellen neu suchen“.

„Regeln als Datei“ ganz unten sichert die Stellen und die Zuordnungen. Die Datei kannst du bei einer ähnlichen Quelle übernehmen.

## Woher ein Wert kommt

Öffne unter „Ergebnisse“ eine Seite. Bei jedem Wert steht seine Herkunft:

| Herkunft | Was sie bedeutet |
|---|---|
| aus deiner Liste | Eine Spalte der Liste, die du hochgeladen hast |
| fest eingestellt | Ein Wert, der für alle Seiten der Quelle gilt |
| von der Seite | Die Seite sagt es selbst, meist unsichtbar für Suchmaschinen |
| Stelle auf der Seite | Eine Regel hat es gefunden |
| KI | Künstliche Intelligenz hat es aus dem Text gelesen |
| von Hand | Jemand hat es eingetragen oder korrigiert |

Gibt es mehrere Werte, gilt der erste in dieser Reihenfolge. In einem eigenen Set kannst du die
Reihenfolge für jedes Feld ändern. Eine Ausnahme: Hat eine Regel der Quelle für ein Feld eine Stelle,
geht sie immer vor die Angabe der Seite. Was von Hand eingetragen ist, gilt immer.

Neben einem Wert aus einer Liste steht klein und gekürzt seine URI: die feste Webadresse, die genau diesen Wert meint,
in jeder Sprache und für jedes Programm. Eine Creative-Commons-Lizenz hat eine, sobald ihre Version bekannt ist. Werte,
deren URI niemand eingetragen hat, haben keine; der Harvester erfindet keine.

Der Harvester rät nicht. Steht auf der Seite ein Wort, das die Liste nicht kennt, bleibt das Feld
leer, und du liest: „Gefunden: ‚Mathe LK‘. Das kennt die Liste nicht.“ Haben mehrere Seiten das Wort,
sag einmal, [was es bedeutet](#welche-wörter-bedeuten-was). Auch eine Lizenz, die
vielleicht nur zu einem Bild gehört, übernimmt er nicht, sondern nennt sie dir.

## Einen Wert korrigieren

1. Öffne unter „Ergebnisse“ die Seite und drücke beim Wert „Korrigieren“. Mit einer Maus erscheint
   das Wort, sobald du auf die Zeile zeigst. Bei leeren Feldern heißt es
   „Eintragen“; du findest sie unten bei „Felder sind noch leer“. Der Text der Seite steht daneben.
2. Ändere den Wert und drücke „Speichern“. Gehört zu dem Feld eine lange Liste, tippe die ersten Buchstaben und
   nimm einen Vorschlag. Du kannst auch die URI eintragen. Speicherst du nichts, bleibt das Feld mit Absicht leer.

„Nächste“ und „Vorige“ oben führen durch die Seiten der Liste, mit dem Filter, den du dort gesetzt hast.

Deine Korrektur bleibt, auch wenn die Seite neu gelesen oder das Set geändert wird. Mit „Korrektur
zurücknehmen“ gilt wieder der frühere Wert.

## Seiten nach Metadaten finden

Unter „Ergebnisse“ hilft dir „Weitere Filter“: Welchen Seiten fehlt das Fach? Wo wurde etwas
von Hand eingetragen? Welche Seiten gehören zu Mathematik? Die Liste zeigt so viele wichtige Felder, wie Platz haben,
und markiert, wo ein nötiges fehlt. Unter „Spalten wählen“ nimmst du bis zu
vier Felder in die Liste auf.

## Ein eigenes Set

Im Menü unter „Metadaten“ stehen alle Sets in einer Tabelle: zuerst die eigenen, dann die Vorlagen. Du siehst, wie
viele Felder jedes hat und welche Quellen es benutzen.

1. Drücke bei einem Set „Bearbeiten“. Bei einer Vorlage bekommst du eine eigene Kopie, und die Vorlage bleibt, wie sie
   ist.
2. Links stehen die Felder. Schalte sie mit dem Haken an oder aus. Die Reihenfolge änderst du mit den Pfeilen, oder du
   ziehst ein Feld an den Punkten links, auch in eine andere Gruppe. Die Knöpfe rechts kopieren oder löschen es. Mit
   einer Maus erscheinen sie, sobald du auf die Zeile zeigst.
3. Klick auf einen Namen. Rechts siehst du die Einstellungen dieses Felds in mehreren Teilen. Ändere sie und drücke
   „Speichern“, das speichert alle Teile auf einmal.
4. Jede Gruppe endet mit einer Zeile für ein neues Feld. Trag einen Namen und die Art des Werts ein und drücke die Eingabetaste. Die
   Zeile bleibt offen für das nächste Feld.
5. Mit dem Stift neben einer Überschrift benennst du die Gruppe um, mit den Pfeilen verschiebst du sie, und mit dem
   Papierkorb löst du sie auf; ihre Felder bleiben. „Gruppe hinzufügen“ steht am Ende der Liste.
6. Wähle das Set dann bei deiner Quelle unter „Metadaten“. Richtest du gerade eine Quelle ein, steht oben ein Knopf dafür,
   bei mehreren das Menü „Gleich benutzen für“.

![Der Editor: oben der Name des Sets, links die Gruppen mit ihren Feldern und den Knöpfen dafür, rechts die Einstellungen des Felds Fach mit Name, Art des Werts und Liste](../images/de/set.webp)

Hast du ein Feld geändert und nicht gespeichert, fragt der Harvester nach, bevor du zu einem anderen gehst. Was du
seltener brauchst, steht unter „Herkunft“ und „Weiteres“. „Anderes Set öffnen“ oben führt zu deinen anderen Sets.

„Neues Set“ oben bietet noch mehr Wege: aus einer Vorlage, leer oder aus einer Datei: einem Set, das du hier
gespeichert hast, oder Dateien aus dem [Schemata-Editor](https://github.com/janschachtschabel/schemata-editor). Nimm
seinen ganzen Export (zip) und wähle eine Fassung, oder einzelne Schemas: `core.json` zusammen mit anderen, etwa
`event.json`, wird ein Set mit Erweiterungen. Was nicht genau so ging, steht über dem neuen Set. Ist eine KI verbunden, kannst du
auch mit Worten beschreiben, was du brauchst. Sie schlägt dir die Felder dann [im Chat](chat.md) vor. Dort kannst du ein
Set auch ändern lassen.

Sets gehören allen: Wer angemeldet ist, kann sie benutzen und ändern. „Löschen“ entfernt ein eigenes Set. Benutzen es
noch Quellen, nennt die Seite sie dir, und du wählst dort zuerst ein anderes Set.

### Was Admins entscheiden

Auf der Seite „Metadaten“ haben Admins zwei Knöpfe mehr, bei einem Set unter „Mehr“:

- **Als Standard für neue Quellen:** Jede neue Quelle bekommt dieses Set. Quellen, die es schon gibt, behalten
  ihres. Die KI bleibt ausgeschaltet, das kostet also nichts. Nur Admins können das Standard-Set löschen;
  dann tritt „Nur Seitendaten“ an seine Stelle.
- **Ausblenden:** Niemand kann diese Vorlage mehr für eine Quelle wählen, auch nicht im Chat. Quellen, die sie
  benutzen, behalten sie. „Wieder einblenden“ holt sie zurück. Der Standard lässt sich nicht ausblenden.

### Wenn sich etwas ändert

Änderst du ein Set oder die Metadaten einer Quelle, bleiben die Ergebnisse zuerst, wie sie sind. Bei
der Quelle steht dann, wie viele mit älteren Einstellungen berechnet sind. Drücke „Neu berechnen“,
wenn du so weit bist. Die Seiten werden dafür nicht noch einmal gelesen.

## Eigene Listen

Felder wie das Fach nehmen nur Werte aus einer Liste an. Ist ein Feld eine „Auswahl aus einer Liste“,
siehst du die Werte in seinen Einstellungen unter „Werte der Liste“. Bei einer eigenen Liste änderst, verschiebst, ergänzt oder
löschst du sie dort. Gehört die Liste zu einer Vorlage oder benutzen sie auch andere Sets, nimm „Eigene Kopie für
dieses Feld“. Für eine neue Liste wählst du „Neue eigene Liste …“ und schreibst einen Wert pro Zeile.

Kennst du die URI eines Werts, schreib sie hinter das Wort: `Mathematik | https://example.org/fach/mathe`. Das geht auch
bei einem Wort, das schon in der Liste steht: Es bekommt die URI. In einer Tabelle zum Hochladen heißt die Spalte `uri`.
Die URI steht unter jedem Eintrag, und du änderst sie unter „Mehr“. Die KI sieht nur die Wörter.

Hat deine Tabelle auch eine Spalte `id`, wird die ID zum Wert in der Datei. Ein Eintrag, der schon mit seiner URI als Wert
in der Liste steht, behält sie, auch wenn du die alten Werte ersetzt: Gelesene Seiten haben sie schon. Der Harvester sagt,
wie viele das sind. Willst du trotzdem die neuen Werte, nenne die Spalte `Wert` und ersetze die alten.

Unter „Metadaten“ und „Auswahllisten“ siehst du
sie alle. Such eine über ihren Namen; die Übersicht hat mehrere Seiten. Die Listen der Vorlagen kannst du kopieren und ändern, oder du legst eine eigene an, auch aus einer
Datei. Auch eine Liste von SkoHub (SKOS) geht, als JSON-Datei oder eingefügt; hat sie Ebenen, stehen hier alle Einträge
untereinander. Trage bei einem Eintrag andere Schreibweisen ein, etwa „Mathe“ bei „Mathematik“. Dann erkennt
der Harvester auch diese.

## Metadaten in den Dateien

Alle Dateien enthalten die Metadaten. In der Tabelle steht für jedes Feld eine Spalte. Heißen zwei Felder
gleich, bekommt das zweite eine Nummer: „Fach 2“.

Hat die Liste eines Felds URIs, stehen sie daneben in einer eigenen Spalte: „Fach (URI)“. Auch die Lizenz hat eine.
Brauchst du sie nicht, schalte sie unter „Weitere Einstellungen“ aus.

Unter „Weitere Einstellungen“ nimmst du zu jedem Wert eine Spalte mit der Herkunft dazu, etwa „Fach (Herkunft)“,
oder die Belege der KI. Für ein anderes Programm wählst du dort Kennungen statt Wörtern und bei den Spalten
„Technische Namen“: Dann heißen sie wie im Set, bei der Vorlage „WLO Basis“ zum Beispiel `ccm:taxonid` und
`ccm:taxonid__origin` oder `ccm:taxonid__uri`, und auch alles, was die Seiten selbst angeben, ist dabei. Die JSON-Dateien haben immer
die technischen Namen, und die URIs unter `uris`. Ein fester Link liefert immer die volle Tabelle. Ein Link aus der Zeit
vor den URIs bleibt, wie er war; lege einen neuen an, um sie zu bekommen.
