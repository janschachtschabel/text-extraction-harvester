"""Raw values in the form of their field."""

import json
import math
import time
from typing import Any

import pytest

from harvester.metadata.definition import FieldDef
from harvester.metadata.values import Normalized, normalize
from harvester.metadata.vocabulary import Matcher, parse_vocabulary

ENTRIES = [
    {"value": "http://x.example/380", "label": {"de": "Mathematik"}, "synonyms": ["Mathe"]},
    {"value": "bio", "label": {"de": "Biologie"}},
    {"value": "mk", "label": {"de": "Methode, Konzept"}},
]
MATCHERS = {
    key: Matcher(
        parse_vocabulary(
            {"key": key, "name": {"de": "V"}, "closed": key == "closed", "entries": ENTRIES}
        )
    )
    for key in ("closed", "open")
}


LICENSES = Matcher(
    parse_vocabulary(
        {
            "key": "licences",
            "name": {"de": "L"},
            "entries": [{"value": "by-sa", "label": {"de": "CC BY-SA"}}],
        }
    )
)


def test_a_licence_fits_a_list_that_names_it_as_people_do() -> None:
    """The pages and the language model bring the key that the lists of the templates have."""
    data = {"key": "k", "label": {"de": "K"}, "type": "vocabulary", "vocabulary": "licences"}
    field = FieldDef.model_validate(data)
    assert normalize(field, "CC_BY_SA", {"licences": LICENSES}).value == "by-sa"
    assert normalize(field, "CC_BY", {"licences": LICENSES}).value is None


def one(type_: str, raw: object, *, imported: bool = False, **values: Any) -> Normalized:
    data = {"key": "k", "label": {"de": "K"}, "type": type_} | values
    return normalize(FieldDef.model_validate(data), raw, MATCHERS, imported=imported)


@pytest.mark.parametrize(
    ("type_", "raw", "value"),
    [
        ("text", "  a \n b ", "a b"),
        ("text", 12, "12"),
        ("text", "2024", "2024"),
        ("long_text", " a\n\nb ", "a\n\nb"),
        ("date", "2024-03-01", "2024-03-01"),
        ("date", "01.03.2024", "2024-03-01"),
        ("date", "1.3.2024", "2024-03-01"),
        ("date", "2024-03-01T10:00:00+01:00", "2024-03-01"),
        ("date", "2024", None),
        ("date", "2024-03", None),
        ("date", "31.02.2024", None),
        ("date", "2024-W10-5", None),
        ("datetime", "2024-03-01T10:00:00+01:00", "2024-03-01T10:00:00+01:00"),
        ("datetime", "01.03.2024, 20:00 Uhr", "2024-03-01T20:00:00"),
        ("datetime", "1.3.2024 9:05", "2024-03-01T09:05:00"),
        ("datetime", "2024-03-01", "2024-03-01"),
        ("datetime", "2024-03-01T25:00", None),
        ("time", "19:00", "19:00"),
        ("time", "9.30 Uhr", "09:30"),
        ("time", "19 Uhr", "19:00"),
        ("time", "25:00", None),
        ("number", "1,5", 1.5),
        ("number", "1.234,5", 1234.5),
        ("number", "1,234.5", 1234.5),
        ("number", "1.234.567", 1234567),
        ("number", "1.5", 1.5),
        ("number", 3.0, 3),
        ("number", 1.234, 1.234),
        ("number", 0.1 + 0.2, 0.1 + 0.2),
        ("number", 1e16, 10**16),
        ("number", 1e-07, 1e-07),
        ("number", 1e300, 1e300),
        ("number", math.inf, None),
        ("number", math.nan, None),
        ("number", 10**400, None),
        ("number", "0.00001", 1e-05),
        ("number", "0.30000000000000004", 0.1 + 0.2),
        ("number", "0.12345678901234567891", None),  # it would be cut
        ("number", "9" * 400, None),
        ("number", "etwa 5", None),
        ("number", "nan", None),
        ("number", True, None),
        ("integer", "1.200", 1200),
        ("integer", "12", 12),
        ("integer", "1,5", None),
        ("integer", 12, 12),
        ("integer", 12.0, 12),
        ("integer", 1.234, None),
        ("integer", 12.345, None),
        ("integer", 1e15, 10**15),
        ("integer", 1e300, None),
        ("integer", math.nan, None),
        ("integer", False, None),
        ("boolean", "ja", True),
        ("boolean", "No", False),
        ("boolean", False, False),
        ("boolean", "vielleicht", None),
        ("url", "https://a.example/x?y=1", "https://a.example/x?y=1"),
        ("url", "ftp://a.example/", None),
        ("url", "javascript:alert(1)", None),
        ("url", "a.example", None),
        ("url", "https://a.example/ b", None),
    ],
)
def test_each_type_reads_its_values(type_: str, raw: object, value: object) -> None:
    found = one(type_, raw)
    assert found.value == value
    assert type(found.value) is type(value)
    assert (found.note is None) == (value is not None)
    if value is None:
        assert found.note == (raw if isinstance(raw, str) else json.dumps(raw))


