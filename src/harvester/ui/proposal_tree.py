"""What a proposal says about the pages of a source, as the tree in which one ticks them.

    made = ProposalTree(language, proposal, payload, back)
    made.rows, made.leaves

Its lines name folders and origins; the folders above them make the tree. What the model is not
sure about comes first, on each level. The order does not change when somebody ticks a row.
"""

from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from typing import Final
from urllib.parse import urlencode

from harvester.accounts.service import Language
from harvester.proposals.kinds import Line, LineChoice, Selection
from harvester.sources.origins import LISTS, is_listing, is_of, kind_of
from harvester.sources.tree import host_name
from harvester.ui.i18n import format_number, translate, translate_count
from harvester.ui.proposal_words import (
    note_text,
    origin_text,
    readable,
    short_samples,
    technical_names,
)
from harvester.ui.tree_rows import Tick, TreeRow, id_of

_FEW: Final = 30  # rows, so that all branches can be open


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


def left_of(line: Line) -> int:
    singles = sum(one.take is False for one in line.singles)
    if line.is_rule and line.choice == "leave":
        return line.pages - sum(one.take is True for one in line.singles)
    return singles


def has_choice(line: Line) -> bool:
    """Else it only says something."""
    return line.is_rule or bool(line.singles)


def is_doubtful(line: Line) -> bool:
    """The model does not know what to do with it."""
    return has_choice(line) and line.verdict == "unsure" and line.note != "yours"


def lines_below(lines: Collection[Line], node: str, origin: str) -> list[int]:
    """The numbers of those that the row with this node and origin stands for."""
    return [
        one.number
        for one in lines
        if has_choice(one)
        and (
            one.node == node and bool(one.origin) and is_of(origin, one.origin)
            if origin
            else bool(node) and one.node.startswith(node)
        )
    ]


@dataclass(frozen=True)
class Leaf:
    """A row without others below it, for one line or several ones that say the same."""

    row: TreeRow
    lines: Sequence[Line]

    @property
    def waits(self) -> bool:
        """For a decision of the user."""
        return any(is_doubtful(one) and one.choice == "ask" for one in self.lines)


@dataclass(frozen=True)
class _Made:
    row: TreeRow
    lines: Sequence[Line]  # all in it


@dataclass
class _Folder:
    path: str
    lines: list[Line] = field(default_factory=list)
    inside: dict[str, "_Folder"] = field(default_factory=dict)


