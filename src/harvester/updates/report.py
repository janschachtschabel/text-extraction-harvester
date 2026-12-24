"""What an update has brought: its figures, and what has changed about the records."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from harvester.queue.models import Task
from harvester.records.models import Record
from harvester.sources.models import Page
from harvester.updates.models import Change, Update

CONTENT: Final = "content"  # the keys of what is no field of the metadata
TITLE: Final = "title"
_EXCERPT: Final = 300  # characters around the first difference
_BEFORE: Final = 60  # of them


@dataclass(frozen=True)
class Figures:
    """Of the selected pages, but for the last one."""

    new: int = 0  # read for the first time
    changed: int = 0
    unchanged: int = 0  # also those that were not read, since the website says so
    gone: int = 0  # not those that were gone before
    failed: int = 0
    undecided: int = 0  # new pages that no rule covers


def figures(session: Session, update: Update) -> Figures:
    """Those of an update whose run is over, or that has none. ``counts`` of the update has the
    pages that did not have to be read as ``unchanged``."""
    pages = select(func.count()).select_from(Page).where(Page.source_id == update.source_id)
    begun = update.started_at or update.created_at
    gone = pages.where(
        Page.decision == "selected",
        Page.gone_at >= begun,
        Page.gone_by.in_(("answer", "missing")),
    )
    undecided = 0
    if update.discovery_id is not None:
        open_ = pages.where(
            Page.decision == "open", Page.gone_at.is_(None), Page.first_seen_at >= begun
        )
        undecided = session.scalar(open_) or 0
    new = changed = failed = 0
    unchanged = update.counts.get("unchanged", 0)
    if update.run_id is not None:
        read = (
            select(Record.status, func.count())
            .where(Record.source_id == update.source_id, Record.run_id == update.run_id)
            .group_by(Record.status)
        )
        states = {status: number for status, number in session.execute(read)}
        new, changed = states.get("new", 0), states.get("changed", 0)
        unchanged += states.get("unchanged", 0)
        unread = (
            select(func.count())
            .select_from(Task)
            .join(Page, Page.id == Task.page_id)
            # A partial result may count as a failure for the page.
            .where(Task.run_id == update.run_id, Task.state.in_(("failed", "partial")))
            .where(Page.read_state == "failed", Page.gone_at.is_(None))
        )
        failed = session.scalar(unread) or 0
    return Figures(new, changed, unchanged, session.scalar(gone) or 0, failed, undecided)


@dataclass(frozen=True)
class Difference:
    """What a run has changed about a record; see `Change`."""

    record_id: int
    run_id: int
    key: str
    old: Any
    new: Any


def content_difference(old: str, old_words: int, new: str, new_words: int) -> tuple[Any, Any]:
    """Both texts around their first difference, on one line each. They differ in more than their
    spaces."""
    before, after = " ".join(old.split()), " ".join(new.split())
    start = max(_common(before, after) - _BEFORE, 0)
    return (
        {"words": old_words, "text": before[start : start + _EXCERPT]},
        {"words": new_words, "text": after[start : start + _EXCERPT]},
    )


def _common(first: str, second: str) -> int:
    """The length of the common beginning. Halving is much quicker than to go through a long
    text sign by sign."""
    least, most = 0, min(len(first), len(second))
    while least < most:
        middle = (least + most + 1) // 2
        if first[least:middle] == second[least:middle]:
            least = middle
        else:
            most = middle - 1
    return least


def store_differences(session: Session, found: Sequence[Difference], now: datetime) -> None:
    """Write them into the history. A record may be computed several times for one run, first
    without and then with the answer of a language model: the history says what is different in
    the end, and nothing if that is what was there before."""
    if not found:
        return
    runs = {one.run_id for one in found}
    known = {
        (one.record_id, one.run_id, one.key): one
        for one in session.scalars(
            select(Change).where(
                Change.record_id.in_({one.record_id for one in found}), Change.run_id.in_(runs)
            )
        )
    }
    updates = {
        run_id: update_id
        for run_id, update_id in session.execute(
            select(Update.run_id, Update.id).where(Update.run_id.in_(runs))
        )
    }
    for one in found:
        change = known.get((one.record_id, one.run_id, one.key))
        if change is None:
            values = {"record_id": one.record_id, "run_id": one.run_id, "key": one.key}
            session.add(
                Change(
                    **values, update_id=updates.get(one.run_id), old=one.old, new=one.new, at=now
                )
            )
        elif value_of(change.old) == value_of(one.new):
            session.delete(change)
        else:
            change.new = one.new


def value_of(side: Any) -> Any:
    """What counts of one side of a `Change`: not where a value comes from."""
    return side.get("value", side) if isinstance(side, dict) else side
