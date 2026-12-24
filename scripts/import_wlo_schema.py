"""Make the templates of `harvester.metadata` from the schema files of the metadata agent.

Run it when that schema has a new version, and read what has changed::

    uv run python scripts/import_wlo_schema.py \\
        ../metadata-agent-10-2026/src/schemata/default/v2.0.0

It writes ``page_data.json``, ``wlo_base.json``, ``wlo_full.json`` and ``vocabularies.json`` into
``src/harvester/metadata/templates``; the same input gives the same bytes. Keys, labels,
instructions and vocabularies are those of the schema (Apache-2.0, see NOTICE), with these
differences:

- The agent's prompts ask for URIs and JSON. Here people read them, and the harvester sends labels
  and a schema, so these phrases are cut or replaced (`_PHRASES`).
- Where a prompt would make a model guess, as with the licence, or does not fit its field, the text
  is ours (`_INSTRUCTIONS`), as is that of the fields that the schema does not have.
- The variants of an object become one list of sub-fields.
- No label stands for two entries of a vocabulary, since nobody could choose either of them: some
  labels are ours (`_ENTRY_LABELS`), and groups of occupations have their code in brackets where a
  sub-group has the same name. A new pair of equal labels ends the script.
"""

import argparse
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from harvester.metadata.definition import (
    Extension,
    FieldDef,
    Group,
    Label,
    SetDefinition,
    make_key,
    parse_definition,
)
from harvester.metadata.vocabulary import Entry, Vocabulary, fold, parse_vocabulary

TARGET: Final = Path(__file__).parents[1] / "src" / "harvester" / "metadata" / "templates"
TYPE_FIELD: Final = "ccm:oeh_extendedType"
_LANGUAGES: Final = ("de", "en")
type _Schema = Mapping[str, Any]
type _Texts = dict[str, tuple[str, str]]  # German, English

# Which fields

# The fields of WLO Basis in their order: the group here, the schema file ("": the field is ours)
# and what the page itself says about it.
_BASE: Final[dict[str, tuple[str, str, tuple[str, ...]]]] = {
    "cclom:title": ("description", "core", ("title",)),
    "hv:short_title": ("description", "", ()),
    "cclom:general_description": ("description", "core", ("description",)),
    "cclom:general_keyword": ("description", "core", ("keywords",)),
    "ccm:taxonid": ("typification", "core", ()),
    "ccm:educationalcontext": ("typification", "core", ("educational_level",)),
    TYPE_FIELD: ("typification", "core", ()),
    "ccm:oeh_lrt": ("typification", "core", ("resource_type",)),
    "ccm:educationalintendedenduserrole": ("typification", "core", ("audience",)),
    "cclom:general_language": ("description", "core", ("language",)),
    "cm:author": ("license", "learning_material", ("authors",)),
    "ccm:oeh_publisher_combined": ("license", "learning_material", ("site_name",)),
    "ccm:commonlicense_key": ("license", "learning_material", ("license",)),
    "ccm:commonlicense_cc_version": ("license", "learning_material", ("license_version",)),
    "ccm:custom_license": ("license", "learning_material", ("custom_license",)),
    "hv:image_license": ("preview", "", ()),
    "preview:url": ("preview", "core", ("image",)),
    "hv:preview_origin": ("preview", "", ("image_origin",)),
    "ccm:wwwurl": ("page", "core", ("url",)),
    "schema:datePublished": ("page", "learning_material", ("published",)),
    "schema:dateModified": ("page", "", ("modified",)),
}
_OWN_FIELDS: Final[dict[str, dict[str, Any]]] = {
    "hv:short_title": {"type": "text", "max_length": 40},
    "hv:image_license": {"type": "text"},
    "hv:preview_origin": {"type": "vocabulary", "vocabulary": "wlo:preview_origin"},
    "schema:dateModified": {"type": "date"},
}
_GROUPS: Final[_Texts] = {
    "description": ("Beschreibung", "Description"),
    "typification": ("Einordnung", "Classification"),
    "license": ("Lizenz und Urheber", "Licence and authors"),
    "preview": ("Vorschaubild", "Preview image"),
    "page": ("Adresse und Daten", "Address and dates"),
}
_QUOTE: Final = frozenset(
    {
        *("ccm:commonlicense_key", "ccm:commonlicense_cc_version", "ccm:custom_license"),
        *("hv:image_license", "cm:author", "ccm:commonlicense_ai_allow_usage"),
    }
)
# What the harvester knows itself or no text says.
_WITHOUT_LLM: Final = frozenset(
    {
        *("ccm:wwwurl", "preview:url", "hv:preview_origin", "ccm:editorial_owner"),
        *("harv:last_run", "harv:next_run", "harv:status", "harv:mode", "harv:scope"),
        *("harv:storage_context", "inherit:topdown_fields", "inherit:bottomup_facets"),
    }
)
# The first ones are in the schema's list of types; the last two only a user can choose.
_EXTENSIONS: Final = (
    *("learning_material", "education_offer", "event", "person", "organization"),
    *("tool_service", "occupation", "didactic_planning_tools", "source", "prompt"),
)
_BY_HAND: Final[_Texts] = {
    "source": ("Quelle", "Source"),
    "prompt": ("KI-Prompt", "AI prompt"),
}

# How they are

_TYPES: Final = {
    **{name: name for name in ("number", "integer", "boolean", "date", "datetime", "time")},
    "uri": "url",
    "object": "object",
}
_LONG: Final = frozenset(
    {
        *("cclom:general_description", "ccm:custom_license", "ccm:data_protection"),
        *("dpf:prior_knowledge", "dpf:diff_strategies", "schema:accessibilitySummary"),
        *("oeh:responsibilities", "oeh:furtherEducation"),
        *("prompt:text", "prompt:systemPrompt", "prompt:negativePrompt", "prompt:exampleOutput"),
    }
)
# Dates of which often only the year is known. A date would have to invent the day.
_PARTIAL_DATE: Final = r"\d{4}(-\d{2}(-\d{2})?)?"
# As in ISO 8601, from years to days and from hours to seconds, and at least one of them.
_DAYS: Final = r"(\d+Y(\d+M)?(\d+D)?|\d+M(\d+D)?|\d+D)"
_HOURS: Final = r"T(\d+H(\d+M)?(\d+S)?|\d+M(\d+S)?|\d+S)"
_DURATION: Final = rf"P(\d+W|{_DAYS}({_HOURS})?|{_HOURS})"
_PARTIAL: Final = frozenset({"schema:foundingDate", "schema:birthDate", "schema:deathDate"})
_LABELS: Final[_Texts] = {
    TYPE_FIELD: ("Inhaltsart", "Content type"),
    "cclom:general_description": ("Beschreibung", "Description"),
    "ccm:wwwurl": ("Adresse der Seite", "Address of the page"),
    "preview:url": ("Vorschaubild", "Preview image"),
    "ccm:oeh_publisher_combined": ("Herausgeber", "Publisher"),
    "ccm:commonlicense_key": ("Lizenz (Creative Commons)", "Licence (Creative Commons)"),
    "ccm:commonlicense_cc_version": ("Version der Lizenz", "Licence version"),
    "ccm:custom_license": ("Andere Lizenz", "Other licence"),
    "hv:short_title": ("Kurztitel", "Short title"),
    "hv:image_license": ("Lizenz des Vorschaubilds", "Licence of the preview image"),
    "hv:preview_origin": ("Herkunft des Vorschaubilds", "Origin of the preview image"),
    "schema:dateModified": ("Änderungsdatum", "Date modified"),
    "ccm:oeh_quality_transparentness": ("Renommee des Anbieters", "Provider reputation"),
    "schema:organizer": ("Veranstalter", "Organisers"),
    "schema:performer": ("Mitwirkende", "Contributors"),
    "schema:sameAs": ("Weitere Adressen und Kennungen", "Other addresses and identifiers"),
    "schema:address": ("Adresse", "Address"),
    "schema:founder": ("Gründerinnen und Gründer", "Founders"),
    "schema:honorificPrefix": ("Titel vor dem Namen", "Title before the name"),
    "schema:honorificSuffix": ("Zusatz nach dem Namen", "Suffix after the name"),
    "schema:birthDate": ("Geburtsdatum", "Date of birth"),
    "schema:deathDate": ("Sterbedatum", "Date of death"),
    "schema:deathPlace": ("Sterbeort", "Place of death"),
    "schema:knowsLanguage": ("Sprachkenntnisse", "Language skills"),
    "schema:alumniOf": ("Studiert oder gelernt an", "Studied or trained at"),
    "schema:workLocation": ("Arbeitsort", "Place of work"),
    "schema:identifier": ("Kennungen (z. B. ORCID)", "Identifiers (e.g. ORCID)"),
    "ccm:publications": ("Publikationen", "Publications"),
    "ccm:services_offered": ("Angebotene Leistungen", "Services offered"),
    "ccm:tool_schema_types": ("Art des Tools (schema.org)", "Kind of tool (schema.org)"),
    "ccm:schema_types_declared": ("Art der Quelle (schema.org)", "Kind of source (schema.org)"),
    "dpf:learning_objectives": ("Lernziele", "Learning objectives"),
    "schema:isBasedOn": ("Basiert auf", "Based on"),
    "schema:provider": ("Anbieter", "Provider"),
    "schema:publisher": ("Herausgeber dieser Fassung", "Publisher of this version"),
    "schema:openingHours": ("Öffnungszeiten", "Opening hours"),
}
_SUB_LABELS: Final[_Texts] = {
    "@type": ("Art", "Kind"),
    "sameAs": ("Verweis", "Reference"),
    "url": ("Webadresse", "Web address"),
    "value": ("Wert", "Value"),
    "propertyID": ("Art der Kennung", "Kind of identifier"),
    "accessibilitySummary": ("Barrierefreiheit", "Accessibility"),
    "accessibilitySupport": ("Hilfen zur Barrierefreiheit", "Accessibility support"),
}

