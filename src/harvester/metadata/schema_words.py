"""What the schema files of the metadata agent mean in this app: their types, what a page itself
says about a field, and their prompts in words for people.

`scripts/import_wlo_schema.py` makes the templates with it, and `schema_files` the sets that
somebody loads from such files.
"""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import cache
from typing import Any, Final

from harvester.metadata.patterns import linear
from harvester.metadata.vocabulary import fold

# What the page itself says about a field; the first one that it has counts.
PAGE_SOURCES: Final[dict[str, tuple[str, ...]]] = {
    "cclom:title": ("title",),
    "cclom:general_description": ("description",),
    "cclom:general_keyword": ("keywords",),
    "ccm:educationalcontext": ("educational_level",),
    "ccm:oeh_lrt": ("resource_type",),
    "ccm:educationalintendedenduserrole": ("audience",),
    "cclom:general_language": ("language",),
    "cm:author": ("authors",),
    "ccm:oeh_publisher_combined": ("site_name",),
    "ccm:commonlicense_key": ("license",),
    "ccm:commonlicense_cc_version": ("license_version",),
    "ccm:custom_license": ("custom_license",),
    "preview:url": ("image",),
    "hv:preview_origin": ("image_origin",),
    "ccm:wwwurl": ("url",),
    "schema:datePublished": ("published",),
    "schema:dateModified": ("modified",),
}
QUOTE: Final = frozenset(
    {
        *("ccm:commonlicense_key", "ccm:commonlicense_cc_version", "ccm:custom_license"),
        *("hv:image_license", "cm:author", "ccm:commonlicense_ai_allow_usage"),
    }
)
# What the harvester knows itself or no text says.
WITHOUT_LLM: Final = frozenset(
    {
        *("ccm:wwwurl", "preview:url", "hv:preview_origin", "ccm:editorial_owner"),
        *("harv:last_run", "harv:next_run", "harv:status", "harv:mode", "harv:scope"),
        *("harv:storage_context", "inherit:topdown_fields", "inherit:bottomup_facets"),
    }
)
TYPES: Final = {
    **{name: name for name in ("number", "integer", "boolean", "date", "datetime", "time")},
    "uri": "url",
    "object": "object",
}
LONG: Final = frozenset(
    {
        *("cclom:general_description", "ccm:custom_license", "ccm:data_protection"),
        *("dpf:prior_knowledge", "dpf:diff_strategies", "schema:accessibilitySummary"),
        *("oeh:responsibilities", "oeh:furtherEducation"),
        *("prompt:text", "prompt:systemPrompt", "prompt:negativePrompt", "prompt:exampleOutput"),
    }
)
# Dates of which often only the year is known. A date would have to invent the day.
PARTIAL_DATE: Final = r"\d{4}(-\d{2}(-\d{2})?)?"
# As in ISO 8601, from years to days and from hours to seconds, and at least one of them.
_DAYS: Final = r"(\d+Y(\d+M)?(\d+D)?|\d+M(\d+D)?|\d+D)"
_HOURS: Final = r"T(\d+H(\d+M)?(\d+S)?|\d+M(\d+S)?|\d+S)"
DURATION: Final = rf"P(\d+W|{_DAYS}({_HOURS})?|{_HOURS})"
PARTIAL: Final = frozenset({"schema:foundingDate", "schema:birthDate", "schema:deathDate"})
KLDB: Final = "/vocabs/kldb/"  # the classification of occupations; its code is the end of the URI

# Prompts

