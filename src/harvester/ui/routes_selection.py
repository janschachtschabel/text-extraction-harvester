"""The pages of a source: the tree on the left, the list of a node on the right, and the ticks.

All of it is one live part. What it shows follows from the address, which every form and link
carries along as ``next``, and from the branches of the tree that the reader has opened, which the
part itself knows (``loaded``). So without a script every link and tick is a page of its own.
"""

import hashlib
from collections.abc import Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Any, Final
from urllib.parse import parse_qsl, unquote, urlencode

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import Language
from harvester.sources.errors import NodeNotFoundError
from harvester.sources.service import PageFilter, PageView, SourceCard, SourceService
from harvester.sources.tree import TreeNode
from harvester.sources.urls import words_of
from harvester.ui.forms import Form, Problem, RowId, SentForm, whole_number
from harvester.ui.i18n import translate
from harvester.ui.session import CurrentUser, for_live_part, language_of, see_other
from harvester.ui.source_page import head_values, source_page, sources_of
from harvester.ui.templating import render

router = APIRouter()

_MAX_TEXT: Final = 200
_MAX_SAMPLE: Final = 60
_MOST_BRANCHES: Final = 200  # that are open at once
# What the list can be narrowed to, in the order of the menu; texts `pages_shown.<key>`.
_SHOWN: Final[dict[str, PageFilter]] = {
    "open": PageFilter(decision="open"),
    "selected": PageFilter(decision="selected"),
    "rejected": PageFilter(decision="rejected"),
    "unread": PageFilter(read_state="unread"),
    "read": PageFilter(read_state="success"),
    "partial": PageFilter(read_state="partial"),
    "failed": PageFilter(read_state="failed"),
    "gone": PageFilter(gone=True),
}


@dataclass(frozen=True)
class View:
    """Which pages the list shows. What makes no sense in an address is ignored."""

    source_id: int
    node: str = ""
    origin: str = ""
    show: str = ""
    text: str = ""
    page: int = 1

    @classmethod
    def of(cls, source_id: int, values: Mapping[str, str]) -> "View":
        show = values.get("show", "")
        return cls(
            source_id,
            values.get("node", ""),
            values.get("origin", "") if values.get("node") else "",
            show if show in _SHOWN else "",
            values.get("text", "").strip()[:_MAX_TEXT],
            max(whole_number(values.get("page", "")) or 1, 1),
        )

    @property
    def is_filtered(self) -> bool:
        return bool(self.show or self.text)

    def path(self, **changes: Any) -> str:
        """The address of the page with these changes; another list begins at its first page."""
        view = replace(self, **({"page": 1} | changes))
        names = ("node", "origin", "show", "text")
        values = {name: getattr(view, name) for name in names if getattr(view, name)}
        if view.page > 1:
            values["page"] = view.page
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


def origin_text(language: Language, origin: str) -> str:
    """Where pages were found, in words: ``wordpress:posts``, ``sitemap:news.xml``, ``link``."""
    kind, _, name = origin.partition(":")
    return translate(language, f"origin.{kind}", name=name)


def _readable(key: str) -> str:
    text = unquote(key).rstrip("/")
    return text if text.isprintable() else key


def _branches(
    service: SourceService, view: View, language: Language, key: str | None, loaded: Collection[str]
) -> list[Branch]:
    rows = service.tree(view.source_id, key)
    alone = key is None and len(rows) == 1  # one website: its folders are what counts
    found = []
    for row in rows:
        on_the_way = not row.origin and view.node.startswith(row.key) and not row.more
        shown = row.has_children and (alone or on_the_way or row.key in loaded)
        name = f"{row.key} {row.origin}"
        found.append(
            Branch(
                row=row,
                id=f"node-{hashlib.sha256(name.encode()).hexdigest()[:12]}",
                label=origin_text(language, row.origin) if row.origin else row.label.rstrip("/"),
                samples=[
                    one if len(one) <= _MAX_SAMPLE else f"{one[:_MAX_SAMPLE]}…"
                    for one in row.samples
                ],
                branches=_branches(service, view, language, row.key, loaded) if shown else None,
                is_open=shown,
            )
        )
    return found


