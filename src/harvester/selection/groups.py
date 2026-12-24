"""The pages of a source in at most 60 groups, each of which a rule of the selection can name.

    counts = node_counts(session, source_id, "all")
    parts = cut(counts, rules)
    shown = samples(session, source_id, parts)

A group is a place in the tree: a folder with all below it, or the pages of one origin directly in
a folder. A page belongs to the most specific group that covers it, just as `tree.rule_for` finds
its rule. So a verdict on a group is a rule, and no page is in two groups or in none.
"""

import json
import re
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from heapq import heapify, heappop, heappush
from typing import Any, Final, Literal

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.orm import Session

from harvester.proposals.kinds import Among
from harvester.records.models import Record, RecordText
from harvester.sources.models import Page
from harvester.sources.tree import SPLIT_FROM, Rules, rule_for, shown_title
from harvester.sources.urls import words_of

MOST: Final = 60
SAME_SHAPE: Final = 5  # folders with names of one shape, from which they stay together
EXCERPT: Final = 300  # signs of the text of a page
NAMED: Final = 8  # folders without a group of their own, that their group names
# Folders that do not all fit: first those that are a real part of their group, in all groups; then
# the largest others, as long as there is room. Smaller ones never use it up.
_LEAST_SHARE: Final = 0.01
_LEAST_PAGES: Final = 3
_ELSEWHERE: Final = ""  # the node of the group for the hosts that are too many

_MONTHS: Final = frozenset(
    (
        *("jan", "january", "januar", "feb", "february", "februar", "mar", "march", "maerz"),
        *("märz", "apr", "april", "may", "mai", "jun", "june", "juni", "jul", "july", "juli"),
        *("aug", "august", "sep", "sept", "september", "oct", "okt", "october", "oktober"),
        *("nov", "november", "dec", "dez", "december", "dezember"),
    )
)
_HEX: Final = re.compile(r"[0-9a-f-]{8,}")
_MIXED: Final = re.compile(r"(?=(?:[a-z]*\d+[a-z]+){2})[a-z0-9]{6,}")
_DIGITS: Final = re.compile(r"\d+")
_WORD: Final = re.compile(r"[^\W\d_]{4,}")
_NO_WORDS: Final = frozenset(("index", "page", "item", "node", "default", "view", "show"))

type NowState = Literal["all", "some", "none"]


@dataclass(frozen=True, slots=True)
class NodeCount:
    """The pages of one origin directly in one folder."""

    node: str
    origin: str
    pages: int
    selected: int = 0


@dataclass(frozen=True)
class Group:
    number: int
    node: str  # as in `Choice`; "": the websites that are too many to have groups of their own
    origin: str  # not empty: only the pages of this origin directly in the node
    pages: int
    is_rest: bool  # other groups lie in it, and their pages are not of this one
    now: NowState  # how many of its pages are selected
    folders: int = 0  # that lie in it and have no group of their own
    names: tuple[str, ...] = ()  # of the largest of these, as paths below the node
    # For want of room it holds more folders than it can name, so a few samples say little of it.
    is_crowded: bool = False

    @property
    def key(self) -> tuple[str, str]:
        return self.node, self.origin


@dataclass(frozen=True)
class Sample:
    """A page as the model sees it."""

    page_id: int
    title: str  # or the words of its address
    url: str
    has_title: bool = True
    type_guess: str | None = None
    text: str = ""  # the start of what was read, or what a search engine says

    @property
    def is_bare(self) -> bool:
        """Whether nothing here says what the page is about."""
        if self.has_title or self.text:
            return False
        return all(word.casefold() in _NO_WORDS for word in _WORD.findall(self.title))


# Cutting


@dataclass(slots=True)
class _Folder:
    path: str
    above: "_Folder | None" = None
    inside: dict[str, "_Folder"] = field(default_factory=dict)
    # The pages directly in it by origin, and in all of it: those that no group further inside
    # has. Each with the selected ones.
    direct: dict[str, tuple[int, int]] = field(default_factory=dict)
    free: tuple[int, int] = (0, 0)
    is_group: bool = False


