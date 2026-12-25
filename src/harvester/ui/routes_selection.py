"""The pages of a source: the tree on the left, the list of a node on the right, and the ticks.

All of it is one live part. What it shows follows from the address, which every form and link
carries along as ``next``, and from the branches of the tree that the reader has opened, which the
part itself knows (``loaded``). So without a script every link and tick is a page of its own.
"""

from collections.abc import Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from typing import Any, Final
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language
from harvester.sources.errors import NodeNotFoundError, SourceBusyError, SourceInputError
from harvester.sources.origins import LISTS
from harvester.sources.search import MOST_ASKED, SearchOrder, covers, domain_of
from harvester.sources.service import PageFilter, PageView, SourceService
from harvester.sources.tree import NodeState, TreeNode, host_name
from harvester.ui.forms import Form, Problem, RowId, SentForm, whole_number
from harvester.ui.i18n import format_number, translate, translate_count
from harvester.ui.judgements import suggestion_of
from harvester.ui.lists import Place, keep_rows, other_rows, pager_of, place_of
from harvester.ui.proposal_words import (
    origin_text,
    readable,
    short_samples,
    technical_names,
    title_of,
)
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import head_values, source_page, sources_of, to_confirm
from harvester.ui.templating import render
from harvester.ui.tree_rows import Tick, Tree, TreeRow, id_of

router = APIRouter()

_MAX_TEXT: Final = 200
_MOST_BRANCHES: Final = 200  # that are open at once
_MOST_PARTLY: Final = 12  # that open by themselves, since only a part of them is ticked
# How many rows a level of the tree has: at first, with each "show more", and at last.
_LEVEL: Final = 50
_MORE_LEVEL: Final = 200
_WIDEST_LEVEL: Final = 1000
# What the list can be narrowed to, in the order of the menu; texts `pages_shown.<key>`.
_SHOWN: Final[dict[str, PageFilter]] = {
    "news": PageFilter(is_news=True),
    "open": PageFilter(decision="open"),
    "selected": PageFilter(decision="selected"),
    "rejected": PageFilter(decision="rejected"),
    "unread": PageFilter(read_state="unread"),
    "read": PageFilter(read_state="success"),
    "partial": PageFilter(read_state="partial"),
    "failed": PageFilter(read_state="failed"),
    "gone": PageFilter(gone=True),
    "doubtful": PageFilter(is_doubtful=True),  # only where there are any
}


@dataclass(frozen=True)
class View:
    """Which pages the list shows. What makes no sense in an address is ignored."""

    source_id: int
    node: str = ""
    origin: str = ""
    show: str = ""
    text: str = ""
    find: str = ""  # a part of a name: the tree shows only the folders with it
    branches: int = 0  # how many rows the tree has below ``node``, if not `_LEVEL`
    proposal: int = 0  # the one of a chat that is shown above the tree
    place: Place = field(default_factory=Place)

    @classmethod
    def of(cls, request: Request, source_id: int, values: Mapping[str, str]) -> "View":
        show = values.get("show", "")
        return cls(
            source_id,
            values.get("node", ""),
            values.get("origin", "") if values.get("node") else "",
            show if show in _SHOWN else "",
            values.get("text", "").strip()[:_MAX_TEXT],
            values.get("find", "").strip()[:_MAX_TEXT],
            _width(values.get("branches", "")),
            whole_number(values.get("proposal", "")) or 0,
            place_of(request, values),
        )

    @property
    def is_filtered(self) -> bool:
        return self.filters_set > 0

    @property
    def filters_set(self) -> int:
        return bool(self.show) + bool(self.text)

    @property
    def page(self) -> int:
        return self.place.page

    def path(self, *, page: int = 1, **changes: Any) -> str:
        """The address of the page with these changes; another list begins at its first page."""
        view = replace(self, **(({"branches": 0} if "node" in changes else {}) | changes))
        names = ("node", "origin", "show", "text", "find", "branches", "proposal")
        values = {name: getattr(view, name) for name in names if getattr(view, name)}
        if page > 1:
            values["page"] = page
        base = f"/sources/{self.source_id}"
        return f"{base}?{urlencode(values)}" if values else base

    @property
    def filter(self) -> PageFilter:
        return replace(
            _SHOWN.get(self.show, PageFilter()),
            node=self.node or None,
            below=not self.origin,
            origin=self.origin or None,
            text=self.text or None,
        )


