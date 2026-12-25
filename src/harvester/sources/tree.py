"""The pages of a source as a tree along their addresses, and the rules of the selection.

A node is a text that ends in ``/`` (`urls.node_of`), so all that lies below it is one range of
the index on ``(source_id, node)``.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from os.path import commonpath
from typing import Any, Final, Literal
from urllib.parse import unquote

import httpx
from sqlalchemy import (
    ColumnElement,
    Subquery,
    and_,
    false,
    func,
    null,
    or_,
    select,
    union,
    union_all,
)
from sqlalchemy.orm import InstrumentedAttribute, Session

from harvester.queue.models import Run
from harvester.records.models import Record
from harvester.sources.models import Page, SelectionRule
from harvester.sources.origins import LISTS, is_listing, is_of, kind_of
from harvester.sources.urls import words_of
from harvester.updates.models import Update

type NodeState = Literal["all", "some", "none"]
type Decision = Literal["open", "selected", "rejected"]
# By node and origin: take, leave, or ask (None) about every page.
type Rules = Mapping[tuple[str, str], bool | None]

MAX_ROWS: Final = 200  # below one node, if nobody says how many; one more row counts the others
SPLIT_FROM: Final = 20  # pages directly in a node, from which their origins get rows
_SAMPLES: Final = 3


@dataclass(frozen=True)
class TreeNode:
    """A row of the tree. All numbers but ``gone`` leave out the pages that are gone."""

    key: str  # the node that a tick decides about
    # Not empty: only the pages directly in the node that were found here. It is an origin, or, for
    # several ones of the same kind, a key of `origins`.
    origin: str
    label: str  # the path from the row above; empty with an ``origin`` or ``more``
    depth: int  # directories below the host
    total: int
    selected: int
    rejected: int
    news: int  # open ones that wait for a decision: see `is_news`
    gone: int
    samples: list[str]  # titles, else words of the address
    has_children: bool
    more: int = 0  # not 0: this row stands for so many further ones below ``key``
    origins: tuple[str, ...] = ()  # all that it holds, if it has an ``origin``
    inside: tuple["TreeNode", ...] = ()  # the rows below it, if it has an ``origin``

    @property
    def state(self) -> NodeState:
        if not self.selected:
            return "none"
        return "all" if self.selected == self.total else "some"


def shown_title() -> ColumnElement[str | None]:
    """The title of a page: the one that was read, else the one it was found with, which may be
    no more than the text of a link."""
    read = select(Record.title).where(Record.page_id == Page.id).correlate(Page).scalar_subquery()
    return func.coalesce(read, Page.title)


def below(node: str, column: InstrumentedAttribute[str] = Page.node) -> ColumnElement[bool]:
    """What lies in ``node`` and below it."""
    return and_(column >= node, column < node[:-1] + "0")  # which follows "/"


def covered(node: str, origin: str) -> ColumnElement[bool]:
    """The pages that a rule for ``node`` and ``origin`` is about."""
    return and_(Page.node == node, Page.origin == origin) if origin else below(node)


def origins_in(session: Session, source_id: int, node: str, key: str) -> list[str]:
    """The origins that the row with ``key`` stands for, of pages directly in ``node``."""
    query = select(Page.origin).where(Page.source_id == source_id, Page.node == node).distinct()
    return sorted(one for one in session.scalars(query) if is_of(key, one))


def decide(rules: Rules, node: str, origin: str) -> Decision:
    """What the most specific of the rules says about a page: the longest node wins, then a rule
    with an origin. If this one asks, the page is open, and no rule above it counts."""
    rule = rule_for(rules, node, origin)
    take = None if rule is None else rules[rule]
    return "open" if take is None else "selected" if take else "rejected"


def rule_for(rules: Rules, node: str, origin: str) -> tuple[str, str] | None:
    """The key of the most specific rule about a page. None: there is no rule at all, which is
    something else than one that asks."""
    if (node, origin) in rules:
        return node, origin
    while node:
        if (node, "") in rules:
            return node, ""
        node = node[: node.rfind("/", 0, -1) + 1]
    return None


def is_news(source_id: int) -> ColumnElement[bool]:
    """A page that waits for a decision. Below a rule that asks this is every open one. Where no
    rule is, it is what was found by the first update or the first reading of the source, or after
    them: what was there before and was not ticked was left out on purpose."""
    began = _began([source_id])
    return _is_news(
        select(began.c.ran).scalar_subquery(), select(began.c.updated).scalar_subquery()
    )


def count_news(session: Session, source_ids: Sequence[int]) -> dict[int, int]:
    """How many pages `is_news` finds in each source that has some."""
    began = _began(source_ids)
    # The others have none, and may have many open pages.
    asking = select(SelectionRule.source_id).where(
        SelectionRule.source_id.in_(source_ids), SelectionRule.take.is_(None)
    )
    query = (
        select(Page.source_id, func.count())
        .outerjoin(began, began.c.source_id == Page.source_id)
        .where(Page.source_id.in_(union(select(began.c.source_id), asking)))
        .where(_is_news(began.c.ran, began.c.updated))
        .group_by(Page.source_id)
    )
    return {source_id: count for source_id, count in session.execute(query)}


def _began(source_ids: Sequence[int]) -> Subquery:
    """When the first run and the first update of each source began. An update that still waits
    has found nothing."""
    moments = union_all(
        select(Run.source_id, Run.created_at.label("ran"), null().label("updated")).where(
            Run.source_id.in_(source_ids)
        ),
        select(Update.source_id, null(), Update.started_at).where(Update.source_id.in_(source_ids)),
    ).subquery()
    one = moments.c
    return (
        select(
            one.source_id, func.min(one.ran).label("ran"), func.min(one.updated).label("updated")
        )
        .group_by(one.source_id)
        .subquery()
    )


def _is_news(ran: ColumnElement[Any], updated: ColumnElement[Any]) -> ColumnElement[bool]:
    is_late = or_(Page.first_seen_at > ran, Page.first_seen_at >= updated)
    is_asked = func.coalesce(Page.decided_by == "rule", false())
    return and_(Page.decision == "open", Page.gone_at.is_(None), or_(is_asked, is_late))


def _counts(source_id: int) -> list[ColumnElement[Any]]:
    live = Page.gone_at.is_(None)
    return [
        func.count().filter(live).label("total"),
        func.count().filter(live, Page.decision == "selected").label("selected"),
        func.count().filter(live, Page.decision == "rejected").label("rejected"),
        func.count().filter(is_news(source_id)).label("news"),
        func.count(Page.gone_at).label("gone"),
    ]


def children(
    session: Session, source_id: int, node: str | None, most: int = MAX_ROWS, keep: str = ""
) -> list[TreeNode]:
    """The rows below ``node``, the largest first; without a node the hosts. Of more than ``most``
    the last row counts the others. The one that holds the node ``keep`` is never among these."""
    rows = _folders(session, source_id, node or "")
    if node:
        rows += _origins(session, source_id, node)
    rows.sort(key=lambda row: (-row.total, row.key, row.origin))
    shown, rest = rows[:most], rows[most:]
    kept = [row for row in rest if keep and not row.origin and keep.startswith(row.key)]
    if kept:
        shown, rest = shown + kept, [row for row in rest if row not in kept]
    split = _split_nodes(session, source_id, [row.key for row in shown if not row.origin])
    rows = [
        row  # which has them already
        if row.origin
        else replace(
            row,
            samples=_samples(session, source_id, row.key),
            has_children=row.has_children or row.key in split,
        )
        for row in shown
    ]
    if rest:
        rows.append(_rest(node or "", rest))
    return rows


def find(
    session: Session,
    source_id: int,
    name: str,
    most: int,
    named: Callable[[str], str] = lambda key: key,
) -> list[TreeNode]:
    """The folders and hosts with ``name`` in theirs, the largest first, each with its whole path
    as the label; and the rows by origin, which ``named`` gives their names."""
    wanted = name.casefold()
    matches: dict[str, bool] = {}
    counts: dict[str, list[int]] = {}
    ends: dict[str, tuple[str, str]] = {}  # the first and the last node in it
    places: dict[str, dict[str, list[int]]] = defaultdict(dict)
    query = select(Page.node, Page.origin, *_counts(source_id)).where(Page.source_id == source_id)
    for node, origin, *numbers in session.execute(
        query.group_by(Page.node, Page.origin).order_by(Page.node)
    ):
        places[node][origin] = numbers
        start = 0
        while start < len(node):
            end = node.index("/", start)
            part = node[start:end]
            if part not in matches:
                matches[part] = wanted in host_name(_readable(part)).casefold()
            if matches[part]:
                key = node[: end + 1]
                if key in counts:
                    counts[key] = [a + b for a, b in zip(counts[key], numbers, strict=True)]
                    ends[key] = (ends[key][0], node)
                else:
                    counts[key], ends[key] = numbers, (node, node)
            start = end + 1
    # A folder that holds only one other is no row of the tree: see `_folders`.
    folders: dict[str, list[int]] = {}
    for key, numbers in counts.items():
        is_host = key.index("/") == len(key) - 1
        folders.setdefault(key if is_host else commonpath(ends[key]) + "/", numbers)
    rows = [_node(key, "", _whole_path(key), numbers) for key, numbers in folders.items()]
    for node, found in places.items():
        for row in _by_kind(node, found):
            rows += [
                replace(one, label=_whole_path(node), has_children=False, inside=())
                for one in (row, *row.inside)
                if wanted in named(one.origin).casefold()
            ]
    rows.sort(key=lambda row: (-row.total, row.key, row.origin))
    shown = [
        replace(one, samples=_samples(session, source_id, one.key, one.origins))
        for one in rows[:most]
    ]
    return [*shown, _rest("", rows[most:])] if rows[most:] else shown


def _whole_path(key: str) -> str:
    host, _, path = key.partition("/")
    return f"{host_name(host)}/{_readable(path)}"


def _folders(session: Session, source_id: int, node: str) -> list[TreeNode]:
    start = len(node)
    end = start + func.instr(func.substr(Page.node, start + 1), "/")
    folder = func.substr(Page.node, 1, end)
    query = select(
        func.min(Page.node).label("first"), func.max(Page.node).label("last"), *_counts(source_id)
    )
    query = query.where(Page.source_id == source_id).group_by(folder)
    if node:
        query = query.where(below(node), Page.node != node)
    rows = []
    for row in session.execute(query):
        # What the first and the last node in order have in common, all between them have, too.
        # So this skips the folders without own pages that hold only one other.
        key = commonpath([row.first, row.last]) + "/"
        if not node:
            key = key[: key.index("/") + 1]  # a host is always a row
        label = _readable(key[start:]) if node else host_name(key)
        rows.append(_node(key, "", label, row[2:], has_children=row.last != key))
    return rows


def _origins(session: Session, source_id: int, node: str) -> list[TreeNode]:
    query = (
        select(Page.origin, *_counts(source_id))
        .where(Page.source_id == source_id, Page.node == node)
        .group_by(Page.origin)
    )
    rows = _by_kind(node, {origin: numbers for origin, *numbers in session.execute(query)})
    if not rows:
        return []
    samples = _samples_by_origin(session, source_id, node)

    def shown(row: TreeNode) -> TreeNode:
        inside = tuple(map(shown, row.inside))
        found = sorted(one for origin in row.origins for one in samples[origin])
        return replace(row, inside=inside, samples=[text for *_, text in found[:_SAMPLES]])

    return list(map(shown, rows))


def _by_kind(node: str, found: Mapping[str, Sequence[int]]) -> list[TreeNode]:
    """The rows for the pages directly in a node, from the numbers of each origin: one for each
    kind of page, and one around those that only list others. None if this parts nothing."""
    if len(found) < 2 or sum(numbers[0] for numbers in found.values()) < SPLIT_FROM:
        return []
    kinds: dict[str, list[TreeNode]] = defaultdict(list)
    for origin, numbers in sorted(found.items()):
        kinds[kind_of(origin)].append(replace(_node(node, origin, "", numbers), origins=(origin,)))
    rows = [_joined(kind, rows) if len(rows) > 1 else rows[0] for kind, rows in kinds.items()]
    if sum(row.total > 0 for row in rows) < 2:
        return []
    lists = [row for row in rows if is_listing(kind_of(row.origins[0]))]
    if 1 < len(lists) < len(rows):
        lists.sort(key=lambda row: (-row.total, row.origin))
        around = replace(_joined(LISTS, lists), inside=tuple(lists), has_children=True)
        rows = [*(row for row in rows if row not in lists), around]
    return rows


def _joined(key: str, rows: Sequence[TreeNode]) -> TreeNode:
    numbers = [
        sum(getattr(row, name) for row in rows)
        for name in ("total", "selected", "rejected", "news", "gone")
    ]
    origins = tuple(origin for row in rows for origin in row.origins)
    return replace(_node(rows[0].key, key, "", numbers), origins=origins)


def _split_nodes(session: Session, source_id: int, nodes: list[str]) -> set[str]:
    """Those of the nodes whose own pages get rows by origin."""
    live = (Page.source_id == source_id, Page.node.in_(nodes), Page.gone_at.is_(None))
    several = (
        select(Page.node)
        .where(*live)
        .group_by(Page.node)
        .having(func.count() >= SPLIT_FROM, func.min(Page.origin) != func.max(Page.origin))
    )
    query = select(Page.node, Page.origin).where(*live, Page.node.in_(several)).distinct()
    kinds: dict[str, set[str]] = defaultdict(set)
    for node, origin in session.execute(query):
        kinds[node].add(kind_of(origin))
    return {node for node, some in kinds.items() if len(some) > 1}


def _samples(session: Session, source_id: int, node: str, origins: Sequence[str] = ()) -> list[str]:
    place = and_(Page.node == node, Page.origin.in_(origins)) if origins else below(node)
    query = (
        select(shown_title(), Page.url)
        .where(Page.source_id == source_id, place, Page.gone_at.is_(None))
        .order_by(Page.title.is_(None), Page.id)
        .limit(_SAMPLES)
    )
    return [title or words_of(url) for title, url in session.execute(query)]


def _samples_by_origin(
    session: Session, source_id: int, node: str
) -> dict[str, list[tuple[bool, int, str]]]:
    """Some pages of each origin directly in the node, in one look at all of them: whether it has
    no title, the id, and the text."""
    order = (Page.title.is_(None), Page.id)
    place = func.row_number().over(partition_by=Page.origin, order_by=order).label("place")
    ranked = (
        select(Page.id, place)
        .where(Page.source_id == source_id, Page.node == node, Page.gone_at.is_(None))
        .subquery()
    )
    query = select(Page.origin, order[0], Page.id, shown_title(), Page.url).where(
        Page.id.in_(select(ranked.c.id).where(ranked.c.place <= _SAMPLES))
    )
    found: dict[str, list[tuple[bool, int, str]]] = defaultdict(list)
    for origin, is_bare, page_id, title, url in session.execute(query):
        found[origin].append((is_bare, page_id, title or words_of(url)))
    return found


def _node(
    key: str, origin: str, label: str, numbers: Sequence[int], *, has_children: bool = False
) -> TreeNode:
    """``numbers`` in the order of `_counts`."""
    total, selected, rejected, news, gone = numbers
    return TreeNode(
        key=key,
        origin=origin,
        label=label,
        depth=key.count("/") - 1,
        total=total,
        selected=selected,
        rejected=rejected,
        news=news,
        gone=gone,
        samples=[],
        has_children=has_children,
    )


def _rest(node: str, rows: Iterable[TreeNode]) -> TreeNode:
    rows = list(rows)
    return TreeNode(
        key=node,
        origin="",
        label="",
        depth=node.count("/"),
        total=sum(row.total for row in rows),
        selected=sum(row.selected for row in rows),
        rejected=sum(row.rejected for row in rows),
        news=sum(row.news for row in rows),
        gone=sum(row.gone for row in rows),
        samples=[],
        has_children=False,
        more=len(rows),
    )


def _readable(path: str) -> str:
    text = unquote(path)
    return text if text.isprintable() else path


def host_name(key: str) -> str:
    """The host as people write it, without punycode."""
    host, _, port = key.rstrip("/").partition(":")
    if "xn--" not in host:
        return key.rstrip("/")
    try:
        host = httpx.URL(f"https://{host}").host
    except (httpx.InvalidURL, UnicodeError):  # `idna` refuses what a website uses all the same
        return key.rstrip("/")
    return f"{host}:{port}" if port else host
