"""What is known in numbers about a source, or about all of them.

Counting goes through every record, so a large harvester takes some seconds for it. ``Statistics``
therefore counts in a thread of its own, one after the other, and keeps what has taken long. Its
methods block, so async code calls them in a thread.
"""

import math
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future
from concurrent.futures import TimeoutError as NotYetError
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from decimal import Decimal
from threading import Lock, Thread
from typing import Any, Final, Literal, cast

import structlog
from sqlalchemy import ColumnElement, Select, and_, case, func, literal, or_, select, true
from sqlalchemy.orm import Session

from harvester.db import Database
from harvester.llm.models import LlmJob, LlmUsage
from harvester.metadata.definition import Extension, FieldDef, Label, SetDefinition
from harvester.metadata.engine import ValueOrigin
from harvester.metadata.models import PAGE_DATA, MetadataSet, RecordMetadata, VocabularyRow
from harvester.queue.models import Run, Task
from harvester.records.models import Record
from harvester.sources.errors import SourceNotFoundError
from harvester.sources.models import Page, Source
from harvester.sources.service import is_given_out
from harvester.workers.models import Worker

type PageState = Literal[
    "success", "partial", "failed", "unread", "kept_back", "unselected", "gone"
]

PAGE_STATES: Final[tuple[PageState, ...]] = (
    *("success", "partial", "failed", "unread", "kept_back", "unselected", "gone"),
)
DAYS: Final = 30
MONTHS: Final = 12
PATIENCE: Final = 1.0  # seconds that a page waits for the numbers
_QUARTER: Final = 900  # seconds
_MOST_VALUES: Final = 10  # of a field
KEEP: Final = timedelta(minutes=10)  # those that took longer than that to count

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class FieldFigure:
    """How often a field is filled."""

    key: str
    label: Label
    filled: int
    of: int  # the records that can have it: those of a type have fields of their own
    origins: Mapping[ValueOrigin, int]  # the most frequent first; together ``filled``


@dataclass(frozen=True)
class Spread:
    """Which values a field with a list has. A record with several values counts for each one."""

    key: str
    label: Label
    # The most frequent ones first. A text: a value that is not in the list.
    values: Sequence[tuple[Label | str, int]]
    others: int  # how often any other value is there
    empty: int  # the records without a value
    of: int  # as in `FieldFigure`


@dataclass(frozen=True)
class MonthFigure:
    """What the language models have cost; a job counts for the month in which it began (UTC), a
    call of a chat or a selection for its own."""

    month: date  # its first day
    calls: int
    cost: Decimal
    unpriced: bool  # some of it had no prices, so it has cost more


@dataclass(frozen=True)
class WorkerFigure:
    """The pages of the last `DAYS` days."""

    name: str | None  # None: it was removed
    read: int
    failed: int


@dataclass(frozen=True)
class Figures:
    made_at: datetime
    pages: Mapping[PageState, int]
    records: int
    # The pages read, the newest first and only days with some; of the last `DAYS` ones.
    days: Sequence[tuple[date, int]]
    errors: Sequence[tuple[str, int]]  # by code, of the pages that could not be read
    fields: Sequence[FieldFigure]
    spread: Sequence[Spread]  # of every field with a list; those that tell the most first
    months: Sequence[MonthFigure]  # the newest first
    workers: Sequence[WorkerFigure]
    # The first day of `days` and `workers`, if the pages of older runs are cleaned up so soon that
    # it is not the first of the last `DAYS` ones.
    since: date | None = None


