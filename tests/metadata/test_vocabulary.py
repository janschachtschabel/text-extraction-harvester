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
