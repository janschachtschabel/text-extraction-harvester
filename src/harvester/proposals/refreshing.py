"""Verdicts of before over the tree of now, without a call to the model. No database."""

from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from harvester.proposals.kinds import Line, LineChoice, Selection, SinglePage
from harvester.sources.service import MAX_CHOICES
from harvester.sources.tree import Rules, rule_for

_SAID: Final[Mapping[str, bool | None]] = {"take": True, "leave": False, "unsure": None}
MOST_NEW: Final = 20  # lines for folders that were not there before


@dataclass(frozen=True)
class Place:
    """The live pages of one origin directly in one folder."""

    node: str
    origin: str
    pages: int
    first_seen_at: datetime  # of the oldest one
    waiting: int = 0  # how many of them are open


@dataclass(frozen=True)
class KnownPage:
    """A page that is there, as a single one of the proposal is now."""

    decision: str
    by_user: bool
    moved_at: datetime | None


def laid_over(
    selection: Selection,
    places: Collection[Place],
    rules: Rules,
    pages: Mapping[int, KnownPage],
    judged_at: datetime,
    now: datetime,
) -> Selection:
    """The same proposal for the pages that are there now.

    - A line keeps its verdict and what the user has chosen, and counts its pages again; without
      any it goes.
    - A folder that is new since the judgement, in one whose parts have lines of their own, gets a
      line that asks. In a folder that was judged as a whole it follows this verdict.
    - A rule that would be replaced without a word gets a line, too, and says what it says now.
    - A single page that a user has decided in the meantime is left out.
    - A folder of misfits becomes its single pages once other pages in it wait for a decision.

    With very many rules of users it can have more lines than `Selection` allows."""
    numbers = iter(range(max((one.number for one in selection.lines), default=0) + 1, 10**9))
    lines = {(one.node, one.origin): one for one in selection.lines if one.is_rule}
    said: dict[bool | None, LineChoice] = {True: "take", False: "leave", None: "ask"}
    added: list[tuple[str, str]] = []

    def add_own_rules() -> None:
        for key, take in sorted(rules.items()):
            if key not in lines and rule_for(dict.fromkeys(lines, None), *key) is not None:
                node, origin = key
                lines[key] = Line(
                    number=next(numbers),
                    node=node,
                    origin=origin,
                    verdict="unsure",
                    note="yours",
                    choice=said[take],
                )
                added.append(key)

    add_own_rules()
    if selection.among == "all":
        others = sum(not one.is_rule for one in selection.lines)
        room = min(MOST_NEW, MAX_CHOICES - len(lines) - others)
        new, too_many = _new_folders(places, lines, rules, judged_at, max(room, 0))
        for node in new:
            lines[node, ""] = Line(
                number=next(numbers), node=node, verdict="unsure", note="new", choice="ask"
            )
            added.append((node, ""))
        for key in too_many:
            lines[key] = lines[key].model_copy(update={"choice": "ask"})
        add_own_rules()  # also those in the new folders
    counts: Counter[tuple[str, str]] = Counter()
    keys: Rules = dict.fromkeys(lines, None)
    for place in places:
        if (found := rule_for(keys, place.node, place.origin)) is not None:
            counts[found] += place.pages
    split = _split(lines)
    if selection.among == "selected":
        for place in places:
            above = rule_for(keys, place.node, place.origin) if place.waiting else None
            if above is not None and lines[above].singles:
                lines[above] = lines[above].model_copy(update={"is_rule": False})
    rest = iter([one for one in selection.lines if not one.is_rule])
    kept: list[Line] = [lines[key] for key in added]
    kept += [lines[one.node, one.origin] if one.is_rule else next(rest) for one in selection.lines]
    result = []
    for line in kept:
        singles = tuple(one for one in line.singles if _still_counts(one, pages, judged_at))
        key = (line.node, line.origin)
        many = counts[key] if line.is_rule else len(singles)
        # A folder whose pages all have narrower lines still decides about those to come.
        stays = line.note == "yours" or (line.is_rule and not line.origin and line.node in split)
        if many or stays:
            result.append(line.model_copy(update={"singles": singles, "pages": many}))
    return selection.model_copy(update={"lines": tuple(result), "judged_at": now})


def _new_folders(
    places: Collection[Place],
    lines: Mapping[tuple[str, str], Line],
    rules: Rules,
    judged_at: datetime,
    most: int,
) -> tuple[list[str], set[tuple[str, str]]]:
    """The highest folders that hold only new pages and have no verdict; and the lines whose
    folder has more of them than fit, so that their verdict cannot stand for all."""
    old = {
        folder
        for place in places
        if place.first_seen_at <= judged_at
        for folder in _folders(place.node)
    }
    split, keys = _split(lines), dict.fromkeys(lines, None)
    found: Counter[str] = Counter()
    above: dict[str, tuple[str, str] | None] = {}
    for place in places:
        if place.first_seen_at <= judged_at:
            continue
        key = rule_for(keys, place.node, place.origin)
        if key is not None and (key[1] or key[0] not in split):
            continue
        if key is None and rule_for(rules, place.node, place.origin) is not None:
            continue  # a user has decided about it, and no line does
        start = 0 if key is None else len(key[0])
        new = (one for one in _folders(place.node) if len(one) > start and one not in old)
        if (folder := next(new, None)) is not None:
            found[folder] += place.pages
            above[folder] = key
    shown = [folder for folder, _ in found.most_common()]
    too_many = {above[one] for one in shown[most:]}
    return shown[:most], {key for key in too_many if key is not None}


def _folders(node: str) -> Iterator[str]:
    """The host, then each folder on the way to the node, and the node itself."""
    end = node.find("/")
    while end >= 0:
        yield node[: end + 1]
        end = node.find("/", end + 1)


def _split(lines: Iterable[tuple[str, str]]) -> set[str]:
    """The folders in which another folder has a line."""
    return {folder for node, _ in lines for folder in _folders(node) if folder != node}


def _still_counts(single: SinglePage, pages: Mapping[int, KnownPage], judged_at: datetime) -> bool:
    page = pages.get(single.page_id)
    if page is None:
        return False
    if not page.by_user or _SAID.get(single.verdict) is not single.take:
        return True  # nobody else has decided, or the user has, on this very card
    if page.decision == "rejected":
        return single.take is not True
    moved_since = page.moved_at is not None and page.moved_at > judged_at
    return not (page.decision == "selected" and single.take is False and moved_since)
