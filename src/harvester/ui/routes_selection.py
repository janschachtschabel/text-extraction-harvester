"""The pages of a source: the tree on the left, the list of a node on the right, and the ticks.

All of it is one live part. What it shows follows from the address, which every form and link
carries along as ``next``, and from the branches of the tree that the reader has opened, which the
part itself knows (``loaded``). So without a script every link and tick is a page of its own.
"""

import hashlib
from collections.abc import Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from typing import Any, Final, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language
from harvester.sources.errors import NodeNotFoundError, SourceBusyError, SourceInputError
from harvester.sources.search import covers, domain_of
from harvester.sources.service import PageFilter, PageView, SourceService
from harvester.sources.tree import TreeNode, host_name
from harvester.ui.forms import Form, Problem, RowId, SentForm, whole_number
from harvester.ui.i18n import translate
from harvester.ui.judgements import suggestion_of
from harvester.ui.lists import Place, keep_rows, other_rows, pager_of, place_of
from harvester.ui.proposal_words import origin_text, readable, title_of
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import head_values, source_page, sources_of
from harvester.ui.templating import render

router = APIRouter()

_MAX_TEXT: Final = 200
_MAX_SAMPLE: Final = 60
_MOST_BRANCHES: Final = 200  # that are open at once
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
        names = ("node", "origin", "show", "text", "find", "branches")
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


@dataclass(frozen=True)
class Branch:
    """A row of the tree with what is known below it."""

    row: TreeNode
    id: str  # for the page; the key holds signs that an id may not have
    label: str
    samples: Sequence[str]
    branches: Sequence["Branch"] | None  # None: not loaded
    is_open: bool  # when the page is loaded; later the reader decides
    blocked: bool = False  # a domain of which a search order takes no hits
    more: int = 0  # of a row for others: how many of them the reader can have next
    wide: int = 0  # and how many rows there are then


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


def _id_of(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()[:12]


def _samples(row: TreeNode) -> list[str]:
    return [one if len(one) <= _MAX_SAMPLE else f"{one[:_MAX_SAMPLE]}…" for one in row.samples]


def _others(row: TreeNode, width: int) -> Branch:
    """The last row of a level that has more."""
    more = min(row.more, _MORE_LEVEL, _WIDEST_LEVEL - width)
    return Branch(row, f"more-{_id_of(row.key)}", "", (), None, False, more=more, wide=width + more)


def _found_branches(service: SourceService, view: View) -> list[Branch]:
    """The folders that the reader looks for, one below the other."""
    return [
        _others(row, _WIDEST_LEVEL)
        if row.more
        else Branch(
            row, f"node-{_id_of(f'{row.key} ')}", row.label.rstrip("/"), _samples(row), None, False
        )
        for row in service.find_folders(view.source_id, view.find, _LEVEL)
    ]


def _branches(
    service: SourceService, view: View, language: Language, key: str | None, opened: Opened
) -> list[Branch]:
    width = opened.wide.get(key or "", _LEVEL)
    rows = service.tree(view.source_id, key, width, view.node)
    order = service.get(view.source_id).search if key is None else None
    alone = key is None and len(rows) == 1  # one website: its folders are what counts
    found = []
    for row in rows:
        if row.more:
            found.append(_others(row, width))
            continue
        on_the_way = not row.origin and view.node.startswith(row.key)
        shown = row.has_children and (alone or on_the_way or row.key in opened.loaded)
        name = f"{row.key} {row.origin}"
        found.append(
            Branch(
                row=row,
                id=f"node-{_id_of(name)}",
                label=origin_text(language, row.origin) if row.origin else row.label.rstrip("/"),
                samples=_samples(row),
                branches=_branches(service, view, language, row.key, opened) if shown else None,
                is_open=shown,
                blocked=order is not None and covers(order.blocked, _host(row.key)),
            )
        )
    return found


def _host(node: str) -> str:
    return node.partition("/")[0]


def _start_of(node: str, pages: Sequence[PageView]) -> str:
    """The start page of a domain, written as in one of its pages: with or without ``www.``."""
    for page in pages:
        if _host(page.node) == _host(node):
            parts = urlsplit(page.url)
            return f"{parts.scheme}://{parts.netloc}/"
    return f"https://{_host(node)}/"


def _values(
    request: Request, view: View, opened: Opened, tab: Literal["pages", "chat"] = "pages"
) -> dict[str, Any]:
    service, language = sources_of(request), language_of(request)
    values = head_values(request, view.source_id, tab)
    rows = view.place.rows
    pages = service.pages(view.source_id, view.filter, view.page, rows)
    view = replace(view, place=Place(pages.page, rows))
    if view.branches:
        opened = replace(opened, wide={view.node: view.branches, **opened.wide})
    if view.find:
        tree = _found_branches(service, view)
    else:
        tree = _branches(service, view, language, None, opened)
    place = origin_text(language, view.origin) if view.origin else readable(view.node)
    order = values["source"].search
    return values | {
        "host_of": lambda node: host_name(_host(node)),
        "is_blocked": lambda node: order is not None and covers(order.blocked, _host(node)),
        "origin_of": lambda page: origin_text(language, page.origin),
        "start_of": lambda node: _start_of(node, pages.items),
        "view": view,
        "return_to": view.path(page=view.page),
        "tree": tree,
        "wide": opened.wide,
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
        # Beside a chat the head stands above both, and the chat is asked instead.
        "beside": tab == "chat",
        "suggestion": None if tab == "chat" else suggestion_of(request, values),
    }


def values_beside(request: Request, source_id: int) -> dict[str, Any]:
    """The pages of a source, for the tab with the chat."""
    view = View.of(request, source_id, {})
    return _values(request, view, Opened(), "chat") | {"list_news": None}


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


def _part(request: Request, view: View, form: Form) -> Response:
    """The live part again, with the same branches."""
    opened = Opened.of(form)
    values = _values(request, view, opened, "chat" if form["beside"] == "1" else "pages")
    if values["source"].removing_at is not None:
        return Response(status_code=204, headers={"hx-redirect": "/sources"})
    live = bool(opened.loaded)
    answer = render(request, "_source_pages.html", list_news=None, live=live, **values)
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
    tree = _branches(service, View(source_id), language_of(request), view.node, Opened())
    return render(
        request,
        "_tree.html",
        tree=tree,
        view=View(source_id),
        key=view.node,
        wide={},
    )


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
    node and origin, or with ``all`` every page of the filtered list."""
    service, view = sources_of(request), _view_of(request, source_id, form)
    service.get(source_id)
    if form["all"] in ("take", "leave") and view.is_filtered:  # else the tree is the place
        service.decide_filtered(source_id, view.filter, form["all"] == "take")
    for name in ("take", "leave"):
        page_id = whole_number(form[name])
        if page_id is not None:
            service.decide_pages(source_id, [page_id], name == "take")
        elif form[name]:
            node, _, origin = form[name].partition(" ")
            # When its last page has gone, the tree that comes back shows that.
            with suppress(NodeNotFoundError):
                service.decide_node(source_id, node, origin, name == "take")
    if not for_live_part(request):
        return see_other(f"{view.path(page=view.page)}#tree")
    return _part(request, view, form)
