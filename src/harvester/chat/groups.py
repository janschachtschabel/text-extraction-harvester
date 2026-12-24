"""The groups of pages that a chat shows to the model: those that a judgement judges, too."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

from sqlalchemy import select

from harvester.db import Database
from harvester.selection.groups import NowState, cut, node_counts, samples
from harvester.sources.models import SelectionRule
from harvester.sources.tree import Rules

SAMPLES: Final = 3


@dataclass(frozen=True)
class ShownGroup:
    """Pages of a source that belong together."""

    node: str  # as in a rule of the selection, with the next one; "": websites without a group
    origin: str
    pages: int
    now: NowState  # how many of them are selected
    samples: Sequence[str] = ()
    is_rest: bool = False  # what the other groups leave in this folder
    folders: int = 0  # that lie in it and are no groups, and the names of the largest
    names: Sequence[str] = ()


# Those of a source, or of one of its folders; empty: there is nothing to divide.
type ListedGroups = Callable[[int, str | None], Sequence[ShownGroup]]


def judged_groups(database: Database) -> ListedGroups:
    def groups(source_id: int, node: str | None) -> list[ShownGroup]:
        with database.read() as session:
            rule = SelectionRule
            keys = session.execute(
                select(rule.node, rule.origin).where(rule.source_id == source_id)
            )
            rules: Rules = dict.fromkeys(((one.node, one.origin) for one in keys), None)
            rows = node_counts(session, source_id)
            if node is not None:
                rows = [one for one in rows if one.node.startswith(node)]
                # The folder is a group in any case, so that none of its pages counts above it.
                inside = (key for key in rules if key[0].startswith(node))
                rules = dict.fromkeys([(node, ""), *inside], None)
            found = cut(rows, rules)
            if [one.key for one in found] == [(node, "")]:
                return []
            shown = samples(session, source_id, found, SAMPLES)
        return [
            ShownGroup(
                *(one.node, one.origin, one.pages, one.now),
                samples=[page.title for page in shown[one.number]],
                is_rest=one.is_rest,
                folders=one.folders,
                names=one.names,
            )
            for one in found
        ]

    return groups
