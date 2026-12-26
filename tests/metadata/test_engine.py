"""From what is stored of a page to values with origins."""

from collections.abc import Mapping
from typing import Any

import pytest

from harvester.metadata import page_values
from harvester.metadata.definition import FieldDef, Label, SetDefinition, parse_definition
from harvester.metadata.engine import (
    Computed,
    Value,
    ValueOrigin,
    compute,
    extension_of,
    uris_of,
    wanted,
)
from harvester.metadata.page_values import Facts
from harvester.metadata.service import _package
from harvester.metadata.vocabulary import Entry, Matcher, Vocabulary, parse_vocabulary

LABEL = {"de": "Feld"}
CC = "https://creativecommons.org"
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
LEVELS_SEK = "https://v.example/s"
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


def words_of(*fields: dict[str, Any], **known: Any) -> dict[str, list[str]] | None:
    given = facts(**known)
    return compute(definition(*fields), None, given, {}, MATCHERS, with_words=True).words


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
    known = EVERYWHERE | ({"selected": {}} if origin == "page" else {})
    assert computed(one, **known).values == {"a": FOUND[origin]}


def test_the_next_origin_steps_in() -> None:
    one = field(page_sources=["title"])
    assert computed(one, **EVERYWHERE).values["a"].origin == "import"
    less = EVERYWHERE | {"imported": {"a": {"Titel": " "}}, "fixed": {}}
    assert computed(one, **less | {"selected": {}}).values["a"].origin == "page"
    assert computed(field(origins=["fixed"]), **less) == Computed({}, {})
    assert computed(field(), **less).values["a"].origin == "selector"  # no page data to use


def test_a_selector_of_the_source_goes_before_the_page() -> None:
    """Whoever writes one wants its value and not that of the page."""
    by_default = field(page_sources=["title"])
    less = EVERYWHERE | {"imported": {}, "fixed": {}}
    assert computed(by_default, **less).values == {"a": FOUND["selector"]}
    # But not before what the source says itself, nor before what a set puts between.
    assert computed(by_default, **EVERYWHERE).values["a"].origin == "import"
    last = field(page_sources=["title"], origins=["page", "fixed", "selector"])
    assert computed(last, **EVERYWHERE).values["a"].origin == "selector"
    first = field(page_sources=["title"], origins=["selector", "import", "page"])
    assert computed(first, **EVERYWHERE).values["a"].origin == "selector"
    without = field(page_sources=["title"], origins=["page"])
    assert computed(without, **EVERYWHERE).values["a"].origin == "page"
    # Where it finds nothing usable, the page counts.
    nothing = less | {"selected": {"a": None}}
    assert computed(by_default, **nothing).values["a"].origin == "page"
    number = field("a", "integer", page_sources=["title"])
    found = computed(number, page_data={"title": "7"}, selected={"a": "many"})
    assert (found.values["a"].value, found.values["a"].origin) == (7, "page")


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
    assert words_of(one, **unknown) == {"l": ["Klasse 5"]}
    both = computed(one, **unknown, selected={"l": "Sek 9"})
    assert both == Computed({}, {"l": "Sek 9 | Klasse 5"})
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


# Licences and images, whose fields belong together

KEY = field("key", "vocabulary", vocabulary="wlo:commonlicense_key", page_sources=["license"])
VERSION = field("version", page_sources=["license_version"])
CUSTOM = field("custom", "long_text", page_sources=["custom_license"])
IMAGE = field("image", "url", page_sources=["image"])
IMAGE_ORIGIN = field(
    "from", "vocabulary", vocabulary="wlo:preview_origin", page_sources=["image_origin"]
)
BY_SA = {"license": {"id": "CC-BY-SA-4.0", "source": "meta", "confidence": "high"}}
RESERVED = {"license": {"label": "Alle Rechte vorbehalten", "source": "meta"}}
PICTURE = "https://i.example/1"


def licensed(
    *fields: dict[str, Any], manual: Mapping[str, Any] | None = None, **known: Any
) -> tuple[dict[str, tuple[Any, ValueOrigin]], dict[str, str]]:
    """The values with their origins, and the notes."""
    matchers = {key: Matcher(one) for key, one in _package()[1].items()}
    wanted = definition(*(fields or (KEY, VERSION, CUSTOM)))
    found = compute(wanted, None, facts(**known), manual or {}, matchers)
    values = {k: (one.value, one.origin) for k, one in found.values.items() if one.value}
    return values, found.notes


