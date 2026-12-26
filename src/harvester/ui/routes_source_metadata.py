"""Which metadata the pages of a source get, and from where: step 3 of a new source, later the tab
"Metadata"."""

import asyncio
import contextlib
import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any, Final

from anyio import from_thread
from fastapi import APIRouter
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language
from harvester.llm.errors import ProfileNotFoundError
from harvester.llm.figures import Draft
from harvester.metadata.definition import FieldDef, Origin, SetDefinition
from harvester.metadata.errors import (
    ExtensionNotFoundError,
    MetadataInputError,
    SetNotFoundError,
)
from harvester.metadata.models import PAGE_DATA
from harvester.metadata.service import SetView, offered
from harvester.metadata.values import normalize
from harvester.metadata.vocabulary import Matcher, fold
from harvester.queue.dispatcher import Dispatcher, Needs, NoWorkerError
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
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other, visitor
from harvester.ui.source_page import (
    CHOOSE_PAGES,
    head_values,
    may_change,
    metadata_news,
    source_page,
    sources_of,
)
from harvester.ui.templating import cap_text, error_text, render, wait_text
from harvester.ui.update_words import ScheduleCost, schedule_cost
from harvester.ui.value_inputs import ValueInput, checked, input_for, raw_of
from harvester.workers.client import (
    MAX_SELECTORS,
    ExtractOptions,
    PageResult,
    Selector,
    WorkerClient,
)
from harvester.workers.errors import WorkerError

router = APIRouter()

_TEST_SECONDS: Final = 60  # for a page in the browser of a worker
_CHECK_SECONDS: Final = 15  # for the selectors alone, when they are saved
_MOST_NAMED: Final = 4  # fields that stay empty
# What few pages say of themselves:
_RARE: Final = ("educational_level", "resource_type", "audience")
_MOST_GROUPS: Final = 6  # names of groups on the card of a set
_MOST_SETS: Final = 6  # that are shown at once; of more only the first ones
_FIRST_SETS: Final = 4


@dataclass(frozen=True)
class _Rule:
    """A selector as it was entered."""

    css: str = ""
    attr: str = ""
    all: bool = False

    def selector(self) -> Selector:
        return Selector(css=self.css, attr=self.attr or None, all=self.all)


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
    extension: str | None = None
    fixed: Mapping[str, Any] = field(default_factory=dict)  # as `raw_of` gives them
    rules: Mapping[str, _Rule] = field(default_factory=dict)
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


