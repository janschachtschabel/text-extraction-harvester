"""What the card of a proposal shows: `_proposal.html`, on the page of a source and in the chat."""

from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlencode

from starlette.requests import Request

from harvester.accounts.service import Language
from harvester.chat.errors import ChatNotFoundError
from harvester.exports.service import ExportService, ExportView
from harvester.llm.caller import Caller
from harvester.proposals.kinds import Selection
from harvester.proposals.service import ProposalService, ProposalView
from harvester.selection.errors import JudgementNotFoundError
from harvester.selection.service import SelectionService
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.service import SourceView
from harvester.ui.change_cards import ChangeCard, by_hand, change_card, chats_of, variant_of
from harvester.ui.forms import whole_number
from harvester.ui.i18n import format_number, translate, translate_count
from harvester.ui.proposal_tree import ProposalTree, left_of, taken_of
from harvester.ui.proposal_words import done_text, problem_text, state_text
from harvester.ui.session import language_of, visitor
from harvester.ui.source_page import (
    OPEN_DISCOVERY,
    discoveries_of,
    may_change,
    sources_for_set,
    sources_of,
)
from harvester.ui.tree_rows import Tree


@dataclass(frozen=True)
class SelectionCard:
    heading: str
    wish: str
    tree: Tree
    unsure: int  # rows that wait for a decision
    still_open: str  # how much of it nobody has decided; empty: nothing
    may_check_fit: bool  # the pages can also be checked while they are read
    checks_fit: bool  # as it was chosen, else what would be possible
    goes_on: int | None  # the judgement that can go on with what it has not looked at


@dataclass(frozen=True)
class ProposalCard:
    view: ProposalView
    source: SourceView | None
    next: str  # the page to come back to; empty: that of the source
    title: str
    text: str  # what became of it, or why it cannot be confirmed
    selection: SelectionCard | None  # only while it is open, as is the next one
    change: ChangeCard | None  # of all other kinds
    words: str  # the end of the keys of its texts, as `variant_of`; else its kind
    file: ExportView | None  # that it has ordered, as long as it is there
    by_hand: str  # the page where a user can do the same
    use_for: Sequence[tuple[int, str]]  # the sources that can have the set that it has made
    can_refresh: bool
    has_llm: bool  # the source has its language model switched on
    in_chat: bool  # its buttons replace only the card
    # Without the tree, which stands on the page of the source: numbers, wish and buttons.
    compact: bool
    is_live: bool  # it replaces one that the reader has open, with its branches as they are

    @property
    def id(self) -> str:
        """Its id on a page, which can hold it twice: in the chat, and with its tree beside it."""
        return card_id(self.view, in_chat=self.in_chat)

    @property
    def is_open(self) -> bool:
        return self.view.state == "open"

    @property
    def shown(self) -> str:
        """Where it stands; its forms carry this along, so that the answer is the same card."""
        return "page" if not self.in_chat else "compact" if self.compact else ""

    @property
    def part(self) -> str:
        """The card as it is now, for a page that shows it."""
        values = {"next": self.next, "shown": self.shown}
        query = urlencode({name: value for name, value in values.items() if value})
        return f"/proposals/{self.view.id}" + (f"?{query}" if query else "")

    @property
    def tree_path(self) -> str:
        """The page of the source with this card and its tree."""
        return tree_path(self.view)


def proposals_of(request: Request) -> ProposalService:
    service: ProposalService = request.app.state.proposals
    return service


def judgements_of(request: Request) -> SelectionService:
    service: SelectionService = request.app.state.judgements
    return service


def caller_of(request: Request) -> Caller:
    caller: Caller = request.app.state.llm_caller
    return caller


def card_id(view: ProposalView, *, in_chat: bool) -> str:
    return f"{'chat-' if in_chat else ''}proposal-{view.id}"


def tree_path(view: ProposalView) -> str:
    return f"/sources/{view.source_id}?proposal={view.id}"


def card_of(
    request: Request,
    view: ProposalView,
    next: str = "",
    *,
    in_chat: bool = False,
    compact: bool = False,
    is_live: bool = False,
) -> ProposalCard:
    """``next``: the page that shows it, if not that of its source. ``compact``: see
    `ProposalCard`."""
    language, source = language_of(request), None
    if view.source_id is not None:
        try:
            source = sources_of(request).get(view.source_id)
        except SourceNotFoundError:
            source = None
    payload, selection, change = view.payload, None, None
    is_open = view.state == "open"
    if isinstance(payload, Selection) and is_open and source is not None:
        selection = _selection_card(request, language, view, payload, source, next, in_chat)
    elif is_open:
        change = change_card(request, view, source)
    words, file = variant_of(payload) or view.kind, None
    if view.state == "accepted" and view.kind == "file":
        file = _file_of(request, view)
        text = "" if file is not None else translate(language, "proposal_done.file_gone")
    elif view.state == "accepted" and view.kind == "source" and source is not None:
        text = _source_text(request, language, source.id, words)
    elif view.state == "accepted" and view.kind == "reading" and in_chat and not view.is_reading:
        text = translate(language, "proposal_done.reading_over")
    elif view.state == "accepted":
        is_late = view.kind == "stop" and not view.figures.get("jobs")
        text = done_text(language, "stop_late" if is_late else words, view.figures)
    elif view.problem is not None:
        text = problem_text(language, view.problem)
    else:
        text = "" if is_open else state_text(language, view.state)
    return ProposalCard(
        view=view,
        source=source,
        next=next,
        title=translate(language, f"proposal_title.{words}"),
        text=text,
        selection=selection,
        change=change,
        words=words,
        file=file,
        by_hand=by_hand(view),
        use_for=_use_for(request, view),
        can_refresh=view.state == "expired" and view.kind == "selection" and source is not None,
        has_llm=source is not None and source.llm_enabled,
        in_chat=in_chat,
        compact=compact,
        is_live=is_live,
    )


