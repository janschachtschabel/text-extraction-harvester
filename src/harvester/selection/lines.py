"""From the verdicts of a judgement to the lines of its proposal. No database."""

from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from typing import Any, Final

from harvester.proposals.kinds import Line, LineChoice, LineNote, SinglePage, Verdict
from harvester.selection.groups import Group, NodeCount
from harvester.selection.progress import OwnRule, Progress
from harvester.sources.service import MAX_CHOICES
from harvester.sources.tree import Rules, rule_for

_WHOLE: Final = 0.8  # share of misfits, from which their whole folder is offered
_LEAST_FOLDER: Final = 5  # pages; a rule for fewer is more than was asked for
_CHOICES: Final[Mapping[Verdict, LineChoice]] = {
    "take": "take",
    "leave": "leave",
    "mixed": "ask",
    "unsure": "ask",
}
_SAID: Final[Mapping[bool | None, LineChoice]] = {True: "take", False: "leave", None: "ask"}
_ORDER: Final[tuple[Verdict, ...]] = ("unsure", "mixed", "take", "leave")


def proposed_lines(
    progress: Progress,
    members: Mapping[int, Sequence[int]],
    waiting: Sequence[NodeCount] = (),
) -> list[Line]:
    """The unsure ones first, then taken and left ones, each by size. ``members``: the pages of
    the groups that were looked at one by one, by the numbers of the groups. ``waiting``: where
    pages wait for a decision, for misfits."""
    match progress.kind:
        case "groups":
            rows = [_of_group(progress, one, members) for one in progress.groups]
        case "hits":
            rows = list(_of_hits(progress, [one for ids in members.values() for one in ids]))
        case "misfits":
            rows = list(_of_misfits(progress, members, waiting))
    rows.sort(key=lambda row: (_ORDER.index(row["verdict"]), -row["pages"]))
    rows = _with_rules(rows, progress.rules)
    return [Line(number=number, **row) for number, row in enumerate(rows, 1)]


def _of_group(
    progress: Progress, group: Group, members: Mapping[int, Sequence[int]]
) -> dict[str, Any]:
    is_elsewhere = not group.node  # no rule can name it
    verdict, reason = progress.said.get(group.key, ("mixed" if is_elsewhere else "unsure", ""))
    note = progress.notes.get(group.key)
    if note is None and verdict == "unsure" and group.key not in progress.read:
        # Whoever had an answer was read, or could not be; so this one was not looked at.
        note = "limit"
    singles: list[SinglePage] = []
    if verdict == "mixed":
        ids = members.get(group.number, ())
        singles = _singles(progress, ids)
        note = _missing(progress, ids)
    return {
        **{"node": group.node, "origin": group.origin, "is_rule": not is_elsewhere},
        **{"verdict": verdict, "reason": reason, "note": note, "pages": group.pages},
        "samples": tuple(progress.titles.get(group.number, ())),
        **{"choice": _CHOICES[verdict], "singles": tuple(singles)},
        **{"folders": group.folders, "folder_names": group.names},
    }


def _singles(progress: Progress, ids: Iterable[int]) -> list[SinglePage]:
    takes: Mapping[str, bool | None] = {"take": True, "leave": False}
    return [
        SinglePage(
            page_id=one,
            verdict="unsure" if (code := progress.pages[one][0]) == "none" else code,
            reason=progress.why(one),
            take=takes.get(code),
        )
        for one in ids
        if one in progress.pages
    ]


def _missing(progress: Progress, ids: Collection[int]) -> LineNote | None:
    if any(one not in progress.pages for one in ids):
        return "limit"
    return "no_answer" if any(progress.pages[one][0] == "none" for one in ids) else None