class Statistics:
    """Safe to use from several threads."""

    def __init__(
        self,
        database: Database,
        now: Callable[[], datetime],
        zone: tzinfo = UTC,
        keep: timedelta | None = None,
    ) -> None:
        """``keep``: how long the pages of a run that is over stay; None: for ever."""
        self._database = database
        self._now = now
        self._zone = zone  # in which a day begins
        self._keep = keep
        self._lock = Lock()  # for the next two
        self._kept: dict[int | None, Figures] = {}
        self._running: dict[int | None, Future[Figures]] = {}
        self._one = Lock()  # held while counting, so that many pages at once do not add up

    def figures(self, source_id: int | None = None, patience: float = PATIENCE) -> Figures | None:
        """The numbers of a source or, without one, of all. If they take longer than ``patience``
        the ones from before, or None; they are there for a later call."""
        with self._lock:
            kept = self._kept.get(source_id)
            if kept is not None and self._now() - kept.made_at < KEEP:
                return kept
            running = self._running.get(source_id)
            if running is None:
                running = self._running[source_id] = Future()
                # A daemon, so that it does not hold up the end of the process.
                Thread(target=self._count, args=(source_id, running), daemon=True).start()
        try:
            return running.result(patience)
        except NotYetError:
            return kept

    def _count(self, source_id: int | None, result: Future[Figures]) -> None:
        found: Figures | None = None
        problem: Exception | None = None
        with self._one:
            started = time.perf_counter()
            try:
                with self._database.read() as session:
                    found = count(session, source_id, self._now(), self._zone, self._keep)
            except Exception as error:
                if not isinstance(error, SourceNotFoundError):
                    _log.exception("statistics_failed", source_id=source_id)
                problem = error
            took = time.perf_counter() - started
        with self._lock:
            del self._running[source_id]
            self._kept.pop(source_id, None)
            if found is not None and took > PATIENCE:
                self._kept[source_id] = found
        if found is not None:
            result.set_result(found)
        else:
            result.set_exception(problem or RuntimeError("nothing was counted"))


def count(
    session: Session,
    source_id: int | None,
    now: datetime,
    zone: tzinfo = UTC,
    keep: timedelta | None = None,
) -> Figures:
    if source_id is not None and session.get(Source, source_id) is None:
        raise SourceNotFoundError
    records = select(func.count()).select_from(Record)
    if source_id is not None:
        records = records.where(Record.source_id == source_id)
    first = usual = now.astimezone(zone).date() - timedelta(days=DAYS - 1)
    if keep is not None:  # the first day of which all is there
        first = max(usual, (now - keep).astimezone(zone).date() + timedelta(days=1))
    fields, spread = _fields(session, source_id)
    days, workers = _tasks(session, source_id, first, zone)
    return Figures(
        made_at=now,
        pages=_pages(session, source_id),
        records=session.scalar(records) or 0,
        days=days,
        errors=_errors(session, source_id),
        fields=fields,
        spread=spread,
        months=_months(session, source_id, now),
        workers=workers,
        since=None if first == usual else first,
    )


def _pages(session: Session, source_id: int | None) -> dict[PageState, int]:
    state = case(
        (Page.gone_at.is_not(None), "gone"),
        (Page.decision != "selected", "unselected"),
        (~is_given_out(), "kept_back"),
        else_=func.coalesce(Page.read_state, "unread"),
    )
    query = select(state, func.count()).group_by(state)
    if source_id is not None:
        query = query.where(Page.source_id == source_id)
    found = {one: number for one, number in session.execute(query)}
    return {one: found.get(one, 0) for one in PAGE_STATES}


def _errors(session: Session, source_id: int | None) -> list[tuple[str, int]]:
    number = func.count()
    code = func.coalesce(Page.error_code, "unknown")
    query = (
        select(code, number)
        .where(is_given_out(), Page.gone_at.is_(None), Page.read_state == "failed")
        .group_by(code)
        .order_by(number.desc(), code)
    )
    if source_id is not None:
        query = query.where(Page.source_id == source_id)
    return [(one, many) for one, many in session.execute(query)]


