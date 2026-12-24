"""What comes with the package, and the script that makes it."""

import json
import re
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest

from harvester.metadata.definition import FieldDef, SetDefinition, parse_definition
from harvester.metadata.service import TEMPLATES
from harvester.metadata.values import normalize
from harvester.metadata.vocabulary import Matcher, Vocabulary, parse_vocabulary

FOLDER = files("harvester.metadata") / "templates"
BASE = [
    *("cclom:title", "hv:short_title", "cclom:general_description", "cclom:general_keyword"),
    *("ccm:taxonid", "ccm:educationalcontext", "ccm:oeh_extendedType", "ccm:oeh_lrt"),
    *("ccm:educationalintendedenduserrole", "cclom:general_language", "cm:author"),
    *("ccm:oeh_publisher_combined", "ccm:commonlicense_key", "ccm:commonlicense_cc_version"),
    *("ccm:custom_license", "hv:image_license", "preview:url", "hv:preview_origin"),
    *("ccm:wwwurl", "schema:datePublished", "schema:dateModified"),
]


def read(name: str) -> Any:
    return json.loads((FOLDER / f"{name}.json").read_text("utf-8"))


def definition(name: str) -> SetDefinition:
    return parse_definition(read(name)["definition"])


@pytest.fixture(scope="module")
def full() -> SetDefinition:
    return definition("wlo_full")


@pytest.fixture(scope="module")
def vocabularies() -> dict[str, Vocabulary]:
    found = [parse_vocabulary(one) for one in read("vocabularies")]
    assert len({one.key for one in found}) == len(found)
    return {one.key: one for one in found}


def instructions(definition: SetDefinition) -> Iterator[tuple[FieldDef, str, str]]:
    for _, field in definition.walk():
        yield field, "de", field.instruction.de
        yield field, "en", field.instruction.en


def test_the_sets_have_their_names_and_fields(full: SetDefinition) -> None:
    names = ["Nur Seitendaten", "WLO Basis", "WLO Basis mit Erweiterungen"]
    assert [read(key)["name"] for key in TEMPLATES] == names
    base = definition("wlo_base")
    assert [one.key for one in base.fields] == BASE
    assert full.fields[: len(BASE)] == base.fields
    assert all(one.active for one in base.fields)
    page = definition("page_data")
    assert [one.key for one in page.fields] == [one.key for one in base.fields if one.page_sources]
    assert not any("llm" in one.origins for one in page.fields)


def test_the_additional_checks_are_there_but_off(full: SetDefinition) -> None:
    more = full.fields[len(BASE) :]
    assert len(more) == 16
    assert not any(one.active for one in more)
    assert {one.group for one in more} == {"quality", "ai_provenance"}


def test_there_is_an_extension_for_every_type(
    full: SetDefinition, vocabularies: dict[str, Vocabulary]
) -> None:
    assert full.type_field == "ccm:oeh_extendedType"
    types = [one.value for one in vocabularies["wlo:oeh_extendedtype"].entries]
    by_llm = [one for one in full.extensions if one.by_llm]
    assert [one.type_value for one in by_llm] == types
    by_hand = [one for one in full.extensions if not one.by_llm]
    assert [(one.key, one.type_value) for one in by_hand] == [("source", None), ("prompt", None)]


def test_every_vocabulary_exists_and_is_used(
    full: SetDefinition, vocabularies: dict[str, Vocabulary]
) -> None:
    named = {field.vocabulary for _, field in full.walk() if field.vocabulary}
    assert named == vocabularies.keys()
    counts = {
        "taxonid": 69,
        "educationalcontext": 12,
        "oeh_lrt": 220,
        "educationalintendedenduserrole": 7,
        "oeh_extendedtype": 8,
        "occupationalcategory": 894,
    }
    assert {key: len(vocabularies[f"wlo:{key}"].entries) for key in counts} == counts


def test_everything_has_a_text_in_both_languages(full: SetDefinition) -> None:
    for path, field in full.walk():
        assert all((field.label.de, field.label.en)), path
    for field, language, text in instructions(SetDefinition(fields=full.fields)):
        assert text, (field.key, language)
    for extension in full.extensions:
        for one in extension.fields:
            assert all((one.instruction.de, one.instruction.en)), one.key


def test_no_instruction_speaks_to_a_machine(full: SetDefinition) -> None:
    forbidden = re.compile(
        r"\bURIs?\b|\bnull\b|[Aa]rray|\bStrings?\b|SKOS|EXA(K|C)T|schema:|w3id|[\[\]]"
        r"|\btrue\b|\bfalse\b|4\.0 als Standard|4\.0 as (the )?default|GENER(IERE|ATE)"
        r"|(?<!')\bJSON|JSON-(Array|Objekt)|[ ,;:][.,;]|\.\.(?!\.)|  "
    )
    for field, language, text in instructions(full):
        text = re.sub(r"'[^']*'|\.\.\.", "''", text)  # examples may name such a format
        assert not forbidden.search(text), (field.key, language, forbidden.search(text))