# Vocabularies

# Names for those whose field has another one, or that several fields share.
_VOCABULARY_NAMES: Final[_Texts] = {
    "oeh_competence_requirements": ("Digitale Kompetenzen", "Digital competencies"),
    "oeh_quality_criminal_law": ("Auffälligkeiten", "Findings"),
    "location_type": ("Art des Ortes", "Kind of place"),
}
_PREVIEW_ORIGIN: Final = {
    "key": "wlo:preview_origin",
    "name": {"de": "Herkunft des Vorschaubilds", "en": "Origin of the preview image"},
    "entries": [
        {"value": "page", "label": {"de": "Bild der Seite", "en": "Image of the page"}},
        {"value": "screenshot", "label": {"de": "Bildschirmfoto", "en": "Screenshot"}},
    ],
}
_KLDB: Final = "/vocabs/kldb/"  # the classification of occupations; its code is the end of the URI
# Labels in place of those of the schema that are technical, or that two entries have; by the field
# and the end of the value.
_ENTRY_LABELS: Final[dict[str, _Texts]] = {
    "ccm:taxonid": {"400": ("Mediendidaktik", "Media didactics")},
    "ccm:oeh_lrt": {
        # Among the software; the other one is among the collections.
        "58bb5be8-301d-488d-a0b1-b74ac9435209": ("Suchmaschine (Software)",) * 2,
        # Among the methods; the other one is among the materials.
        "74a7c3cb-82db-4e63-8c0d-1726e2fe53b4": ("Stationenlernen (Methode)",) * 2,
    },
    "oeh:educationalOffering": {
        "learning-support-youth": ("Lernförderung", "Learning Support (Youth)"),
    },
    "oeh:assessment_type": {
        "selbsttest": ("Selbsttest", "Self-test"),
        "klausur": ("Klausur", "Exam"),
        "projektbewertung": ("Projektbewertung", "Project evaluation"),
        "peer_review": ("Peer-Review", "Peer review"),
        "muendlich": ("Mündlich", "Oral"),
        "praxis": ("Praxis", "Practical"),
    },
    "oeh:accessibility_conformance": {
        "wcag20_a": ("WCAG 2.0 Stufe A", "WCAG 2.0 Level A"),
        "wcag20_aa": ("WCAG 2.0 Stufe AA", "WCAG 2.0 Level AA"),
        "wcag21_aa": ("WCAG 2.1 Stufe AA", "WCAG 2.1 Level AA"),
        "none": ("Keine", "None"),
    },
    "harv:mode": {
        "crawler-generic": ("Crawler (allgemein)", "Crawler (generic)"),
        "crawler-rss": ("Crawler (RSS)", "Crawler (RSS)"),
        "crawler-api": ("Crawler (API)", "Crawler (API)"),
    },
    "inherit:topdown_fields": {"login_required": ("Anmeldung erforderlich", "Login required")},
    "inherit:bottomup_facets": {"login_required": ("Anmeldung erforderlich", "Login required")},
}
# Other words for exactly the same, by the German label; the schema has none.
_SYNONYMS: Final[dict[str, dict[str, tuple[str, ...]]]] = {
    "ccm:taxonid": {
        "Mathematik": ("Mathe", "Math", "Maths"),
        "Deutsch": ("German", "Deutschunterricht"),
        "Deutsch als Zweitsprache": ("DaZ",),
        "Alt-Griechisch": ("Altgriechisch",),
        "Biologie": ("Bio",),
        "Geografie": ("Geographie", "Erdkunde"),
        "Gesellschaftskunde": ("Sozialkunde",),
        "Informatik": ("Computer Science", "Computing"),
        "Kunst": ("Art", "Kunsterziehung", "Kunstunterricht"),
        "Musik": ("Musikunterricht",),
        "Open Educational Resources": ("OER",),
        "Politik": ("Politische Bildung",),
        "Religion": ("Religionslehre", "Religionsunterricht"),
        "Sachunterricht": ("Sachkunde", "Heimat- und Sachunterricht"),
        "Sexualerziehung": ("Sexualkunde",),
        "Sport": ("Sports", "Sportunterricht"),
    },
    "ccm:educationalcontext": {
        "Elementarbereich": ("Kindergarten", "Kita", "Vorschule", "preschool"),
        "Primarstufe": (
            *("Grundschule", "Primarbereich"),
            *("primary", "primary education", "elementary school"),
        ),
        "Sekundarstufe I": (
            *("Sekundarstufe 1", "Sek I", "Sek 1", "Mittelstufe"),
            *("lower secondary", "lower secondary education"),
        ),
        "Sekundarstufe II": (
            *("Sekundarstufe 2", "Sek II", "Sek 2", "Oberstufe"),
            *("upper secondary", "upper secondary education"),
        ),
        "Hochschule": ("Universität", "university"),
        "Berufliche Bildung": ("Berufsbildung", "Berufsschule"),
        "Erwachsenenbildung": ("adult education",),
    },
    "ccm:educationalintendedenduserrole": {
        "Lehrer/in": (
            *("Lehrer", "Lehrerin", "Lehrer/innen", "Lehrer:innen", "Lehrer*innen"),
            *("Lehrerinnen und Lehrer", "Lehrkraft", "Lehrkräfte", "Lehrende", "Lehrperson"),
            *("teachers", "educator", "instructor"),
        ),
        "Lerner/in": (
            *("Lernende", "Lerner", "Schüler", "Schülerin", "Schüler/in", "Schüler/innen"),
            *("Schüler:innen", "Schüler*innen", "Schülerinnen und Schüler", "Studierende"),
            *("learners", "student", "students", "pupil", "pupils"),
        ),
        "Eltern": ("Erziehungsberechtigte", "parents"),
        "Verwaltung": ("administrator", "administration"),
        "Autor/in": ("Autor", "Autorin", "Autor:in"),
        "Berater/in": ("Berater", "Beraterin", "Berater:in", "counselor"),
        "andere": ("Sonstige", "others"),
    },
    "ccm:oeh_lrt": {
        "Arbeitsblatt": ("Arbeitsblätter", "worksheet"),
        "Video (Material)": ("Video",),
        "Bild (Material)": ("Bild", "image", "picture"),
        "Präsentation": ("presentation",),
        "Webseite": ("website", "web page"),
        "Wörterbuch": ("dictionary",),
        "Lexikon oder Enzyklopädie": ("Lexikon", "Enzyklopädie", "encyclopedia"),
        "Datenbank": ("database",),
        "Kurs": ("course",),
        "Sprachkurs": ("language course",),
        "Unterrichtsplanung": ("lesson plan",),
        "Unterrichtseinheit und -sequenz": ("Unterrichtseinheit", "teaching unit"),
        "Lernspiel": ("educational game", "learning game"),
        "Übungsmaterial": ("Übung", "Übungen", "exercise", "exercises"),
        "Karte": ("Landkarte", "map"),
        "Poster und Plakat": ("Poster", "Plakat"),
        "Foto": ("photo", "photograph"),
        "Fallstudie": ("case study",),
        "Checkliste": ("checklist",),
        "Lehrbuch und Grundlagenwerk (auch E-Book)": ("Lehrbuch", "textbook"),
        "Artikel und Einzelpublikation": ("Artikel", "article"),
        "Klausur, Klassenarbeit und Test": ("Klausur", "Klassenarbeit", "exam"),
        "Radio, Podcastfolge und Interview": ("Podcast", "Podcastfolge"),
        "Erklärvideo und gefilmtes Experiment": ("Erklärvideo", "explainer video"),
        "Fragebogen und Umfrage": ("Fragebogen", "questionnaire"),
        "Wiki (dynamisch)": ("Wiki",),
        "Graph, Diagramm und Charts": ("Diagramm", "diagram"),
        "Lernpfad, Lernobjekt": ("Lernpfad", "learning path"),
        "Noten": ("sheet music",),
        "Musik": ("music",),
    },
    "cclom:general_language": {
        "Deutsch": ("de-DE", "de-AT", "de-CH", "de_DE", "de_AT", "de_CH", "deu"),
        "Englisch": ("en-US", "en-GB", "en-AU", "en_US", "en_GB", "en_AU", "eng"),
        "Französisch": ("fr-FR",),
        "Spanisch": ("es-ES",),
        "Italienisch": ("it-IT",),
    },
    "priceCurrency": {"Euro (EUR)": ("Euro", "€")},
    "ccm:commonlicense_key": {
        "CC0": ("CC-0", "CC 0", "CC Zero"),
        "CC BY": ("CC-BY",),
        "CC BY-SA": ("CC-BY-SA",),
        "CC BY-ND": ("CC-BY-ND",),
        "CC BY-NC": ("CC-BY-NC",),
        "CC BY-NC-SA": ("CC-BY-NC-SA",),
        "CC BY-NC-ND": ("CC-BY-NC-ND",),
    },
}

