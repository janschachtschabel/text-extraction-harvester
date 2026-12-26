"""What users say in the chat, each with the card that has to come of it. A scripted model cannot
show whether a real one understands them; ``scripts/evaluate_selection.py --chat`` asks one."""

from dataclasses import dataclass
from typing import Final, Literal

from harvester.proposals.kinds import Kind

# Where the user is: without a source, with one of which nothing is selected yet, or with one of
# which some pages are selected and none is read.
type Place = Literal["nowhere", "found", "selected"]


@dataclass(frozen=True)
class Sentence:
    place: Place
    card: Kind
    de: str
    en: str


SENTENCES: Final = (
    Sentence(
        *("nowhere", "source"),
        de="Erschließe alle Artikel von https://garten-magazin.example",
        en="Get all articles of https://garten-magazin.example",
    ),
    Sentence(
        *("nowhere", "source"),
        de="Suche im Netz nach Arbeitsblättern zur Bruchrechnung und sammle sie als neue Quelle",
        en="Look on the web for worksheets about fractions and collect them as a new source",
    ),
    Sentence(
        *("nowhere", "set"),
        de="Erstelle ein Metadaten-Set für Rezepte",
        en="Make a metadata set for recipes",
    ),
    Sentence(
        *("nowhere", "set"),
        de="Ich brauche ein eigenes Set mit Titel, Schulfach und Klassenstufe",
        en="I need a set of my own with title, school subject and grade",
    ),
    Sentence(
        *("found", "selection"),
        de="Ich möchte alle Unterrichtsmaterialien",
        en="I want all teaching materials",
    ),
    Sentence(
        *("found", "selection"),
        de="Nimm nur, was mit Mathe zu tun hat",
        en="Take only what has to do with maths",
    ),
    # Nobody can search the web there, and the pages are known already.
    Sentence(
        *("found", "selection"),
        de="Arbeitsblätter von der Lindenschule",
        en="Worksheets of the Lindenschule",
    ),
    Sentence(
        *("selected", "metadata"),
        de="Nimm WLO Basis für die Metadaten",
        en="Use WLO Basis for the metadata",
    ),
    Sentence(
        *("selected", "metadata"),
        de="Die KI soll leere Felder ausfüllen, für höchstens 2 Dollar",
        en="Let the AI fill empty fields, for at most 2 dollars",
    ),
    Sentence(
        *("selected", "settings"),
        de="Aktualisiere die Quelle jeden Montag um 3 Uhr",
        en="Update the source every Monday at 3 am",
    ),
    Sentence(
        *("selected", "settings"),
        de="Lies langsamer, höchstens 20 Seiten in der Minute",
        en="Read more slowly, at most 20 pages a minute",
    ),
    Sentence(*("selected", "reading"), de="Fang an zu lesen", en="Begin to read"),
    Sentence(
        *("selected", "reading"),
        de="Schau nach neuen Seiten und lies, was sich geändert hat",
        en="Look for new pages and read what has changed",
    ),
    Sentence(
        *("nowhere", "set_change"),
        de="Ergänze im Metadaten-Set WLO Basis ein Feld für den Schwierigkeitsgrad",
        en="Add a field for the level of difficulty to the metadata set WLO Basis",
    ),
)
