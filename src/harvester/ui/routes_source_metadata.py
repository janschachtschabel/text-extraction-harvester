"""Which metadata the pages of a source get, and from where: step 3 of a new source, later the tab
"Metadata"."""

import contextlib
import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any, Final, Literal

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language
from harvester.llm.errors import ProfileNotFoundError
from harvester.llm.figures import Draft
from harvester.metadata.definition import FieldDef, Origin, SetDefinition
from harvester.metadata.errors import (
    ExtensionNotFoundError,
    SetNotFoundError,
)
from harvester.metadata.models import PAGE_DATA
from harvester.metadata.service import SetView, offered
from harvester.metadata.vocabulary import Matcher, fold
from harvester.sources.errors import (
    AdminNeededError,
    SourceBusyError,
    SourceChangedError,
    SourceInputError,
)
from harvester.sources.service import (
    Column,
    SourceCard,
    SourceDraft,
    SourceLlm,
    SourceMetadata,
    SourceView,
)
from harvester.ui.forms import Form, Problem, RowId, SentForm, incomplete, whole_number
from harvester.ui.i18n import translate, translate_count
from harvester.ui.llm_words import USUAL_CAP, offer_for, read_cap, set_for_ai
from harvester.ui.metadata_words import metadata_of, set_name
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import (
    CHOOSE_PAGES,
    head_values,
    may_change,
    metadata_news,
    source_page,
    sources_of,
)
from harvester.ui.templating import cap_text, render
from harvester.ui.update_words import ScheduleCost, schedule_cost
from harvester.ui.value_inputs import ValueInput, checked, input_for, raw_of
from harvester.workers.client import (
    Selector,
)

router = APIRouter()

_TEST_SECONDS: Final = 60  # for a page in the browser of a worker
_CHECK_SECONDS: Final = 15  # for the selectors alone, when they are saved
_MOST_NAMED: Final = 4  # fields that stay empty
# What few pages say of themselves:
_RARE: Final = ("educational_level", "resource_type", "audience")
_MOST_GROUPS: Final = 6  # names of groups on the card of a set
_MOST_SETS: Final = 6  # that are shown at once; of more only the first ones
_FIRST_SETS: Final = 4


# Where the values come from: only from what the pages say of themselves, or from the rules for this
# website, too, or from a model that reads every page.
type _Way = Literal["page", "rules", "ai"]


@dataclass(frozen=True)
class _Llm:
    """The choice about the language model as it was entered."""

    enabled: bool
    profile_id: int | None
    cap: str


@dataclass(frozen=True)
class _Draft:
    """What the form shows; the values by the keys of the fields."""

    chosen: SetView
    llm: _Llm
    way: _Way = "page"
    extension: str | None = None
    fixed: Mapping[str, Any] = field(default_factory=dict)  # as `raw_of` gives them
    columns: Mapping[str, str] = field(default_factory=dict)

    @property
    def definition(self) -> SetDefinition:
        return self.chosen.definition

    def fields(self, origin: Origin) -> dict[str, FieldDef]:
        """Those that may have a value from there. The field that chooses an extension has one
        already when the source has chosen it."""
        extensions = self.definition.extensions
        given = any(one.key == self.extension and one.type_value for one in extensions)
        return {
            one.key: one
            for one in self.definition.fields_for(self.extension)
            if origin in one.origins and not (given and one.key == self.definition.type_field)
        }


# From the source, and from the form


def _is_new(card: SourceCard) -> bool:
    """Whether the way to a new source is not over yet."""
    return card.last_run is None


def _proposed(definition: _Draft, columns: Sequence[Column]) -> dict[str, str]:
    """A column that is called like a field belongs to it."""
    free = definition.fields("import")
    names = {
        fold(name): key
        for key, one in reversed(free.items())
        for name in (one.label.en, one.label.de, key)
        if name
    }
    found: dict[str, str] = {}
    for column in columns:
        key = names.get(fold(column.name))
        if key and key not in found.values():
            found[column.name] = key
    return found


def _stored_llm(request: Request, source: SourceView) -> _Llm:
    cap = source.llm_cap if source.llm_enabled else source.llm_cap or USUAL_CAP
    return _Llm(source.llm_enabled, source.llm_profile_id, cap_text(language_of(request), cap))


def _stored_way(source: SourceView) -> _Way:
    return "rules" if source.rules_on else "ai" if source.llm_enabled else "page"


def _stored(request: Request, card: SourceCard, columns: Sequence[Column]) -> _Draft:
    source = card.source
    draft = _Draft(
        metadata_of(request).get_set(source.metadata_set_id),
        _stored_llm(request, source),
        _stored_way(source),
        source.extension,
        source.fixed_values,
        source.import_map,
    )
    if _is_new(card) and not source.import_map:
        draft = replace(draft, columns=_proposed(draft, columns))
    return draft