def test_a_licence_comes_whole_from_one_origin() -> None:
    page = {"key": ("CC_BY_SA", "page"), "version": ("4.0", "page")}
    assert licensed(page_data=BY_SA) == (page, {})
    fixed = {"key": ("CC_BY", "fixed")}
    assert licensed(page_data=BY_SA, fixed={"key": "CC_BY"}) == (fixed, {"version": "4.0"})
    # Also if the page names the same one: nobody has said that it is this version.
    assert licensed(page_data=BY_SA, fixed={"key": "CC BY-SA"})[0] == {"key": ("CC_BY_SA", "fixed")}
    assert licensed(page_data=RESERVED, fixed={"key": "CC_BY"}) == (
        fixed,
        {"custom": "Alle Rechte vorbehalten"},
    )
    other = licensed(page_data=BY_SA, fixed={"custom": "Vertrag"})
    assert other == (
        {"custom": ("Vertrag", "fixed")},
        {"key": "CC BY-SA", "version": "4.0"},
    )
    # A version alone is no licence.
    assert licensed(page_data=BY_SA, fixed={"version": "3.0"})[0] == page
    assert licensed(VERSION, fixed={"version": "3.0"})[0] == {"version": ("3.0", "fixed")}


@pytest.mark.parametrize("origin", ["import", "fixed", "selector"])
def test_one_text_fills_all_fields_of_a_licence(origin: str) -> None:
    def given(text: str) -> dict[str, Any]:
        if origin == "import":
            return {"imported": {"key": {"Lizenz": text}}, "page_data": {}}
        return {"fixed" if origin == "fixed" else "selected": {"key": text}}

    both = {"key": ("CC_BY_SA", origin), "version": ("4.0", origin)}
    for text in ("CC BY-SA 4.0", f"{CC}/licenses/by-sa/4.0/", "CC BY-SA 4.0 International"):
        assert licensed(**given(text)) == (both, {}), text
    assert licensed(**given("CC0")) == ({"key": ("CC_0", origin)}, {})
    assert licensed(**given("CC BY-SA 3.0 DE")) == (
        both | {"version": ("3.0", origin)},
        {"version": "CC BY-SA 3.0 DE"},
    )
    assert licensed(**given("Alle Rechte vorbehalten")) == (
        {"custom": ("Alle Rechte vorbehalten", origin)},
        {},
    )
    assert licensed(KEY, **given("CC BY-SA 4.0"))[0] == {"key": ("CC_BY_SA", origin)}
    assert licensed(KEY, **given("Copyright")) == ({}, {"key": "Copyright"})


def test_a_selector_for_a_part_of_a_licence() -> None:
    page = {"key": ("CC_BY_SA", "page"), "version": ("4.0", "page")}
    whole = licensed(page_data=BY_SA, selected={"key": "CC BY 3.0"})
    assert whole[0] == {"key": ("CC_BY", "selector"), "version": ("3.0", "selector")}
    other = licensed(page_data=BY_SA, selected={"custom": "Vertrag"})
    assert other[0] == {"custom": ("Vertrag", "selector")}
    version = licensed(page_data=BY_SA, selected={"version": "3.0"})
    assert version == (page | {"version": ("3.0", "selector")}, {})
    assert licensed(page_data=BY_SA, selected={"version": ""})[0] == page
    # It says nothing about a licence that the source names itself.
    fixed = licensed(page_data=BY_SA, fixed={"key": "CC_BY"}, selected={"version": "3.0"})
    assert fixed[0] == {"key": ("CC_BY", "fixed")}


def test_a_selector_for_an_image() -> None:
    page = {"images": [{"url": "https://i.example/page"}]}
    values, _ = licensed(IMAGE, IMAGE_ORIGIN, page_data=page, selected={"image": PICTURE})
    assert values["image"] == (PICTURE, "selector")


def test_a_cell_with_another_licence_is_not_overruled_by_the_page() -> None:
    cells = {"key": {"Lizenz": "Alle Rechte vorbehalten"}}
    assert licensed(page_data=BY_SA, imported=cells)[0] == {
        "custom": ("Alle Rechte vorbehalten", "import")
    }
    nothing = {"key": {"Lizenz": "unbekannt"}}
    assert licensed(page_data=BY_SA, imported=nothing)[0]["key"] == ("CC_BY_SA", "page")