class ProposalTree:
    def __init__(
        self,
        language: Language,
        proposal_id: int,
        source_id: int,
        payload: Selection,
        back: str,
        own: str = "",
    ) -> None:
        """``back``: the page with the card, if it is not that of the source. ``own``: how its ids
        begin, where the same tree can be on the page twice."""
        self._own = own
        self._language = language
        self._proposal_id = proposal_id
        self._source_id = source_id
        self._back = back
        self._keeps = payload.among == "selected"
        self._is_small = len(payload.lines) <= _FEW
        self.leaves: list[Leaf] = []
        top = _Folder("")
        for line in payload.lines:
            folder = top
            for name in line.node.split("/")[:-1]:
                if name not in folder.inside:
                    folder.inside[name] = _Folder(f"{folder.path}{name}/")
                folder = folder.inside[name]
            folder.lines.append(line)
        made = [self._leaf([one], line_name(language, one)) for one in top.lines]
        made += [self._folder(one, "") for one in top.inside.values()]
        self.rows = [one.row for one in self._sorted(made)]
        if len(self.rows) == 1:
            self.rows = [replace(self.rows[0], only="")]  # that would be all

    def _folder(self, folder: _Folder, above: str) -> _Made:
        while above and not folder.lines and len(folder.inside) == 1:  # as in the tree itself
            (folder,) = folder.inside.values()
        label = readable(folder.path[len(above) :]) if above else host_name(folder.path)
        own = [one for one in folder.lines if not one.origin]
        if len(folder.lines) == len(own) == 1 and not folder.inside:
            return self._leaf(own, label)
        made = [self._folder(one, folder.path) for one in folder.inside.values()]
        made += self._kinds(folder)
        made += [
            self._leaf([one], self._say("rest") if one.is_rule else self._verdict(one))
            for one in own
        ]
        return self._branch(folder.path, "", label, made, is_open=not above)

    def _kinds(self, folder: _Folder) -> list[_Made]:
        """A row for each kind of page directly in the folder, as in the tree itself."""
        kinds: dict[str, list[Line]] = defaultdict(list)
        for line in folder.lines:
            if line.origin:
                kinds[kind_of(line.origin)].append(line)
        made = {kind: self._kind(folder.path, kind, some) for kind, some in kinds.items()}
        lists = [one for kind, one in made.items() if is_listing(kind)]
        if not 1 < len(lists) < len(made) + len(folder.inside):
            return list(made.values())
        others = [one for kind, one in made.items() if not is_listing(kind)]
        label = origin_text(self._language, LISTS)
        return [*others, self._branch(folder.path, LISTS, label, lists)]

    def _kind(self, node: str, kind: str, lines: list[Line]) -> _Made:
        label = origin_text(self._language, kind)
        is_one = len({one.verdict for one in lines}) == 1 and not any(
            one.singles or not one.is_rule for one in lines
        )
        if is_one or len(lines) == 1:
            return self._leaf(lines, label, kind)
        origins = sorted({one.origin for one in lines})
        made = []
        for line in lines:
            words = [] if line.is_rule else [self._verdict(line)]
            if len(origins) > 1:
                words.insert(0, self._say("part", number=origins.index(line.origin) + 1))
            made.append(self._leaf([line], " · ".join(words)))
        return self._branch(node, kind, label, made)

    def _say(self, key: str, **values: object) -> str:
        return translate(self._language, f"proposal_line.{key}", **values)

    def _verdict(self, line: Line) -> str:
        if not line.singles:
            return self._say("unseen")
        return self._say("misfits" if line.verdict == "leave" else "misfits_unsure")

    def _sorted(self, made: Sequence[_Made]) -> list[_Made]:
        return sorted(
            made,
            key=lambda one: (
                not any(map(is_doubtful, one.lines)),
                -sum(line.pages for line in one.lines),
            ),
        )

    def _on(self, line: Line) -> int:
        """Its pages with a tick."""
        return line.pages - left_of(line) if self._keeps else taken_of(line)

    def _tick(self, lines: Sequence[Line]) -> Tick | None:
        some = [one for one in lines if has_choice(one)]
        if not some:
            return None
        on, pages = sum(map(self._on, some)), sum(one.pages for one in some)
        if on == pages and (pages or all(one.choice == "take" for one in some)):
            return "true"
        return "mixed" if on or any(one.choice == "ask" for one in some) else "false"

    def _count(self, lines: Sequence[Line]) -> str:
        on, pages = sum(map(self._on, lines)), sum(one.pages for one in lines)
        if not 0 < on < pages:
            return translate_count(self._language, "queue.found", pages)
        numbers = {"taken": on, "all": pages}
        shown = {name: format_number(self._language, one) for name, one in numbers.items()}
        return translate(self._language, "proposal_card.some", **shown)

    def _leaf(self, lines: list[Line], label: str, kind: str = "") -> _Made:
        first, tick = lines[0], self._tick(lines)
        following: LineChoice = "take"
        if tick == "true":
            following = "leave"
        elif tick == "false" and all(one.proposed == "ask" for one in lines):
            following = "ask"  # and with it what the model has said about each page
        is_one = len(lines) == 1
        place = f"{first.node} {kind}"
        value = str(first.number) if is_one else place
        name = f"{self._own}line-{self._proposal_id}-{first.number}"
        row = TreeRow(
            id=name,
            label=label,
            tick=tick,
            press=("choice", f"{value} {following}")
            if is_one
            else ("branch", f"{following} {place}"),
            only=value if tick and not self._keeps else "",
            count=self._count(lines),
            link=self._link(first, kind if not is_one else first.origin),
            tip=technical_names(self._language, [one.origin for one in lines if one.origin]),
            samples=short_samples([text for one in lines for text in one.samples][:3]),
            notes=self._notes(lines),
        )
        leaf = Leaf(row, lines)
        if leaf.waits:
            mark = translate(self._language, "proposal_card.unsure_mark")
            is_undecided = tick == "mixed" and not any(map(taken_of, lines))
            marked = replace(row, marks=((mark, True),), is_undecided=is_undecided)
            leaf = replace(leaf, row=marked)
        self.leaves.append(leaf)
        return _Made(leaf.row, lines)

    def _link(self, line: Line, origin: str) -> str:
        if line.singles:
            return lines_path(self._proposal_id, line.number, next=self._back)
        if not line.node:
            return ""
        place = {"node": line.node} | ({"origin": origin} if origin else {})
        return f"/sources/{self._source_id}?{urlencode(place)}#pages"

    def _notes(self, lines: Sequence[Line]) -> list[str]:
        found = [note_text(self._language, one.note) if one.note else one.reason for one in lines]
        found += [_folders(self._language, one) for one in lines]
        return [text for text in dict.fromkeys(found) if text]

    def _branch(
        self, node: str, origin: str, label: str, made: Sequence[_Made], *, is_open: bool = False
    ) -> _Made:
        lines = [line for one in made for line in one.lines]
        place, tick = f"{node} {origin}", self._tick(lines)
        is_open = is_open or self._is_small or any(map(is_doubtful, lines))
        row = TreeRow(
            id=f"{self._own}branch-{self._proposal_id}-{id_of(place)}",
            label=label,
            tick=tick,
            press=("branch", f"{'leave' if tick == 'true' else 'take'} {place}"),
            only=place if tick and not self._keeps else "",
            count=self._count(lines),
            rows=[one.row for one in self._sorted(made)],
            is_open=is_open,
        )
        return _Made(row, lines)


def _folders(language: Language, line: Line) -> str:
    if not line.folders:
        return ""
    names = ", ".join(map(readable, line.folder_names))
    if line.folders > len(line.folder_names):
        names += " …"
    return translate_count(language, "proposal_line.folders", line.folders, names=names)


def line_name(language: Language, line: Line) -> str:
    """Of a line that stands alone."""
    if not line.node:
        key = "elsewhere" if line.verdict == "mixed" else line.verdict
        return translate(language, f"proposal_line.{key}")
    host, slash, path = line.node.partition("/")
    name = readable(f"{host_name(host)}{slash}{path}")
    return f"{name} · {origin_text(language, line.origin)}" if line.origin else name
