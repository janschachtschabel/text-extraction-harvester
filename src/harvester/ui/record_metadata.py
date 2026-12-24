"""What is known about a page and where it comes from, in the words of the reader."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from starlette.requests import Request

from harvester.accounts.service import Language
from harvester.metadata.definition import FieldDef, SetDefinition
from harvester.metadata.engine import Value, role_of
from harvester.metadata.values import number_text
from harvester.metadata.vocabulary import Matcher
from harvester.previews.paths import is_path
from harvester.records.service import FieldView, ManualView, RecordView
from harvester.ui.i18n import CATALOGUES, translate
from harvester.ui.metadata_words import metadata_of, set_name
from harvester.ui.session import accounts_of, language_of
from harvester.ui.source_page import sources_of
from harvester.ui.value_inputs import ValueInput, input_for

# Where the engine finds what a page says about teaching (LRMI).
_LRMI: Final = frozenset(
    {"educationalLevel", "educationalAlignment", "learningResourceType", "audience"}
    | {"educationalRole"}
)


def value_texts(
    language: Language,
    field: FieldDef,
    value: Any,
    matchers: Mapping[str, Matcher],
    *,
    pictures: bool = False,
) -> list[str]:
    """Each value in words; an object is one text with its parts. ``pictures``: leave the address
    of a screenshot, for a place that shows it."""
    if value is None:
        return []
    texts = []
    for one in value if isinstance(value, list) else [value]:
        if isinstance(one, bool):
            texts.append(translate(language, f"yes_no.{str(one).lower()}"))
        elif isinstance(one, dict):
            parts = {part.key: part for part in field.fields}
            texts.append(
                " · ".join(
                    f"{parts[key].label.get(language)}: "
                    + ", ".join(value_texts(language, parts[key], inner, matchers))
                    for key, inner in one.items()
                    if key in parts
                )
            )
        elif is_path(one) and not pictures:
            texts.append(translate(language, "picture.screenshot"))
        elif isinstance(one, float):
            texts.append(number_text(one))
        else:
            matcher = matchers.get(field.vocabulary or "")
            entry = matcher.match(str(one)) if matcher else None
            texts.append((entry.label.get(language) if entry else "") or str(one))
    return texts


@dataclass(frozen=True)
class ShownField:
    key: str
    label: str
    required: bool
    texts: Sequence[str]
    several: bool  # each text is a value of its own
    is_long: bool
    origin: str | None  # texts `origin_badge.<origin>`; None: there is no value
    detail: str  # where exactly, if that says more
    note: str
    note_kind: str  # why it was left out; texts `record_note.<kind>`
    by: str = ""  # who has corrected it, and when
    at: datetime | None = None
    before: Sequence[str] = ()  # without the correction
    before_origin: str | None = None
    input: ValueInput | None = None  # while it is being corrected
    goes_with: str = ""  # hidden by a correction of this: texts `record_meta.goes_with.<what>`
    chooses: bool = False  # the other fields depend on it

    @property
    def is_empty(self) -> bool:
        return self.origin is None and not self.note


@dataclass(frozen=True)
class ShownGroup:
    title: str
    fields: Sequence[ShownField]


@dataclass(frozen=True)
class ShownMetadata:
    set_name: str
    version: int
    groups: Sequence[ShownGroup]  # what is there or needed
    empty: Sequence[ShownField]
    kept: Mapping[str, str]  # corrections of fields that the set does not have any more


def _detail(language: Language, value: Value) -> str:
    detail = value.detail or ""
    if value.origin == "import":
        return translate(language, "record_meta.column", name=detail)
    if value.origin != "page":
        return ""
    if detail in _LRMI:
        return translate(language, "record_meta.lrmi")
    key = f"license_place.{detail.replace('-', '_')}"
    return translate(language, key) if key in CATALOGUES[language] else ""


def shown_metadata(
    request: Request, record: RecordView, edit: str | None = None, raw: Any = None
) -> ShownMetadata:
    """``edit``: the key of the field with a form; ``raw``: what was sent with it, if anything."""
    language, metadata = language_of(request), record.metadata
    definition = SetDefinition(
        fields=tuple(
            one.field for one in metadata.fields if one.field.vocabulary or one.field.fields
        )
    )
    lists = metadata_of(request).vocabularies_for(definition)
    matchers = {key: Matcher(one) for key, one in lists.items()}
    names = {one.id: one.name for one in accounts_of(request).list_users()}
    # Of the source now: a group that it does not have any more has no title.
    set_ = metadata_of(request).get_set(sources_of(request).get(record.source_id).metadata_set_id)
    titles = {one.id: one.label.get(language) for one in set_.definition.groups}
    chooser = set_.definition.type_field

    def shown(one: FieldView) -> ShownField:
        field, value, manual = one.field, one.value, one.manual
        computed = value.computed if value else None
        misfit = manual is not None and manual.value is not None and value and value.value is None
        kind = "found"
        if misfit:
            kind = "misfit"
        elif field.vocabulary and "license" not in field.page_sources:
            kind = "not_in_list"
        return ShownField(
            field.key,
            field.label.get(language),
            field.required,
            value_texts(language, field, value.value if value else None, matchers, pictures=True),
            field.multiple,
            field.type == "long_text",
            value.origin if value else None,
            _detail(language, value) if value else "",
            one.note or "",
            kind,
            names.get(manual.by or 0, "") if manual else "",
            manual.at if manual else None,
            value_texts(language, field, computed.value if computed else None, matchers),
            computed.origin if computed else None,
            _input(one, lists, language, raw) if field.key == edit else None,
            _goes_with(one),
            field.key == chooser,
        )

    groups: dict[str, list[ShownField]] = {}
    empty = []
    for view in metadata.fields:
        one = shown(view)
        if one.is_empty and not one.required:
            empty.append(one)
        else:
            groups.setdefault(titles.get(view.field.group, ""), []).append(one)
    return ShownMetadata(
        set_name(language, metadata.set_name),
        metadata.set_version,
        [ShownGroup(title, fields) for title, fields in groups.items()],
        empty,
        {key: _plain(one) for key, one in metadata.kept.items()},
    )


def _goes_with(one: FieldView) -> str:
    """Empty by itself, since a user has corrected the licence or image that the value was of."""
    value = one.value
    if one.manual or value is None or value.origin != "manual" or value.value is not None:
        return ""
    return "image" if role_of(one.field) == "image_origin" else "license"


def _input(one: FieldView, lists: Any, language: Language, raw: Any) -> ValueInput:
    if raw is None and one.value is not None:
        raw = one.value.value
    if raw is None and one.manual is not None:
        raw = one.manual.value  # it does not fit any more, and may need only a small change
    return input_for(one.field, "value", raw, lists, language)


def _plain(manual: ManualView) -> str:
    value = manual.value
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