def test_columns_of_their_own_for_key_and_version() -> None:
    cells = {"key": {"L": "CC BY"}, "version": {"V": "4"}}
    assert licensed(page_data=BY_SA, imported=cells)[0] == {
        "key": ("CC_BY", "import"),
        "version": ("4.0", "import"),
    }


def test_a_list_of_licences_of_a_user_goes_before_ours() -> None:
    own = parse_vocabulary(
        {"key": "own", "name": LABEL, "entries": [{"value": "x", "label": {"de": "CC BY 4.0"}}]}
    )
    wanted = definition(KEY | {"vocabulary": "own"}, VERSION)
    said = facts(fixed={"key": "CC BY 4.0"})
    found = compute(wanted, None, said, {}, {"own": Matcher(own)}).values
    assert (found["key"].value, found["version"].value) == ("x", "4.0")


def test_the_licence_of_a_country_leaves_a_note() -> None:
    declared = {"id": "CC-BY-SA-3.0", "url": f"{CC}/licenses/by-sa/3.0/de/"}
    values, notes = licensed(page_data={"license": declared | {"source": "meta"}})
    assert values["version"] == ("3.0", "page")
    assert notes == {"version": f"{CC}/licenses/by-sa/3.0/de/"}


def test_a_licence_of_a_user_hides_the_rest_of_the_other() -> None:
    assert licensed(page_data=BY_SA, manual={"key": "CC_BY_NC"})[0] == {
        "key": ("CC_BY_NC", "manual")
    }
    assert licensed(page_data=RESERVED, manual={"key": "CC_BY"})[0] == {"key": ("CC_BY", "manual")}
    assert licensed(page_data=BY_SA, manual={"custom": "Vertrag"})[0] == {
        "custom": ("Vertrag", "manual")
    }
    assert licensed(page_data=BY_SA, manual={"key": None})[0] == {}
    assert licensed(page_data=RESERVED, manual={"key": None})[0].keys() == {"custom"}
    assert licensed(page_data=BY_SA, manual={"version": "3.0"})[0] == {
        "key": ("CC_BY_SA", "page"),
        "version": ("3.0", "manual"),
    }


def test_an_image_and_its_origin_belong_together() -> None:
    page = {"images": [{"url": "https://i.example/page"}]}
    both = (IMAGE, IMAGE_ORIGIN)
    assert licensed(*both, page_data=page)[0]["from"] == ("page", "page")
    for known in ({"manual": {"image": PICTURE}}, {"fixed": {"image": PICTURE}}):
        values, notes = licensed(*both, page_data=page, **known)
        assert (set(values), notes) == ({"image"}, {})
        assert values["image"][0] == PICTURE
    assert licensed(*both, page_data=page, manual={"image": None})[0] == {}

    entries = [{"value": one, "label": {"de": one}} for one in ("page", "manual")]
    own = parse_vocabulary({"key": "own", "name": LABEL, "entries": entries})
    wanted = definition(IMAGE, IMAGE_ORIGIN | {"vocabulary": "own"})
    found = compute(wanted, None, facts(page_data=page), {"image": PICTURE}, {"own": Matcher(own)})
    assert found.values["from"].value == "manual"
    assert found.values["from"].computed is not None


def test_the_first_of_two_fields_for_the_same_wins() -> None:
    """As the copy of a field had it, which is no reason to empty the original."""
    copies = (KEY | {"key": "key2"}, VERSION | {"key": "version2"}, CUSTOM | {"key": "custom2"})
    said = by_llm(
        key=("CC_BY_SA", "CC BY-SA 4.0"),
        key2=("CC_BY", "irgendeine freie Lizenz"),
        version=("4.0", "CC BY-SA 4.0"),
        version2=("3.0", "CC BY 3.0"),
    )
    found = licensed(KEY, VERSION, CUSTOM, *copies, **said)[0]
    assert (found["key"], found["version"]) == (("CC_BY_SA", "llm"), ("4.0", "llm"))
    said = by_llm(custom=("Vertrag", "Alle Rechte vorbehalten"), custom2=("x", "x"))
    found = licensed(KEY, VERSION, CUSTOM, *copies, **said)[0]
    assert found["custom"] == ("Alle Rechte vorbehalten", "llm")

    origins = [{"value": one, "label": {"de": one}} for one in ("page", "fixed")]
    own = parse_vocabulary({"key": "own", "name": LABEL, "entries": origins})
    source = IMAGE_ORIGIN | {"vocabulary": "own"}
    both = (IMAGE, source, IMAGE | {"key": "image2"}, source | {"key": "from2"})
    known = facts(fixed={"image": PICTURE})
    values = compute(definition(*both), None, known, {}, {"own": Matcher(own)}).values
    assert (values["image"].value, values["from"].value) == (PICTURE, "fixed")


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
        ({"label": "CC BY", "url": f"{CC}/licenses/by-sa/"}, "CC_BY_SA", None, None),
        ({"label": "CC BY-SA 4.0", "url": f"{CC}/licenses/by-sa/deed.de"}, "CC_BY_SA", "4.0", None),
        ({"label": "CC BY 4.0", "url": f"{CC}/licenses/by-sa/"}, "CC_BY_SA", None, None),
        ({"label": "CC BY 5.0"}, None, None, "CC BY 5.0"),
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