def _source_text(request: Request, language: Language, source_id: int, words: str) -> str:
    """What has become of a new source or order up to now."""
    latest = discoveries_of(request).latest(source_id)
    if latest is not None and latest.state in OPEN_DISCOVERY:
        return done_text(language, words, {})
    text = translate(language, f"proposal_done.{words}_there")
    if found := sources_of(request).card(source_id).found:
        text += " " + translate_count(language, "search.found", found)
    return text


def _use_for(request: Request, view: ProposalView) -> Sequence[tuple[int, str]]:
    """That of the chat, or else those that are on their way to their first reading."""
    user = visitor(request)
    if view.kind != "set" or view.state != "accepted" or not view.link or user is None:
        return ()
    set_id = whole_number(view.link.rpartition("/")[2]) or 0
    if view.chat_id is not None:
        try:
            source_id = chats_of(request).get(view.chat_id, user.id).source_id
            source = None if source_id is None else sources_of(request).get(source_id)
        except (ChatNotFoundError, SourceNotFoundError):
            source = None
        if source is not None and may_change(source, user):
            return () if source.metadata_set_id == set_id else ((source.id, source.name),)
    return sources_for_set(request, user, set_id)[:2]


def _file_of(request: Request, view: ProposalView) -> ExportView | None:
    """None: it was deleted, by somebody or after its time."""
    exports: ExportService = request.app.state.exports
    if view.source_id is None:
        return None
    found = exports.list_exports(view.source_id)
    return next((one for one in found if one.id == view.figures.get("export")), None)


def _selection_card(
    request: Request,
    language: Language,
    view: ProposalView,
    payload: Selection,
    source: SourceView,
    next: str,
    in_chat: bool,
) -> SelectionCard:
    is_misfits = payload.among == "selected"
    lines = payload.lines
    made = ProposalTree(language, view.id, source.id, payload, next, "chat-" if in_chat else "")
    pages, taken = sum(one.pages for one in lines), sum(taken_of(one) for one in lines)
    shown = {
        "taken": format_number(language, taken),
        "all": format_number(language, pages),
    }
    if is_misfits:
        heading = translate_count(
            language, "proposal_card.heading_misfits", sum(left_of(one) for one in lines)
        )
    elif source.kind == "search":
        heading = translate(language, "proposal_card.heading_hits", **shown)
    elif taken:
        areas = sum(any(map(taken_of, one.lines)) for one in made.leaves)
        heading = translate_count(language, "proposal_card.heading", areas, **shown)
    else:
        heading = translate(language, "proposal_card.heading_none", all=shown["all"])

    def extent(areas: int, pages: int) -> str:
        """The hits of a search lie in no areas."""
        words = translate_count(language, "queue.found", pages)
        if source.kind == "search":
            return words
        return ", ".join((translate_count(language, "proposal_card.areas", areas), words))

    # What a click on the button would leave as it is.
    waiting = [one for one in made.leaves if one.waits]
    asked = [] if is_misfits else [line for one in waiting for line in one.lines]
    still = sum(one.pages - taken_of(one) - left_of(one) for one in asked)
    return SelectionCard(
        heading=heading,
        wish="" if is_misfits else payload.wish,
        tree=Tree(
            made.rows,
            form=f"{card_id(view, in_chat=in_chat)}-lines",
            chosen="",  # the heading says it
            post=f"/proposals/{view.id}/choose",
            keeps=is_misfits,
        ),
        unsure=len(waiting),
        still_open=extent(len(waiting), still) if still else "",
        # What a user has decided about hits and misfits, page by page, is not questioned again.
        may_check_fit=not is_misfits
        and source.kind != "search"
        and bool(payload.wish or source.wish),
        checks_fit=source.llm_enabled if source.check_fit is None else source.check_fit,
        goes_on=_goes_on(request, view),
    )


def _goes_on(request: Request, view: ProposalView) -> int | None:
    if view.judgement_id is None:
        return None
    try:
        judgement = judgements_of(request).get(view.judgement_id)
    except JudgementNotFoundError:
        return None
    return judgement.id if judgement.can_go_on and caller_of(request).state().ready else None
