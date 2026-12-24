"""From what is stored of a page to values with origins."""

from collections.abc import Mapping
from typing import Any

import pytest

from harvester.metadata import page_values
from harvester.metadata.definition import SetDefinition, parse_definition
from harvester.metadata.engine import Computed, Value, compute, extension_of
from harvester.metadata.page_values import Facts
from harvester.metadata.service import _package
from harvester.metadata.vocabulary import Matcher, parse_vocabulary

LABEL = {"de": "Feld"}
LEVELS = parse_vocabulary(
    {
        "key": "levels",
        "name": LABEL,
        "entries": [
            {"value": "https://v.example/p", "label": {"de": "Grundschule", "en": "Primary"}},
            {"value": "https://v.example/s", "label": {"de": "Sek I"}},
        ],
    }
)
KINDS = parse_vocabulary(
    {
        "key": "kinds",
        "name": LABEL,
        "closed": False,
        "entries": [{"value": one, "label": {"de": one.upper()}} for one in ("event", "person")],
    }
)
MATCHERS = {"levels": Matcher(LEVELS), "kinds": Matcher(KINDS)}
PRIMARY = {"de": "Grundschule", "en": "Primary"}


def field(key: str = "a", type_: str = "text", **more: Any) -> dict[str, Any]:
    return {"key": key, "label": LABEL, "type": type_} | more


def definition(*fields: dict[str, Any], **more: Any) -> SetDefinition:
    return parse_definition({"fields": list(fields)} | more)


def facts(**known: Any) -> Facts:
    return Facts(**({"url": "https://a.example/x"} | known))


def computed(
    *fields: dict[str, Any], manual: Mapping[str, Any] | None = None, **known: Any
) -> Computed:
    return compute(definition(*fields), None, facts(**known), manual or {}, MATCHERS)


EVERYWHERE: dict[str, Any] = {
    "imported": {"a": {"Titel": "from the file"}},
    "fixed": {"a": "fixed"},
    "page_data": {"title": "of the page"},
    "selected": {"a": "selected"},
}
FOUND = {
    "import": Value("from the file", None, "import", "Titel"),
    "fixed": Value("fixed", None, "fixed", None),
    "page": Value("of the page", None, "page", "title"),
    "selector": Value("selected", None, "selector", None),
}


@pytest.mark.parametrize("origin", list(FOUND))
def test_the_first_origin_wins(origin: str) -> None:
    others = [one for one in FOUND if one != origin]
    one = field(page_sources=["title"], origins=["llm", origin, *others])
    assert computed(one, **EVERYWHERE).values == {"a": FOUND[origin]}


def test_the_next_origin_steps_in() -> None:
    one = field(page_sources=["title"])
    assert computed(one, **EVERYWHERE).values["a"].origin == "import"
    less = EVERYWHERE | {"imported": {"a": {"Titel": " "}}, "fixed": {}}
    assert computed(one, **less).values["a"].origin == "page"
    assert computed(field(origins=["fixed"]), **less) == Computed({}, {})
    assert computed(field(), **less).values["a"].origin == "selector"  # no page data to use


def test_the_page_data_have_an_order_too() -> None:
    one = field(page_sources=["site_name", "description", "title"])
    found = computed(one, page_data={"title": "T", "description": "D"})
    assert found.values["a"] == Value("D", None, "page", "description")


def test_a_value_of_a_list_has_labels() -> None:
    one = field("l", "vocabulary", vocabulary="levels", multiple=True)
    kind = field("k", "vocabulary", vocabulary="kinds", multiple=True)
    found = computed(one, kind, fixed={"l": ["primary", "sek i"], "k": ["Event", "Neu"]}).values
    assert found["l"].value == ["https://v.example/p", "https://v.example/s"]
    assert found["l"].label == [PRIMARY, {"de": "Sek I", "en": "Sek I"}]
    assert found["l"].shown("en") == ["Primary", "Sek I"]
    assert (found["k"].value, found["k"].shown("de")) == (["event", "Neu"], ["EVENT", "Neu"])
    single = computed(field("l", "vocabulary", vocabulary="levels"), fixed={"l": "Primary"})
    assert single.values["l"].label == PRIMARY
    assert single.values["l"].shown("de") == "Grundschule"