_WORD: Final = re.compile(r"'([^']+)'")
_BREAK: Final = re.compile(r" [(/]")
# In this order, on what the schema says. The first ones cut examples in JSON or with URIs. They
# also run on what users upload, so RE2 matches them: Python's own `re` can need seconds for that.
_SEVERAL: Final = r"'\1'; "  # one of several examples
PHRASES: Final[dict[str, tuple[tuple[str, str], ...]]] = {
    "de": (
        (r"Beispiele?: \[\{.*\}\](?: \([^)]*\))?\.", ""),
        (r"Beispiele?: \['http://w3id.*$", ""),
        (r", Quelle \(z\.B\. Datenportale.*$", "."),  # types that the list does not have
        (r"\['([^\]]*)'\], ", _SEVERAL),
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
        (r"Verwende EXAKT: .*?'\.( |$)", r"Wähle aus der Liste.\1"),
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
        (r"\['([^\]]*)'\], ", _SEVERAL),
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
        (r"Use EXACT: .*?'\.( |$)", r"Choose from the list.\1"),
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


@cache
def _phrases(language: str) -> list[tuple[Any, Callable[[Any], str]]]:
    return [(linear(pattern), _new_words(new)) for pattern, new in PHRASES[language]]


def _new_words(new: str) -> Callable[[Any], str]:
    """What takes the place of a match. The templates of RE2 itself break letters with accents."""

    def words(found: Any) -> str:
        if new == _SEVERAL:  # only where another one follows
            follows = found.string[found.end() : found.end() + 1] == "["
            return f"'{found[1]}'; " if follows else str(found[0])
        return new.replace(r"\1", found[1]) if r"\1" in new else new

    return words


def readable(text: str, language: str, entries: Sequence[Mapping[str, Any]]) -> str:
    """A prompt of the schema for people: without JSON and URIs, and with the labels of this
    language where it names values or labels of the other one."""
    for pattern, new in _phrases(language):
        text = pattern.sub(new, text)
    names: dict[str, str] = {}
    for entry in entries:
        label = entry["label"].get(language) or entry["label"]["de"]
        for name in (entry.get("value"), *entry["label"].values()):
            if name in names:
                continue
            names[name] = label
            # A technical value, also where it has no quotes.
            if name and "_" in name and name in text:
                text = _quoted(text, name)
    wanted = {fold(one) for one in _WORD.findall(text)}
    whole = _by_beginning(wanted, dict.fromkeys(names.values())) if wanted else {}

    def label_of(found: re.Match[str]) -> str:
        """The whole label, also for its beginning: 'Few-Shot' is 'Few-Shot (with examples)'."""
        labels = whole.get(fold(found[1]), ())
        return f"'{names.get(found[1]) or (labels[0] if len(labels) == 1 else found[1])}'"

    def once(found: re.Match[str]) -> str:
        """'Accessibility' = accessibility: ..."""
        same = _letters(found[1]) == _letters(found[2] or found[3])
        return f"'{found[1]}'" if same else found[0]

    text = _WORD.sub(label_of, text)
    # A bound, since without one a text full of open brackets would take long.
    text = re.sub(r"'([^']+)' (?:\(([^)]{0,400})\)|= ([^':]*)(?=:))", once, text)
    return " ".join(text.split())


def _by_beginning(wanted: set[str], labels: Iterable[str]) -> dict[str, list[str]]:
    """The labels that are one of these words, or have it before a bracket or a slash."""
    found: dict[str, list[str]] = {}
    for label in labels:
        folded = fold(label)
        ends = {len(folded), *(one.start() for one in _BREAK.finditer(folded))}
        for beginning in {folded[:end] for end in ends} & wanted:
            found.setdefault(beginning, []).append(label)
    return found


def _quoted(text: str, name: str) -> str:
    """The text with quotes around this name wherever it stands as a word and has none."""
    pieces, end = [], 0
    at = text.find(name)
    while at >= 0:
        after = at + len(name)
        before, behind = text[at - 1 : at], text[after : after + 1]
        is_word = _is_letter(before) != _is_letter(name[0]) and before != "'"
        if is_word and _is_letter(behind) != _is_letter(name[-1]) and behind != "'":
            pieces += [text[end:at], f"'{name}'"]
            at = end = after
        else:
            at += 1
        at = text.find(name, at)
    return "".join((*pieces, text[end:]))


def _is_letter(sign: str) -> bool:
    """As ``\\w``; nothing is none."""
    return sign.isalnum() or sign == "_"


def _letters(text: str) -> str:
    return re.sub(r"\W", "", text).casefold()
