"""What the card of a proposal says that is not about the selection: a new source, other metadata,
a new set, other settings, or the start of the reading. See `_proposal_change.html`."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final
from urllib.parse import urlencode, urlsplit

from starlette.requests import Request

from harvester.accounts.service import Language
from harvester.chat.errors import ChatNotFoundError
from harvester.chat.service import ChatService
from harvester.metadata.definition import FieldDef
from harvester.metadata.errors import SetNotFoundError
from harvester.proposals.kinds import (
    FileOrder,
    MetadataChange,
    MetadataValues,
    NewSet,
    NewSource,
    Payload,
    Reading,
    ScheduleValues,
    SetChange,
    SettingsChange,
    SettingsValues,
    Stop,
)
from harvester.proposals.service import ProposalView
from harvester.sources.extent import Extent, area_of, root_of
from harvester.sources.service import SourceView
from harvester.sources.tree import host_name
from harvester.ui.chat_jobs import job_name, job_status, jobs_of
from harvester.ui.i18n import format_number, translate, translate_count
from harvester.ui.llm_words import profile_for
from harvester.ui.metadata_words import metadata_of, set_name
from harvester.ui.session import language_of, visitor
from harvester.ui.source_page import able_workers, sources_of
from harvester.ui.templating import about_text, limit_text, wait_text

_FIELDS: Final = 8  # names of a new set, else folded
_FACTS: Final = 10  # rows of a changed set, else folded
_SAME: Final = 3  # sources for the same website
_CHOICES: Final = ("format", "mode", "preview")  # their texts stand in `reading`


@dataclass(frozen=True)
class Fact:
    """A row: what it is about, how it will be, and how it is now."""

    label: str
    value: str
    before: str = ""
    note: str = ""  # quietly behind it


@dataclass(frozen=True)
class ExtentChoice:
    extent: Extent
    is_chosen: bool
    asks: str = ""  # the name of what has to be typed first; empty: one press is enough
    value: str = ""  # what stands in this field


@dataclass(frozen=True)
class ChangeCard:
    lead: str  # what it is about, large
    address: str  # below it, as text
    wish: str
    notes: Sequence[str]  # what follows from the click
    warnings: Sequence[str]
    facts: Sequence[Fact]
    more_facts: Sequence[Fact]  # folded away
    names: Sequence[Fact]  # the fields of a set, each with its kind
    more_names: Sequence[Fact]  # folded away
    same: Sequence[SourceView]  # the sources that a new one is like
    extents: Sequence["ExtentChoice"]  # how much of a website a new one can be about
    no_topic: str = ""  # why one of them is missing


def chats_of(request: Request) -> ChatService:
    service: ChatService = request.app.state.chats
    return service


def by_hand(view: ProposalView) -> str:
    """The page where a user can do the same without the card."""
    payload = view.payload
    if isinstance(payload, NewSource):
        if payload.extent is None:
            return "/sources/new?purpose=once" if payload.purpose == "once" else "/sources/new"
        known = {
            "purpose": "once" if payload.purpose == "once" else "",
            "goal": payload.extent,
            "start_url": payload.start_url or payload.website,
            "topic": ", ".join(payload.words) if payload.extent == "topic" else "",
        }
        return f"/sources/new?{urlencode({key: one for key, one in known.items() if one})}"
    if isinstance(payload, SetChange):
        return f"/metadata/sets/{payload.set_id}"
    if isinstance(payload, Stop):
        return "/jobs"
    if isinstance(payload, NewSet) or view.source_id is None:
        return "/metadata"
    tabs = {
        **{"metadata": "/metadata", "settings": "/settings", "reading": "/start"},
        **{"file": "/results"},
    }
    return f"/sources/{view.source_id}{tabs.get(view.kind, '')}"


def variant_of(payload: Payload) -> str:
    """The end of the keys of its texts, where a kind has two of them; else empty."""
    if isinstance(payload, Stop) and payload.pauses:
        return "pause"
    if isinstance(payload, NewSource) and payload.purpose == "once":
        return "order"
    return "set_copy" if isinstance(payload, SetChange) and payload.is_copy else ""


def change_card(
    request: Request, view: ProposalView, source: SourceView | None
) -> ChangeCard | None:
    """None: for a selection, or the source is gone."""
    language, payload = language_of(request), view.payload
    match payload:
        case NewSource():
            return _new_source(request, language, view, payload)
        case NewSet():
            return _new_set(language, payload)
        case MetadataChange() if source is not None:
            return _metadata(request, language, payload, source)
        case Stop():
            return _stop(request, language, payload)
        case SetChange():
            return _set_change(request, language, payload)
        case FileOrder() if source is not None:
            return _card(
                lead=translate(language, f"file_format.{payload.format}"), address=source.name
            )
        case SettingsChange():
            return _card(facts=_settings(language, payload))
        case Reading() if source is not None:
            return _reading(request, language, payload, source)
    return None


def _card(**values: Any) -> ChangeCard:
    usual: dict[str, Any] = {"lead": "", "address": "", "wish": ""}
    usual |= dict.fromkeys(
        ("notes", "warnings", "facts", "more_facts", "names", "more_names", "same", "extents"), ()
    )
    return ChangeCard(**(usual | values))


def _is_admin(request: Request) -> bool:
    user = visitor(request)
    return user is not None and user.role == "admin"


def _new_source(
    request: Request, language: Language, view: ProposalView, payload: NewSource
) -> ChangeCard:
    per_minute = translate_count(language, "change.per_minute", payload.pages_per_minute)
    only_texts = []
    if payload.with_metadata is False:
        texts = translate(language, "only_texts.title")
        only_texts.append(Fact(translate(language, "change.collects"), texts))
    if payload.extent is None and payload.search is not None:
        return _card(
            lead=", ".join(payload.search.terms),
            wish=payload.wish,
            notes=[translate(language, "change.search_follows")],
            facts=[
                Fact(
                    translate(language, "change.most_new"),
                    translate_count(language, "queue.found", payload.search.most_new),
                ),
                Fact(translate(language, "change.reads_at_most"), per_minute),
                *only_texts,
            ],
        )
    parts = urlsplit(payload.start_url or root_of(payload.website))
    is_foreign = _is_foreign(request, view)
    warnings = [translate(language, "change.foreign_address")] if is_foreign else []
    missing = able_workers(request, search=True)[1]
    extents = _extents(payload, can_search=missing is None)
    no_topic = translate(language, "change.no_topic") if missing == "no_search_worker" else ""
    if payload.search is not None:
        if missing is not None:
            warnings.append(wait_text(language, _is_admin(request), missing))
        return _card(
            lead=host_name(parts.netloc),
            wish=payload.wish,
            notes=[translate(language, "change.topic_follows")],
            warnings=warnings,
            facts=[
                Fact(translate(language, "change.words"), ", ".join(payload.search.terms)),
                *only_texts,
            ],
            extents=extents,
        )
    return _card(
        lead=host_name(parts.netloc),
        address=payload.start_url if parts.path.strip("/") or parts.query else "",
        wish=payload.wish,
        notes=[
            translate(
                language,
                "change.area_follows" if payload.extent == "area" else "change.website_follows",
            )
        ],
        warnings=warnings,
        extents=extents,
        no_topic=no_topic,
        same=sources_of(request).with_address(payload.start_url or "")[:_SAME],
        facts=[
            Fact(
                translate(language, "change.finds_at_most"),
                translate_count(language, "queue.found", payload.max_pages),
            ),
            Fact(translate(language, "change.reads_at_most"), per_minute),
            *only_texts,
        ],
    )


def _extents(payload: NewSource, *, can_search: bool) -> list[ExtentChoice]:
    chosen, address = payload.extent, payload.website
    has_area = area_of(address) is not None
    found = [
        ExtentChoice("whole", chosen == "whole"),
        ExtentChoice("area", chosen == "area", "" if has_area else "address", address),
    ]
    if can_search or chosen == "topic":
        words = ", ".join(payload.words)
        found.append(ExtentChoice("topic", chosen == "topic", "" if words else "words"))
    return found


def _is_foreign(request: Request, view: ProposalView) -> bool:
    """Whether the user has never named this address. The chat knows it."""
    user = visitor(request)
    if view.chat_id is None or user is None or view.state != "open":
        return False
    try:
        messages = chats_of(request).messages(view.chat_id, user.id)
    except ChatNotFoundError:
        return False
    return any(one.foreign_address for one in messages if one.proposal_id == view.id)


def _new_set(language: Language, payload: NewSet) -> ChangeCard:
    names = [
        Fact(one.label.get(language) or one.key, _kind_words(language, one))
        for one in payload.definition.fields
    ]
    most = _FIELDS if len(names) > _FIELDS + 1 else len(names)
    return _card(
        lead=payload.name,
        facts=[],
        notes=[translate_count(language, "change.fields", len(names))],
        names=names[:most],
        more_names=names[most:],
    )


def _kind_words(language: Language, field: FieldDef) -> str:
    words = [translate(language, f"field_type.{field.type}")]
    if field.multiple:
        words.append(translate(language, "change_field.several"))
    if field.required:
        words.append(translate(language, "change_field.required"))
    return ", ".join(words)


def _stop(request: Request, language: Language, payload: Stop) -> ChangeCard:
    facts = []
    for one in payload.jobs:
        job = jobs_of(request).get(one.kind, one.id)
        status = "" if job is None else job_status(language, job)
        facts.append(Fact(job_name(language, one.kind), one.name, note=status))
    key = "change.pause_follows" if payload.pauses else "change.stop_follows"
    return _card(facts=facts, notes=[translate(language, key)])


def _set_change(request: Request, language: Language, payload: SetChange) -> ChangeCard:
    old = set_name(language, payload.old_name)
    facts = []
    if payload.is_copy:
        notes = [translate(language, "change.copies", name=old)]
    else:
        notes = _used_by(request, language, payload.set_id)
        if payload.name != payload.old_name:
            name = translate(language, "change.name")
            facts.append(Fact(name, payload.name or "", payload.old_name))
    for one in payload.changes:
        if one.before is None and one.field is not None:
            words, field = "added", one.field
            note = translate(language, f"field_type.{field.type}")
        elif one.before is not None:
            words, field = "removed" if one.field is None else "changed", one.before
            note = "" if one.field is None else _field_words(language, field, one.field)
        else:
            continue
        label = translate(language, f"change_field.{words}")
        facts.append(Fact(label, field.label.get(language) or field.key, note=note))
    most = _FACTS if len(facts) > _FACTS + 1 else len(facts)
    return _card(
        lead=payload.name if payload.is_copy else old,
        facts=facts[:most],
        more_facts=facts[most:],
        notes=notes,
    )


def _used_by(request: Request, language: Language, set_id: int) -> list[str]:
    try:
        count = len(metadata_of(request).get_set(set_id).used_by)
    except SetNotFoundError:
        return []
    return [translate_count(language, "change.used_by", count)] if count else []


def _field_words(language: Language, old: FieldDef, new: FieldDef) -> str:
    """What becomes of a field, in a few words."""

    def words(key: str, **values: str) -> str:
        return translate(language, f"change_field.{key}", **values)

    found = []
    if new.label.get(language) != old.label.get(language):
        found.append(words("name", name=new.label.get(language)))
    elif new.label != old.label:
        found.append(words("other_name"))
    if new.type != old.type:
        found.append(translate(language, f"field_type.{new.type}"))
    if new.multiple != old.multiple:
        found.append(words("several" if new.multiple else "single"))
    if new.required != old.required:
        found.append(words("required" if new.required else "optional"))
    if new.vocabulary != old.vocabulary and new.type == old.type:
        found.append(words("vocabulary"))
    if new.instruction != old.instruction:
        found.append(words("instruction"))
    if new.page_sources != old.page_sources:
        found.append(words("page_sources"))
    return ", ".join(found)


def _changed(language: Language, values: Sequence[tuple[str, str, str | None]]) -> tuple[Fact, ...]:
    """``values``: which one (`change.<key>`), as it will be, and as it is. Only what changes."""
    return tuple(
        Fact(translate(language, f"change.{key}"), after, before or "")
        for key, after, before in values
        if after != before
    )


def _metadata(
    request: Request, language: Language, payload: MetadataChange, source: SourceView
) -> ChangeCard:
    after = _metadata_words(request, language, payload)
    before = {}
    if payload.before is not None:
        before = _metadata_words(request, language, payload.before)
    facts = _changed(language, [(key, value, before.get(key)) for key, value in after.items()])
    if after["set"] == before.get("set"):  # so that a reader sees that it was understood
        facts = (Fact(translate(language, "change.set"), after["set"]), *facts)
    notes, warnings = [], []
    if payload.llm:
        profile = profile_for(request, source.llm_profile_id)
        if profile is None:
            warnings.append(translate(language, "change.no_ai"))
        else:
            notes.append(translate(language, "llm_offer.goes_to", host=profile.host))
    return _card(facts=facts, notes=notes, warnings=warnings)


def _metadata_words(request: Request, language: Language, values: MetadataValues) -> dict[str, str]:
    name, extension = translate(language, "set_template.page_data.name"), values.extension
    try:
        found = None if values.set_id is None else metadata_of(request).get_set(values.set_id)
    except SetNotFoundError:
        found, name = None, translate(language, "proposal_problem.set_gone")
    if found is not None:
        name = set_name(language, found.name)
        labels = {one.key: one.label.get(language) for one in found.definition.extensions}
        extension = labels.get(extension or "") or extension
    words = {
        "set": name,
        "extension": extension or translate(language, "change.by_page"),
        "llm": translate(language, f"change_llm.{'on' if values.llm else 'off'}"),
    }
    if values.llm:
        cap = values.cap
        words["cap"] = (
            translate(language, "change.no_cap") if cap is None else limit_text(language, cap)
        )
    return words


def _settings(language: Language, payload: SettingsChange) -> Sequence[Fact]:
    after = _settings_words(language, payload)
    before = {} if payload.before is None else _settings_words(language, payload.before)
    return _changed(language, [(key, value, before.get(key)) for key, value in after.items()])


def _settings_words(language: Language, values: SettingsValues) -> dict[str, str]:
    words = {}
    for name, value in values.changes().items():
        if name in _CHOICES:
            words[name] = translate(language, f"reading.{name}.{value}")
        elif name == "languages":
            words[name] = ", ".join(value) or translate(language, "change.no_languages")
        elif name == "pages_per_minute":
            words[name] = format_number(language, value)
        else:
            words[name] = str(value)
    if values.purpose is not None:
        words["purpose"] = translate(language, f"change_purpose.{values.purpose}")
    if values.schedule is not None:
        words["schedule"] = _schedule(language, values.schedule)
    return words


def _schedule(language: Language, values: ScheduleValues) -> str:
    parts = [translate(language, f"schedule.{values.every}")]
    if values.every == "weekly" and values.day is not None:
        parts.append(translate(language, f"weekday.{values.day}"))
    if values.every in ("monthly", "yearly") and values.day is not None:
        parts.append(translate(language, "schedule.day_of_month", day=values.day))
    if values.every == "yearly" and values.month is not None:
        parts[-1] += f" {translate(language, f'month.{values.month}')}"
    if values.every != "never" and values.at:
        parts.append(translate(language, "change.at", time=values.at.removeprefix("0")))
    return ", ".join(parts)


def _reading(
    request: Request, language: Language, payload: Reading, source: SourceView
) -> ChangeCard:
    is_all = payload.what != "new"
    pages = translate_count(language, "queue.found", payload.pages)
    facts = [
        Fact(
            translate(language, "change.duration"),
            translate_count(language, "change.minutes", payload.minutes),
        )
    ]
    if source.llm_enabled or payload.cost is not None:
        cost = translate(language, "change.cost_unknown")
        if payload.cost is not None:
            cost = about_text(language, Decimal(payload.cost))
        facts.append(Fact(translate(language, "change.cost"), cost))
    if payload.file is not None:
        file = translate(language, f"file_format.{payload.file}")
        facts.append(Fact(translate(language, "change.file"), file))
    missing = able_workers(
        request,
        browser=source.mode == "browser",
        contract=source.contract,
        chosen=source.worker_ids,
    )[1]
    return _card(
        lead=translate(language, "change.at_most", what=pages) if is_all else pages,
        facts=facts,
        notes=[translate(language, f"change_reading.{payload.what}")],
        warnings=[] if missing is None else [wait_text(language, _is_admin(request), missing)],
    )
