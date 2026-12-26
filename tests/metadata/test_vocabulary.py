"""Lists of values and what finds their entries."""

from typing import Any

import pytest

from harvester.metadata.errors import DefinitionError
from harvester.metadata.vocabulary import MAX_ENTRIES, Matcher, Vocabulary, parse_vocabulary

MATHS = "http://w3id.org/openeduhub/vocabs/discipline/380"
SUBJECTS = [
    {"value": MATHS, "label": {"de": "Mathematik", "en": "Mathematics"}, "synonyms": ["Mathe"]},
    {"value": "daz", "label": {"de": "Deutsch als Zweitsprache"}, "synonyms": ["DaZ"]},
    {"value": "s1", "label": {"de": "Suchmaschine"}},
    {"value": "s2", "label": {"de": "Suchmaschine"}},
    {"value": "x1", "label": {"de": "Eins"}, "synonyms": ["Zahl", "Mathematik"]},
    {"value": "x2", "label": {"de": "Zwei"}, "synonyms": ["Zahl"]},
    {"value": "a-b", "label": {"de": "Schüler - Lehrer"}},
]


def vocabulary(entries: Any = SUBJECTS, **values: Any) -> Vocabulary:
    return parse_vocabulary({"key": "v", "name": {"de": "Fach"}, "entries": entries} | values)


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        (MATHS, MATHS),
        (MATHS.replace("http:", "https:"), MATHS),
        (f"{MATHS}/", MATHS),
        ("Mathematik", MATHS),  # a label goes before the synonym of another entry
        ("mathematik ", MATHS),
        ("MATHEMATICS", MATHS),
        ("Mathe", MATHS),
        ("Mathe\u00admatik", MATHS),  # a soft hyphen
        ("daz", "daz"),
        ("Deutsch\u00a0als  Zweitsprache", "daz"),
        ("Schu\u0308ler \u2013 Lehrer", "a-b"),
        ("s2", "s2"),
        ("Suchmaschine", None),  # which one?
        ("Zahl", None),
        ("Mathematk", None),  # nothing is guessed
        ("Math", None),
        ("", None),
    ],
)
def test_a_word_finds_its_entry(raw: str, value: str | None) -> None:
    entry = Matcher(vocabulary()).match(raw)
    assert (entry and entry.value) == value


@pytest.mark.parametrize(
    ("entries", "path", "code"),
    [
        ([{"value": "a", "label": {}}], "entries.0.label", "missing"),
        ([{"value": "", "label": {"de": "A"}}], "entries.0.value", "invalid"),
        ([{"label": {"de": "A"}}], "entries.0.value", "missing"),
        (
            [{"value": f"{scheme}://a/b", "label": {"de": "A"}} for scheme in ("http", "https")],
            "entries.1.value",
            "twice",
        ),
        (["A"], "entries.0", "invalid"),
    ],
)
def test_an_entry_that_does_not_fit_is_named(entries: Any, path: str, code: str) -> None:
    with pytest.raises(DefinitionError) as caught:
        vocabulary(entries)
    assert [(one.path, one.code) for one in caught.value.problems] == [(path, code)]


def test_there_is_a_bound_for_entries() -> None:
    entries = [{"value": str(number), "label": {"de": "x"}} for number in range(MAX_ENTRIES + 1)]
    assert len(vocabulary(entries[1:]).entries) == MAX_ENTRIES
    with pytest.raises(DefinitionError) as caught:
        vocabulary(entries)
    assert [one.code for one in caught.value.problems] == ["too_many"]


def test_a_name_is_needed() -> None:
    with pytest.raises(DefinitionError):
        vocabulary(name={})


def test_the_fingerprint_changes_with_the_entries_and_not_with_the_name() -> None:
    first = vocabulary()
    assert vocabulary(name={"de": "Fächer"}).fingerprint == first.fingerprint
    assert vocabulary(closed=False).fingerprint != first.fingerprint
    assert vocabulary(SUBJECTS[1:]).fingerprint != first.fingerprint


SA = "https://creativecommons.org/licenses/by-sa/4.0/"


def test_a_code_has_its_uri_beside_it() -> None:
    entries: list[dict[str, Any]] = [
        {"value": "sa", "label": {"de": "Teilen"}, "uri": SA},
        {"value": MATHS, "label": {"de": "Mathematik"}},
        {"value": "oeh:x", "label": {"de": "X"}},
        # Another entry has this as its value, which counts more.
        {"value": "m", "label": {"de": "M"}, "uri": MATHS},
        {"value": "one", "label": {"de": "A"}, "uri": "https://a.example/two"},
        {"value": "two", "label": {"de": "B"}, "uri": "https://a.example/two"},
    ]
    found = vocabulary(entries)
    assert [one.address for one in found.entries[:3]] == [SA, MATHS, ""]
    matcher = Matcher(found)
    for raw in (SA, SA.replace("https", "HTTP").rstrip("/"), "sa", "Teilen"):
        assert matcher.match(raw) is found.entries[0]
    assert matcher.match(MATHS) is found.entries[1]
    assert matcher.match("https://a.example/two") is None  # nobody knows which of them


def test_a_uri_that_says_nothing_is_not_kept() -> None:
    """So a list from before there were URIs has the same fingerprint, and the same file."""
    old = vocabulary([{"value": "a", "label": {"de": "A"}}, {"value": MATHS, "label": {"de": "M"}}])
    new = vocabulary(
        [
            {"value": "a", "label": {"de": "A"}, "uri": " "},
            {"value": MATHS, "label": {"de": "M"}, "uri": f"{MATHS}/"},
        ]
    )
    assert new.fingerprint == old.fingerprint
    assert not any("uri" in one for one in new.dump_entries())
    # That of this list with the harvester of commit 9e04770.
    assert old.fingerprint == "7477c9217cc72b37abe35a9d7115cf8be1cd6f81d1896b67d53f73e8368bff11"
    mapped = vocabulary([{"value": "a", "label": {"de": "A"}, "uri": SA}])
    assert mapped.dump_entries() == [{"value": "a", "label": {"de": "A"}, "uri": SA}]
    assert mapped.fingerprint != vocabulary([{"value": "a", "label": {"de": "A"}}]).fingerprint


@pytest.mark.parametrize(
    "uri", ["oeh:format/online", "www.a.example", "javascript:alert(1)", "https://", "https://a b"]
)
def test_a_uri_is_a_web_address(uri: str) -> None:
    with pytest.raises(DefinitionError) as caught:
        vocabulary([{"value": "a", "label": {"de": "A"}, "uri": uri}])
    assert [(one.path, one.code) for one in caught.value.problems] == [("entries.0.uri", "invalid")]