def test_an_object_is_found_by_its_address_too() -> None:
    """Whatever its name is; the note has the name."""
    wanted = field("l", "vocabulary", vocabulary="levels", page_sources=["educational_level"])
    for term in (
        {"@id": "http://v.example/s", "name": "Lower secondary (Germany)"},
        {"id": "https://v.example/s", "prefLabel": {"de": "Unbekannt", "en": "Unknown"}},
        {"id": "x", "prefLabel": {"de": "Unbekannt", "en": "Sek I"}},
        {"@id": "https://v.example/s", "name": "Primary"},
    ):
        found = computed(wanted, page_data={"lrmi": {"educationalLevel": term}})
        assert found.values["l"].value == "https://v.example/s", term
        assert found.notes == {}
    aligned = {"alignmentType": "educationalLevel", "targetName": "?", "targetUrl": LEVELS_SEK}
    found = computed(wanted, page_data={"lrmi": {"educationalAlignment": aligned}})
    assert found.values["l"].value == LEVELS_SEK
    unknown = {"@id": "https://v.example/x", "name": "Klasse 5"}
    said = {"lrmi": {"educationalLevel": [unknown]}}
    assert computed(wanted, page_data=said) == Computed({}, {"l": "Klasse 5"})
    assert words_of(wanted, page_data=said) == {"l": ["Klasse 5"]}
    words = field("t", page_sources=["educational_level"])
    found = computed(words, page_data={"lrmi": {"educationalLevel": unknown}})
    assert found.values["t"].value == "Klasse 5"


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


# What the model has answered


def by_llm(stage: str = "base", **answers: Any) -> dict[str, Any]:
    """Pairs of a value and its quote, or a value alone."""
    given = {}
    for key, one in answers.items():
        value, quote = one if isinstance(one, tuple) else (one, None)
        given[key] = {"value": value, "quote": quote, "model": "m"}
    return {"answers": {stage: given}}


def test_an_answer_fills_what_is_empty() -> None:
    one = field(page_sources=["title"])
    found = computed(one, **by_llm(a="of the model"))
    assert found.values == {"a": Value("of the model", None, "llm", "m")}
    of_page = computed(one, page_data={"title": "of the page"}, **by_llm(a="of the model"))
    assert of_page.values["a"].origin == "page"
    assert computed(field(origins=["page"]), **by_llm(a="x")).values == {}
    mine = computed(one, manual={"a": "mine"}, **by_llm(a="x")).values["a"]
    assert (mine.value, mine.computed) == ("mine", Value("x", None, "llm", "m"))


def test_words_of_the_model_find_their_entries() -> None:
    one = field("l", "vocabulary", vocabulary="levels", multiple=True)
    found = computed(one, **by_llm(l=["primary", "Klasse 5"]))
    assert found.values["l"].value == ["https://v.example/p"]
    assert found.values["l"].label == [PRIMARY]
    assert found.notes == {"l": "Klasse 5"}
    assert computed(one, **by_llm(l=["Klasse 5"])) == Computed({}, {"l": "Klasse 5"})


def test_evidence_goes_with_the_value() -> None:
    found = computed(field(quote=True), **by_llm(a=("Anna", "von Anna"))).values["a"]
    assert (found.value, found.evidence) == ("Anna", "von Anna")
    assert Value.load(found.dump()) == found
    assert computed(field(quote=True), **by_llm(a="Anna")).values == {}