def _width(text: str) -> int:
    """How many rows a level is to have, 0 if that is no more than usual."""
    number = whole_number(text) or 0
    return min(number, _WIDEST_LEVEL) if number > _LEVEL else 0


@dataclass(frozen=True)
class Opened:
    """What the reader has opened in the tree."""

    loaded: Collection[str] = ()  # the keys of the branches
    wide: Mapping[str, int] = field(default_factory=dict)  # of levels with more rows than usual

    @classmethod
    def of(cls, form: Form) -> "Opened":
        wide = {}
        for one in [*form.all("wide")[:_MOST_BRANCHES], form["widen"]]:
            number, _, key = one.partition(" ")
            if width := _width(number):
                wide[key] = width
        return cls(set(form.all("loaded")[:_MOST_BRANCHES]), wide)


_TICKS: Final[Mapping[NodeState, Tick]] = {"all": "true", "some": "mixed", "none": "false"}


class _Rows:
    """Makes the rows of the tree for a page."""

    def __init__(
        self, service: SourceService, view: View, language: Language, opened: Opened
    ) -> None:
        self._service = service
        self._view = view
        self._language = language
        self._opened = opened
        self._partly = _MOST_PARTLY
        order = service.get(view.source_id).search
        self._blocked = () if order is None else order.blocked

    def below(self, key: str | None) -> list[TreeRow]:
        """Without a node the hosts."""
        width = self._opened.wide.get(key or "", _LEVEL)
        nodes = self._service.tree(self._view.source_id, key, width, self._view.node)
        # One website: its folders are what counts.
        alone = key is None and len(nodes) == 1
        return [
            self._others(node, width) if node.more else self._row(node, is_all=alone)
            for node in nodes
        ]

    def found(self) -> tuple[list[TreeNode], list[TreeRow]]:
        """What the reader looks for, one below the other."""
        nodes = found_nodes(self._service, self._view, self._language)
        return nodes, [
            self._others(node, _WIDEST_LEVEL)
            if node.more
            else replace(
                self._row(node),
                label=_joined_path(node.label, self._name(node) if node.origin else ""),
            )
            for node in nodes
        ]

    def _name(self, node: TreeNode) -> str:
        if node.origin:
            return origin_text(self._language, node.origin)
        return node.label.rstrip("/")

    def _row(self, node: TreeNode, *, is_all: bool = False) -> TreeRow:
        """``is_all``: it is the only website."""
        view, name = self._view, f"{node.key} {node.origin}"
        is_chosen = (view.node, view.origin) == (node.key, node.origin)
        is_open = is_all and node.has_children
        is_news = False
        rows: Sequence[TreeRow] | None = ()
        if node.inside:
            rows = [self._row(one) for one in node.inside]
            is_open = any(one.is_chosen for one in rows) or node.state == "some"
        elif node.has_children:
            on_the_way = view.node.startswith(node.key)
            is_known = node.key in self._opened.loaded
            is_open = is_open or on_the_way or is_known
            if not is_open and node.state == "some" and self._partly:
                # What is ticked in it can be seen. Who has closed it knows that already.
                self._partly -= 1
                is_open = is_news = True
            rows = self.below(node.key) if is_open else None
        marks = []
        if not node.origin and node.depth == 0 and covers(self._blocked, _host(node.key)):
            marks.append((translate(self._language, "domain.mark"), False))
        if node.news:
            count = format_number(self._language, node.news)
            marks.append((translate(self._language, "tree.open", count=count), True))
        value = name.strip()
        return TreeRow(
            id=f"node-{id_of(name)}",
            label=self._name(node),
            tick=_TICKS[node.state] if node.total else None,
            press=("leave" if node.state == "all" else "take", value),
            only=value if node.total and not is_all else "",
            count=translate_count(self._language, "queue.found", node.total),
            link=view.path(node=node.key, origin=node.origin, show="", text=""),
            tip=technical_names(self._language, node.origins),
            marks=marks,
            samples=short_samples(node.samples),
            rows=rows,
            is_open=is_open,
            is_news=is_news,
            is_chosen=is_chosen,
            key="" if node.origin else node.key,
            way=view.path(node=node.key, origin="", show="", text=""),
            wide=self._opened.wide.get(node.key, 0) if not node.origin else 0,
        )

    def _others(self, node: TreeNode, width: int) -> TreeRow:
        """The last row of a level that has more. ``wide``: how many rows there can be next."""
        language, id = self._language, f"more-{id_of(node.key)}"
        all_ = format_number(language, node.more)
        more = min(node.more, _MORE_LEVEL, _WIDEST_LEVEL - width)
        if not more:
            key = "tree.more_found" if self._view.find else "tree.more_by_name"
            return TreeRow(id, "", rest=translate(language, key, count=all_))
        if more == node.more:
            text = translate_count(language, "tree.show_more", more)
        else:
            shown = format_number(language, more)
            text = translate(language, "tree.show_some", count=shown, all=all_)
        link = self._view.path(node=node.key, origin="", branches=width + more)
        return TreeRow(id, "", link=link, rest=text, wide=width + more)