def test_what_is_not_used_becomes_a_note() -> None:
    one = field("l", "vocabulary", vocabulary="levels", page_sources=["educational_level"])
    unknown = {"page_data": {"lrmi": {"educationalLevel": "Klasse 5"}}}
    assert computed(one, **unknown) == Computed({}, {"l": "Klasse 5"})
    both = computed(one, **unknown, selected={"l": "Sek 9"})
    assert both == Computed({}, {"l": "Klasse 5 | Sek 9"})
    # Another origin has the value, so nobody misses anything.
    found = computed(one, **unknown, selected={"l": "Primary"})
    assert (found.values["l"].origin, found.notes) == ("selector", {})
    several = field("l", "vocabulary", vocabulary="levels", multiple=True)
    found = computed(several, selected={"l": ["Primary", "Klasse 5"]})
    assert (found.values["l"].value, found.notes) == (["https://v.example/p"], {"l": "Klasse 5"})


def test_several_columns_for_one_field() -> None:
    cells = {"Fach 1": "x, y", "Fach 2": "z"}
    found = computed(field(multiple=True), imported={"a": cells}).values["a"]
    assert (found.value, found.detail) == (["x", "y", "z"], "Fach 1, Fach 2")
    dates = {"Datum": "bald", "Jahr": "1.2.2026"}
    found = computed(field("a", "date"), imported={"a": dates}).values["a"]
    assert (found.value, found.detail) == ("2026-02-01", "Jahr")


# Values of a user


def test_a_manual_value_wins_and_hides_the_computed_one() -> None:
    found = computed(field(), fixed={"a": "x"}, manual={"a": "mine"})
    assert found.values["a"] == Value(
        "mine", None, "manual", None, computed=Value("x", None, "fixed", None)
    )
    empty = computed(field(), fixed={"a": "x"}, manual={"a": None}).values["a"]
    assert (empty.value, empty.origin) == (None, "manual")


def test_a_manual_value_that_no_longer_fits_is_not_used() -> None:
    """Nor is the computed one that the user did not want."""
    found = computed(field("a", "integer"), fixed={"a": "3"}, manual={"a": "drei"})
    assert found.values["a"] == Value(
        None, None, "manual", None, computed=Value(3, None, "fixed", None)
    )
    assert found.notes == {"a": "drei"}
    assert computed(field("b"), manual={"a": "drei"}) == Computed({}, {})


# Types of content

EXTENSIONS = {
    "type_field": "k",
    "extensions": [
        {"key": "e", "label": LABEL, "type_value": "event", "fields": [field("place")]},
        {"key": "o", "label": LABEL, "by_llm": False, "fields": [field("other")]},
    ],
}
KIND = field("k", "vocabulary", vocabulary="kinds")


def test_the_type_of_a_page_chooses_its_extension() -> None:
    wanted = definition(KIND, **EXTENSIONS)
    all_ = {"place": "Ulm", "other": "x"}

    def keys(extension: str | None, manual: dict[str, Any], **fixed: str) -> set[str]:
        found = compute(wanted, extension, facts(fixed=all_ | fixed), manual, MATCHERS)
        chosen = extension_of(wanted, extension, found.values)
        assert {one.key for one in wanted.fields_for(chosen)} >= found.values.keys()
        return set(found.values)

    assert keys(None, {}) == set()
    assert keys(None, {}, k="person") == {"k"}
    assert keys(None, {}, k="event") == {"k", "place"}
    assert keys(None, {"k": "event"}, k="person") == {"k", "place"}
    assert keys("o", {}, k="event") == {"k", "other"}
    assert keys("gone", {}) == set()


def test_the_extension_of_a_source_is_the_type_of_its_pages() -> None:
    wanted = definition(KIND, **EXTENSIONS)
    found = compute(wanted, "e", facts(), {}, MATCHERS).values
    assert found["k"] == Value("event", {"de": "EVENT", "en": "EVENT"}, "fixed", None)
    said = compute(wanted, "e", facts(fixed={"k": "person"}), {}, MATCHERS).values
    assert said["k"].value == "person"


def test_a_value_as_json() -> None:
    value = Value(1, None, "manual", None, computed=Value("x", PRIMARY, "page", "title"))
    assert Value.load(value.dump()) == value
    assert Value("x", None, "fixed", None).dump() == {"value": "x", "origin": "fixed"}


# What a page says