# Instructions

_COMPETENCIES: Final = (
    "Wähle zutreffende Einträge aus der Liste. Mehrere sind möglich.",
    "Choose matching entries from the list. Several are possible.",
)
# Ours, by the key, or by the extension and the key.
_INSTRUCTIONS: Final[_Texts] = {
    "hv:short_title": (
        "Ein kurzer Titel mit höchstens 40 Zeichen, zum Beispiel für Kacheln und Listen. Er nennt "
        "das Thema und lässt Zusätze weg. Beispiele: 'Brüche addieren', 'Photosynthese'.",
        "A short title of at most 40 characters, for example for tiles and lists. It names the "
        "topic and leaves out additions. Examples: 'Adding fractions', 'Photosynthesis'.",
    ),
    "ccm:oeh_lrt": (
        "Was die Seite anbietet. Wähle nur aus der Liste, z. B. 'Arbeitsblatt', "
        "'Video (Material)', 'Simulation', 'Kurs'. Mehrere sind möglich.",
        "What the page offers. Choose only from the list, e.g. 'Arbeitsblatt' (worksheet), "
        "'Video (Material)', 'Simulation', 'Kurs' (course). Several are possible.",
    ),
    "ccm:commonlicense_key": (
        "Die Creative-Commons-Lizenz, unter der der Inhalt der Seite steht. Suche nach einem "
        "Lizenzhinweis, einem CC-Symbol oder einem Link zu creativecommons.org. Nennt die Seite "
        "keine Creative-Commons-Lizenz, bleibt das Feld leer: 'frei nutzbar' oder 'nur für "
        "nicht-kommerzielle Zwecke' ist noch keine.",
        "The Creative Commons licence of the content of the page. Look for a licence note, a CC "
        "symbol or a link to creativecommons.org. If the page names no Creative Commons licence, "
        "the field stays empty: 'free to use' or 'non-commercial use only' is not one yet.",
    ),
    "ccm:commonlicense_cc_version": (
        "Die Versionsnummer der Creative-Commons-Lizenz, wie sie auf der Seite steht, z. B. '3.0' "
        "bei 'CC BY 3.0 DE' oder bei einem Link zu creativecommons.org/licenses/by/3.0. Ist keine "
        "Version zu sehen, bleibt das Feld leer; angenommen wird keine.",
        "The version number of the Creative Commons licence as the page shows it, e.g. '3.0' for "
        "'CC BY 3.0 DE' or for a link to creativecommons.org/licenses/by/3.0. If no version is "
        "visible, the field stays empty; none is assumed.",
    ),
    "hv:image_license": (
        "Die Lizenz des Vorschaubilds, wenn die Seite sie nennt, z. B. in der Bildunterschrift "
        "'Foto: Erika Muster, CC BY 4.0'. Die Lizenz des Textes gilt nicht von selbst für das "
        "Bild. Ist nichts genannt, bleibt das Feld leer.",
        "The licence of the preview image if the page names it, e.g. in the caption 'Photo: Jane "
        "Doe, CC BY 4.0'. The licence of the text does not cover the image by itself. If nothing "
        "is named, the field stays empty.",
    ),
    "preview:url": (
        "Die Webadresse eines Bildes, das die Seite gut zeigt. Meist nennt die Seite es selbst.",
        "The web address of an image that shows the page well. Mostly the page names it itself.",
    ),
    "hv:preview_origin": (
        "Woher das Vorschaubild kommt: von der Seite selbst oder als Bildschirmfoto.",
        "Where the preview image comes from: from the page itself or as a screenshot.",
    ),
    "ccm:wwwurl": (
        "Die Webadresse der Seite. Der Harvester trägt sie selbst ein.",
        "The web address of the page. The Harvester fills it in itself.",
    ),
    "schema:datePublished": (
        "Der Tag, an dem der Inhalt veröffentlicht wurde, wenn die Seite ihn nennt, z. B. "
        "'2024-03-15'. Ist nur eine Änderung datiert, gehört sie zum Änderungsdatum.",
        "The day on which the content was published, if the page names it, e.g. '2024-03-15'. If "
        "only a change has a date, it belongs to the date modified.",
    ),
    "schema:dateModified": (
        "Der Tag, an dem der Inhalt zuletzt geändert wurde, wenn die Seite ihn nennt, z. B. als "
        "'Stand: 15.03.2024' oder 'Zuletzt aktualisiert am ...'.",
        "The day on which the content was last changed, if the page names it, e.g. as 'As of 15 "
        "March 2024' or 'Last updated on ...'.",
    ),
    "oeh:format": (
        "Wie das Angebot stattfindet. 'vor Ort' oder ein Raum: 'Präsenz'; 'jederzeit' oder "
        "'on demand': 'Online (Selbstlernkurs)'; Präsenz und online gemischt: 'Blended Learning "
        "mit festen Präsenz-Gruppenterminen'; online zu festen Zeiten, etwa ein Webinar: 'Online "
        "mit festen Online-Gruppenterminen'; ein offener Kurs für sehr viele: 'Massive Open Online "
        "Course (MOOC)'.",
        "How it takes place. 'On site' or a room: 'In-person'; 'any time' or 'on demand': 'Online "
        "(self-paced)'; on site and online mixed: 'Blended learning with fixed in-person group "
        "sessions'; online at fixed times, such as a webinar: 'Online with fixed online group "
        "sessions'; an open course for very many: 'Massive Open Online Course (MOOC)'.",
    ),
    "oeh:accessibility_conformance": (
        "Die Stufe der Barrierefreiheit nach WCAG, wenn die Seite sie nennt.",
        "The level of accessibility according to WCAG, if the page names it.",
    ),
    "learning_material/ccm:oeh_competence_requirements": (
        f"Welche digitalen Kompetenzen setzt das Lernmaterial voraus? {_COMPETENCIES[0]}",
        f"Which digital competencies does the learning material require? {_COMPETENCIES[1]}",
    ),
    "learning_material/ccm:competence": (
        f"Welche digitalen Kompetenzen vermittelt das Lernmaterial? {_COMPETENCIES[0]}",
        f"Which digital competencies does the learning material teach? {_COMPETENCIES[1]}",
    ),
    "learning_material/ccm:oeh_competence_check": (
        f"Welche digitalen Kompetenzen prüft das Lernmaterial? {_COMPETENCIES[0]}",
        f"Which digital competencies does the learning material assess? {_COMPETENCIES[1]}",
    ),
    "ccm:oeh_event_begin": (
        "Wann die Veranstaltung beginnt: der Tag und, wenn genannt, die Uhrzeit, wie sie auf der "
        "Seite steht. Beispiele: '2026-09-15T20:00' (bei '15.09.2026, 20:00 Uhr'), '2026-03-01' "
        "(bei '1. März 2026').",
        "When the event begins: the day and, if named, the time as the page shows it. Examples: "
        "'2026-09-15T20:00' (for '15 September 2026, 8 pm'), '2026-03-01' (for '1 March 2026').",
    ),
    "ccm:oeh_event_end": (
        "Wann die Veranstaltung endet: der Tag und, wenn genannt, die Uhrzeit, wie sie auf der "
        "Seite steht. Steht dort nur eine Uhrzeit ('bis 18:00'), gilt der Tag des Beginns. "
        "Beispiele: '2026-09-15T22:00', '2026-09-30'.",
        "When the event ends: the day and, if named, the time as the page shows it. If there is "
        "only a time ('until 6 pm'), the day of the beginning counts. Examples: "
        "'2026-09-15T22:00', '2026-09-30'.",
    ),
    "schema:eventStatus": (
        "Findet die Veranstaltung statt? Suche nach 'abgesagt', 'verschoben', 'neuer Termin' oder "
        "'findet online statt'. Ist sie einfach angekündigt, dann ist sie 'Geplant'.",
        "Does the event take place? Look for 'cancelled', 'postponed', 'new date' or 'moved "
        "online'. If it is simply announced, it is 'Scheduled'.",
    ),
    "event/schema:location": (
        "Wo die Veranstaltung stattfindet: ein Ort mit Name und Adresse oder ein Ort im Netz mit "
        "seiner Webadresse. Eine hybride Veranstaltung hat beides.",
        "Where the event takes place: a place with its name and address, or a place on the web "
        "with its address. A hybrid event has both.",
    ),
    "organization/schema:publicAccess": (
        "Ist der Ort öffentlich zugänglich? Ja, wenn ihn alle besuchen können; nein, wenn nur auf "
        "Einladung oder nach Anmeldung. Ist es unklar, bleibt das Feld leer.",
        "Is the place open to the public? Yes, if everybody can visit it; no, if only by "
        "invitation or appointment. If it is unclear, the field stays empty.",
    ),
    "organization/schema:geo": (
        "Die Koordinaten des Hauptstandorts als Dezimalzahlen, z. B. Breitengrad 48.1299 und "
        "Längengrad 11.5833, wenn die Seite sie nennt.",
        "The coordinates of the main location as decimal numbers, e.g. latitude 48.1299 and "
        "longitude 11.5833, if the page names them.",
    ),
    "organization/schema:contactPoint": (
        "Einzelne Kontaktstellen mit ihren Daten, z. B. 'Besucherservice', 'Pressestelle' oder "
        "'Studierendenservice': die Art, E-Mail, Telefon und Sprachen.",
        "Single contact points with their data, e.g. 'Visitor service', 'Press office' or "
        "'Student services': the kind, email, telephone and languages.",
    ),
    "organization/schema:amenityFeature": (
        "Was es vor Ort gibt, z. B. WLAN, Café, Garderobe, Museumsshop, Schließfächer oder "
        "Wickelraum, mit einer kurzen Beschreibung, wenn es eine gibt.",
        "What there is on site, e.g. Wi-Fi, café, cloakroom, gift shop, lockers or baby changing "
        "room, with a short description if there is one.",
    ),
    "schema:foundingDate": (
        "Wann die Organisation gegründet wurde, so genau, wie die Seite es sagt. Suche nach "
        "'Gegründet', 'Gründung' oder 'seit'. Beispiele: '1903', '1998-05-15'.",
        "When the organisation was founded, as precisely as the page says. Look for 'Founded', "
        "'Established' or 'since'. Examples: '1903', '1998-05-15'.",
    ),
    "schema:birthDate": (
        "Das Geburtsdatum, so genau, wie die Seite es nennt, z. B. '1985-03-15' oder '1985'.",
        "The date of birth as precisely as the page names it, e.g. '1985-03-15' or '1985'.",
    ),
    "schema:deathDate": (
        "Das Sterbedatum, so genau, wie die Seite es nennt, z. B. '2015-03-15' oder '2015'. Nur, "
        "wenn die Person verstorben ist.",
        "The date of death as precisely as the page names it, e.g. '2015-03-15' or '2015'. Only "
        "if the person has died.",
    ),
    "schema:additionalName": (
        "Weitere Namen der Person: Künstlername, Pseudonym, Spitzname oder Geburtsname.",
        "Other names of the person: stage name, pseudonym, nickname or name at birth.",
    ),
    "schema:affiliation": (
        "Organisationen, denen die Person angehört, z. B. Fachgesellschaften, Netzwerke, Beiräte "
        "oder Vereine, mit ihrer Rolle dort. Der Arbeitgeber hat ein eigenes Feld.",
        "Organisations that the person belongs to, e.g. professional societies, networks, "
        "advisory boards or associations, with their role there. The employer has a field of its "
        "own.",
    ),
    "schema:nationality": (
        "Die Staatsangehörigkeit, wenn die Seite sie nennt, z. B. 'Deutschland', 'Österreich'.",
        "The nationality, if the page names it, e.g. 'Germany', 'Austria'.",
    ),
    "schema:knowsLanguage": (
        "Welche Sprachen die Person spricht, z. B. 'Deutsch', 'Englisch', 'Französisch'.",
        "Which languages the person speaks, e.g. 'German', 'English', 'French'.",
    ),
    "schema:gender": (
        "Das Geschlecht, wenn die Seite es nennt.",
        "The gender, if the page names it.",
    ),
    "ccm:open_source": (
        "Ist der Quelltext offen? Ja, wenn die Seite das sagt oder eine Open-Source-Lizenz nennt, "
        "z. B. 'MIT' oder 'GPL'; nein, wenn sie sagt, dass er nicht offen ist. Sagt die Seite "
        "nichts dazu, bleibt das Feld leer.",
        "Is the source code open? Yes, if the page says so or names an open source licence, e.g. "
        "'MIT' or 'GPL'; no, if it says that the code is not open. If the page says nothing about "
        "it, the field stays empty.",
    ),
    "oeh:offers_certificate": (
        "Gibt es ein Zertifikat? Ja oder nein, wenn die Seite es sagt. Sagt die Seite nichts dazu, "
        "bleibt das Feld leer.",
        "Is there a certificate? Yes or no, if the page says so. If the page says nothing about "
        "it, the field stays empty.",
    ),
    TYPE_FIELD: (
        "Was die Seite selbst zeigt, nicht, wer sie betreibt. Lernmaterial: Arbeitsblätter, "
        "Videos, Audios, Übungen, Simulationen, Lernspiele, Texte und Bilder zum Lernen. "
        "Bildungsangebot: Kurse, Seminare, Workshops, Studiengänge, Weiterbildungen und "
        "Zertifikatsprogramme, auch wenn sie feste Termine haben. Veranstaltung: etwas, das "
        "einmal zu einer festen Zeit stattfindet, z. B. eine Tagung, ein Konzert, ein Vortrag, "
        "eine Messe, ein Festival oder ein einzelnes Webinar. Das Datum, an dem ein Text "
        "veröffentlicht wurde, macht ihn nicht zur Veranstaltung. Person: jemand wird "
        "vorgestellt. Organisation: eine Einrichtung stellt sich selbst vor. Tool/Dienst: "
        "Software, Apps, Plattformen. Beruf: Berufsbilder und Tätigkeitsfelder. Didaktische "
        "Planung: Unterrichtsentwürfe und Methoden. Passt nichts davon, bleibt das Feld leer.",
        "What the page itself shows, not who runs it. Learning Material: worksheets, videos, "
        "audios, exercises, simulations, learning games, texts and images for learning. "
        "Educational Offering: courses, seminars, workshops, degree programmes, continuing "
        "education and certificate programmes, also if they have fixed dates. Event: something "
        "that takes place once at a set time, e.g. a conference, a concert, a lecture, a fair, a "
        "festival or a single webinar. The date on which a text was published does not make it an "
        "event. Person: somebody is presented. Organization: an institution presents itself. "
        "Tool/Service: software, apps, platforms. Occupation: job profiles and fields of work. "
        "Didactic Planning: lesson designs and methods. If none of these fits, the field stays "
        "empty.",
    ),
    "ccm:commonlicense_ai_allow_usage": (
        "Ob die Seite ausdrücklich etwas über die Nutzung für KI-Training oder Text und Data "
        "Mining sagt. 'Ja \u2013 KI-Nutzung erlaubt', wenn sie diese Nutzung erlaubt; 'Nein \u2013 "
        "KI-Nutzung untersagt', wenn sie sich diese Nutzung vorbehält oder sie untersagt. Aus der "
        "Lizenz allein folgt nichts. Sagt die Seite nichts dazu, bleibt das Feld leer.",
        "Whether the page explicitly says something about use for AI training or text and data "
        "mining. 'Yes \u2013 AI usage permitted' if it allows this use; 'No \u2013 AI usage not "
        "permitted' if it reserves or forbids this use. The licence alone says nothing about it. "
        "If the page says nothing about it, the field stays empty.",
    ),
    **{
        f"{extension}/ccm:price": (
            "Ob die Nutzung kostet. 'nein (kostenfrei)' nur, wenn die Seite ausdrücklich sagt, "
            "dass sie kostenlos ist (kostenlos, kostenfrei, gratis, 0 €); 'ja (kostenpflichtig)', "
            "wenn ein Preis, ein Abo oder Lizenzkosten genannt werden; 'zusätzliche Inhalte / "
            "Features per Kauf möglich', wenn ein Basisangebot frei ist, aber Erweiterungen "
            "kosten. Eine freie Lizenz (CC, OER) sagt nichts über die Kosten. Sagt die Seite "
            "nichts dazu, bleibt das Feld leer.",
            "Whether the use costs money. 'no (free of charge)' only if the page says explicitly "
            "that it is free (free, free of charge, no fee, €0); 'yes (paid)' if a price, a "
            "subscription or a licence fee is mentioned; 'additional content / features "
            "purchasable' if a basic offer is free but extras cost money. A free licence (CC, "
            "OER) says nothing about the cost. If the page says nothing about it, the field stays "
            "empty.",
        )
        for extension in ("learning_material", "tool_service")
    },
    "oeh:isNonprofit": (
        "Ist die Organisation gemeinnützig? 'gemeinnützig' oder 'nicht gemeinnützig' nur, wenn die "
        "Seite es sagt, z. B. mit 'gemeinnützig anerkannt' oder 'gGmbH'. Aus einer Rechtsform wie "
        "e. V., Stiftung oder GmbH allein folgt nichts. Sagt die Seite nichts dazu, bleibt das "
        "Feld leer.",
        "Is the organisation non-profit? Only if the page says so, e.g. with 'registered charity' "
        "or 'non-profit'. A legal form such as an association, a foundation or a limited company "
        "alone says nothing about it. If the page says nothing about it, the field stays empty.",
    ),
    "ccm:data_protection": (
        "Was die Seite selbst zum Datenschutz sagt, z. B. 'DSGVO-konform (Selbstauskunft)', "
        "'AV-Vertrag vorhanden' oder 'Datenverarbeitung in EU/EWR'. Sagt die Seite nichts dazu, "
        "bleibt das Feld leer.",
        "What the page itself says about data protection, e.g. 'GDPR-compliant "
        "(self-declaration)', 'DPA available' or 'Data processing in EU/EEA'. If the page says "
        "nothing about it, the field stays empty.",
    ),
    "ccm:educationaltypicalagerange_from": (
        "Das untere Alter der Zielgruppe in Jahren, z. B. 6, 10 oder 14. Nur, wenn die Seite ein "
        "Alter nennt; aus einer Klassenstufe oder Schulform wird keines abgeleitet.",
        "The lower age of the target group in years, e.g. 6, 10 or 14. Only if the page names an "
        "age; none is derived from a grade or a type of school.",
    ),
    "ccm:educationaltypicalagerange_to": (
        "Das obere Alter der Zielgruppe in Jahren, z. B. 10 oder 16. Nur, wenn die Seite ein "
        "Alter nennt; aus einer Klassenstufe oder Schulform wird keines abgeleitet.",
        "The upper age of the target group in years, e.g. 10 or 16. Only if the page names an "
        "age; none is derived from a grade or a type of school.",
    ),
    "dpf:learning_objectives": (
        "Was die Lernenden danach können, ein Lernziel je Eintrag.",
        "What the learners can do afterwards, one objective for each entry.",
    ),
    "ccm:educationaldifficulty": (
        "Wie schwierig die Aktivität für die Zielgruppe ist, von 1 (sehr leicht) bis 5.",
        "How difficult the activity is for its audience, from 1 (very easy) to 5.",
    ),
    "source/schema:sameAs": (
        "Webadressen, unter denen die Quelle dauerhaft bekannt ist, z. B. DOI, Handle, Wikidata "
        "oder GitHub.",
        "Web addresses under which the source is permanently known, e.g. DOI, Handle, Wikidata or "
        "GitHub.",
    ),
    "source/schema:isBasedOn": (
        "Die Webadresse des Originals, wenn die Quelle auf einem anderen Werk beruht.",
        "The web address of the original, if the source is based on another work.",
    ),
    "source/schema:citation": (
        "Die Webadressen der Werke, die als Quellen oder Literatur genannt sind.",
        "The web addresses of the works that are named as sources or literature.",
    ),
    "source/schema:provider": (
        "Die Webadresse der Plattform, die die Inhalte bereitstellt.",
        "The web address of the platform that provides the content.",
    ),
    "ccm:tool_schema_types": (
        "Was für ein Tool es ist. Wähle aus der Liste.",
        "What kind of tool it is. Choose from the list.",
    ),
    "ccm:schema_types_declared": (
        "Was für eine Quelle es ist. Wähle aus der Liste.",
        "What kind of source it is. Choose from the list.",
    ),
    "ccm:source_kind": (
        "Was für eine Quelle es ist. Wähle aus der Liste, z. B. 'Portal', 'Datenbank', 'Blog'.",
        "What kind of source it is. Choose from the list, e.g. 'Portal', 'Datenbank' (database), "
        "'Blog'.",
    ),
    "ccm:application_category": (
        "Wofür das Tool gedacht ist. Wähle aus der Liste, z. B. 'Lern-App', "
        "'Kurseditor und Lernplattform', 'Lernen, Quiz und Spiel'.",
        "What the tool is made for. Choose from the list, e.g. 'Lern-App' (learning app), "
        "'Kurseditor und Lernplattform' (course editor and learning platform).",
    ),
    "source/schema:publisher": (
        "Die Webadresse der Einrichtung, die diese Fassung herausgibt.",
        "The web address of the institution that publishes this version.",
    ),
}
# In this order, on what the schema says. The first ones cut examples in JSON or with URIs.
_PHRASES: Final[dict[str, tuple[tuple[str, str], ...]]] = {
    "de": (
        (r"Beispiele?: \[\{.*\}\](?: \([^)]*\))?\.", ""),
        (r"Beispiele?: \['http://w3id.*$", ""),
        (r", Quelle \(z\.B\. Datenportale.*$", "."),  # types that the list does not have
        (r"\['([^\]]*)'\], (?=\[)", r"'\1'; "),
        (r"\['([^\]]*)'\]", r"'\1'"),
        (r"\bGENERIERE\b", "Schreibe"),
        (r"Extrahiere oder erstelle eine Zusammenfassung", "Schreibe eine Zusammenfassung"),
        (
            r"Gib strukturierte (?:Offer-)?Objekte mit (.+?) und ggf\. URL zurück\.",
            r"Nenne \1 und, wenn vorhanden, die Webadresse.",
        ),
        (r"Preis, Währung und, wenn", "Preis und Währung und, wenn"),
        (r"Gib [^.]*\b(?:JSON-Array|Array)\b[^.]*? zurück\.", ""),
        (r"Gib jede Zeitangabe als eigenen Array-Eintrag zurück", "Jede Angabe ist ein Eintrag"),
        (r",? und gib ein JSON-Array der Werte zurück", ""),
        (r" und gib (?:die passende URI|den passenden Wert) zurück", ""),
        (r"mit der URI für ", "mit "),
        (
            r"Wähle (?:NUR )?aus den vorgegebenen (?:Vokabular-)?URIs[^.]*\.",
            "Wähle nur aus der Liste.",
        ),
        (r"Wähle zutreffende URIs[^.]*\.", "Wähle zutreffende Einträge aus der Liste."),
        (
            r"aus de[mr] (?:hierarchischen |vorgegebenen )?(?:SKOS-)?Vokabular(?:liste)?",
            "aus der Liste",
        ),
        (r"Verwende EXAKT: .*?'\.(?= |$)", "Wähle aus der Liste."),
        (
            r"Verwende EXAKT(?:E|(?: die| eines der))? Labels(?: aus der Liste)?",
            "Wähle aus der Liste",
        ),
        (r"Verwende die EXAKTEN Labels wie vorgegeben", "Wähle aus der Liste"),
        (
            r"aus der Liste\. Mehrfachauswahl möglich\. Wähle aus der Liste\.",
            "aus der Liste. Mehrfachauswahl möglich.",
        ),
        (r"Wähle GENAU eine der vorgegebenen Optionen", "Wähle genau einen Eintrag"),
        (r"Wähle GENAU eine Option", "Wähle genau einen Eintrag"),
        (r"Trifft nichts zu: leeres Array oder null\.", "Trifft nichts zu, bleibt das Feld leer."),
        (r"sondern null\.", "sondern das Feld bleibt leer."),
        (r": null(?: zurückgeben)?(?: \(keine Angabe\))?\.", ": Feld leer lassen."),
        (r"Gib nur EINEN Namen als String zurück\.", "Nur ein Name."),
        (r"Gib den ISO-639-1-Code in Kleinbuchstaben zurück\. ", ""),
        (r"Verwende ISO 639-1-Codes \(2 Buchstaben, klein\)", "Nimm Kürzel aus 2 Buchstaben"),
        (r"konvertiere ins ISO 8601-Duration-Format", "schreibe sie als Kürzel"),
        (r"als ISO 8601(?: Duration)?", "als Kürzel"),
        (r" als ISO-8601", ""),
        (
            r"Suche nach Impressum, Copyright-Hinweisen, Domainnamen oder Logos",
            "Suche im Impressum und in Copyright-Hinweisen",
        ),
        (r" Verwende 99 wenn keine Obergrenze genannt\.", ""),
        (r", 'P7S' \(7 Semester\)", ""),
        (r" Gib einen realistischen Rahmen als Freitext an\.", " Nur, was die Seite nennt."),
        (r"anders als schema:name", "anders als der gebräuchliche Name"),
        (r"anders als schema:address", "anders als die Adresse"),
        (r"steht in schema:address", "steht in der Adresse"),
        (r" Gib als Freitext zurück\.", ""),
        (r"\bz\.\s?B\.", "z. B."),
        (r" Wähle die passendste spezifische Ebene \(4-Steller bevorzugt\)\.", ""),
        (r"oder 'ähnlich' erwähnt", "oder Ähnliches erwähnt"),
        (r"gehören in 'Identifier'", "gehören zu den Kennungen"),
        (r"'Bild-KI', ", ""),
        (r"Berufe in der (Lehrtätigkeit an allgemeinbild)enden Schulen", r"\1. Schulen"),
    ),
    "en": (
        (r"Examples?: \[\{.*\}\](?: \([^)]*\))?\.", ""),
        (r"Examples?: \['http://w3id.*$", ""),
        (r", Source \(e\.g\. data portals.*$", "."),
        (r"\['([^\]]*)'\], (?=\[)", r"'\1'; "),
        (r"\['([^\]]*)'\]", r"'\1'"),
        (r"\bGENERATE\b", "Write"),
        (r"Extract or create an accessibility summary", "Write a summary of the accessibility"),
        (
            r"Return structured (?:Offer )?objects with (.+?),? and optional URL\.",
            r"Give \1 and, if there is one, the web address.",
        ),
        (r"Give price, currency and", "Give price and currency and"),
        (r"Return each time entry as a separate array item", "Each time is an entry"),
        (r"Return [^.]*\b(?:JSON array|array)\b[^.]*\.", ""),
        (r" and return a JSON array of the values", ""),
        (r" and return the matching (?:URI|value)", ""),
        (r"with the URI for ", "with "),
        (
            r"Choose ONLY from (?:the )?provided (?:vocabulary )?URIs[^.]*\.",
            "Choose only from the list.",
        ),
        (r"Select matching URIs[^.]*\.", "Choose matching entries from the list."),
        (
            r"from (?:the |provided )?(?:hierarchical )?(?:SKOS )?vocabulary(?: list)?",
            "from the list",
        ),
        (r"Use EXACT: .*?'\.(?= |$)", "Choose from the list."),
        (r"Use EXACT (?:one of the )?labels(?: from the list| as given)?", "Choose from the list"),
        (
            r"from the list\. Multiple selection possible\. Choose from the list\.",
            "from the list. Multiple selection possible.",
        ),
        (r"Choose EXACTLY one of the given options", "Choose exactly one entry"),
        (r"Choose EXACTLY one(?: option)?\b", "Choose exactly one entry"),
        (
            r"If nothing applies: empty array or null\.",
            "If nothing applies, the field stays empty.",
        ),
        (r"that is NOT level 0 but null\.", "that is NOT level 0: the field stays empty."),
        (r": (?:return )?null(?: \(not stated\))?\.", ": leave the field empty."),
        (r"Return only ONE name as string\.", "Only one name."),
        (r"Return ISO 639-1 code in lowercase\. ", ""),
        (r"Use ISO 639-1 codes \(2 lowercase letters\)", "Use codes of 2 lowercase letters"),
        (r"convert to ISO 8601 duration format", "write it as a short code"),
        (r"as ISO 8601(?: Duration)?", "as a short code"),
        (r" as ISO-8601", ""),
        (
            r"Look for imprint, copyright notices, domain names, or logos",
            "Look in the imprint and in copyright notices",
        ),
        (r" Use 99 if no upper bound is mentioned\.", ""),
        (r", 'P7S' \(7 semesters\)", ""),
        (r" Provide a realistic range as free text\.", " Only what the page names."),
        (r"different from schema:name", "different from the common name"),
        (r"different from schema:address", "different from the address"),
        (r"goes in schema:address", "goes in the address"),
        (r" Return as free text\.", ""),
        (r" Choose the most specific level \(4-digit preferred\)\.", ""),
        (r"belong in 'Identifier'", "belong to the identifiers"),
        (r"'Image AI', ", ""),
        (r"Berufe in der (Lehrtätigkeit an allgemeinbild)enden Schulen", r"\1. Schulen"),
        (r"'degree program'", "'Degree Program'"),
        (r"'dual education'", "'Dual Training'"),
        (r"'Developing knowledge & competencies'", "'Knowledge & Competence Development'"),
        (r"'teacher', 'Scientist/Researcher', 'E-Learning expert'", "'Teacher', 'Scientist'"),
    ),
}