def cut(rows: Iterable[NodeCount], rules: Rules, most: int = MOST) -> list[Group]:
    """Begin with the hosts and split the largest group again and again.

    - What a split leaves in a folder is the rest of this folder, with the rule of the folder.
    - A place with a rule is always a group, so no decision of a user disappears in a larger one;
      of too many rules those with the most pages.
    - Folders with names of one shape, such as years, stay together in the rest, so the next year
      follows them. The pages beside them are groups by origin.
    - Folders for which there is no room stay in the rest, which counts and names them.
    - A host whose pages all lie in one folder is this folder.
    - Of more hosts than fit, the smaller ones are one group without a rule."""
    top = _tree(rows)
    counts: dict[tuple[str, str], tuple[int, int]] = {}

    def claim(folder: _Folder, origin: str = "") -> tuple[str, str]:
        key = (folder.path, origin)
        if origin:
            counts[key] = folder.direct.pop(origin)
            start: _Folder | None = folder
        else:
            counts[key] = folder.free
            folder.is_group = True
            start = folder.above
        pages, selected = counts[key]
        while start is not None:
            start.free = (start.free[0] - pages, start.free[1] - selected)
            if start.is_group:
                counts[start.path, ""] = start.free
                break
            start = start.above
        return key

    hosts = sorted(top.inside.values(), key=lambda one: (-one.free[0], one.path))
    ruled = _ruled(top, rules)
    if len(hosts) + len(ruled) > most:
        if len(hosts) <= most // 2:
            ruled = ruled[: most - len(hosts)]
        else:
            top.is_group = True
            counts[top.path, ""] = top.free
            ruled = ruled[: most - 1]
            hosts = hosts[: most - 1 - len(ruled)]
    # A rule for a host is one of both.
    for folder, origin in ruled:
        claim(folder, origin)
    for host in hosts:
        if not host.is_group and host.free[0]:
            claim(_only_folder(host))

    folders = {folder.path: folder for folder in _all(top) if folder.is_group and folder is not top}
    waiting = [(-counts[path, ""][0], path) for path in folders]
    heapify(waiting)
    while waiting:
        room = most - sum(pages > 0 for pages, _ in counts.values())
        _, path = heappop(waiting)
        for folder, origin in _parts(folders[path], room):
            key = claim(folder, origin)
            if not origin:
                folders[folder.path] = folder
                heappush(waiting, (-counts[key][0], folder.path))

    # What is left of the room goes to the largest of the small parts, wherever they lie.
    small: list[tuple[int, str, str]] = []
    places: dict[str, _Folder] = {}

    def offer(group: _Folder) -> None:
        for count, folder, origin in _all_parts(group):
            if count >= _LEAST_PAGES:
                places[folder.path] = folder
                heappush(small, (-count, folder.path, origin))

    for folder in folders.values():
        offer(folder)
    while small and sum(pages > 0 for pages, _ in counts.values()) < most:
        _, path, origin = heappop(small)
        folder = places[path]
        key = claim(folder, origin)
        if not origin:
            folders[path] = folder
            offer(folder)

    keys = {key for key, (pages, _) in counts.items() if pages}
    split = {
        "/".join(node.split("/")[:end]) + "/"
        for node, origin in keys
        for end in range(1, node.count("/") + (1 if origin else 0))
    }
    order = sorted(keys, key=lambda key: (-counts[key][0], key))
    return [
        Group(
            number,
            node,
            origin,
            pages=counts[node, origin][0],
            is_rest=not origin and (node in split or node == _ELSEWHERE),
            now=_state(*counts[node, origin]),
            **({} if origin or node == _ELSEWHERE else _inside(folders[node])),
        )
        for number, (node, origin) in enumerate(order, 1)
    ]


def divided(
    crowd: Group,
    groups: Collection[Group],
    rows: Iterable[NodeCount],
    rules: Rules,
    keys: Rules,
    most: int,
) -> list[Group]:
    """The parts of a group, at most ``most``, with new numbers. ``groups``: all that there are,
    with ``keys`` from them; the pages of the others stay where they are."""
    inside = [row for row in rows if rule_for(keys, row.node, row.origin) == crowd.key]
    parts = []
    for one in cut(inside, rules, most):
        if crowd.node.startswith(one.node) and crowd.node != one.node and not one.origin:
            # The pages of a folder further up are not of this group.
            below = crowd.node[len(one.node) :]
            names = tuple(name.removeprefix(below) for name in one.names)
            one = replace(one, node=crowd.node, names=names)
        parts.append(one)
    nodes = [(one.node, one.origin) for one in (*groups, *parts)]
    last = max(one.number for one in groups)
    return [
        replace(
            one,
            number=last + n,
            is_rest=not one.origin
            and any(node.startswith(one.node) and (node, by) != one.key for node, by in nodes),
        )
        for n, one in enumerate(parts, 1)
    ]


def _only_folder(host: _Folder) -> _Folder:
    """The folder that has all the pages of the host, so that a verdict on them is none on
    folders to come. Not a single year: the next one belongs to it."""
    folder = host
    while not folder.direct:
        inner = [one for one in folder.inside.values() if not one.is_group and one.free[0]]
        if len(inner) != 1 or shape(_name(inner[0])) is not None:
            break
        folder = inner[0]
    return folder


