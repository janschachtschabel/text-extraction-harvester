"""What the page of a source says about the language model that suggests a selection:
`_judgement.html`, and below it the card of `proposal_cards`."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final

from starlette.requests import Request

from harvester.accounts.service import Language
from harvester.proposals.errors import ProposalNotFoundError
from harvester.proposals.service import ProposalView
from harvester.selection.service import CAP, JudgementView
from harvester.sources.service import SourceView
from harvester.ui.chat_column import open_chat
from harvester.ui.forms import whole_number
from harvester.ui.i18n import format_number, translate, translate_count
from harvester.ui.proposal_cards import (
    ProposalCard,
    caller_of,
    card_of,
    judgements_of,
    proposals_of,
    tree_path,
)
from harvester.ui.proposal_words import ask_error_text, done_text
from harvester.ui.session import language_of, visitor
from harvester.ui.source_page import updates_of
from harvester.ui.update_report import hits_text

_TOLD_FOR: Final = timedelta(hours=1)  # that one has ended without a proposal
_SOON: Final = timedelta(seconds=15)  # after a search, until the model has begun


@dataclass(frozen=True)
class Progress:
    """A judgement that is at work."""

    text: str
    total: int  # 0: nobody knows how much there is
    done: int
    can_cancel: bool  # the one of a chat is stopped there


@dataclass(frozen=True)
class Ending:
    """One that has brought no proposal."""

    text: str
    is_error: bool
    goes_on: int | None  # it can go on with what it has not looked at


@dataclass(frozen=True)
class Suggestion:
    has_model: bool  # else only an admin sees that there could be one
    host: str
    has_prices: bool
    most_calls: int
    wish: str  # for the field
    can_ask: bool  # there are pages, and nothing is at work
    progress: Progress | None
    begins_soon: bool
    ending: Ending | None
    card: ProposalCard | None
    decided: str  # what became of the proposal that was confirmed just now

    @property
    def is_at_work(self) -> bool:
        return self.progress is not None or self.begins_soon


def usual_wish(language: Language, source: SourceView) -> str:
    """What the field says at first."""
    if source.wish:
        return source.wish
    if source.search is not None:
        return ", ".join(source.search.terms)
    return translate(language, "suggest.usual_wish")


def suggestion_of(
    request: Request, values: Mapping[str, Any], proposal_id: int | None = None
) -> Suggestion | None:
    """``values``: those of the head. ``proposal_id``: one of a chat, whose tree is to stand here.
    None: the user sees nothing of it."""
    user, source, language = visitor(request), values["source"], language_of(request)
    if user is None or source.removing_at is not None:
        return None
    state = caller_of(request).state()
    judgement = judgements_of(request).latest(source.id)
    is_open = judgement is not None and judgement.finished_at is None
    proposal = proposals_of(request).open_for(source.id, user.id, "selection")
    # The one of a chat has its tree here while this chat is open, or when somebody comes from it.
    card, chat = None, open_chat(request)
    asked = _asked(request, source.id, user.id, proposal_id)
    if (asked is None or asked.state != "open") and proposal is not None:
        is_beside = chat is not None and chat.id is not None and proposal.chat_id == chat.id
        asked = proposal if is_beside else asked
    if asked is not None:
        card = card_of(request, asked, tree_path(asked))
    elif proposal is not None and proposal.chat_id is None and not is_open:
        card = card_of(request, proposal)
    decided = _decided(request, language, source.id, user.id)
    if asked is not None and asked.state == "accepted":  # one line says it, and the tree is next
        card, decided = None, done_text(language, asked.kind, asked.figures)
    progress = None
    if judgement is not None and is_open:
        progress = progress_of(language, judgement, is_searching=values["searching"])
    if not (state.ready or card or progress or decided or user.role == "admin"):
        return None
    ending = None
    if judgement is not None and not is_open:
        ending = _ending(request, language, judgement, can_ask=state.ready)
    if not state.ready and not (card or progress or decided or values["card"].found):
        return None
    return Suggestion(
        has_model=state.ready,
        host=state.host or "",
        has_prices=state.has_prices,
        most_calls=CAP.calls or 0,
        wish=usual_wish(language, source),
        can_ask=state.ready and values["card"].found > 0 and progress is None,
        progress=progress,
        begins_soon=progress is None and _begins_soon(request, values, judgement),
        ending=ending,
        card=card,
        decided=decided,
    )


def _asked(
    request: Request, source_id: int, user_id: int, proposal_id: int | None
) -> ProposalView | None:
    if proposal_id is None:
        return None
    try:
        view = proposals_of(request).get(proposal_id, user_id)
    except ProposalNotFoundError:
        return None
    return view if (view.source_id, view.kind) == (source_id, "selection") else None


def progress_of(language: Language, one: JudgementView, *, is_searching: bool) -> Progress:
    """``is_searching``: the source is still being searched for its pages."""
    done, total = format_number(language, one.step_done), format_number(language, one.step_total)
    if one.step == "waiting":
        key = "suggest_step.waiting" if is_searching else "suggest_step.begins"
        text = translate(language, key)
    elif one.step == "groups":
        text = translate_count(language, "suggest_step.groups", one.step_total)
    else:
        step = "looking_waits" if one.step == "looking" and one.waits else one.step
        text = translate(language, f"suggest_step.{step}", done=done, total=total)
    has_total = one.step in ("looking", "pages")
    return Progress(
        text,
        one.step_total if has_total else 0,
        one.step_done if has_total else 0,
        can_cancel=one.chat_id is None,
    )


def nothing_text(language: Language, one: JudgementView) -> str:
    """Why one that is done has brought no proposal."""
    if one.among == "selected":
        text = translate(language, "suggest.no_misfit")
    elif one.can_go_on:  # so there are pages
        return translate(language, "suggest.not_all")
    else:
        text = translate(language, "suggest.no_pages")
    return f"{text} {translate(language, 'suggest.not_all')}" if one.can_go_on else text


def _ending(
    request: Request, language: Language, one: JudgementView, *, can_ask: bool
) -> Ending | None:
    if one.chat_id is not None or one.finished_at is None:
        return None  # the chat says it
    if one.finished_at < request.app.state.now() - _TOLD_FOR:
        return None
    goes_on = one.id if one.can_go_on and can_ask and not one.automatic else None
    if one.state == "failed":
        text = ask_error_text(language, one.reason or "internal_error")
        if one.automatic:
            text = f"{translate(language, 'suggest.hits_left')} {text}"
        return Ending(text, True, goes_on)
    if one.state == "done" and one.automatic and one.left_out is not None:
        left = translate(language, "suggest.hits_left")
        return Ending(f"{left} {hits_text(language, one.left_out)}", False, None)
    if one.state != "done" or one.automatic or one.proposal_id is not None:
        return None
    return Ending(nothing_text(language, one), False, goes_on)


def _begins_soon(
    request: Request, values: Mapping[str, Any], judgement: JudgementView | None
) -> bool:
    """New hits of a search that has just ended are judged without a button. The page looks again
    until this has begun."""
    order, search = values["source"].search, values["search"]
    if order is None or order.take != "fitting" or search is None or values["update"]:
        return False
    ended = search.view.finished_at
    if (
        ended is None
        or search.view.state != "finished"
        or ended < request.app.state.now() - _SOON
        or values["card"].found <= values["card"].selected
    ):
        return False
    if judgement is not None and judgement.created_at is not None and judgement.created_at >= ended:
        return False
    last = updates_of(request).list(values["source"].id, limit=1)
    return not last or last[0].discovery_id != search.view.id  # an update has done it already


def _decided(request: Request, language: Language, source_id: int, user_id: int) -> str:
    """After "Übernehmen" the address names the proposal."""
    proposal_id = whole_number(request.query_params.get("decided", ""))
    if proposal_id is None:
        return ""
    try:
        view = proposals_of(request).get(proposal_id, user_id)
    except ProposalNotFoundError:
        return ""
    if view.source_id != source_id or view.state != "accepted":
        return ""
    return done_text(language, view.kind, view.figures)