def _stored(request: Request, card: SourceCard, columns: Sequence[Column]) -> _Draft:
    source = card.source
    draft = _Draft(
        metadata_of(request).get_set(source.metadata_set_id),
        _stored_llm(request, source),
        source.extension,
        source.fixed_values,
        {
            key: _Rule(one["css"], one.get("attr") or "", bool(one.get("all")))
            for key, one in source.selectors.items()
        },
        source.import_map,
    )
    if _is_new(card) and not source.import_map:
        draft = replace(draft, columns=_proposed(draft, columns))
    return draft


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
    llm = _stored_llm(request, card.source)
    if form["llm_shown"]:  # else there was nothing to choose
        llm = _Llm(form["llm"] == "on", whole_number(form["llm_profile"]), form["llm_cap"].strip())
    draft = _Draft(view, llm, form["extension"] if form["extension"] in extensions else None)
    fixed, rules = draft.fields("fixed"), draft.fields("selector")
    given = dict(zip(form.all("column"), form.all("column_field"), strict=False))
    draft = replace(
        draft,
        fixed={
            key: raw_of(fixed[key], form, f"fixed/{key}")
            for key in form.all("fixed_field")
            if key in fixed
        },
        rules={
            key: _Rule(
                form[f"css/{key}"].strip(), form[f"attr/{key}"].strip(), form[f"all/{key}"] == "on"
            )
            for key in form.all("selector_field")
            if key in rules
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


@dataclass(frozen=True)
class _RuleRow:
    key: str
    label: str
    rule: _Rule
    found: Sequence[str] | None  # by the last test; None: there was none
    value: str = ""  # what becomes of it, where that is something else
    left: str = ""  # what does not fit
    beats_page: bool = False  # the page may say something here, too


@dataclass(frozen=True)
class _Tested:
    """What a page has at the selectors, or why nobody knows."""

    found: Mapping[str, Any] = field(default_factory=dict)
    problem: str = ""
    refused: bool = False  # the worker does not understand a selector


def _names(language: Language, fields: Mapping[str, FieldDef]) -> list[tuple[str, str]]:
    return [(key, one.label.get(language)) for key, one in fields.items()]


def _rule_rows(
    language: Language, draft: _Draft, matchers: Mapping[str, Matcher], tested: _Tested | None
) -> list[_RuleRow]:
    rows, fields = [], draft.fields("selector")
    for key, rule in draft.rules.items():
        if key not in fields:
            continue
        one = fields[key]
        beats_page = "page" in one.origins and bool(one.page_sources)
        row = _RuleRow(key, one.label.get(language), rule, None, beats_page=beats_page)
        if tested is not None and not tested.problem and rule.css:
            raw = tested.found.get(key)
            found = [str(text) for text in (raw if isinstance(raw, list) else [raw]) if text]
            result = normalize(one, raw, matchers)
            values = result.value if isinstance(result.value, list) else [result.value]
            texts = [
                _label_of(one, value, matchers, language) for value in values if value is not None
            ]
            value = ", ".join(texts) if texts != found else ""
            row = replace(row, found=found, value=value, left=result.note or "")
        rows.append(row)
    return rows


def _label_of(
    field: FieldDef, value: Any, matchers: Mapping[str, Matcher], language: Language
) -> str:
    entry = matchers[field.vocabulary].match(value) if field.vocabulary else None
    return (entry.label.get(language) if entry else "") or str(value)


def _first_page(request: Request, source_id: int) -> str:
    return sources_of(request).page_to_try(source_id) or ""


def _form_values(
    request: Request,
    card: SourceCard,
    draft: _Draft,
    columns: Sequence[Column],
    *,
    tested: _Tested | None = None,
    test_url: str = "",
    opened: str = "",
) -> dict[str, Any]:
    """For the part of the form that depends on the set. ``opened``: the section that a button
    was in."""
    language = language_of(request)
    fixed, rules = draft.fields("fixed"), draft.fields("selector")
    shown = SetDefinition(fields=tuple({**fixed, **rules}.values()))
    vocabularies = metadata_of(request).vocabularies_for(shown)
    matchers = {key: Matcher(one) for key, one in vocabularies.items()}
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
    test_url = test_url or _first_page(request, card.source.id)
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
        "rules": _rule_rows(language, draft, matchers, tested),
        "rules_free": _names(language, {k: v for k, v in rules.items() if k not in draft.rules}),
        "tested": tested,
        "test_url": test_url,
        "opened": opened,
        "offer": offer,
        "rarely_stated": _rarely_stated(language, draft),
        "set_for_ai": set_name(language, other.name) if other else "",
        "schedule_cost": _schedule_cost(request, card.source, draft.llm),
    }


def _rarely_stated(language: Language, draft: _Draft) -> str:
    """The names of what mostly stays empty unless a model or a user says it."""
    given = {*draft.fixed, *draft.rules, *draft.columns.values()}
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
    llm = _Llm(asked["llm"] == "on", whole_number(asked["llm_profile"]), asked["llm_cap"].strip())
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
    if action == "add_selector":
        if form["new_selector"] in draft.fields("selector"):
            draft = replace(draft, rules=dict(draft.rules) | {form["new_selector"]: _Rule()})
        return page(draft, opened="selectors")
    if action == "drop_selector":
        rules = {key: rule for key, rule in draft.rules.items() if key != about}
        return page(replace(draft, rules=rules), opened="selectors")
    if action == "test":
        tested = _test(request, card.source, draft, form["test_url"].strip())
        more: dict[str, Any] = {
            "tested": tested,
            "test_url": form["test_url"].strip(),
            "opened": "selectors",
        }
        return page(draft, **more)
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
    selectors: dict[str, Selector] = {}
    for key, rule in draft.rules.items():
        if not rule.css:
            continue
        try:
            selectors[key] = rule.selector()
        except ValidationError:
            problem = Problem(422, translate(language, "selector.too_long"), f"css/{key}")
            return page(draft, problem, opened="selectors")
    if selectors and {key: one.model_dump() for key, one in selectors.items()} != source.selectors:
        # One that no worker understands would break the reading of every page.
        tested = _test(request, source, draft, "", seconds=_CHECK_SECONDS)
        if tested.refused:
            problem = Problem(422, tested.problem, "selectors")
            return page(draft, problem, opened="selectors")
    metadata = SourceMetadata(
        metadata_set_id=_set_id(draft),
        extension=draft.extension,
        fixed_values=fixed,
        selectors=selectors,
        import_map=draft.columns,
    )
    llm = draft.llm
    # A cap that nobody sees is none.
    chosen = SourceLlm(llm.enabled, llm.profile_id, read_cap(llm.cap) if llm.enabled else None)
    try:
        sources_of(request).change_metadata(source.id, metadata, by, llm=chosen, seen=seen)
    except SourceInputError as error:
        problem = Problem(422, translate(language, f"source_input.{error.problem}"), "llm_cap")
        return page(draft, problem)
    except MetadataInputError as error:
        problem = Problem(422, translate(language, f"metadata_input.{error.problem}"), "selectors")
        return page(draft, problem, opened="selectors")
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


# Trying selectors at a page


def _test(
    request: Request, source: SourceView, draft: _Draft, url: str, *, seconds: float = _TEST_SECONDS
) -> _Tested:
    """Read one page of the source with all selectors of the form. Without an address it is the
    first page, read the fast way."""
    language = language_of(request)

    def failed(key: str, *, refused: bool = False) -> _Tested:
        return _Tested(problem=translate(language, key), refused=refused)

    service = sources_of(request)
    page = url or _first_page(request, source.id)
    if not page or not service.has_page(source.id, page):  # no worker reads a foreign address
        return failed("selector.page_unknown")
    names = {f"f{number}": key for number, key in enumerate(draft.rules, 1) if draft.rules[key].css}
    if not names:
        return failed("selector.none")
    if len(names) > MAX_SELECTORS:
        return failed("metadata_input.too_many_selectors")
    mode = source.mode if url else "fast"
    try:
        options = ExtractOptions(
            mode=mode,
            format=source.format,
            contract=source.contract,
            languages=tuple(source.languages),
            selectors={name: draft.rules[key].selector() for name, key in names.items()},
        )
    except ValidationError:
        return failed("selector.too_long")
    dispatcher: Dispatcher = request.app.state.dispatcher
    needs = Needs(
        contract=source.contract,
        browser=mode == "browser",
        workers=source.workers,
    )

    async def read() -> PageResult:
        chosen = dispatcher.pick(needs)

        def call(client: WorkerClient) -> Any:
            return client.extract(page, options, enforce=chosen.features.compliance_choice)

        async with asyncio.timeout(seconds):
            return await dispatcher.call(
                call, worker_id=chosen.id, agreement=source.id if source.contract else None
            )

    try:
        result = from_thread.run(read)
    except NoWorkerError as error:
        user = visitor(request)
        is_admin = user is not None and user.role == "admin"
        return _Tested(problem=wait_text(language, is_admin, error.reason))
    except TimeoutError:
        return failed("selector.too_slow")
    except WorkerError as error:
        if error.kind == "refused":
            return failed("selector.refused", refused=True)
        return failed("selector.no_answer")
    if result.data is None or result.status == "failed":
        return _Tested(problem=error_text(language, result.error_code or "unknown", "what"))
    values = result.data.structured.values if result.data.structured else {}
    return _Tested({key: values.get(name) for name, key in names.items()})
