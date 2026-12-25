"""The list of values below the field that uses it: what `_set_list.html` shows."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from starlette.requests import Request

from harvester.accounts.service import Language
from harvester.metadata.definition import FieldDef
from harvester.metadata.editing import Place
from harvester.metadata.service import SetView, VocabularyView
from harvester.metadata.vocabulary import Entry, fold
from harvester.ui.forms import Form
from harvester.ui.metadata_words import mark, metadata_of, some_names

ROWS: Final = 25
OTHER: Final[Mapping[Language, Language]] = {"de": "en", "en": "de"}
INPUTS: Final = ("label", "other", "synonyms", "value")  # of a row
NEW_LIST: Final = "+new"  # no key of a list begins with a plus
type Typed = Mapping[str, str]  # one row of the form, by the names of its inputs


@dataclass(frozen=True)
class EntryRow:
    id: str  # for the page: the same as long as the value is
    old: str  # the value as it is stored
    seen: str
    form: Typed  # what its inputs show
    first: bool
    last: bool


def entry_form(entry: Entry, language: Language) -> dict[str, str]:
    """What the inputs of a row show for it."""
    label = entry.label.model_dump()
    shown = entry.label.get(language)
    other = label[OTHER[language]]
    return {
        "label": shown,
        "other": other if other != shown else "",
        "synonyms": "\n".join(entry.synonyms),
        "value": entry.value,
    }


def seen_row(row: Typed) -> str:
    """The mark of what its inputs show: so an untouched row is known as such."""
    return mark(*(row[one].replace("\r\n", "\n") for one in INPUTS))


@dataclass(frozen=True)
class ListPlace:
    """Which entries of a long list are shown."""

    text: str = ""
    page: int = 1


def _matches(entry: Entry, wanted: str) -> bool:
    words = (entry.label.de, entry.label.en, entry.value, *entry.synonyms)
    return any(wanted in fold(one) for one in words)


def list_values(
    request: Request,
    view: SetView,
    place: Place,
    field: FieldDef,
    language: Language,
    at: ListPlace | None = None,
    typed: Mapping[str, Typed] | None = None,
) -> dict[str, Any]:
    """``typed``: rows of the form by their old values, which could not be saved."""
    lists = metadata_of(request).list_vocabularies()
    found = next((one for one in lists if one.vocabulary.key == field.vocabulary), None)
    if found is None:
        return {"list": None}
    at = at or ListPlace()
    every = found.vocabulary.entries
    wanted = fold(at.text)
    entries = [one for one in every if _matches(one, wanted)] if wanted else list(every)
    pages = max(-(-len(entries) // ROWS), 1)
    page = min(max(at.page, 1), pages)
    first = (page - 1) * ROWS
    typed = typed or {}
    rows = [
        EntryRow(
            f"entry-{mark(one.value)}",
            one.value,
            seen_row(entry_form(one, language)),
            typed.get(one.value) or entry_form(one, language),
            number == 0 or bool(wanted),
            number == len(entries) - 1 or bool(wanted),
        )
        for number, one in enumerate(entries[first : first + ROWS], first)
    ]
    return {
        "list": found,
        "list_name": found.vocabulary.name.get(language),
        "list_total": len(every),
        "list_found": len(entries),
        "list_rows": rows,
        "list_page": page,
        "list_pages": pages,
        "list_text": at.text,
        "list_editable": view.builtin_key is None and not found.builtin,
        "list_shared": _shared(view, place, found, language),
        "list_note": "",
        "list_problem": None,
        "list_add_problem": None,
        "list_form": Form(),
        "list_undo": None,
        "list_levels": False,
        "copied": False,
    }


def _shared(
    view: SetView, place: Place, found: VocabularyView, language: Language
) -> dict[str, str]:
    """Who else uses the list: other sets, and other fields of this one."""
    path = "/".join(place)
    fields = [name for at, name in _users(view, found.vocabulary.key, language) if at != path]
    sets: Sequence[str] = [one for one in found.used_by if one != view.name]
    return {
        "sets": some_names(language, sets),
        "fields": ", ".join(dict.fromkeys(fields)),
    }


def _users(view: SetView, key: str, language: Language) -> list[tuple[str, str]]:
    """The places and names of the fields with this list."""
    found = []

    def walk(parent: Place, fields: Sequence[FieldDef]) -> None:
        for one in fields:
            place = (*parent, one.key)
            if one.vocabulary == key:
                found.append(("/".join(place), one.label.get(language)))
            walk(place, one.fields)

    walk(("-",), view.definition.fields)
    for extension in view.definition.extensions:
        walk((extension.key,), extension.fields)
    return found


def undo_text(number: int, entry: Entry) -> str:
    """What brings a deleted entry back."""
    return json.dumps({"number": number, "entry": entry.model_dump(mode="json")})