def _texts(pair: tuple[str, str]) -> dict[str, str]:
    return dict(zip(_LANGUAGES, pair, strict=True))


class _Import:
    """The fields of the schemas as ours. Collects the vocabularies that they name."""

    def __init__(self, schemas: Mapping[str, _Schema]) -> None:
        self._schemas = schemas
        self.vocabularies: dict[str, Vocabulary] = {
            "wlo:preview_origin": parse_vocabulary(_PREVIEW_ORIGIN)
        }

    # Sets

    def base(self) -> list[FieldDef]:
        fields = []
        for key, (group, file, page_sources) in _BASE.items():
            more: dict[str, Any] = {"group": group, "page_sources": page_sources}
            if file:
                fields.append(self._field(self._raw(file, key), file, more))
            else:
                texts = {"label": _texts(_LABELS[key]), "instruction": _texts(_INSTRUCTIONS[key])}
                fields.append(_made(key, texts | _OWN_FIELDS[key] | more))
        return fields

    def _raw(self, file: str, key: str) -> _Schema:
        found: _Schema = next(one for one in self._schemas[file]["fields"] if one["id"] == key)
        return found

    def full(self, base: Sequence[FieldDef]) -> SetDefinition:
        known = {one.key for one in base}
        checks = [
            self._field(one, "core", {"active": False, "group": one["group"]})
            for one in self._schemas["core"]["fields"]
            if one["id"] not in known
        ]
        groups = _base_groups() + self._groups("core", checks)
        types = {
            one["schema_file"].removesuffix(".json"): one
            for one in self._raw("core", TYPE_FIELD)["system"]["vocabulary"]["concepts"]
        }
        extensions = []
        for name in _EXTENSIONS:
            fields = [
                self._field(one, name, {"group": f"{name}:{one['group']}"})
                for one in self._schemas[name]["fields"]
                if one["id"] not in known
            ]
            groups += self._groups(name, fields)
            by_hand = name in _BY_HAND
            extensions.append(
                Extension(
                    key=name,
                    label=Label(**(_texts(_BY_HAND[name]) if by_hand else types[name]["label"])),
                    type_value=None if by_hand else types[name]["uri"],
                    by_llm=not by_hand,
                    fields=tuple(fields),
                )
            )
        return SetDefinition(
            groups=tuple(groups),
            fields=(*base, *checks),
            extensions=tuple(extensions),
            type_field=TYPE_FIELD,
        )

    def _groups(self, file: str, fields: Sequence[FieldDef]) -> list[Group]:
        """The groups of the schema that these fields use, under the ids that the fields have."""
        used = {one.group for one in fields}
        ids = [
            (one["id"] if file == "core" else f"{file}:{one['id']}", one["label"])
            for one in self._schemas[file]["groups"]
        ]
        return [Group(id=id_, label=Label(**label)) for id_, label in ids if id_ in used]

    # Fields

    def _field(self, raw: _Schema, file: str, more: Mapping[str, Any]) -> FieldDef:
        key, system = raw["id"], raw["system"]
        values = self._typed(raw) | dict(more)
        values["required"] = system["required"] and file == "core"
        values["label"] = _texts(_LABELS[key]) if key in _LABELS else raw["label"]
        values["instruction"] = self._instruction(raw, file)
        if values["type"] == "text":
            rules = system.get("validation", {})
            pattern = rules.get("pattern") or rules.get("regex") or ""
            if pattern.startswith("^(https?://"):
                values["type"] = "url"
            elif pattern.startswith("^P"):
                values["pattern"] = _DURATION
            elif pattern:
                values["pattern"] = pattern
        elif key in _PARTIAL:
            values |= {"type": "text", "pattern": _PARTIAL_DATE}
        return _made(key, values)

    def _typed(self, raw: _Schema) -> dict[str, Any]:
        """The type of a field or sub-field, with its vocabulary or sub-fields."""
        key, system = raw["id"], raw.get("system", {})
        items = system.get("items", {})
        values: dict[str, Any] = {"multiple": bool(system.get("multiple"))}
        entries = system.get("vocabulary", {}).get("concepts")
        variants = system.get("variants") or items.get("variants")
        if entries:
            return values | {"type": "vocabulary", "vocabulary": self._vocabulary(raw)}
        if variants or "fields" in raw:
            fields = self._sub_fields(key, variants or [raw])
            return values | {"type": "object", "fields": fields}
        name = items.get("datatype") or system["datatype"]
        type_ = "url" if key in ("url", "sameAs") else _TYPES.get(name, "text")
        if entries == []:  # a list that is still to come: the URIs would have been its values
            type_ = "text"
        if system.get("validation", {}).get("integer"):
            type_ = "integer"
        return values | {"type": "long_text" if key in _LONG else type_}

    def _sub_fields(self, key: str, variants: Sequence[_Schema]) -> list[dict[str, Any]]:
        """Those of all variants, each once. With several variants the first tells which."""
        fields: dict[str, dict[str, Any]] = {}
        if len(variants) > 1:
            name = f"{key.rpartition(':')[2]}_type"
            entries = [{"value": one["@type"], "label": one["label"]} for one in variants]
            label = _texts(_VOCABULARY_NAMES[name])
            vocabulary = self._keep(name, label, entries)
            fields["@type"] = {
                "key": "@type",
                "label": _texts(_SUB_LABELS["@type"]),
                "type": "vocabulary",
                "vocabulary": vocabulary,
            }
        for one in (field for variant in variants for field in variant["fields"]):
            label = _texts(_SUB_LABELS[one["id"]]) if one["id"] in _SUB_LABELS else one["label"]
            fields.setdefault(one["id"], {"key": one["id"], "label": label} | self._typed(one))
        return list(fields.values())

    # Vocabularies

    def _vocabulary(self, raw: _Schema) -> str:
        words = _SYNONYMS.get(raw["id"], {})
        entries = []
        for one in _concepts(raw):
            label = one["label"]
            entry = {"value": one.get("uri") or one["value"], "label": label}
            entries.append(entry | {"synonyms": words.get(label["de"], ())})
        unknown = words.keys() - {one["label"]["de"] for one in entries}
        if unknown:
            raise ValueError(f"{raw['id']}: synonyms for labels that are gone: {sorted(unknown)}")
        name = raw["id"].rpartition(":")[2]
        label = _LABELS.get(raw["id"])
        return self._keep(name, _texts(label) if label else raw["label"], entries)

    def _keep(self, name: str, label: Mapping[str, str], entries: Sequence[_Schema]) -> str:
        """The key of a vocabulary with these entries: the first one that has them."""
        found = tuple(Entry.model_validate(one) for one in entries)
        for key, known in self.vocabularies.items():
            if {one.value: one.label for one in known.entries} == {
                one.value: one.label for one in found
            }:
                return key
        name = make_key(name, ())
        if name in _VOCABULARY_NAMES:
            label = _texts(_VOCABULARY_NAMES[name])
        _refuse_equal_labels(name, found)
        key = make_key(name, {one.removeprefix("wlo:") for one in self.vocabularies})
        key = f"wlo:{key}"
        self.vocabularies[key] = parse_vocabulary({"key": key, "name": label, "entries": found})
        return key

    # Instructions

    def _instruction(self, raw: _Schema, file: str) -> dict[str, str]:
        key = raw["id"]
        own = _INSTRUCTIONS.get(f"{file}/{key}") or _INSTRUCTIONS.get(key)
        if own:
            return _texts(own)
        entries = _concepts(raw)
        return {
            language: _readable(raw["prompt"][language], language, entries)
            for language in _LANGUAGES
        }