def test_the_note_of_an_answer() -> None:
    answers = {"base": {"a": {"value": None, "quote": None, "note": "Kein Zitat", "model": "m"}}}
    one = field(page_sources=["title"])
    assert computed(one, answers=answers) == Computed({}, {"a": "Kein Zitat"})
    assert computed(one, answers=answers, page_data={"title": "T"}).notes == {}
    answers["base"]["a"] = {"value": "x", "quote": None, "note": "y fehlt", "model": "m"}
    assert computed(one, answers=answers).notes == {"a": "y fehlt"}


def test_a_licence_of_the_model_comes_whole_from_its_quote() -> None:
    quote = "CC BY-SA 4.0"
    both = {"key": ("CC_BY_SA", "llm"), "version": ("4.0", "llm")}
    assert licensed(**by_llm(key=("CC_BY", quote))) == (both, {})
    same = by_llm(key=("CC_BY_SA", "CC BY-SA"), version=("4.0", quote))
    assert licensed(**same) == (both, {})
    # The version of another licence is not that of this one.
    other = by_llm(key=("CC_BY_SA", "CC BY-SA"), version=("3.0", "CC BY 3.0"))
    assert licensed(**other)[0] == {"key": ("CC_BY_SA", "llm")}
    # Nor is there a second licence beside it.
    two = by_llm(key=("CC_BY_SA", quote), custom=("x", "Alle Rechte vorbehalten"))
    assert licensed(**two)[0] == both
    custom = by_llm(custom=("Alle Rechte", "Alle Rechte vorbehalten"))
    assert licensed(**custom)[0] == {"custom": ("Alle Rechte vorbehalten", "llm")}
    for nothing in (("CC_BY", None), ("CC_BY", "Arbeitsblatt"), (None, None)):
        assert licensed(**by_llm(key=nothing))[0] == {}, nothing
    assert licensed(**by_llm(version=("4.0", quote)))[0] == {}  # it names no licence alone
    assert licensed(VERSION, **by_llm(version=("4.0", quote)))[0] == {"version": ("4.0", "llm")}


def test_the_evidence_of_a_licence() -> None:
    matchers = {key: Matcher(one) for key, one in _package()[1].items()}
    said = facts(**by_llm(key=("CC_BY_SA", "CC BY-SA"), version=("4.0", "CC BY-SA 4.0")))
    found = compute(definition(KEY, VERSION, CUSTOM), None, said, {}, matchers).values
    assert (found["key"].evidence, found["version"].evidence) == ("CC BY-SA", "CC BY-SA 4.0")
    assert found["key"].detail == "m"


def test_a_licence_of_the_page_goes_before_that_of_the_model() -> None:
    said = by_llm(key=("CC_BY", "CC BY 3.0"), custom=("x", "Alle Rechte vorbehalten"))
    values, notes = licensed(page_data=BY_SA, **said)
    assert values == {"key": ("CC_BY_SA", "page"), "version": ("4.0", "page")}
    assert "custom" not in values
    reserved, _ = licensed(page_data=RESERVED, **said)
    assert reserved == {"custom": ("Alle Rechte vorbehalten", "page")}
    assert notes.keys() <= {"custom"}


def test_a_list_of_licences_of_a_user_and_the_model() -> None:
    entries = [{"value": "x", "label": {"de": "Pixabay-Lizenz"}}]
    own = parse_vocabulary({"key": "own", "name": LABEL, "entries": entries})
    said = facts(**by_llm(key=("Pixabay-Lizenz", "Pixabay-Lizenz")))
    set_ = definition(KEY | {"vocabulary": "own"}, CUSTOM)
    found = compute(set_, None, said, {}, {"own": Matcher(own)}).values
    assert {key: one.value for key, one in found.items()} == {"key": "x"}


def test_the_type_of_the_first_answer_chooses_the_second_question() -> None:
    set_ = definition(KIND, **EXTENSIONS)
    base = by_llm(k="Event")["answers"]
    both = base | by_llm("extension", place="Ulm")["answers"]
    found = compute(set_, None, facts(answers=both), {}, MATCHERS).values
    assert (found["k"].value, found["place"].value) == ("event", "Ulm")
    found = compute(set_, None, facts(answers=both), {"k": "person"}, MATCHERS).values
    assert "place" not in found
    # Some extensions are only for a user to choose.
    by_hand = [EXTENSIONS["extensions"][0] | {"by_llm": False}]  # type: ignore[operator]
    closed = definition(KIND, type_field="k", extensions=by_hand)
    assert compute(closed, None, facts(answers=both), {}, MATCHERS).values.keys() == {"k"}