def _joined_path(path: str, kind: str) -> str:
    return " · ".join(one for one in (path.rstrip("/"), kind) if one)


def found_nodes(service: SourceService, view: View, language: Language) -> list[TreeNode]:
    return service.find_folders(
        view.source_id, view.find, _LEVEL, lambda key: origin_text(language, key)
    )


def _outermost(nodes: Sequence[TreeNode]) -> list[TreeNode]:
    """Those that lie in no other one."""
    folders = tuple(one.key for one in nodes if not one.origin and not one.more)
    kinds = {one.key: one.origins for one in nodes if one.origin == LISTS}
    return [
        one
        for one in nodes
        if not one.more
        and not (one.key.startswith(folders) if one.origin else _is_inside(one.key, folders))
        and not (one.origin and one.origin != LISTS and one.origins[0] in kinds.get(one.key, ()))
    ]


def _is_inside(key: str, folders: Sequence[str]) -> bool:
    return any(key != one and key.startswith(one) for one in folders)


def _tree_of(service: SourceService, view: View, language: Language, opened: Opened) -> Tree:
    made = _Rows(service, view, language, opened)
    if view.find:
        nodes, rows = made.found()
        counted, words = _outermost(nodes), "tree.chosen_shown"
    else:
        rows, words = made.below(None), "tree.chosen"
        counted = service.tree(view.source_id, None, 1)
    return Tree(
        rows,
        form="decide",
        chosen=translate(
            language,
            words,
            count=format_number(language, sum(one.selected for one in counted)),
            all=format_number(language, sum(one.total for one in counted)),
        ),
        is_part=bool(view.find),
        source=f"/sources/{view.source_id}",
        wide=opened.wide.get("", 0),
    )


def _host(node: str) -> str:
    return node.partition("/")[0]


def _topic_start(service: SourceService, source_id: int, order: SearchOrder | None) -> str:
    """The address of the one website in which a search looks for its words, with the scheme and
    the port that its pages have; empty: there are several."""
    if order is None or len(order.allowed) != 1:
        return ""
    [domain] = order.allowed
    for host in service.tree(source_id):
        if host.key.rstrip("/").partition(":")[0] == domain:  # and none below it
            some = PageFilter(node=host.key, gone=None)
            return _start_of(host.key, service.pages(source_id, some, size=1).items)
    return _start_of(f"{domain}/", ())


