"""The history of a page that was read: what each reading has changed, in words."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from starlette.requests import Request

from harvester.accounts.service import Language
from harvester.metadata.definition import FieldDef, SetDefinition
from harvester.metadata.vocabulary import Matcher
from harvester.records.service import RecordView
from harvester.ui.i18n import translate, translate_count
from harvester.ui.lists import Pager, Place, pager_of
from harvester.ui.metadata_words import metadata_of
from harvester.ui.record_metadata import value_texts
from harvester.ui.session import language_of
from harvester.ui.source_page import updates_of
from harvester.updates.report import CONTENT, TITLE
from harvester.updates.service import ChangeView


@dataclass(frozen=True)
class ShownChange:
    label: str
    at: datetime
    old: str  # empty: there was nothing
    new: str
    old_words: str = ""  # of a text, of which only the place of the change is shown
    new_words: str = ""


@dataclass(frozen=True)
class History:
    changes: Sequence[ShownChange]
    total: int
    last_at: datetime | None
    pager: Pager


def history_of(request: Request, record: RecordView, place: Place, kept: str = "") -> History:
    """``kept``: the list that the reader came from, for the links to other pages of it."""
    language = language_of(request)
    service = updates_of(request)
    found = service.history(record.id, place.page, place.rows)
    last = found.items[0].at if found.items and found.page == 1 else None
    if found.page > 1:
        last = service.history(record.id, 1, 1).items[0].at
    fields = {one.field.key: one.field for one in record.metadata.fields}
    named = tuple(fields[key] for key in {one.key for one in found.items} if key in fields)
    lists = metadata_of(request).vocabularies_for(SetDefinition(fields=named))
    matchers = {key: Matcher(one) for key, one in lists.items()}
    path = f"/sources/{record.source_id}/results/{record.id}"

    def address(page: int) -> str:
        return f"{path}?{urlencode({'page': page} | ({'list': kept} if kept else {}))}"

    return History(
        [_shown(language, one, fields.get(one.key), matchers) for one in found.items],
        found.total,
        last,
        pager_of(found, place.rows, address, card="history"),
    )


def _shown(
    language: Language,
    change: ChangeView,
    field: FieldDef | None,
    matchers: Mapping[str, Matcher],
) -> ShownChange:
    if change.key == CONTENT:
        old, new = change.old or {}, change.new or {}
        words = [
            translate_count(language, "history.words", one.get("words", 0)) for one in (old, new)
        ]
        label = translate(language, "record.text")
        return ShownChange(label, change.at, _excerpt(old), _excerpt(new), *words)
    if change.key == TITLE:
        label = translate(language, "page_field.title")
        return ShownChange(label, change.at, change.old or "", change.new or "")

    def text(side: Any) -> str:
        value = side.get("value") if isinstance(side, dict) else side
        if field is not None:
            return ", ".join(value_texts(language, field, value, matchers))
        return ", ".join(map(_plain, value if isinstance(value, list) else [value]))

    label = field.label.get(language) if field is not None else change.key
    return ShownChange(label, change.at, text(change.old), text(change.new))


def _excerpt(side: Mapping[str, Any]) -> str:
    """The place of the change in a text, with a sign where the text goes on."""
    text: str = side.get("text", "").strip()
    if len(text.split()) >= side.get("words", 0):
        return text
    return f"{'' if text[:1].isupper() else '… '}{text}{'' if text[-1:] in tuple('.!?') else ' …'}"


def _plain(value: Any) -> str:
    """Of a field that the set does not have any more."""
    if value is None or isinstance(value, str):
        return value or ""
    return json.dumps(value, ensure_ascii=False)