def _way_in(form: Form) -> _Way | None:
    ways: tuple[_Way, ...] = ("page", "rules", "ai")
    return next((one for one in ways if one == form["way"]), None)


def _llm_in(form: Form, way: _Way) -> _Llm:
    """Beside rules the model only fills what these leave empty, and only with a tick."""
    is_on = way == "ai" or (way == "rules" and form["llm"] == "on")
    return _Llm(is_on, whole_number(form["llm_profile"]), form["llm_cap"].strip())


def _sent(
    request: Request, form: Form, card: SourceCard, columns: Sequence[Column]
) -> _Draft | None:
    """What the form says, for the set that is chosen in it. None: not one of our forms, or the
    set is gone."""
    set_id = whole_number(form["set"])
    if set_id is None:
        return None
    try:
        view = metadata_of(request).get_set(set_id)
    except SetNotFoundError:
        return None
    is_same = form["shown_set"] == form["set"]  # else the rest of the form is about another set
    extensions = {one.key for one in view.definition.extensions}
    way = _way_in(form) or _stored_way(card.source)
    llm = _stored_llm(request, card.source)
    if form["llm_shown"]:  # else there was nothing to choose
        llm = _llm_in(form, way)
    draft = _Draft(view, llm, way, form["extension"] if form["extension"] in extensions else None)
    fixed = draft.fields("fixed")
    given = dict(zip(form.all("column"), form.all("column_field"), strict=False))
    draft = replace(
        draft,
        fixed={
            key: raw_of(fixed[key], form, f"fixed/{key}")
            for key in form.all("fixed_field")
            if key in fixed
        },
        columns={name: key for name, key in given.items() if key in draft.fields("import")},
    )
    if not is_same and _is_new(card):
        draft = replace(draft, columns=_proposed(draft, columns) | dict(draft.columns))
    return draft


# The page


@dataclass(frozen=True)
class _SetChoice:
    id: int
    name: str
    text: str
    chosen: bool
    is_default: bool


def _set_choices(request: Request, chosen: int, own: int) -> list[_SetChoice]:
    """``chosen`` in the form; ``own``: the set that the source has, also if it is hidden."""
    language = language_of(request)
    choices = []
    for view in offered(metadata_of(request).list_sets(), {chosen, own}):
        name, text = view.name, view.description
        if view.builtin_key:
            name = set_name(language, name)
            text = translate(language, f"set_template.{view.builtin_key}.text")
        used = {one.group for one in view.definition.fields if one.active}
        groups = [one.label.get(language) for one in view.definition.groups if one.id in used]
        holds = translate_count(
            language, "sets.fields", sum(one.active for one in view.definition.fields)
        )
        if groups:
            more = " …" if len(groups) > _MOST_GROUPS else ""
            holds = f"{holds}: {', '.join(groups[:_MOST_GROUPS])}{more}"
        if extensions := len(view.definition.extensions):
            holds = f"{holds}, {translate_count(language, 'sets.extensions', extensions)}"
        text = f"{text} {holds}." if text else f"{holds}."
        choices.append(_SetChoice(view.id, name, text, view.id == chosen, view.is_default))
    return choices


def _folded(choices: Sequence[_SetChoice]) -> tuple[list[_SetChoice], list[_SetChoice]]:
    """The sets that are shown at once, and the rest if there are many: the chosen one, the
    default and the first ones always stay in sight."""
    if len(choices) <= _MOST_SETS:
        return list(choices), []
    first = {one.id for one in choices[:_FIRST_SETS]}
    shown = [one for one in choices if one.id in first or one.chosen or one.is_default]
    return shown, [one for one in choices if one not in shown]


def _names(language: Language, fields: Mapping[str, FieldDef]) -> list[tuple[str, str]]:
    return [(key, one.label.get(language)) for key, one in fields.items()]


def _form_values(
    request: Request,
    card: SourceCard,
    draft: _Draft,
    columns: Sequence[Column],
    *,
    opened: str = "",
) -> dict[str, Any]:
    """For the part of the form that depends on the set. ``opened``: the section that a button
    was in."""
    language = language_of(request)
    fixed = draft.fields("fixed")
    vocabularies = metadata_of(request).vocabularies_for(
        SetDefinition(fields=tuple(fixed.values()))
    )
    inputs: list[tuple[str, ValueInput]] = [
        (key, input_for(fixed[key], f"fixed/{key}", raw, vocabularies, language))
        for key, raw in draft.fixed.items()
        if key in fixed
    ]
    offer = offer_for(
        request,
        card.source.id,
        Draft(_set_id(draft), draft.extension, draft.llm.profile_id),
        card.selected,
    )
    other = set_for_ai(request, but=draft.chosen.id) if offer.state == "no_fields" else None
    chooser = next(
        (one for one in draft.definition.fields if one.key == draft.definition.type_field), None
    )
    return {
        "source": card.source,
        "draft": draft,
        "extensions": [(one.key, one.label.get(language)) for one in draft.definition.extensions],
        "chooser": chooser.label.get(language) if chooser else "",
        "columns": columns,
        "column_fields": _names(language, draft.fields("import")),
        "fixed": inputs,
        "fixed_free": _names(language, {k: v for k, v in fixed.items() if k not in draft.fixed}),
        "takes_rules": bool(draft.fields("selector")),
        "rule_count": len(card.source.selectors.keys() & draft.fields("selector").keys()),
        "opened": opened,
        "offer": offer,
        "rarely_stated": _rarely_stated(language, draft),
        "set_for_ai": set_name(language, other.name) if other else "",
        "schedule_cost": _schedule_cost(request, card.source, draft.llm),
    }