def _tasks(
    session: Session, source_id: int | None, since: date, zone: tzinfo
) -> tuple[list[tuple[date, int]], list[WorkerFigure]]:
    first = datetime.combine(since, datetime.min.time(), zone)
    # No zone begins its days at another moment than a full quarter of an hour in UTC.
    quarter = cast(ColumnElement[int], func.unixepoch(Task.finished_at) // _QUARTER)
    is_read = case((Task.state == "failed", 0), else_=1)
    query = (
        select(quarter, Task.worker_id, is_read, func.count())
        .where(Task.finished_at >= first, Task.state.in_(("done", "partial", "failed")))
        .group_by(quarter, Task.worker_id, is_read)
    )
    if source_id is not None:
        query = query.join(Run, Run.id == Task.run_id).where(Run.source_id == source_id)
    days: defaultdict[date, int] = defaultdict(int)
    by_worker: defaultdict[int | None, list[int]] = defaultdict(lambda: [0, 0])
    for quarters, worker_id, read, number in session.execute(query):
        by_worker[worker_id][read] += number
        if read:
            moment = datetime.fromtimestamp(quarters * _QUARTER, zone)
            days[moment.date()] += number
    names = {one: name for one, name in session.execute(select(Worker.id, Worker.name))}
    workers = [
        WorkerFigure(None if one is None else names.get(one), read, failed)
        for one, (failed, read) in by_worker.items()
    ]
    return sorted(days.items(), reverse=True), sorted(
        workers, key=lambda one: (-one.read, one.name is None, one.name)
    )


def _months(session: Session, source_id: int | None, now: datetime) -> list[MonthFigure]:
    months = now.year * 12 + now.month - MONTHS  # since the year 0, and from 0
    first = datetime(months // 12, months % 12 + 1, 1, tzinfo=UTC)
    found: dict[str, MonthFigure] = {}
    for table, moment, calls in (
        (LlmJob, LlmJob.created_at, LlmJob.calls),
        (LlmUsage, LlmUsage.at, literal(1)),
    ):
        month = func.strftime("%Y-%m-01", moment)
        used = table.tokens_input + table.tokens_output > 0
        query = (
            select(
                *(month, func.sum(calls), func.sum(table.cost)),
                func.max(case((and_(table.cost.is_(None), used), 1), else_=0)),
            )
            .where(moment >= first)
            .group_by(month)
            .having(func.sum(calls) > 0)
        )
        if source_id is not None:
            query = query.where(table.source_id == source_id)
        for text, number, cost, unpriced in session.execute(query):
            known = found.get(text) or MonthFigure(date.fromisoformat(text), 0, Decimal(0), False)
            found[text] = MonthFigure(
                known.month,
                known.calls + number,
                known.cost + (cost or Decimal(0)),
                known.unpriced or bool(unpriced),
            )
    return [found[text] for text in sorted(found, reverse=True)]


# The fields


@dataclass
class _Tally:
    label: Label
    of: int = 0
    origins: defaultdict[ValueOrigin, int] = field(default_factory=lambda: defaultdict(int))


type _Sources = Mapping[int, tuple[str | None, SetDefinition]]  # the extension, and the set
# By source and key: the origins with the value, if that chooses an extension, and their number.
type _Filled = Mapping[int, Mapping[str, Sequence[tuple[ValueOrigin, Any, int]]]]


def _fields(session: Session, source_id: int | None) -> tuple[list[FieldFigure], list[Spread]]:
    """The fields of the sets that the sources have now, in their order. With several sources
    those come first that the most records can have."""
    query = select(Source.id, Source.extension, MetadataSet.definition).join(
        MetadataSet,
        or_(
            MetadataSet.id == Source.metadata_set_id,
            and_(Source.metadata_set_id.is_(None), MetadataSet.builtin_key == PAGE_DATA),
        ),
    )
    if source_id is not None:
        query = query.where(Source.id == source_id)
    parsed: dict[str, SetDefinition] = {}
    sources: dict[int, tuple[str | None, SetDefinition]] = {}
    for one, extension, raw in session.execute(query.order_by(Source.id)):
        if (text := str(raw)) not in parsed:
            parsed[text] = SetDefinition.model_validate(raw)
        sources[one] = extension, parsed[text]
    totals_query = select(Record.source_id, func.count()).group_by(Record.source_id)
    if source_id is not None:
        totals_query = totals_query.where(Record.source_id == source_id)
    totals = {one: number for one, number in session.execute(totals_query)}
    filled: dict[int, dict[str, list[tuple[ValueOrigin, Any, int]]]] = {}
    for one, key, origin, kind, number in session.execute(_filled(sources, source_id)):
        filled.setdefault(one, {}).setdefault(key, []).append((origin, kind, number))

    tallies: dict[str, _Tally] = {}
    for one, one_field, of in _in_use(sources, filled, totals):
        tally = tallies.setdefault(one_field.key, _Tally(one_field.label))
        tally.of += of
        for origin, _, number in filled.get(one, {}).get(one_field.key, []):
            tally.origins[origin] += number
    figures = [_figure(key, tally) for key, tally in tallies.items()]
    if source_id is None:
        figures.sort(key=lambda one: -one.of)
    return figures, _spread(session, source_id, sources, filled, totals)


def _in_use(
    sources: _Sources, filled: _Filled, totals: Mapping[int, int]
) -> Iterator[tuple[int, FieldDef, int]]:
    """The active fields of each source, with the number of records that can have them, if there
    is one."""
    for one, (chosen, definition) in sources.items():
        total = totals.get(one, 0)
        kinds = filled.get(one, {}).get(definition.type_field or "", [])
        parts = [(definition.fields, total)]
        for extension in definition.extensions:
            if chosen is None:
                parts.append((extension.fields, _with_type(extension, kinds)))
            elif extension.key == chosen:
                parts.append((extension.fields, total))
        for fields, of in parts:
            yield from ((one, field, of) for field in fields if of and field.active)


def _figure(key: str, tally: _Tally) -> FieldFigure:
    # A record keeps the values of an older type or set until it is computed again.
    filled = min(sum(tally.origins.values()), tally.of)
    origins = dict(sorted(tally.origins.items(), key=lambda one: -one[1]))
    return FieldFigure(key, tally.label, filled, tally.of, origins)


def _with_type(extension: Extension, kinds: Sequence[tuple[ValueOrigin, Any, int]]) -> int:
    """How many records have the fields of the extension, as `engine.extension_of` decides."""
    return sum(
        number
        for origin, kind, number in kinds
        if kind == extension.type_value and (extension.by_llm or origin != "llm")
    )


def _filled(sources: _Sources, source_id: int | None) -> Select[Any]:
    """By source, field and origin the number of values; of the fields that choose an extension by
    value, too."""
    entry = func.json_each(RecordMetadata.values).table_valued("key", "value")
    value = func.json_extract(entry.c.value, "$.value")
    choosing: defaultdict[str, list[int]] = defaultdict(list)
    for one, (chosen, definition) in sources.items():
        if definition.type_field and definition.extensions and chosen is None:
            choosing[definition.type_field].append(one)
    whens: list[tuple[ColumnElement[bool], ColumnElement[Any]]] = [
        (and_(entry.c.key == key, Record.source_id.in_(ids)), value)
        for key, ids in choosing.items()
    ]
    kind = case(*whens) if whens else func.nullif(1, 1)
    origin = func.json_extract(entry.c.value, "$.origin")
    query = (
        select(Record.source_id, entry.c.key, origin, kind, func.count())
        .select_from(RecordMetadata)
        .join(Record, Record.id == RecordMetadata.record_id)
        .join(entry, true())
        .where(value.is_not(None))
        .group_by(Record.source_id, entry.c.key, origin, kind)
    )
    if source_id is not None:
        query = query.where(Record.source_id == source_id)
    return cast(Select[Any], query)


# The values


@dataclass
class _Values:
    label: Label
    of: int = 0
    filled: int = 0
    values: Counter[str] = field(default_factory=Counter)

    @property
    def shown(self) -> list[tuple[str, int]]:
        return sorted(self.values.items(), key=lambda one: (-one[1], one[0]))[:_MOST_VALUES]


def _spread(
    session: Session,
    source_id: int | None,
    sources: _Sources,
    filled: _Filled,
    totals: Mapping[int, int],
) -> list[Spread]:
    # By source, key and list; two extensions may have the same field.
    can_have: dict[tuple[int, str, str], int] = defaultdict(int)
    # By key and list: under one key two sets may mean different things.
    found: dict[tuple[str, str], _Values] = {}
    for one, field_, of in _in_use(sources, filled, totals):
        if field_.vocabulary is not None:
            can_have[one, field_.key, field_.vocabulary] += of
            found.setdefault((field_.key, field_.vocabulary), _Values(field_.label))
    if not found:
        return []
    counted: defaultdict[tuple[int, str], dict[str, int]] = defaultdict(dict)
    keys = {key for key, _ in found}
    for one, key, value, number in session.execute(_by_value(keys, source_id)):
        counted[one, key][str(value)] = number
    for (one, key, vocabulary), of in can_have.items():
        mine = found[key, vocabulary]
        mine.of += of
        # As in `_figure`.
        mine.filled += min(sum(number for *_, number in filled.get(one, {}).get(key, [])), of)
        mine.values.update(counted[one, key])
    wanted: defaultdict[str, set[str]] = defaultdict(set)
    for (_, name), mine in found.items():
        wanted[name].update(value for value, _ in mine.shown)
    labels = _labels(session, wanted)
    records = sum(totals.values())
    ordered = sorted(found.items(), key=lambda one: _telling(one[1], records), reverse=True)
    return [
        Spread(
            key=key,
            label=mine.label,
            values=[(labels.get((name, value), value), number) for value, number in mine.shown],
            others=mine.values.total() - sum(number for _, number in mine.shown),
            empty=mine.of - mine.filled,
            of=mine.of,
        )
        for (key, name), mine in ordered
    ]


def _telling(mine: _Values, records: int) -> tuple[float, int]:
    """How much somebody learns from the values: more, the more of them there are, the more evenly
    they are spread and the more records have one. The same value everywhere says little, and so
    does another one for each record, where nearly all are among the others."""
    total = mine.values.total()
    numbers = [number for _, number in mine.shown]
    shares = [number / total for number in (*numbers, total - sum(numbers)) if number]
    entropy = -sum(share * math.log(share) for share in shares)
    return entropy * mine.filled / records, mine.filled


def _labels(session: Session, wanted: Mapping[str, set[str]]) -> dict[tuple[str, str], Label]:
    """Of these values, by the keys of their lists; those by the key of the list and the value."""
    query = select(VocabularyRow.key, VocabularyRow.entries).where(VocabularyRow.key.in_(wanted))
    found = {}
    for key, entries in session.execute(query):
        for entry in entries:
            if entry["value"] in wanted[key]:
                found[key, entry["value"]] = Label.model_validate(entry["label"])
    return found


def _by_value(keys: set[str], source_id: int | None) -> Select[Any]:
    """By source, field and value the number of records; each value of a list for itself."""
    entry = func.json_each(RecordMetadata.values).table_valued("key", "value", name="entry")
    # One row for each value of an array, and one for a single value.
    one = func.json_each(entry.c.value, "$.value").table_valued("value", name="one")
    query = (
        select(Record.source_id, entry.c.key, one.c.value, func.count())
        .select_from(RecordMetadata)
        .join(Record, Record.id == RecordMetadata.record_id)
        .join(entry, true())
        .join(one, true())
        .where(entry.c.key.in_(keys), one.c.value.is_not(None))
        .group_by(Record.source_id, entry.c.key, one.c.value)
    )
    if source_id is not None:
        query = query.where(Record.source_id == source_id)
    return cast(Select[Any], query)
