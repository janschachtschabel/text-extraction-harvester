"""The rules of a source: where on its pages the values of the fields are, and what the words that
were found there mean. Both can be suggested, and neither needs a language model."""

from dataclasses import dataclass
from functools import partial
from typing import Any, Final

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.metadata.definition import FieldDef, SetDefinition
from harvester.metadata.errors import MetadataInputError
from harvester.metadata.runner import MetadataRunner
from harvester.metadata.vocabulary import Matcher, Vocabulary
from harvester.rules.candidates import Place
from harvester.rules.drafts import Places, Words
from harvester.rules.news import RuleNews
from harvester.rules.service import (
    CAP,
    MOST_SAMPLES,
    JobView,
    Kind,
    fields_for_places,
    fields_with_lists,
    saved_places,
)
from harvester.sources.errors import AdminNeededError, SourceBusyError, SourceChangedError
from harvester.sources.service import SourceView
from harvester.ui.forms import Form, Problem, RowId, SentForm, SentUpload
from harvester.ui.i18n import translate, translate_count
from harvester.ui.metadata_words import json_file, metadata_of
from harvester.ui.proposal_cards import caller_of
from harvester.ui.proposal_words import ask_error_text
from harvester.ui.rule_rows import (
    SentWords,
    as_file,
    from_file,
    merged,
    place_rows,
    places_in_form,
    selectors_of,
    word_fields,
    words_in_form,
)
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import (
    after_metadata,
    head_values,
    may_change,
    metadata_news,
    records_of,
    rules_of,
    source_page,
    sources_of,
)
from harvester.ui.templating import about_text, limit_text, render
from harvester.workers.client import Selector

router = APIRouter()

_OWN_REASONS: Final = ("no_pages", "no_worker", "old_worker", "unreadable")
_USUALLY_SHOWN: Final = 6  # fields without a place that are not folded away


@dataclass(frozen=True)
class _Lists:
    """The fields of the set of a source, with what belongs to them."""

    for_places: list[FieldDef]
    with_words: dict[str, FieldDef]
    vocabularies: dict[str, Vocabulary]
    matchers: dict[str, Matcher]


def _lists(request: Request, source: SourceView) -> _Lists:
    metadata = metadata_of(request)
    definition = metadata.get_set(source.metadata_set_id).definition
    places = fields_for_places(definition, source.extension)
    words = fields_with_lists(definition)
    every = {one.key: one for one in (*places, *words.values())}
    vocabularies = metadata.vocabularies_for(SetDefinition(fields=tuple(every.values())))
    matchers = {key: Matcher(one) for key, one in vocabularies.items()}
    return _Lists(places, words, vocabularies, matchers)


# What the page shows


def _reason_text(request: Request, view: JobView | None) -> str:
    """Why the last job has come to nothing; empty: it has not."""
    if view is None or view.state != "failed" or view.reason is None:
        return ""
    language = language_of(request)
    if view.reason in _OWN_REASONS:
        return translate(language, f"rules_failed.{view.reason}")
    return ask_error_text(language, view.reason)  # type: ignore[arg-type]


def _progress(request: Request, view: JobView) -> dict[str, Any]:
    language = language_of(request)
    if view.waits:
        text = translate(language, "rules.waits")
    elif view.kind == "words":
        text = translate(language, "rules.asking_words")
    elif view.step == "asking":
        text = translate(language, "rules.asking_places")
    else:
        text = translate_count(language, "rules.reading", view.total) if view.total else ""
    return {
        "kind": view.kind,
        "text": text or translate(language, "rules.begins"),
        "done": view.done,
        "total": view.total,
    }