def _concepts(raw: _Schema) -> list[_Schema]:
    """The entries of the field's vocabulary, with the labels that they have here."""
    vocabulary = raw["system"].get("vocabulary", {})
    # The others are headings.
    found = [one for one in vocabulary.get("concepts", []) if one.get("type") != "ConceptScheme"]
    codes: dict[str, list[str]] = {}  # of the occupations, by their names
    for one in found:
        if _KLDB in one.get("uri", ""):
            codes.setdefault(fold(one["label"]["de"]), []).append(_end(one))
    ours = dict(_ENTRY_LABELS.get(raw["id"], {}))
    entries: list[_Schema] = []
    for one in found:
        end, label = _end(one), one["label"]
        if end in ours:
            label = _texts(ours.pop(end))
        elif end in sorted(codes.get(fold(label["de"]), []))[:-1]:  # the last one is a sub-group
            label = {language: f"{text} (KldB {end})" for language, text in label.items()}
        entries.append({**one, "label": label})
    if found and ours:
        raise ValueError(f"{raw['id']}: labels for values that are gone: {sorted(ours)}")
    return entries


def _end(concept: _Schema) -> str:
    value: str = concept.get("uri") or concept["value"]
    return value.rpartition("/")[2]


def _refuse_equal_labels(name: str, entries: Sequence[Entry]) -> None:
    """Nobody could choose an entry whose label another one has, in either language."""
    known: dict[str, str] = {}
    for entry in entries:
        for label in {fold(entry.label.de), fold(entry.label.en)} - {""}:
            if known.setdefault(label, entry.value) != entry.value:
                raise ValueError(f"{name}: {known[label]} and {entry.value} are both {label!r}")