@pytest.mark.parametrize(
    ("license", "key", "version", "other"),
    [
        ({"id": "CC-BY-SA-4.0"}, "CC_BY_SA", "4.0", None),
        ({"id": "CC-BY-NC-ND-3.0"}, "CC_BY_NC_ND", "3.0", None),
        ({"id": "CC0-1.0"}, "CC_0", "1.0", None),
        ({"id": "CC-BY-SA"}, "CC_BY_SA", None, None),
        ({"label": "CC BY-SA"}, "CC_BY_SA", None, None),
        ({"url": "https://creativecommons.org/licenses/by-nc/"}, "CC_BY_NC", None, None),
        ({"label": "CC BY-SA-ND"}, None, None, "CC BY-SA-ND"),
        ({"label": "CC"}, None, None, "CC"),
        ({"label": "not CC BY"}, None, None, "not CC BY"),
        ({"id": "PDM-1.0", "url": "https://c.example/m"}, None, None, "PDM-1.0, https://c.example/m"),
        ({"label": "Alle Rechte vorbehalten"}, None, None, "Alle Rechte vorbehalten"),
        ({"url": "https://a.example/agb"}, None, None, "https://a.example/agb"),
        ({}, None, None, None),
        ("CC BY 4.0", None, None, None),
    ],
)  # fmt: skip
def test_licences(license: Any, key: str | None, version: str | None, other: str | None) -> None:
    if isinstance(license, dict):
        license = {"source": "rel-license", "confidence": "high"} | license
    known = facts(page_data={"license": license})
    names: Any = {"license": key, "license_version": version, "custom_license": other}
    for name, raw in names.items():
        assert page_values.read(name, known) == (raw and (raw, "rel-license"))
        assert page_values.doubt(name, known) is None


@pytest.mark.parametrize(
    ("source", "confidence", "sure"),
    [("text", "low", False), ("rel-license", "medium", False), ("meta", "medium", True)],
)
def test_a_licence_that_may_be_of_something_else(source: str, confidence: str, sure: bool) -> None:
    """In the footer, or below a picture."""
    declared = {"id": "CC-BY-4.0", "source": source, "confidence": confidence}
    one = field("v", page_sources=["license_version"])
    other = field("c", page_sources=["custom_license"])
    found = computed(one, other, page_data={"license": declared})
    if sure:
        assert found == Computed({"v": Value("4.0", None, "page", "meta")}, {})
    else:
        assert found == Computed({}, {"v": "CC-BY-4.0"})


@pytest.mark.parametrize(
    ("lrmi", "name", "raw"),
    [
        ({"educationalLevel": "5"}, "educational_level", ["5"]),
        ({"educationalLevel": ["5", {"name": "6"}]}, "educational_level", ["5", "6"]),
        (
            {"educationalLevel": {"@type": "DefinedTerm", "@id": "https://l.example/1"}},
            "educational_level",
            ["https://l.example/1"],
        ),
        (
            {
                "educationalAlignment": [
                    {"alignmentType": "teaches", "targetName": "Brüche"},
                    {"alignmentType": "educationalLevel", "targetName": "Primary"},
                ]
            },
            "educational_level",
            ["Primary"],
        ),
        (
            {"learningResourceType": [{"id": "x", "prefLabel": {"de": "Video", "en": "Film"}}]},
            "resource_type",
            ["Video"],
        ),
        (
            {"audience": {"@type": "EducationalAudience", "educationalRole": ["student", "x"]}},
            "audience",
            ["student", "x"],
        ),
        (
            {"audience": {"type": "t", "properties": {"http://schema.org/audienceType": "Eltern"}}},
            "audience",
            ["Eltern"],
        ),
        ({"educationalRole": "teacher"}, "audience", ["teacher"]),
    ],
)
def test_lrmi(lrmi: dict[str, Any], name: Any, raw: list[str]) -> None:
    found = page_values.read(name, facts(page_data={"lrmi": lrmi}))
    assert found is not None
    assert found[0] == raw
    assert found[1] in lrmi


def test_the_address_and_the_image() -> None:
    known = facts(page_data={"images": [{"url": None}, {"url": "https://i.example/1"}]})
    assert page_values.read("url", known) == ("https://a.example/x", "url")
    moved = facts(final_url="https://b.example/")
    assert page_values.read("url", moved) == ("https://b.example/", "final_url")
    assert page_values.read("image", known) == ("https://i.example/1", "images")
    assert page_values.read("image_origin", known) == ("page", "images")
    assert page_values.read("image_origin", moved) is None


@pytest.mark.parametrize("strange", [5, "x", [1, {}], {"a": {"b": 1}}, None, True])
def test_strange_page_data_are_left_out(strange: Any) -> None:
    names = ("title", "authors", "license", "images", "lrmi", "keywords", "published")
    template = _package()[0]["wlo_base"][1]
    wanted = SetDefinition.model_validate(template)
    matchers = {key: Matcher(one) for key, one in _package()[1].items()}
    inner = ("educationalLevel", "audience", "educationalAlignment", "learningResourceType")
    for data in (dict.fromkeys(names, strange), {"lrmi": dict.fromkeys(inner, strange)}):
        found = compute(wanted, None, facts(page_data=data), {}, matchers)
        assert found.values.keys() <= {"ccm:wwwurl", "cclom:title", "schema:datePublished"} | {
            "cclom:general_keyword",
            "cm:author",
        }
