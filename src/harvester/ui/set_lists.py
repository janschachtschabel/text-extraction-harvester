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
from harvester.metadata.vocabulary import Entry, fold, is_uri
from harvester.ui.forms import Form
from harvester.ui.i18n import translate
from harvester.ui.metadata_words import mark, metadata_of, some_names

ROWS: Final = 25
OTHER: Final[Mapping[Language, Language]] = {"de": "en", "en": "de"}
INPUTS: Final = ("label", "other", "synonyms", "value", "uri")  # of a row
NEW_LIST: Final = "+new"  # no key of a list begins with a plus
NOT_YET: Final = "new"  # the mark of a row that is in the form and not in the list
type Typed = Mapping[str, str]  # one row of the form, by the names of its inputs


@dataclass(frozen=True)
class EntryRow:
    id: str  # for the page: the same as long as the value is
    old: str  # the value as it is stored
    seen: str
    form: Typed  # what its inputs show
    first: bool
    last: bool
    now: str = ""  # what somebody else has saved, where the inputs show something else

    @property
    def is_new(self) -> bool:
        """Typed for an entry that is not in the list any more."""
        return self.seen == NOT_YET

    @property
    def uri(self) -> str:
        """The address that its inputs name."""
        value, uri = self.form["value"].strip(), self.form["uri"].strip()
        return uri or (value if is_uri(value) else "")

    @property
    def is_uri_the_value(self) -> bool:
        """So one input is enough for both."""
        return bool(self.uri) and not self.form["uri"].strip()

    @property
    def is_unsaved(self) -> bool:
        return is_typed({**self.form, "seen": self.seen})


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
        "uri": entry.uri,
    }


def seen_row(row: Typed) -> str:
    """The mark of what its inputs show: so an untouched row is known as such."""
    return mark(*(row[one].replace("\r\n", "\n") for one in INPUTS))


def is_typed(row: Typed) -> bool:
    """Whether somebody has changed the row since the page was made."""
    return row["seen"] == NOT_YET or seen_row(row) != row["seen"]


def _differs(row: Typed, now: Typed, language: Language) -> str:
    """What is stored where the row says something else."""
    names = {
        "label": "entry_form.word",
        "other": f"field_form.label_{OTHER[language]}",
        "synonyms": "entry_form.synonyms",
        "value": "entry_form.uri"
        if is_uri(now["value"]) and not now["uri"]
        else "entry_form.value",
        "uri": "entry_form.uri",
    }
    return "; ".join(
        f"{translate(language, names[one])}: {', '.join(now[one].splitlines()) or '-'}"
        for one in INPUTS
        if row[one].replace("\r\n", "\n") != now[one]
    )


@dataclass(frozen=True)
class ListPlace:
    """Which entries of a long list are shown."""

    text: str = ""
    page: int = 1


def _matches(entry: Entry, wanted: str) -> bool:
    words = (entry.label.de, entry.label.en, entry.value, entry.uri, *entry.synonyms)
    return any(wanted in fold(one) for one in words)


def list_values(
    request: Request,
    view: SetView,
    place: Place,
    field: FieldDef,
    language: Language,
    at: ListPlace | None = None,
    typed: Sequence[Typed] = (),
) -> dict[str, Any]:
    """``typed``: changed rows of a form that could not be saved. All of them are shown, wherever
    their entries are now, and beside each what somebody else has saved there in between."""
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
    here = {one.value for one in every}
    waiting = {row["old"]: row for row in typed if row["seen"] != NOT_YET and row["old"] in here}

    def row_of(entry: Entry, is_first: bool, is_last: bool) -> EntryRow:
        now = entry_form(entry, language)
        seen, mine = seen_row(now), waiting.pop(entry.value, now)
        differs = _differs(mine, now, language) if mine.get("seen", seen) != seen else ""
        name = f"entry-{mark(entry.value)}"
        return EntryRow(name, entry.value, seen, mine, is_first, is_last, differs)

    rows = [
        row_of(one, number == 0 or bool(wanted), number == len(entries) - 1 or bool(wanted))
        for number, one in enumerate(entries[first : first + ROWS], first)
    ]
    # Others have moved these to another page.
    rows += [row_of(one, True, True) for one in every if one.value in waiting]
    lost = [row for row in typed if row["seen"] == NOT_YET or row["old"] not in here]
    rows += [
        EntryRow(f"entry-new-{number}", row["old"], NOT_YET, row, True, True)
        for number, row in enumerate(lost)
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
        "list_shared": shared_with(view, place, found, language),
        "list_edits": found.edits,
        "list_note": "",
        "list_problem": None,
        "list_add_problem": None,
        "list_form": Form(),
        "list_undo": None,
        "list_levels": False,
        "copied": False,
    }


def shared_with(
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
