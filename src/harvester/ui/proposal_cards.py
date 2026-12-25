"""What the card of a proposal shows: `_proposal.html`, on the page of a source and in the chat."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal
from urllib.parse import urlencode

from starlette.requests import Request

from harvester.accounts.service import Language
from harvester.llm.caller import Caller
from harvester.proposals.kinds import Line, LineChoice, Selection
from harvester.proposals.service import ProposalService, ProposalView
from harvester.selection.errors import JudgementNotFoundError
from harvester.selection.service import MOST_GROUPS, SelectionService
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.service import SourceView
from harvester.sources.tree import host_name
from harvester.ui.change_cards import ChangeCard, by_hand, change_card
from harvester.ui.i18n import format_number, translate, translate_count
from harvester.ui.proposal_words import (
    done_text,
    note_text,
    origin_text,
    problem_text,
    readable,
    state_text,
)
from harvester.ui.session import language_of
from harvester.ui.source_page import sources_of

type Tick = Literal["true", "false", "mixed"]
# Texts `proposal_card.<key>`; those with "misfits" are for pages that are selected already.
type Part = Literal["unsure", "take", "leave", "misfits", "misfits_unsure", "yours"]

_OPEN: Final = {"unsure": 5, "misfits_unsure": 5, "take": 7, "misfits": 7}  # rows, else folded
_MOST: Final = MOST_GROUPS  # rows of a part. The model judges no more; only rules can be more


@dataclass(frozen=True)
class Row:
    """A line of the proposal."""

    number: int
    name: str
    link: str  # to its pages; empty: there is nothing to see
    count: str
    reason: str
    samples: Sequence[str]
    folders: str  # in it that have no line of their own
    note: str  # why the model has said nothing
    choice: LineChoice
    has_choice: bool  # False: it only says something
    asks: bool  # the model does not know, so there is more to choose than yes or no
    tick: Tick
    next: LineChoice  # what a press on the tick means


@dataclass(frozen=True)
class CardPart:
    key: Part
    extent: str  # of all its rows, in words
    rows: Sequence[Row]
    more: Sequence[Row] = ()  # folded away
    is_folded: bool = False  # as a whole
    beyond: int = 0  # rows that are not shown at all


@dataclass(frozen=True)
class SelectionCard:
    heading: str
    wish: str
    is_misfits: bool
    parts: Sequence[CardPart]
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
    by_hand: str  # the page where a user can do the same
    can_refresh: bool
    has_llm: bool  # the source has its language model switched on
    in_chat: bool  # its buttons replace only the card

    @property
    def is_open(self) -> bool:
        return self.view.state == "open"


def proposals_of(request: Request) -> ProposalService:
    service: ProposalService = request.app.state.proposals
    return service


def judgements_of(request: Request) -> SelectionService:
    service: SelectionService = request.app.state.judgements
    return service


def caller_of(request: Request) -> Caller:
    caller: Caller = request.app.state.llm_caller
    return caller


def card_of(
    request: Request, view: ProposalView, next: str = "", *, in_chat: bool = False
) -> ProposalCard:
    """``next``: the page that shows it, if not that of its source."""
    language, source = language_of(request), None
    if view.source_id is not None:
        try:
            source = sources_of(request).get(view.source_id)
        except SourceNotFoundError:
            source = None
    payload, selection, change = view.payload, None, None
    is_open = view.state == "open"
    if isinstance(payload, Selection) and is_open and source is not None:
        selection = _selection_card(request, language, view, payload, source, next)
    elif is_open:
        change = change_card(request, view, source)
    if view.state == "accepted":
        text = done_text(language, view.kind, view.figures)
    elif view.problem is not None:
        text = problem_text(language, view.problem)
    else:
        text = "" if is_open else state_text(language, view.state)
    return ProposalCard(
        view=view,
        source=source,
        next=next,
        title=translate(language, f"proposal_title.{view.kind}"),
        text=text,
        selection=selection,
        change=change,
        by_hand=by_hand(view),
        can_refresh=view.state == "expired" and view.kind == "selection" and source is not None,
        has_llm=source is not None and source.llm_enabled,
        in_chat=in_chat,
    )


def lines_path(proposal_id: int, line: int, page: int = 1, next: str = "") -> str:
    """The single pages of a line. ``next``: the page with the card."""
    query = ({"page": page} if page > 1 else {}) | ({"next": next} if next else {})
    base = f"/proposals/{proposal_id}/lines/{line}"
    return f"{base}?{urlencode(query, safe='/')}" if query else base


def taken_of(line: Line) -> int:
    """How many of its pages would be selected."""
    singles = sum(one.take is True for one in line.singles)
    if line.is_rule and line.choice == "take":
        return line.pages - sum(one.take is False for one in line.singles)
    return singles


def _left_of(line: Line) -> int:
    singles = sum(one.take is False for one in line.singles)
    if line.is_rule and line.choice == "leave":
        return line.pages - sum(one.take is True for one in line.singles)
    return singles


def _selection_card(
    request: Request,
    language: Language,
    view: ProposalView,
    payload: Selection,
    source: SourceView,
    next: str,
) -> SelectionCard:
    is_misfits = payload.among == "selected"
    lines = payload.lines
    pages, taken = sum(one.pages for one in lines), sum(taken_of(one) for one in lines)
    shown = {
        "taken": format_number(language, taken),
        "all": format_number(language, pages),
    }
    if is_misfits:
        heading = translate_count(
            language, "proposal_card.heading_misfits", sum(_left_of(one) for one in lines)
        )
    elif source.kind == "search":
        heading = translate(language, "proposal_card.heading_hits", **shown)
    elif taken:
        areas = sum(taken_of(one) > 0 for one in lines)
        heading = translate_count(language, "proposal_card.heading", areas, **shown)
    else:
        heading = translate(language, "proposal_card.heading_none", all=shown["all"])

    by_part: dict[Part, list[Row]] = {}
    extents: dict[Part, tuple[int, int]] = {}
    keys: tuple[Part, ...] = ("unsure", "take", "leave", "yours")
    if is_misfits:
        keys = ("misfits", "misfits_unsure", "yours")
    for line in lines:
        part = _part_of(line, is_misfits)
        by_part.setdefault(part, []).append(_row(language, view, line, next))
        areas, among = extents.get(part, (0, 0))
        extents[part] = areas + 1, among + line.pages

    def extent(areas: int, pages: int) -> str:
        """The hits of a search lie in no areas."""
        words = translate_count(language, "queue.found", pages)
        if source.kind == "search":
            return words
        return ", ".join((translate_count(language, "proposal_card.areas", areas), words))

    # What a click on the button would leave as it is.
    asked = [] if is_misfits else [one for one in lines if one.choice == "ask"]
    asked = [one for one in asked if one.verdict == "unsure" and one.note != "yours"]
    still = sum(one.pages - taken_of(one) - _left_of(one) for one in asked)
    return SelectionCard(
        heading=heading,
        wish="" if is_misfits else payload.wish,
        is_misfits=is_misfits,
        parts=[
            _card_part(key, extent(*extents[key]), by_part[key]) for key in keys if key in by_part
        ],
        still_open=extent(len(asked), still) if still else "",
        # What a user has decided about hits and misfits, page by page, is not questioned again.
        may_check_fit=not is_misfits
        and source.kind != "search"
        and bool(payload.wish or source.wish),
        checks_fit=source.llm_enabled if source.check_fit is None else source.check_fit,
        goes_on=_goes_on(request, view),
    )


def _part_of(line: Line, is_misfits: bool) -> Part:
    if line.note == "yours":
        return "yours"
    if is_misfits:
        return "misfits" if line.verdict == "leave" else "misfits_unsure"
    if line.verdict == "take" or line.verdict == "leave":
        return line.verdict
    return "unsure"


def _card_part(key: Part, extent: str, rows: Sequence[Row]) -> CardPart:
    shown = rows[:_MOST]
    beyond = len(rows) - len(shown)
    if key not in _OPEN:
        return CardPart(key, extent, shown, is_folded=True, beyond=beyond)
    most = _OPEN[key]
    if len(shown) <= most + 1:  # nobody folds a single row away
        most = len(shown)
    return CardPart(key, extent, shown[:most], shown[most:], beyond=beyond)


def _goes_on(request: Request, view: ProposalView) -> int | None:
    if view.judgement_id is None:
        return None
    try:
        judgement = judgements_of(request).get(view.judgement_id)
    except JudgementNotFoundError:
        return None
    return judgement.id if judgement.can_go_on and caller_of(request).state().ready else None


def _row(language: Language, view: ProposalView, line: Line, back: str) -> Row:
    taken, name = taken_of(line), line_name(language, line)
    tick: Tick = "mixed"
    if taken == line.pages:
        tick = "true"
    elif not taken and line.choice != "ask":
        tick = "false"
    following: LineChoice = "take"
    if tick == "true":
        following = "leave"
    elif tick == "false" and line.proposed == "ask":
        following = "ask"  # and with it what the model has said about each page
    link = ""
    if line.singles:
        link = lines_path(view.id, line.number, next=back)
    elif line.node:
        place = {"node": line.node} | ({"origin": line.origin} if line.origin else {})
        link = f"/sources/{view.source_id}?{urlencode(place)}#pages"
    has_choice = line.is_rule or bool(line.singles)
    count = translate_count(language, "queue.found", line.pages)
    if 0 < taken < line.pages:
        count = translate(
            language,
            "proposal_card.some",
            taken=format_number(language, taken),
            all=format_number(language, line.pages),
        )
    return Row(
        number=line.number,
        name=name,
        link=link,
        count=count,
        reason=line.reason,
        samples=line.samples[:3],
        folders=_folders(language, line),
        note=note_text(language, line.note) if line.note and line.note != "yours" else "",
        choice=line.choice,
        has_choice=has_choice,
        asks=has_choice and line.verdict == "unsure" and line.note != "yours",
        tick=tick,
        next=following,
    )


def _folders(language: Language, line: Line) -> str:
    if not line.folders:
        return ""
    names = ", ".join(map(readable, line.folder_names))
    if line.folders > len(line.folder_names):
        names += " …"
    return translate_count(language, "proposal_line.folders", line.folders, names=names)


def line_name(language: Language, line: Line) -> str:
    if not line.node:
        key = "elsewhere" if line.verdict == "mixed" else line.verdict
        return translate(language, f"proposal_line.{key}")
    host, slash, path = line.node.partition("/")
    name = readable(f"{host_name(host)}{slash}{path}")
    return f"{name} · {origin_text(language, line.origin)}" if line.origin else name
