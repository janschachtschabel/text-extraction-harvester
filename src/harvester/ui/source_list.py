"""All sources with what each of them needs, for their list and for the start page."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from starlette.requests import Request

from harvester.sources.service import SourceCard
from harvester.ui.source_page import Stage, sources_of, stage_of, undecided_of
from harvester.ui.update_words import updates_by_source
from harvester.updates.service import UpdateView


@dataclass(frozen=True)
class ListedSource:
    card: SourceCard
    stage: Stage
    undecided: int  # new pages that no rule covers
    open_update: UpdateView | None
    last_update: UpdateView | None  # that is over

    @property
    def update_failed(self) -> bool:
        """The next one that works is the end of the trouble."""
        last = self.last_update
        return self.open_update is None and last is not None and last.state == "failed"

    @property
    def needs_somebody(self) -> bool:
        """Whatever else it does, unless it is being removed."""
        if self.card.source.removing_at is None and (
            self.card.ai_paused or self.undecided or self.update_failed
        ):
            return True
        return self.stage in GROUPS["needs"]

    def is_in(self, group: str) -> bool:
        """Each one is in one group."""
        if self.needs_somebody:
            return group == "needs"
        return self.stage in GROUPS[group]


# What the list can be narrowed to; texts `sources_shown.<key>`.
GROUPS: Final[dict[str, frozenset[Stage]]] = {
    "needs": frozenset({"removal_broken", "empty", "choose", "ready", "paused"}),
    "works": frozenset({"reading", "searching", "removing"}),
    "done": frozenset({"read"}),
}


def listed_sources(request: Request) -> Sequence[ListedSource]:
    """By name."""
    open_, over = updates_by_source(request)
    return [
        ListedSource(
            card,
            stage_of(request, card),
            undecided_of(card),
            open_.get(card.source.id),
            over.get(card.source.id),
        )
        for card in sources_of(request).list_sources()
    ]