def _place_values(
    request: Request,
    source: SourceView,
    lists: _Lists,
    chosen: dict[str, Place | None] | None = None,
    form: Form | None = None,
) -> dict[str, Any]:
    """``chosen``: by the form that is shown again."""
    language, service = language_of(request), rules_of(request)
    job = service.latest(source.id, "places")
    found = job.places if job else Places()
    saved = saved_places(source)
    shown: dict[str, Place | None] = {**saved, **found.chosen} if chosen is None else chosen
    news = service.news([source.id]).get(source.id, RuleNews())
    rows = place_rows(
        language,
        lists.for_places,
        lists.matchers,
        shown,
        saved,
        found,
        source.value_map,
        dict(news.broken),
    )
    first = set(form["shown"].split(",")) if form else {one.key for one in rows if one.place}
    others = [one for one in rows if one.key not in first]
    if len(others) <= _USUALLY_SHOWN:
        others = []
    price = service.price_of_look(len(rows))
    samples = [one.url for one in found.pages] or service.samples(source.id)
    is_draft = any(one.is_new for one in rows)
    return {
        "places": [one for one in rows if one not in others],
        "other_places": others,
        "shown_keys": ",".join(one.key for one in rows if one not in others),
        "samples": found.read,
        "unread_samples": [one for one in found.pages if not one.is_read],
        "sample_urls": samples,
        "foreign": "",
        "most_samples": MOST_SAMPLES,
        "places_job": _progress(request, job) if job and job.is_open else None,
        "places_failed": _reason_text(request, job),
        "by_ai": found.by_ai,
        # It says how the suggestions came about, so it goes with them.
        "ai_problem": ask_error_text(language, found.ai_problem)
        if found.ai_problem and is_draft
        else "",
        "is_draft": is_draft,
        "was_looked": bool(found.pages),
        "has_rules": bool(saved),
        "look_price": about_text(language, price) if price is not None else "",
    }


def _word_values(
    request: Request, source: SourceView, lists: _Lists, sent: SentWords | None = None
) -> dict[str, Any]:
    language, service = language_of(request), rules_of(request)
    job = service.latest(source.id, "words")
    said = Words()
    if job:
        matchers = {
            key: lists.matchers[one.vocabulary or ""] for key, one in lists.with_words.items()
        }
        said = job.words.still_true(
            lambda key, value: key in matchers and matchers[key].match(value) is not None
        )
    words = service.open_words(source.id)
    fields = word_fields(
        *(language, lists.with_words, lists.vocabularies, words, source.value_map, said),
        sent,
    )
    # What has been asked about already is not paid twice.
    unasked = [
        (count, len(lists.vocabularies[lists.with_words[one.key].vocabulary or ""].entries))
        for one in fields
        if (
            count := sum(
                each.key not in said.asked.get(one.key, ()) for each in words.get(one.key, ())
            )
        )
    ]
    price = service.price_of_words(unasked)
    counts = records_of(request).counts(source.id)
    return {
        "word_fields": fields,
        "open_count": sum(map(len, words.values())),
        "suggested": sum(one.suggested for one in fields),
        "words_job": _progress(request, job) if job and job.is_open else None,
        "words_failed": _reason_text(request, job),
        "words_problem": ask_error_text(language, said.ai_problem) if said.ai_problem else "",
        "can_ask": bool(unasked),
        "was_asked": bool(said.asked),
        "words_price": about_text(language, price) if price is not None else "",
        "is_read": bool(counts.total),
        "computing": counts.due,
        "uncounted": rules_of(request).uncounted(source.id),
        "words_wrong": bool(sent and sent.wrong),
    }


def _base_values(request: Request, source: SourceView, user: UserView) -> dict[str, Any]:
    state = caller_of(request).state()
    return {
        "source": source,
        "user": user,
        "may_change": may_change(source, user),
        "ai_host": state.host if state.problem is None else None,
        "ai_cap": limit_text(language_of(request), CAP.usd),
        "rules_seen": sources_of(request).metadata_mark(source.id),
        "is_first": sources_of(request).card(source.id).is_new,  # so saving leads on
    }


def _page(
    request: Request,
    user: UserView,
    source_id: int,
    problem: Problem | None = None,
    **changes: Any,
) -> Response:
    values = head_values(request, source_id, "metadata")
    source: SourceView = values["source"]
    base = _base_values(request, source, user)  # its mark first: see `routes_source_metadata`
    lists = _lists(request, source)
    values |= base | _place_values(request, source, lists) | _word_values(request, source, lists)
    values |= {
        "news": metadata_news(request, source_id),
        "note": request.query_params.get("note", ""),
        "return_to": f"/sources/{source_id}/rules",
    }
    return source_page(request, "source_rules.html", values | changes, problem)


@router.get("/sources/{source_id}/rules")
def rules(request: Request, user: CurrentUser, source_id: RowId) -> Response:
    if not sources_of(request).get(source_id).with_metadata:
        return see_other(f"/sources/{source_id}/metadata")
    return _page(request, user, source_id)


@router.get("/sources/{source_id}/rules/{part}/live")
def live(request: Request, user: CurrentUser, source_id: RowId, part: str) -> Response:
    """The part that is at work."""
    if part not in ("places", "words") or not for_live_part(request):
        return see_other(f"/sources/{source_id}/rules")
    source = sources_of(request).get(source_id)
    values, lists = _base_values(request, source, user), _lists(request, source)
    make = _place_values if part == "places" else _word_values
    return render(request, f"_rules_{part}.html", **values, **make(request, source, lists))