def _start_of(node: str, pages: Sequence[PageView]) -> str:
    """The start page of a domain, written as in one of its pages: with or without ``www.``."""
    for page in pages:
        if _host(page.node) == _host(node):
            parts = urlsplit(page.url)
            return f"{parts.scheme}://{parts.netloc}/"
    return f"https://{_host(node)}/"


def _topic_sites(order: SearchOrder | None) -> list[str]:
    """The websites in which alone a search looks for its words; empty: it is none of these."""
    allowed = () if order is None else order.allowed
    return [host_name(one) for one in allowed] if len(allowed) <= MOST_ASKED else []


def _values(request: Request, view: View, opened: Opened) -> dict[str, Any]:
    service, language = sources_of(request), language_of(request)
    values = head_values(request, view.source_id, "pages")
    rows = view.place.rows
    pages = service.pages(view.source_id, view.filter, view.page, rows)
    view = replace(view, place=Place(pages.page, rows))
    if view.branches:
        opened = replace(opened, wide={view.node: view.branches, **opened.wide})
    tree = _tree_of(service, view, language, opened)
    place = origin_text(language, view.origin) if view.origin else readable(view.node)
    order = values["source"].search
    suggestion = suggestion_of(request, values, view.proposal or None)
    card = suggestion.card if suggestion else None
    if card is not None and card.selection is not None:
        values["to_confirm"] = to_confirm(card.view, f"{card.id}-confirm-form")
    return values | {
        "host_of": lambda node: host_name(_host(node)),
        "topic_sites": _topic_sites(order),
        "topic_start": _topic_start(service, view.source_id, order),
        "is_blocked": lambda node: order is not None and covers(order.blocked, _host(node)),
        "origin_of": lambda page: origin_text(language, page.origin),
        "start_of": lambda node: _start_of(node, pages.items),
        "view": view,
        "return_to": view.path(page=view.page),
        "tree": tree,
        "pages": pages,
        "pager": pager_of(
            pages,
            rows,
            lambda page: view.path(page=page),
            card="pages",
            post=f"/sources/{view.source_id}/view",
        ),
        "place": place,
        "shown": tuple(
            one
            for one in _SHOWN
            if one != "doubtful" or values["card"].doubtful or view.show == one
        ),
        "title_of": title_of,
        "suggestion": suggestion,
    }


def values_beside(request: Request, source_id: int) -> dict[str, Any]:
    """The pages of a source, for the page of a chat about it."""
    return _values(request, View.of(request, source_id, {}), Opened()) | {"list_news": None}


def pages_page(
    request: Request,
    source_id: int,
    problem: Problem | None = None,
    list_news: dict[str, Any] | None = None,
) -> Response:
    view = View.of(request, source_id, request.query_params if problem is None else {})
    if problem is None and (
        elsewhere := other_rows(request, view.place, view.path(page=view.page))
    ):
        return elsewhere
    values = _values(request, view, Opened()) | {"list_news": list_news}
    blocked, order = request.query_params.get("blocked"), values["source"].search
    if order is not None and blocked is not None and blocked in order.blocked:
        values["blocked_now"] = host_name(blocked)
    return source_page(request, "_source_pages.html", values, problem)


def _part(request: Request, view: View, form: Form, *, changed: bool = False) -> Response:
    """The live part again, with the same branches. ``changed``: a card in the chat may say
    something else now."""
    opened = Opened.of(form)
    values = _values(request, view, opened)
    if values["source"].removing_at is not None:
        return Response(status_code=204, headers={"hx-redirect": "/sources"})
    live = bool(opened.loaded)
    headers = {"hx-trigger": "proposal-changed"} if changed else None
    answer = render(
        request, "_source_pages.html", headers=headers, list_news=None, live=live, **values
    )
    return keep_rows(request, answer, view.place)


def _view_of(request: Request, source_id: int, form: Form) -> View:
    """From ``next``, or for the filters from the fields themselves."""
    if form["next"]:
        return View.of(request, source_id, dict(parse_qsl(form["next"].partition("?")[2])))
    return View.of(request, source_id, form)


_COUNTS: Final = ("added", "known", "invalid", "over")
NAMED_ROWS: Final = 10  # of those that were left out of a list