def test_whether_a_question_is_needed() -> None:
    title = field(page_sources=["title"])
    set_ = definition(title, KIND, field("no", origins=["page"]), **EXTENSIONS)
    page: dict[str, Any] = {"page_data": {"title": "T"}}
    kind: dict[str, Any] = {"fixed": {"k": "event"}}

    def needed(stage: Any, extension: str | None = None, manual: Any = None, **known: Any) -> bool:
        return wanted(set_, extension, facts(**known), manual or {}, MATCHERS, stage)

    assert needed("base")
    assert needed("base", **page)
    assert not needed("base", **page, **kind)
    assert not needed("base", manual={"a": "x", "k": None})  # a user wants it empty
    # An answer that is there already does not count as filled without it.
    assert needed("base", **by_llm(a="x", k="event"))
    assert not needed("extension")
    assert needed("extension", **by_llm(k="event"))
    assert not needed("extension", **by_llm(k="person"))
    assert not needed("extension", **by_llm(k="event"), manual={"place": "Ulm"})
    # With the type of the source all is one question.
    assert needed("base", "e", manual={"a": "x"})
    assert not needed("base", "e", manual={"a": "x", "place": "Ulm"})
    assert not needed("extension", "e")


def test_a_page_with_a_licence_needs_no_question_for_the_other_one() -> None:
    set_ = definition(KEY, VERSION, CUSTOM)
    matchers = {key: Matcher(one) for key, one in _package()[1].items()}
    no_version = {"license": {"label": "CC BY-SA", "source": "meta", "confidence": "high"}}
    for data in (BY_SA, RESERVED, no_version):
        assert not wanted(set_, None, facts(page_data=data), {}, matchers, "base")
    assert wanted(set_, None, facts(), {}, matchers, "base")
    assert not wanted(set_, None, facts(), {"key": "CC_BY"}, matchers, "base")


DECLARED = {
    **{"id": "CC-BY-SA-4.0", "label": "CC BY-SA 4.0", "url": f"{CC}/licenses/by-sa/4.0/"},
    **{"source": "json-ld", "confidence": "high"},
}
PORT = DECLARED | {"id": None, "label": None, "url": f"{CC}/licenses/by-sa/3.0/de/"}


@pytest.mark.parametrize(
    ("value", "label"),
    [
        (f"{CC}/licenses/by-sa/4.0/", "Offen"),
        ("4", "CC BY-SA 4.0"),
        ("by-sa", "CC BY-SA"),
        ("CC_BY_SA", "Offen"),
    ],
)
def test_the_licence_of_the_page_in_any_list(value: str, label: str) -> None:
    """The entries of a list outside of WLO are often addresses, or names with a version."""
    entries = [{"value": value, "label": {"de": label}}]
    own = Matcher(parse_vocabulary({"key": "own", "name": LABEL, "entries": entries}))
    one = definition(field(type_="vocabulary", vocabulary="own", page_sources=["license"]))
    found = compute(one, None, facts(page_data={"license": DECLARED}), {}, {"own": own})
    assert (found.values["a"].value, found.values["a"].origin) == (value, "page")
    assert found.notes == {}


@pytest.mark.parametrize(
    ("type_", "declared", "value"),
    [
        ("text", DECLARED, "CC BY-SA 4.0"),
        ("text", PORT, "CC BY-SA"),
        ("url", DECLARED, f"{CC}/licenses/by-sa/4.0/"),
        ("url", DECLARED | {"url": None}, f"{CC}/licenses/by-sa/4.0/"),
        ("url", PORT, f"{CC}/licenses/by-sa/3.0/de/"),
        ("url", DECLARED | {"id": None, "url": None, "label": "CC0"}, None),
    ],
)
def test_the_licence_of_the_page_without_a_list(
    type_: str, declared: dict[str, Any], value: str | None
) -> None:
    found = computed(field(type_=type_, page_sources=["license"]), page_data={"license": declared})
    assert (found.values["a"].value if "a" in found.values else None) == value


# URIs

CODES = parse_vocabulary(
    {
        "key": "codes",
        "name": LABEL,
        "closed": False,
        "entries": [
            {"value": "p", "label": {"de": "Primar"}, "uri": "https://v.example/p"},
            {"value": "oeh:s", "label": {"de": "Sek"}},
        ],
    }
)