def _state(pages: int, selected: int) -> NowState:
    return "none" if not selected else "all" if selected == pages else "some"


def _tree(rows: Iterable[NodeCount]) -> _Folder:
    top = _Folder(_ELSEWHERE)
    known: dict[str, _Folder] = {}
    for row in rows:
        folder = known.get(row.node)
        if folder is None:
            folder = top
            for name in row.node.split("/")[:-1]:
                inner = folder.inside.get(name)
                if inner is None:
                    inner = folder.inside[name] = _Folder(f"{folder.path}{name}/", folder)
                folder = inner
            known[row.node] = folder
        pages, selected = folder.direct.get(row.origin, (0, 0))
        folder.direct[row.origin] = (pages + row.pages, selected + row.selected)
    for folder in reversed(list(_all(top))):  # what lies inside comes first
        parts = [*folder.direct.values(), *(one.free for one in folder.inside.values())]
        folder.free = (sum(one[0] for one in parts), sum(one[1] for one in parts))
    return top


def _all(top: _Folder) -> Iterator[_Folder]:
    waiting = [top]
    while waiting:
        folder = waiting.pop()
        yield folder
        waiting += folder.inside.values()


def _ruled(top: _Folder, rules: Rules) -> list[tuple[_Folder, str]]:
    """The places with a rule that have pages, those with the most first."""
    found = []
    for node, origin in rules:
        folder: _Folder | None = top
        for name in node.split("/")[:-1]:
            folder = None if folder is None else folder.inside.get(name)
        if folder is None or folder is top or (origin and origin not in folder.direct):
            continue
        pages = folder.direct[origin][0] if origin else folder.free[0]
        found.append((-pages, node, origin, folder))
    found.sort(key=lambda one: one[:3])
    return [(folder, origin) for _, _, origin, folder in found]


def _open(folder: _Folder) -> tuple[_Folder, list[_Folder]]:
    """The folder that holds all that is left of a group, and those in it that are no groups."""
    while True:
        inner = [one for one in folder.inside.values() if not one.is_group and one.free[0]]
        if folder.direct or len(inner) != 1:
            return folder, inner
        folder = inner[0]


def _alone(folder: _Folder, inner: Sequence[_Folder]) -> list[_Folder]:
    """Those without many others of the same shape."""
    shapes = Counter(shape(_name(one)) for one in folder.inside.values())
    return [one for one in inner if (same := shape(_name(one))) is None or _is_few(shapes[same])]


def _inside(group: _Folder) -> dict[str, Any]:
    """What a group says about the folders in it that have no group of their own."""
    folder, inner = _open(group)
    inner.sort(key=lambda one: (-one.free[0], one.path))
    crowd = sum(one.free[0] >= _LEAST_PAGES for one in _alone(folder, inner))
    return {
        "folders": len(inner),
        "names": tuple(one.path[len(group.path) : -1] for one in inner[:NAMED]),
        "is_crowded": crowd > NAMED,
    }


def _parts(folder: _Folder, room: int) -> list[tuple[_Folder, str]]:
    """What to take out of a group, so that the rest of it is still one: folders and origins. At
    most ``room`` groups more than before."""
    pages, parts = folder.free[0], _all_parts(folder)
    leaves_none = sum(count for count, _, _ in parts) == pages
    if len(parts) - leaves_none > room:
        least = max(_LEAST_PAGES, pages * _LEAST_SHARE)
        parts = [one for one in parts[: max(room, 0)] if one[0] >= least]
    return [(one, origin) for _, one, origin in parts]


def _all_parts(folder: _Folder) -> list[tuple[int, _Folder, str]]:
    """The largest first, with their pages."""
    pages = folder.free[0]
    folder, inner = _open(folder)
    alone = _alone(folder, inner)
    has_same = len(alone) < len(inner)
    parts: list[tuple[int, _Folder, str]] = [(one.free[0], one, "") for one in alone]
    beside = sum(count for count, _ in folder.direct.values())
    if has_same or (len(folder.direct) > 1 and beside >= SPLIT_FROM):
        parts += [(count, folder, origin) for origin, (count, _) in folder.direct.items()]
    parts.sort(key=lambda one: (-one[0], one[1].path, one[2]))
    if len(parts) == 1 and parts[0][0] == pages:
        return []  # the same group under another name
    return parts


def _is_few(count: int) -> bool:
    return count < SAME_SHAPE