def _of_hits(progress: Progress, ids: Sequence[int]) -> Iterator[dict[str, Any]]:
    """Hits lie anywhere, so no rule fits them: a line for each verdict, with its pages."""
    singles = _singles(progress, ids)
    for verdict in ("unsure", "take", "leave"):
        some = [one for one in singles if one.verdict == verdict]
        note = _missing(progress, [one.page_id for one in some])
        if some:
            yield _only_pages("", "", verdict, some, note)
    if left := len(ids) - len(singles):
        yield _unseen("", "", left)


def _of_misfits(
    progress: Progress, members: Mapping[int, Sequence[int]], waiting: Sequence[NodeCount]
) -> Iterator[dict[str, Any]]:
    """Only what does not fit, or perhaps not. What the model has not looked at stays, and so does
    what waits for a decision: a rule for the folder would decide about it without a word."""
    for group in progress.groups:
        ids = members.get(group.number, ())
        singles = _singles(progress, ids)
        wrong = [one for one in singles if one.verdict == "leave"]
        unsure = [one for one in singles if one.verdict == "unsure"]
        if (
            group.node
            and not group.is_rest  # a rule for it would be one for the groups in it, too
            and len(ids) >= _LEAST_FOLDER
            and len(singles) == len(ids)
            and not any(_covers(group, one) for one in waiting)
            and len(wrong) >= _WHOLE * len(ids)
        ):
            # The others are named, too, so that they stay; a doubt removes nothing.
            stay = {"verdict": "take", "take": True}
            row = _only_pages(group.node, group.origin, "leave", wrong, None)
            kept = [one if one in wrong else one.model_copy(update=stay) for one in singles]
            yield row | {"is_rule": True, "pages": len(ids), "singles": tuple(kept)}
        else:
            for verdict, some in (("leave", wrong), ("unsure", unsure)):
                if some:
                    note = _missing(progress, [one.page_id for one in some])
                    yield _only_pages(group.node, group.origin, verdict, some, note)
        if left := len(ids) - len(singles):
            yield _unseen(group.node, group.origin, left)


def _covers(group: Group, place: NodeCount) -> bool:
    if group.origin:
        return (place.node, place.origin) == group.key
    return place.node.startswith(group.node)


def _only_pages(
    node: str, origin: str, verdict: Any, singles: Sequence[SinglePage], note: LineNote | None
) -> dict[str, Any]:
    reasons = Counter(one.reason for one in singles if one.reason).most_common(1)
    choice: LineChoice = _CHOICES[verdict]
    return {
        **{"node": node, "origin": origin, "is_rule": False, "verdict": verdict},
        **{"reason": reasons[0][0] if reasons else "", "note": note, "pages": len(singles)},
        **{"samples": (), "choice": choice, "singles": tuple(singles)},
    }


def _unseen(node: str, origin: str, count: int) -> dict[str, Any]:
    """Says only that so many pages were not looked at."""
    return _only_pages(node, origin, "unsure", (), "limit") | {"pages": count}


def _with_rules(rows: list[dict[str, Any]], rules: Sequence[OwnRule]) -> list[dict[str, Any]]:
    """A rule for a folder replaces those below it. The user's own that no line names get lines,
    which leave them as they are. If they are too many, their folder gets no rule."""
    keys: Rules = {(row["node"], row["origin"]): None for row in rows if row["is_rule"]}
    others = [
        (key, one)
        for one in rules
        if (one.node, one.origin) not in keys
        and (key := rule_for(keys, one.node, one.origin)) is not None
    ]
    others.sort(key=lambda pair: -pair[1].pages)
    room = MAX_CHOICES - len(rows)
    untouched = {key for key, _ in others[room:]}
    for row in rows:
        if row["is_rule"] and (row["node"], row["origin"]) in untouched:
            row |= {"is_rule": False, "verdict": "unsure", "choice": "ask", "note": "yours"}
    return rows + [
        {
            **{"node": one.node, "origin": one.origin, "verdict": "unsure", "note": "yours"},
            **{"pages": one.pages, "choice": _SAID[one.take]},
        }
        for key, one in others[:room]
        if key not in untouched
    ]