def _readable(text: str, language: str, entries: Sequence[_Schema]) -> str:
    """A prompt of the schema for people: without JSON and URIs, and with the labels of this
    language where it names values or labels of the other one."""
    for pattern, new in _PHRASES[language]:
        text = re.sub(pattern, new, text)
    names: dict[str, str] = {}
    for entry in entries:
        label = entry["label"].get(language) or entry["label"]["de"]
        for name in (entry.get("value"), *entry["label"].values()):
            names.setdefault(name, label)
            if name and "_" in name:  # a technical value, also where it has no quotes
                text = re.sub(rf"(?<!')\b{re.escape(name)}\b(?!')", f"'{name}'", text)
    shown = [fold(one) for one in names.values()], list(names.values())

    def label_of(found: re.Match[str]) -> str:
        """The whole label, also for its beginning: 'Few-Shot' is 'Few-Shot (with examples)'."""
        name = fold(found[1])
        whole = {
            label
            for folded, label in zip(*shown, strict=True)
            if folded == name or folded.startswith((f"{name} (", f"{name} /"))
        }
        return f"'{names.get(found[1]) or (whole.pop() if len(whole) == 1 else found[1])}'"

    def once(found: re.Match[str]) -> str:
        """'Accessibility' = accessibility: ..."""
        same = _letters(found[1]) == _letters(found[2] or found[3])
        return f"'{found[1]}'" if same else found[0]

    text = re.sub(r"'([^']+)'", label_of, text)
    text = re.sub(r"'([^']+)' (?:\(([^)]*)\)|= ([^':]*)(?=:))", once, text)
    return " ".join(text.split())