def test_what_an_instruction_offers_is_in_the_list(
    full: SetDefinition, vocabularies: dict[str, Vocabulary]
) -> None:
    """'Wähle aus der Liste, z. B. 'A', 'B'' with entries that exist."""
    for field, language, text in instructions(full):
        if not field.vocabulary:
            continue
        match = Matcher(vocabularies[field.vocabulary]).match
        for examples in re.findall(r"(?:Liste|list), (?:z\. B\.|e\.g\.) (.*?)\.(?: |$)", text):
            for example in re.findall(r"'([^']+)'", examples):
                assert match(example), (field.key, language, example)


def test_a_licence_is_never_guessed(full: SetDefinition) -> None:
    fields = {one.key: one for one in full.fields}
    quoted = {one.key for one in fields.values() if one.quote}
    assert quoted == {
        *("ccm:commonlicense_key", "ccm:commonlicense_cc_version", "ccm:custom_license"),
        *("hv:image_license", "cm:author", "ccm:commonlicense_ai_allow_usage"),
    }
    version = fields["ccm:commonlicense_cc_version"]
    assert "bleibt das Feld leer" in version.instruction.de
    assert "stays empty" in version.instruction.en
    assert fields["hv:short_title"].max_length == 40


def test_the_words_of_a_page_find_their_entries(vocabularies: dict[str, Vocabulary]) -> None:
    def match(name: str, word: str) -> str | None:
        entry = Matcher(vocabularies[f"wlo:{name}"]).match(word)
        return entry.label.de if entry else None

    subject = "http://w3id.org/openeduhub/vocabs/discipline/380"
    for word in ("Mathe", "mathematik ", subject, subject.replace("http", "https")):
        assert match("taxonid", word) == "Mathematik"
    assert match("educationalcontext", "Grundschule") == "Primarstufe"
    assert match("educationalintendedenduserrole", "student") == "Lerner/in"
    assert match("general_language", "de") == "Deutsch"
    assert match("commonlicense_key", "CC BY-SA") == "CC BY-SA"
    assert match("commonlicense_key", "CC-BY-SA") == "CC BY-SA"
    assert match("educationalcontext", "Primary") == "Primarstufe"
    assert match("general_language", "en-AU") == "Englisch"
    assert match("general_language", "de_DE") == "Deutsch"
    assert match("occupationalcategory", "Köche/Köchinnen (KldB 2930)")


def test_every_label_finds_its_entry(vocabularies: dict[str, Vocabulary]) -> None:
    for vocabulary in vocabularies.values():
        match = Matcher(vocabulary).match
        for entry in vocabulary.entries:
            for label in filter(None, (entry.label.de, entry.label.en)):
                assert match(label) == entry, (vocabulary.key, label)


def test_no_label_is_a_technical_name(vocabularies: dict[str, Vocabulary]) -> None:
    technical = re.compile(r"[a-z0-9]+([_:][a-z0-9]+)+|none")
    for vocabulary in vocabularies.values():
        for entry in vocabulary.entries:
            for label in (entry.label.de, entry.label.en):
                assert not technical.fullmatch(label), (vocabulary.key, label)


def test_the_llm_is_not_asked_what_no_page_says(full: SetDefinition) -> None:
    source = next(one for one in full.extensions if one.key == "source")
    without = {one.key for one in source.fields if "llm" not in one.origins}
    assert without == {
        *("harv:last_run", "harv:next_run", "harv:status", "harv:mode", "harv:scope"),
        *("harv:storage_context", "inherit:topdown_fields", "inherit:bottomup_facets"),
        "ccm:editorial_owner",
    }


@pytest.mark.parametrize(
    "key",
    [
        *("ccm:open_source", "oeh:offers_certificate", "ccm:commonlicense_ai_allow_usage"),
        *("ccm:price", "oeh:isNonprofit", "ccm:data_protection"),
        *("ccm:educationaltypicalagerange_from", "ccm:educationaltypicalagerange_to"),
    ],
)
def test_what_the_page_does_not_say_stays_empty(full: SetDefinition, key: str) -> None:
    found = [one for _, one in full.walk() if one.key == key]
    assert found
    for one in found:
        text = one.instruction.de
        assert re.search(r"[Nn]ur, wenn|bleibt das Feld leer|Feld leer lassen", text), text
        assert not re.search(r"CC-lizenziert|Leite|wenn e\.\s?V|[Ss]ofern bekannt", text), text


@pytest.mark.parametrize(
    ("text", "fits"),
    [
        *(("PT45M", True), ("PT1H30M", True), ("P2D", True), ("P4W", True), ("P3Y6M", True)),
        *(("P1DT2H", True), ("P", False), ("PT", False), ("P1DT", False), ("P1D2H", False)),
        *(("P6M etwa", False), ("45 Minuten", False)),
    ],
)
def test_a_duration_has_at_least_one_part(full: SetDefinition, text: str, fits: bool) -> None:
    keys = {"oeh:time_required", "schema:duration", "schema:timeToComplete"}
    found = [one for _, one in full.walk() if one.key in keys and one.pattern]
    assert {one.key for one in found} == keys
    for one in found:
        assert (normalize(one, text, {}).value is not None) == fits, one.key


def test_the_notice_names_the_metadata_agent() -> None:
    notice = (Path(__file__).parents[2] / "NOTICE").read_text("utf-8")
    assert "Metadata Agent API" in notice
    assert "src/harvester/metadata/templates" in notice