def _name(folder: _Folder) -> str:
    return folder.path[folder.path.rfind("/", 0, -1) + 1 : -1]


def shape(name: str) -> str | None:
    """What names of folders have in common that only count or date something; None: it is a word
    of its own."""
    name = name.casefold()
    if name in _MONTHS:
        return "month"
    if not _DIGITS.search(name):
        return None
    if _DIGITS.fullmatch(name):
        return "#"
    if _HEX.fullmatch(name) and any(sign in "abcdef" for sign in name):
        return "id"
    if _MIXED.fullmatch(name):
        return "id"
    return _DIGITS.sub("#", name)


# From the database


def _taking_part(source_id: int, among: Among) -> ColumnElement[bool]:
    live = and_(Page.source_id == source_id, Page.gone_at.is_(None))
    if among == "all":
        return live
    return and_(live, Page.decision == ("open" if among == "open" else "selected"))


def node_counts(session: Session, source_id: int, among: Among = "all") -> list[NodeCount]:
    """The live pages, or those of them that are open or selected."""
    query = (
        select(
            *(Page.node, Page.origin, func.count()),
            func.count().filter(Page.decision == "selected"),
        )
        .where(_taking_part(source_id, among))
        .group_by(Page.node, Page.origin)
    )
    return [NodeCount(*row) for row in session.execute(query)]


def page_ids(
    session: Session,
    source_id: int,
    groups: Collection[Group],
    among: Among = "all",
    *,
    without_own: bool = False,
) -> dict[int, list[int]]:
    """The pages of each group by its number, in the order of their addresses. ``groups``: all of
    them, or pages of a missing one count for the group around it. ``without_own``: leave out those
    that a user has decided one by one."""
    numbers = {one.key: one.number for one in groups}
    keys: Rules = dict.fromkeys(numbers, None)
    # The websites without a group of their own have no rule, so no key finds them.
    others = numbers.get((_ELSEWHERE, ""))
    found: dict[int, list[int]] = {one.number: [] for one in groups}
    query = select(Page.id, Page.node, Page.origin).where(_taking_part(source_id, among))
    if without_own:
        query = query.where(Page.decided_by.is_distinct_from("user"))
    places: dict[tuple[str, str], list[int] | None] = {}
    for page_id, node, origin in session.execute(query.order_by(Page.url_key)):
        place = (node, origin)
        if place not in places:
            key = rule_for(keys, node, origin)
            number = others if key is None else numbers[key]
            places[place] = None if number is None else found[number]
        ids = places[place]
        if ids is not None:
            ids.append(page_id)
    return found


def samples(
    session: Session,
    source_id: int,
    groups: Collection[Group],
    each: int = 8,
    *,
    among: Among = "all",
) -> dict[int, list[Sample]]:
    """Some pages of each group by its number, evenly spread over the order of their addresses.
    ``groups`` as in `page_ids`."""
    ids = {
        number: _spread(all_, each)
        for number, all_ in page_ids(session, source_id, groups, among).items()
    }
    shown = as_samples(session, [one for some in ids.values() for one in some])
    return {number: [shown[one] for one in some] for number, some in ids.items()}


def _spread(ids: Sequence[int], most: int) -> list[int]:
    if len(ids) <= most:
        return list(ids)
    if most == 1:
        return [ids[len(ids) // 2]]
    return [ids[n * (len(ids) - 1) // (most - 1)] for n in range(most)]


def as_samples(session: Session, ids: Collection[int], signs: int = EXCERPT) -> dict[int, Sample]:
    """These pages with the first ``signs`` of their texts, in one query."""
    listed = func.json_each(json.dumps(list(ids))).table_valued("value")
    query = (
        select(
            *(Page.id, Page.url, shown_title(), Page.type_guess, Page.snippet),
            func.substr(RecordText.content, 1, signs),
        )
        .outerjoin(Record, Record.page_id == Page.id)
        .outerjoin(RecordText, RecordText.record_id == Record.id)
        .where(Page.id.in_(select(listed.c.value)))
    )
    return {
        page_id: Sample(
            page_id,
            title=(title or "").strip() or words_of(url),
            url=url,
            has_title=bool((title or "").strip()),
            type_guess=guess,
            text=(text or snippet or "").strip(),
        )
        for page_id, url, title, guess, snippet, text in session.execute(query)
    }


def rule_counts(rows: Iterable[NodeCount], rules: Rules) -> dict[tuple[str, str], int]:
    """How many pages each of the rules decides about."""
    counts = dict.fromkeys(rules, 0)
    for row in rows:
        key = rule_for(rules, row.node, row.origin)
        if key is not None:
            counts[key] += row.pages
    return counts