def _rarely_stated(language: Language, draft: _Draft) -> str:
    """The names of what mostly stays empty unless a model or a user says it."""
    given = {*draft.fixed, *draft.columns.values()}
    names = [
        one.label.get(language)
        for key, one in draft.fields("llm").items()
        if key not in given
        and (not one.page_sources or one.page_sources[0] in _RARE)
        and one.vocabulary
    ] or [
        one.label.get(language)
        for key, one in draft.fields("llm").items()
        if key not in given and not one.page_sources
    ]
    if len(names) > _MOST_NAMED:
        names = [*names[: _MOST_NAMED - 1], f"{names[_MOST_NAMED - 1]} …"]
    return ", ".join(names)


def _schedule_cost(request: Request, source: SourceView, llm: _Llm) -> ScheduleCost | None:
    cap = read_cap(llm.cap)
    if llm.enabled and cap == 0:  # what was entered is no limit
        return None
    choice = SourceLlm(llm.enabled, llm.profile_id, cap)
    return schedule_cost(request, source, source.schedule, choice)


def _set_id(draft: _Draft) -> int | None:
    return None if draft.chosen.builtin_key == PAGE_DATA else draft.chosen.id


def _page(
    request: Request,
    source_id: int,
    draft: _Draft | None = None,
    problem: Problem | None = None,
    seen: str = "",
    **more: Any,
) -> Response:
    """``seen``: the mark of the settings that the form began with, while it is still open."""
    # Before the rest: what somebody saves in between then counts as a change.
    seen = seen or sources_of(request).metadata_mark(source_id)
    values = head_values(request, source_id, "metadata")
    card: SourceCard = values["card"]
    columns = sources_of(request).columns(source_id) if card.source.kind == "list" else []
    wanted = draft is not None or card.source.with_metadata
    draft = draft or _stored(request, card, columns)
    values |= _form_values(request, card, draft, columns, **more)
    own = metadata_of(request).get_set(card.source.metadata_set_id).id
    shown, folded = _folded(_set_choices(request, draft.chosen.id, own))
    values |= {
        "sets": shown,
        "more_sets": folded,
        "step": _is_new(card),
        "seen": seen,
        "wanted": wanted,
        "saved": request.query_params.get("saved") == "1",
        "news": metadata_news(request, source_id),
    }
    if for_live_part(request):  # a problem is said in its place, since htmx shows no 4xx
        return render(request, "_source_metadata_fields.html", wrong=problem, **values)
    return source_page(request, "source_metadata.html", values | {"wrong": problem}, problem)