@pytest.mark.parametrize("raw", [None, "", " \n", [], {}, [None, ""]])
def test_nothing_is_nothing(raw: object) -> None:
    assert one("text", raw) == one("closed", raw, type="vocabulary", vocabulary="closed")
    assert one("text", raw) == Normalized()


@pytest.mark.parametrize(
    ("raw", "value", "note"),
    [
        ("Mathe", "http://x.example/380", None),
        ("mathematik ", "http://x.example/380", None),
        ("http://x.example/380", "http://x.example/380", None),
        ("https://x.example/380/", "http://x.example/380", None),
        ("Rechnen", None, "Rechnen"),
    ],
)
def test_a_closed_list_has_only_its_values(raw: str, value: str | None, note: str | None) -> None:
    assert one("vocabulary", raw, vocabulary="closed") == Normalized(value, note)


def test_an_open_list_takes_other_words_too() -> None:
    raw = ["Mathe", "Rechnen"]
    found = one("vocabulary", raw, vocabulary="open", multiple=True)
    assert found == Normalized(["http://x.example/380", "Rechnen"])


def test_what_does_not_fit_is_noted_and_the_rest_kept() -> None:
    found = one("vocabulary", "Mathe|Rechnen\nBiologie", vocabulary="closed", multiple=True)
    assert found == Normalized(["http://x.example/380", "bio"], "Rechnen")


def test_a_field_with_one_value_takes_the_first_usable_one() -> None:
    assert one("integer", ["x", "3", "4"]) == Normalized(3, "x | 4")
    assert one("text", "a, b; c") == Normalized("a, b; c")


def test_the_same_value_is_there_once() -> None:
    assert one("text", ["a", "a ", "b"], multiple=True) == Normalized(["a", "b"])


@pytest.mark.xdist_group("measured")
def test_many_values_are_compared_quickly() -> None:
    raw = [str(number % 30_000) for number in range(60_000)]
    began = time.process_time()
    assert len(one("text", raw, multiple=True).value) == 30_000
    assert time.process_time() - began < 2


@pytest.mark.parametrize(
    ("type_", "raw", "value"),
    [
        ("text", "a, b", ["a", "b"]),
        ("text", "Müller, Anna; Weber, Max", ["Müller, Anna", "Weber, Max"]),
        ("text", "a|b, c", ["a", "b", "c"]),
        ("number", "1,5; 2", [1.5, 2]),
        ("url", "https://a.example/1,2, https://b.example/", None),
    ],
)
def test_a_column_of_a_file_has_more_separators(type_: str, raw: str, value: Any) -> None:
    value = value or ["https://a.example/1,2", "https://b.example/"]
    assert one(type_, raw, multiple=True, imported=True).value == value


def test_only_a_column_splits_at_a_comma() -> None:
    assert one("text", "a, b", multiple=True).value == ["a, b"]
    assert one("text", "a, b", imported=True).value == "a, b"


def test_an_entry_with_a_comma_stays_whole() -> None:
    raw = "Methode, Konzept; Biologie"
    found = one("vocabulary", raw, vocabulary="closed", multiple=True, imported=True)
    assert found == Normalized(["mk", "bio"])


def test_nothing_is_cut_to_fit() -> None:
    assert one("text", "abcdef", max_length=5) == Normalized(None, "abcdef")
    assert one("text", "3.0 DE", pattern=r"\d\.\d") == Normalized(None, "3.0 DE")
    assert one("text", "3.0", pattern=r"\d\.\d") == Normalized("3.0")


@pytest.mark.xdist_group("measured")
@pytest.mark.parametrize(
    ("pattern", "text", "fits"),
    [
        ("a?" * 28 + "a" * 28, "a" * 28, True),
        ("(a+)+b", "a" * 1000, False),
        (r"\w*\d*\w*\d*\w*!", "a" * 1000, False),
    ],
)
def test_no_pattern_holds_up_the_service(pattern: str, text: str, fits: bool) -> None:
    """Python's own `re` needs years for these."""
    began = time.process_time()
    assert (one("text", text, pattern=pattern).value is not None) == fits
    assert time.process_time() - began < 1


OBJECT: dict[str, Any] = {
    "multiple": True,
    "fields": [
        {"key": "name", "label": {"de": "N"}, "type": "text"},
        {"key": "price", "label": {"de": "P"}, "type": "number"},
    ],
}


def test_an_object_has_its_sub_fields() -> None:
    raw = [{"name": "A", "price": "1,5"}, {"name": "B", "price": "frei", "x": 1}, "C", {}]
    raw.append({"price": 1.5, "name": "A"})  # the first one again
    found = one("object", raw, **OBJECT)
    assert found == Normalized([{"name": "A", "price": 1.5}, {"name": "B"}], found.note)
    assert found.note == "x: 1, price: frei | C"


def test_an_object_in_a_cell_is_read() -> None:
    assert one("object", '[{"name": "A"}]', imported=True, **OBJECT).value == [{"name": "A"}]
    assert one("object", "[{", imported=True, **OBJECT) == Normalized(None, "[{")


def test_a_note_is_short_and_can_be_stored() -> None:
    note = one("date", "x\ud800" * 1000).note
    assert note is not None
    assert len(note) == 500
    assert note.endswith("…")
    note.encode()
    assert one("text", "a\ud800").value == "a?"