def _letters(text: str) -> str:
    return re.sub(r"\W", "", text).casefold()


def _made(key: str, values: dict[str, Any]) -> FieldDef:
    if key in _WITHOUT_LLM:
        values["origins"] = ("import", "fixed", "page", "selector")
    return FieldDef.model_validate({"key": key, "quote": key in _QUOTE} | values)


def _base_groups() -> list[Group]:
    return [Group(id=key, label=Label(**_texts(texts))) for key, texts in _GROUPS.items()]


def build(schemas: Mapping[str, _Schema]) -> dict[str, Any]:
    """The content of the template files by their names, from the schema files by theirs."""
    source = _Import(schemas)
    base = source.base()
    page = [one for one in base if one.page_sources]
    used = {one.group for one in page}
    sets = {
        "page_data": (
            "Nur Seitendaten",
            SetDefinition(
                groups=tuple(one for one in _base_groups() if one.id in used),
                fields=tuple(
                    one.model_copy(update={"origins": ("import", "fixed", "page", "selector")})
                    for one in page
                ),
            ),
        ),
        "wlo_base": (
            "WLO Basis",
            SetDefinition(groups=tuple(_base_groups()), fields=tuple(base)),
        ),
        "wlo_full": ("WLO Basis mit Erweiterungen", source.full(base)),
    }
    files: dict[str, Any] = {
        key: {"name": name, "definition": parse_definition(definition).dump()}
        for key, (name, definition) in sets.items()
    }
    files["vocabularies"] = [
        one.model_dump(mode="json", exclude_defaults=True) for one in source.vocabularies.values()
    ]
    return files


def _read(folder: Path) -> Iterator[tuple[str, _Schema]]:
    for name in ("core", *_EXTENSIONS):
        yield name, json.loads((folder / f"{name}.json").read_text("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0] if __doc__ else None)
    parser.add_argument("folder", type=Path, help="the folder of one version of the schema")
    parser.add_argument("--target", type=Path, default=TARGET)
    arguments = parser.parse_args()
    for name, content in build(dict(_read(arguments.folder))).items():
        text = json.dumps(content, ensure_ascii=False, indent=1)
        (arguments.target / f"{name}.json").write_text(f"{text}\n", "utf-8")


if __name__ == "__main__":
    main()