# Where is what?


def _changing(request: Request, user: UserView, source_id: int) -> SourceView:
    source = sources_of(request).get(source_id)
    if not may_change(source, user):
        raise AdminNeededError
    return source


def _begun(request: Request, user: UserView, source_id: int, begin: Any, at: str) -> Response:
    try:
        begin()
    except SourceBusyError:
        view = rules_of(request).latest(source_id, "words" if at == "words" else "places")
        if view is None or not view.is_open:  # else two clicks: the page shows it at work
            text = translate(language_of(request), "problem.source_in_use")
            return _page(request, user, source_id, Problem(409, text))
    return see_other(f"/sources/{source_id}/rules#{at}")


@router.post("/sources/{source_id}/rules/look")
def look(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    _changing(request, user, source_id)
    urls = form["urls"].split()
    service = sources_of(request)
    foreign = next((one for one in urls if not service.has_page(source_id, one)), None)
    if foreign is not None:
        text = translate(language_of(request), "rules.foreign", url=foreign)
        changes = {"sample_urls": urls, "foreign": text}
        return _page(request, user, source_id, Problem(422, text, "urls"), **changes)
    begin = partial(rules_of(request).look, source_id, user.id, urls=urls, ai=form["ai"] == "on")
    return _begun(request, user, source_id, begin, "places")


@router.post("/sources/{source_id}/rules/cancel")
def cancel(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    _changing(request, user, source_id)
    kind: Kind = "words" if form["kind"] == "words" else "places"
    rules_of(request).cancel(source_id, kind)
    return see_other(f"/sources/{source_id}/rules#{kind}")


@router.post("/sources/{source_id}/rules/places")
def change_places(
    request: Request, user: CurrentUser, source_id: RowId, form: SentForm
) -> Response:
    """Show what is at the chosen places, or save them. One that nobody has looked at yet is tried
    before: a selector that no worker understands would break the reading of every page."""
    source = _changing(request, user, source_id)
    lists = _lists(request, source)
    chosen, service = places_in_form(form, lists.for_places), rules_of(request)
    page = partial(_page, request, user, source_id)
    job = service.latest(source_id, "places")
    found = job.places if job else Places()
    saved = set(saved_places(source).values())
    unknown = {
        one for one in chosen.values() if one and found.at(one) is None and one not in found.refused
    }
    refused = [one for one in chosen.values() if one in found.refused]
    if form["action"] == "show" and not unknown:
        values = _place_values(request, source, lists, chosen, form)
        if for_live_part(request):
            base = _base_values(request, source, user) | {"rules_seen": form["seen"]}
            return render(request, "_rules_places.html", **base, **values)
        return page(**values, rules_seen=form["seen"])
    # Nobody can say that these are wrong while there is no worker.
    in_vain = job is not None and (job.state, job.reason) == ("failed", "no_worker")
    untried = unknown - saved - set(job.tried if job and in_vain else ())
    if form["action"] == "show" or untried:
        begin = partial(service.try_places, source_id, user.id, chosen)
        answer = _begun(request, user, source_id, begin, "places")
        if for_live_part(request):
            return Response(status_code=204, headers={"hx-refresh": "true"})
        return answer
    values = _place_values(request, source, lists, chosen, form) | {"rules_seen": form["seen"]}
    if refused:
        text = translate(language_of(request), "rules.refused")
        return page(Problem(422, text), **values)
    try:
        selectors = selectors_of(chosen, lists.for_places)
        # Those of fields that the set does not have now are kept for another one.
        known = {one.key for one in lists.for_places}
        kept = {key: one for key, one in _selectors_now(source).items() if key not in known}
        sources_of(request).change_rules(
            source_id, user.id, selectors=kept | selectors, seen=form["seen"]
        )
    except MetadataInputError as error:
        text = translate(language_of(request), f"metadata_input.{error.problem}")
        return page(Problem(422, text), **values)
    except (SourceChangedError, SourceBusyError) as error:
        return page(_conflict(request, error), **(values | _new_mark(request, source_id, error)))
    service.settle(source_id)
    card = sources_of(request).card(source_id)
    if card.is_new:
        return see_other(after_metadata(card))
    return see_other(f"/sources/{source_id}/rules?note=places")


def _selectors_now(source: SourceView) -> dict[str, Selector]:
    return {key: Selector.model_validate(one) for key, one in source.selectors.items()}


def _conflict(request: Request, error: Exception) -> Problem:
    key = (
        "source_metadata.changed"
        if isinstance(error, SourceChangedError)
        else "problem.source_in_use"
    )
    return Problem(409, translate(language_of(request), key))


def _new_mark(request: Request, source_id: int, error: Exception) -> dict[str, str]:
    """Whoever has read that somebody else was quicker and saves again means it."""
    if not isinstance(error, SourceChangedError):
        return {}
    return {"rules_seen": sources_of(request).metadata_mark(source_id)}


# Which word means what?


@router.post("/sources/{source_id}/rules/ask-words")
def ask_words(request: Request, user: CurrentUser, source_id: RowId) -> Response:
    _changing(request, user, source_id)
    begin = partial(rules_of(request).ask_words, source_id, user.id)
    return _begun(request, user, source_id, begin, "words")


@router.post("/sources/{source_id}/rules/words")
def change_words(request: Request, user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    """Save what words mean, or forget it for one (``forget``: the key of the field and the
    word)."""
    source = _changing(request, user, source_id)
    lists = _lists(request, source)
    if about := form["forget"]:
        key, _, word = about.partition(" ")
        value_map = {name: dict(one) for name, one in source.value_map.items()}
        value_map.get(key, {}).pop(word, None)
        sent = SentWords()
    else:
        drop_rest = form["action"] == "drop_rest"
        sent = words_in_form(form, lists.with_words, lists.matchers, drop_rest=drop_rest)
        value_map = merged(source.value_map, sent)
    if sent.wrong:
        values = _word_values(request, source, lists, sent) | {"rules_seen": form["seen"]}
        problem = Problem(422, translate(language_of(request), "rules.no_entry"))
        return _page(request, user, source_id, problem, **values)
    try:
        sources_of(request).change_rules(source_id, user.id, value_map=value_map, seen=form["seen"])
    except (SourceChangedError, SourceBusyError) as error:
        values = _word_values(request, source, lists, sent) | _new_mark(request, source_id, error)
        return _page(request, user, source_id, _conflict(request, error), **values)
    _recompute(request, source_id)
    return see_other(f"/sources/{source_id}/rules?note=words#words")


def _recompute(request: Request, source_id: int) -> None:
    runner: MetadataRunner = request.app.state.metadata_runner
    runner.recompute(source_id)


@router.post("/sources/{source_id}/rules/collect")
def collect_words(request: Request, user: CurrentUser, source_id: RowId) -> Response:
    """The words of records that were made before anybody noted them."""
    _changing(request, user, source_id)
    _recompute(request, source_id)
    return see_other(f"/sources/{source_id}/rules#words")


# As a file


@router.get("/sources/{source_id}/rules.json")
def export_rules(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    source = sources_of(request).get(source_id)
    return json_file(as_file(source.selectors, source.value_map), f"{source.name} rules")


@router.post("/sources/{source_id}/rules/upload")
def import_rules(
    request: Request, user: CurrentUser, source_id: RowId, upload: SentUpload
) -> Response:
    """The meanings count at once, where nobody has said another one. The places are tried on the
    sample pages first, and are saved by a user."""
    source = _changing(request, user, source_id)
    lists, language = _lists(request, source), language_of(request)
    found = from_file(upload.content)
    if found is None:
        text = translate(language, "rules.no_file")
        return _page(request, user, source_id, Problem(422, text, "file"))
    places, words = found
    known = {one.key for one in lists.for_places}
    sent = SentWords()
    for key, one in words.items():
        if key not in lists.with_words:
            continue
        matcher = lists.matchers[lists.with_words[key].vocabulary or ""]
        for word, value in one.items():
            entry = matcher.match(value) if value is not None else None
            if value is None or entry is not None:
                sent.meanings.setdefault(key, {})[word] = entry.value if entry else None
    own = SentWords(meanings={key: dict(one) for key, one in source.value_map.items()})
    value_map = merged(sent.meanings, own)
    if value_map != source.value_map:
        try:
            sources_of(request).change_rules(source_id, user.id, value_map=value_map)
        except SourceBusyError as error:
            return _page(request, user, source_id, _conflict(request, error))
        _recompute(request, source_id)
    places = {key: one for key, one in places.items() if key in known}
    if not places:
        return see_other(f"/sources/{source_id}/rules?note=imported")
    chosen = {**saved_places(source), **places}
    begin = partial(rules_of(request).try_places, source_id, user.id, chosen)
    return _begun(request, user, source_id, begin, "places")