def uris(
    *fields: dict[str, Any], manual: Mapping[str, Any] | None = None, **known: Any
) -> dict[str, Any]:
    """What `uris_of` says after the values were stored."""
    wanted_ = definition(*fields)
    found = compute(
        wanted_, None, facts(**known), manual or {}, MATCHERS | {"codes": Matcher(CODES)}
    )
    stored = {key: Value.load(value.dump()) for key, value in found.values.items()}
    return uris_of(wanted_.fields, stored, found.notes)


def test_the_uris_of_values() -> None:
    level = field("l", "vocabulary", vocabulary="levels")
    code = field("c", "vocabulary", vocabulary="codes", multiple=True)
    text = field("t", "url")
    fixed = {"l": "Primary", "c": ["Primar", "Sek", "Neu"], "t": "https://a.example"}
    # Only the entries of lists have any, and a code none that its list does not say.
    assert uris(level, code, text, fixed=fixed) == {
        "l": "https://v.example/p",
        "c": ["https://v.example/p", None, None],
    }
    assert uris(level, code, manual={"l": "https://v.example/s/", "c": ["Sek"]}) == {
        "l": LEVELS_SEK
    }
    # Whoever knows the URI may enter it, too.
    assert uris(code, manual={"c": ["http://v.example/p"]}) == {"c": ["https://v.example/p"]}


def test_the_uris_in_an_object() -> None:
    inner = [
        field("l", "vocabulary", vocabulary="levels"),
        field("c", "vocabulary", vocabulary="codes"),
        field("t"),
    ]
    values = [{"l": "Sek I", "c": "Primar", "t": "x"}, {"t": "y"}]
    found = uris(field("o", "object", fields=inner, multiple=True), fixed={"o": values})
    assert found == {"o": [{"l": LEVELS_SEK, "c": "https://v.example/p"}, None]}


LICENSED = [
    field("k", page_sources=["license"]),
    field("v", page_sources=["license_version"]),
]


@pytest.mark.parametrize(
    ("declared", "manual", "expected"),
    [
        ({"id": "CC-BY-SA-4.0"}, {}, f"{CC}/licenses/by-sa/4.0/"),
        ({"id": "CC0-1.0"}, {}, f"{CC}/publicdomain/zero/1.0/"),
        ({"label": "CC BY-SA"}, {}, None),
        # Made for one country: its own address if the page has it, and never the general one.
        ({"url": f"{CC}/licenses/by/3.0/de/"}, {}, f"{CC}/licenses/by/3.0/de/"),
        ({"label": "CC BY 3.0 DE"}, {}, None),
        ({"id": "CC-BY-SA-4.0"}, {"k": "CC BY"}, None),  # the version was that of another one
        ({"label": "All rights reserved"}, {}, None),
    ],
)
@pytest.mark.parametrize("type_", ["text", "vocabulary"])
def test_the_uri_of_a_licence(
    declared: dict[str, Any], manual: dict[str, Any], expected: str | None, type_: str
) -> None:
    declared = {"source": "json-ld", "confidence": "high"} | declared
    keys = [{"value": one, "label": LABEL} for one in ("CC_BY", "CC_BY_SA", "CC_0")]
    list_ = parse_vocabulary({"key": "cc", "name": LABEL, "entries": keys})
    more = {"vocabulary": "cc"} if type_ == "vocabulary" else {}
    wanted_ = definition(LICENSED[0] | {"type": type_} | more, LICENSED[1])
    known = facts(page_data={"license": declared})
    found = compute(wanted_, None, known, manual, {"cc": Matcher(list_)})
    assert uris_of(wanted_.fields, found.values, found.notes).get("k") == expected


def test_the_version_that_a_user_has_corrected() -> None:
    declared = {"id": "CC-BY-SA-4.0", "source": "json-ld", "confidence": "high"}
    key = LICENSED[0] | {"type": "vocabulary", "vocabulary": "cc"}
    entries = [{"value": "CC_BY_SA", "label": LABEL}]
    list_ = parse_vocabulary({"key": "cc", "name": LABEL, "entries": entries})
    wanted_ = definition(key, LICENSED[1])
    known = facts(page_data={"license": declared})
    found = compute(wanted_, None, known, {"v": "3.0"}, {"cc": Matcher(list_)})
    uri = uris_of(wanted_.fields, found.values, found.notes)["k"]
    assert uri == f"{CC}/licenses/by-sa/3.0/"


