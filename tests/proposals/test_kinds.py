"""What a proposal can say, and above all what it cannot."""

from typing import Any

import pytest
from pydantic import ValidationError

from harvester.metadata.errors import DefinitionError
from harvester.proposals.kinds import Kind, as_json, parse_payload
from harvester.sources.service import MAX_CHOICES
from harvester.updates.schedule import ScheduleInputError
from proposals.conftest import line

ONE = {"page_id": 4, "verdict": "take", "take": True}
FULL: dict[Kind, dict[str, Any]] = {
    "selection": {"lines": [line(1, "/blog/", "take")]},
    "source": {"kind": "website", "start_url": "https://e.example"},
    "metadata": {"set_id": None, "extension": None, "llm": False, "cap": "0.5"},
    "set": {"name": "Mine", "definition": {"fields": []}},
    "settings": {"name": "New", "schedule": {"every": "daily", "at": "03:00"}},
    "reading": {"what": "new", "pages": 3, "minutes": 1},
}


@pytest.mark.parametrize("kind", FULL)
def test_a_payload_comes_back_as_it_was_stored(kind: Kind) -> None:
    payload = parse_payload(kind, FULL[kind])
    assert parse_payload(kind, as_json(payload)) == payload


@pytest.mark.parametrize("kind", FULL)
@pytest.mark.parametrize("name", ["contract", "overview_urls", "delete", "removing", "feeds"])
def test_no_kind_can_delete(kind: Kind, name: str) -> None:
    with pytest.raises(ValidationError):
        parse_payload(kind, FULL[kind] | {name: True})


@pytest.mark.parametrize(
    ("kind", "changes"),
    [
        ("source", {"kind": "list"}),
        ("source", {"kind": "search", "start_url": None}),
        (
            "source",
            {"kind": "search", "start_url": None, "search": {"terms": ["x"], "take": "all"}},
        ),
        ("source", {"search": {"terms": ["x"]}}),
        ("settings", {"start_url": "https://other.example"}),
        ("settings", {"name": None, "schedule": None}),
        ("metadata", {"fixed_values": {}}),
        ("metadata", {"cap": "0"}),
        ("metadata", {"llm_profile_id": 2}),
        ("reading", {"what": "reset"}),
        ("selection", {"lines": [line(1, "/a/", "take"), line(1, "/b/", "take")]}),
        ("selection", {"lines": [line(1, "/a/", "take"), line(2, "/a/", "leave")]}),
        ("selection", {"lines": [line(1, "/a", "take")]}),
        ("selection", {"lines": [line(1, "/a/", "reject")]}),
        ("selection", {"lines": [line(1, "/a/", "take", singles=[ONE, ONE])]}),
        (
            "selection",
            {
                "lines": [
                    line(n, f"/{n}/", "take", singles=[ONE | {"take": n == 1}]) for n in (1, 2)
                ]
            },
        ),
        ("selection", {"lines": [line(1, "/a/", "take", singles=[ONE | {"page_id": 2**63}])]}),
        ("selection", {"lines": [line(n, f"/{n}/", "take") for n in range(1, MAX_CHOICES + 2)]}),
        ("metadata", {"set_id": 2**63}),
        ("metadata", {"set_id": 0}),
    ],
)
def test_what_is_refused(kind: Kind, changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        parse_payload(kind, FULL[kind] | changes)


def test_a_set_and_a_schedule_that_make_no_sense() -> None:
    field = {"key": "a", "type": "vocabulary", "label": {"de": "A", "en": "A"}}
    with pytest.raises((DefinitionError, ValidationError)):
        parse_payload("set", FULL["set"] | {"definition": {"fields": [field, field]}})
    with pytest.raises(ScheduleInputError):
        parse_payload("settings", {"schedule": {"every": "daily", "at": "25:00"}})


def test_single_pages_need_no_folder() -> None:
    singles = [{"page_id": 4, "verdict": "leave", "take": False}]
    one = {"number": 1, "is_rule": False, "verdict": "mixed", "choice": "ask", "singles": singles}
    other = one | {"number": 2, "singles": [singles[0] | {"page_id": 5}]}
    parse_payload("selection", {"lines": [one, other]})