def _values(request: Request, view: View, loaded: Collection[str] = ()) -> dict[str, Any]:
    service, language = sources_of(request), language_of(request)
    values = head_values(request, view.source_id, "pages")
    pages = service.pages(view.source_id, view.filter, view.page)
    view = replace(view, page=pages.page)
    place = origin_text(language, view.origin) if view.origin else _readable(view.node)
    return values | {
        "view": view,
        "return_to": view.path(page=view.page),
        "tree": _branches(service, view, language, None, loaded),
        "pages": pages,
        "place": place,
        "shown": tuple(_SHOWN),
        "title_of": _title_of,
        "first_time": _is_first_time(values["card"]),
    }


def _is_first_time(card: SourceCard) -> bool:
    """Whether nobody has decided anything yet, so that no page counts as new."""
    return not card.selected and card.open == card.found


def _title_of(page: PageView) -> str:
    return page.title or words_of(page.url)


def pages_page(
    request: Request,
    source_id: int,
    problem: Problem | None = None,
    list_news: dict[str, Any] | None = None,
) -> Response:
    view = View.of(source_id, request.query_params if problem is None else {})
    values = _values(request, view) | {"list_news": list_news}
    return source_page(request, "_source_pages.html", values, problem)


def _part(request: Request, view: View, form: Form) -> Response:
    """The live part again, with the same branches."""
    loaded = set(form.all("loaded")[:_MOST_BRANCHES])
    values = _values(request, view, loaded)
    if values["source"].removing_at is not None:
        return Response(status_code=204, headers={"hx-redirect": "/sources"})
    return render(request, "_source_pages.html", list_news=None, live=bool(loaded), **values)


def _view_of(source_id: int, form: Form) -> View:
    """From ``next``, or for the filters from the fields themselves."""
    if form["next"]:
        return View.of(source_id, dict(parse_qsl(form["next"].partition("?")[2])))
    return View.of(source_id, form)


_COUNTS: Final = ("added", "known", "invalid", "over")


@router.get("/sources/{source_id}")
def source_pages(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    query = request.query_params
    list_news = None
    if query.get("list") in ("new", "again"):  # an upload has just been taken in
        counts = {name: whole_number(query.get(name, "")) or 0 for name in _COUNTS}
        list_news = counts | {"again": query["list"] == "again"}
    return pages_page(request, source_id, list_news=list_news)


@router.post("/sources/{source_id}/view")
def source_view(request: Request, _user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    """Another list of pages, or the same one after some seconds. This changes nothing; it is no
    GET because the open branches are too long for an address."""
    view = _view_of(source_id, form)
    if not for_live_part(request):
        return see_other(view.path(page=view.page))
    return _part(request, view, form)


@router.get("/sources/{source_id}/tree")
def source_branch(request: Request, _user: CurrentUser, source_id: RowId) -> Response:
    """What is below one node."""
    view = View.of(source_id, request.query_params)
    if not for_live_part(request) or not view.node:
        return see_other(view.path())
    service = sources_of(request)
    tree = _branches(service, View(source_id), language_of(request), view.node, ())
    return render(
        request,
        "_tree.html",
        tree=tree,
        view=View(source_id),
        key=view.node,
        first_time=_is_first_time(service.card(source_id)),
    )


@router.post("/sources/{source_id}/decide")
def decide(request: Request, _user: CurrentUser, source_id: RowId, form: SentForm) -> Response:
    """Take or leave what the pressed button names: a page by its number, a row of the tree by its
    node and origin, or with ``all`` every page of the filtered list."""
    service, view = sources_of(request), _view_of(source_id, form)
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