# What found words mean


SUBJECTS = {
    "subject": Matcher(
        Vocabulary(
            key="subject",
            name=Label(de="Fach"),
            entries=(
                Entry(value="s/380", label=Label(de="Mathematik")),
                Entry(value="s/460", label=Label(de="Physik")),
                Entry(value="s/1", label=Label(de="Methode, Konzept")),
            ),
        )
    )
}


def in_list(facts: Facts, **changes: Any) -> tuple[Any, Any, Any]:
    """The value, the note and the open words of a field with a list."""
    about = {"key": "fach", "label": Label(de="Fach"), "type": "vocabulary", "multiple": True}
    about |= {"vocabulary": "subject", "page_sources": ("keywords",)}
    one = FieldDef.model_validate(about | changes)
    found = compute(SetDefinition(fields=(one,)), None, facts, {}, SUBJECTS, with_words=True)
    assert compute(SetDefinition(fields=(one,)), None, facts, {}, SUBJECTS).words is None
    value = found.values.get("fach")
    return value and value.value, found.notes.get("fach"), (found.words or {}).get("fach")


def test_words_that_are_not_in_the_list_are_listed() -> None:
    page = {"keywords": ["Mathe LK", "Physik", "Mathe  lk"]}
    note = "Mathe LK | Mathe lk"
    assert in_list(Facts("u", page_data=page)) == (["s/460"], note, ["Mathe LK"])
    # What a user has said about it counts, however the word is written.
    said = {"fach": {"mathe lk": "s/380"}}
    facts = Facts("u", page_data=page, value_map=said)
    assert in_list(facts) == (["s/380", "s/460"], None, None)
    left_out = Facts("u", page_data=page, value_map={"fach": {"mathe lk": None}})
    assert in_list(left_out) == (["s/460"], None, None)
    # An entry that has left the list decides nothing any more.
    gone = Facts("u", page_data=page, value_map={"fach": {"mathe lk": "s/999"}})
    assert in_list(gone) == (["s/460"], note, ["Mathe LK"])


def test_a_place_with_several_words_in_one_text() -> None:
    facts = Facts("u", selected={"fach": ["Mathematik, Physik; Werken", "Methode, Konzept"]})
    assert in_list(facts) == (["s/380", "s/460", "s/1"], "Werken", ["Werken"])
    whole = Facts("u", selected=facts.selected, value_map={"fach": {"werken": "s/460"}})
    assert in_list(whole)[0] == ["s/380", "s/460", "s/1"]
    # The whole text, if a user has decided about it.
    text = Facts("u", selected={"fach": ["Bruch, Dezimal"]}, value_map={"fach": {}})
    assert in_list(text)[2] == ["Bruch", "Dezimal"]
    text = Facts(
        "u", selected={"fach": ["Bruch, Dezimal"]}, value_map={"fach": {"bruch, dezimal": "s/380"}}
    )
    assert in_list(text) == (["s/380"], None, None)
    single = Facts("u", selected={"fach": "Mathe"}, value_map={"fach": {"mathe": "s/380"}})
    assert in_list(single, multiple=False) == ("s/380", None, None)


def test_a_list_that_is_open_knows_every_word() -> None:
    kind = field("k", "vocabulary", vocabulary="kinds", multiple=True, page_sources=["keywords"])
    page = {"page_data": {"keywords": ["Event", "Neu"]}}
    assert computed(kind, **page).values["k"].value == ["event", "Neu"]
    assert words_of(kind, **page) == {}


def test_only_words_that_could_have_been_the_value_are_listed() -> None:
    page = {"keywords": ["Werken"]}
    done = Facts("u", page_data=page, imported={"fach": {"Fach": "Physik"}})
    assert in_list(done) == (["s/460"], None, None)
    assert in_list(Facts("u", page_data=page, fixed={"fach": "Physik"}))[2] is None
    assert in_list(Facts("u", page_data={"keywords": ["x" * 201]}))[2] is None  # a text
    # Neither the answers of a model nor corrections go through the map.
    said = {"base": {"fach": {"value": ["Werken"], "model": "m"}}}
    facts = Facts("u", answers=said, value_map={"fach": {"werken": "s/380"}})
    assert in_list(facts) == (None, "Werken", None)