@router.get("/sources/{source_id}/metadata")
def source_metadata(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    card = sources_of(request).card(source_id)
    draft = None
    if wanted := request.query_params.get("set"):  # from the page of a set, or from the chat
        columns = sources_of(request).columns(source_id) if card.source.kind == "list" else []
        draft = _sent(request, Form(set=wanted), card, columns)
        if draft is not None and not _is_new(card):  # what fits into this set, too, stays
            draft = replace(_stored(request, card, columns), chosen=draft.chosen, extension=None)
    return _page(request, source_id, draft)


@router.get("/sources/{source_id}/metadata/cost")
def schedule_cost_part(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """What the schedule would cost with the limit in the address. Only htmx asks for it."""
    if not for_live_part(request):
        return see_other(f"/sources/{source_id}/metadata")
    source, asked = sources_of(request).get(source_id), Form(request.query_params)
    llm = _llm_in(asked, _way_in(asked) or _stored_way(source))
    cost = _schedule_cost(request, source, llm)
    return render(request, "_schedule_cost.html", source=source, schedule_cost=cost)


@router.post("/sources/{source_id}/metadata")
def change_metadata(
    request: Request, user: CurrentUser, source_id: RowId, form: SentForm
) -> Response:
    """Save, or one of the buttons that only change what the form shows."""
    service = sources_of(request)
    card = service.card(source_id)
    if not may_change(card.source, user):
        raise AdminNeededError
    if form["wanted"] == "no" and form["action"] in ("", "save"):
        return _want_only_texts(request, card, user.id, form["seen"])
    columns = service.columns(source_id) if card.source.kind == "list" else []
    page = partial(_page, request, source_id, seen=form["seen"])
    draft = _sent(request, form, card, columns)
    if draft is None:
        return _page(request, source_id, problem=incomplete(request))
    action, _, about = form["action"].partition(":")
    if action == "add_fixed":
        if form["new_fixed"] in draft.fields("fixed"):
            draft = replace(draft, fixed=dict(draft.fixed) | {form["new_fixed"]: None})
        return page(draft, opened="fixed")
    if action == "drop_fixed":
        fixed = {key: raw for key, raw in draft.fixed.items() if key != about}
        return page(replace(draft, fixed=fixed), opened="fixed")
    if action == "show" or (form["shown_set"] != form["set"] and not _is_new(card)):
        # Without a script the fields on the page are those of another set.
        return page(draft)
    return _save(request, card, draft, user.id, form["seen"])


def _save(request: Request, card: SourceCard, draft: _Draft, by: int, seen: str) -> Response:
    source, language = card.source, language_of(request)
    page = partial(_page, request, source.id, seen=seen)
    fields = draft.fields("fixed")
    definition = SetDefinition(fields=tuple(fields[key] for key in draft.fixed))
    lists = metadata_of(request).vocabularies_for(definition)
    matchers = {key: Matcher(one) for key, one in lists.items()}
    fixed: dict[str, Any] = {}
    for key, raw in draft.fixed.items():
        value, text = checked(language, fields[key], raw, matchers)
        if text:
            problem = Problem(422, text, f"fixed/{key}")
            return page(draft, problem, opened="fixed")
        if value is not None:
            fixed[key] = value
    metadata = SourceMetadata(
        metadata_set_id=_set_id(draft),
        extension=draft.extension,
        fixed_values=fixed,
        selectors={key: Selector.model_validate(one) for key, one in source.selectors.items()},
        import_map=draft.columns,
        rules_on=draft.way == "rules",
    )
    llm = draft.llm
    # A cap that nobody sees is none.
    chosen = SourceLlm(llm.enabled, llm.profile_id, read_cap(llm.cap) if llm.enabled else None)
    try:
        sources_of(request).change_metadata(source.id, metadata, by, llm=chosen, seen=seen)
    except SourceInputError as error:
        problem = Problem(422, translate(language, f"source_input.{error.problem}"), "llm_cap")
        return page(draft, problem)
    except SourceChangedError:
        # Shown with a new mark: whoever has read this and saves again means it.
        problem = Problem(409, translate(language, "source_metadata.changed"))
        return _page(request, source.id, draft, problem)
    except SourceBusyError:
        problem = Problem(409, translate(language, "problem.source_in_use"))
        return page(draft, problem)
    except (
        SetNotFoundError,
        ExtensionNotFoundError,
        ProfileNotFoundError,
    ):  # removed in this moment
        return _page(request, source.id, problem=incomplete(request))
    if not source.with_metadata:
        _want_pictures(request, card, by, wanted=True)
    if draft.way == "rules" and not source.selectors:  # where they are made
        return see_other(f"/sources/{source.id}/rules")
    return _next_page(card)


def _want_only_texts(request: Request, card: SourceCard, by: int, seen: str) -> Response:
    source_id = card.source.id
    try:
        sources_of(request).want_only_texts(source_id, by, seen=seen or None)
    except SourceChangedError:
        text = translate(language_of(request), "source_metadata.changed")
        return _page(request, source_id, problem=Problem(409, text))
    except SourceBusyError:
        text = translate(language_of(request), "problem.source_in_use")
        return _page(request, source_id, problem=Problem(409, text))
    _want_pictures(request, card, by, wanted=False)
    return _next_page(card)


def _want_pictures(request: Request, card: SourceCard, by: int, *, wanted: bool) -> None:
    """Pictures of the pages belong to the metadata: before the first reading they are made with
    them, or not at all. Later that is a setting of its own."""
    if not _is_new(card):
        return
    names = [one.name for one in dataclasses.fields(SourceDraft)]
    draft = SourceDraft(**{name: getattr(card.source, name) for name in names})
    draft = replace(draft, preview=SourceDraft("list").preview if wanted else "none")
    with contextlib.suppress(SourceBusyError):  # it is no reason to refuse the rest
        sources_of(request).update(card.source.id, draft, by)


def _next_page(card: SourceCard) -> Response:
    source = card.source
    if _is_new(card):
        # The set may be chosen before the pages, which come next then.
        way = "/start" if card.selected else f"?note={CHOOSE_PAGES}"
        return see_other(f"/sources/{source.id}{way}")
    return see_other(f"/sources/{source.id}/metadata?saved=1")