@router.get("/sources/{source_id}")
def source_pages(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    query = request.query_params
    list_news = None
    if query.get("list") in ("new", "again"):  # an upload has just been taken in
        counts = {name: whole_number(query.get(name, "")) or 0 for name in _COUNTS}
        named = [whole_number(one) for one in query.get("rows", "").split(",")[:NAMED_ROWS]]
        rows = [str(one) for one in named if one]
        list_news = counts | {"again": query["list"] == "again", "rows": rows}
    return pages_page(request, source_id, list_news=list_news)


@router.post("/sources/{source_id}/view")
def source_view(request: Request, _user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    """Another list of pages, or the same one after some seconds. This changes nothing; it is no
    GET because the open branches are too long for an address."""
    view = _view_of(request, source_id, form)
    if not for_live_part(request):
        return keep_rows(request, see_other(view.path(page=view.page)), view.place)
    return _part(request, view, form)


@router.get("/sources/{source_id}/tree")
def source_branch(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """What is below one node."""
    view = View.of(request, source_id, request.query_params)
    if not for_live_part(request) or not view.node:
        return see_other(view.path())
    service = sources_of(request)
    service.get(source_id)  # which may be gone
    rows = _Rows(service, View(source_id), language_of(request), Opened()).below(view.node)
    tree = Tree(rows, form="decide", chosen="", source=f"/sources/{source_id}")
    return render(request, "_tree.html", tree=tree, key=view.node)


@router.post("/sources/{source_id}/block")
def block_domain(
    request: Request, _user: CurrentUser, source_id: RowId, form: SentForm
) -> Response:
    """No hits of this domain any more. What waits for a decision is shown next."""
    service = sources_of(request)
    if service.get(source_id).kind != "search":
        return see_other(f"/sources/{source_id}")
    try:
        service.block_domain(source_id, form["domain"])
    except SourceInputError as error:
        text = translate(language_of(request), f"source_input.{error.problem}")
        return pages_page(request, source_id, Problem(422, text))
    except SourceBusyError:
        text = translate(language_of(request), "problem.source_in_use")
        return pages_page(request, source_id, Problem(409, text))
    query = urlencode({"show": "open", "blocked": domain_of(form["domain"])})
    return see_other(f"/sources/{source_id}?{query}")


@router.post("/sources/{source_id}/decide")
def decide(request: Request, _user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    """Take or leave what the pressed button names: a page by its number, a row of the tree by its
    node and origin, with ``all`` every page of the filtered list, or with ``tree`` all that the
    tree shows. ``only``: this row and nothing else."""
    service, view = sources_of(request), _view_of(request, source_id, form)
    service.get(source_id)
    if form["all"] in ("take", "leave") and view.is_filtered:  # else the tree is the place
        service.decide_filtered(source_id, view.filter, form["all"] == "take")
    # When the last page of a row has gone, the tree that comes back shows that.
    with suppress(NodeNotFoundError):
        if form["tree"] in ("take", "leave"):
            _decide_tree(service, view, language_of(request), form["tree"] == "take")
        elif form["only"]:
            node, _, origin = form["only"].partition(" ")
            service.decide_only(source_id, node, origin)
    for name in ("take", "leave"):
        page_id = whole_number(form[name])
        if page_id is not None:
            service.decide_pages(source_id, [page_id], name == "take")
        elif form[name]:
            node, _, origin = form[name].partition(" ")
            with suppress(NodeNotFoundError):
                service.decide_node(source_id, node, origin, name == "take")
    if not for_live_part(request):
        return see_other(f"{view.path(page=view.page)}#tree")
    return _part(request, view, form, changed=True)


def _decide_tree(service: SourceService, view: View, language: Language, take: bool) -> None:
    if not view.find:
        service.decide_all(view.source_id, take)
        return
    rows = _outermost(found_nodes(service, view, language))
    places = [(one.key, one.origin) for one in rows]
    service.decide_nodes(view.source_id, places, take, spares_blocked=True)
