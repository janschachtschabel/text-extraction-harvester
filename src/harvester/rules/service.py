"""The jobs that look for rules: where on the pages of a source the values of its fields are, and
what the words that were found there mean.

    service = RulesService(database, sources, metadata, dispatcher, caller, now)
    service.start()                         # in the event loop of the dispatcher, after it
    service.look(source_id, by)             # from any thread, as are `try_places`, `ask_words`,
    service.latest(source_id, "places")     # `latest` and `cancel`
    await service.stop()                    # before the dispatcher is stopped

What a job has found is a draft. It counts once a user has saved it with
`SourceService.change_rules`. One task leads each job. After a restart a look at pages begins again,
and a question about words goes on after the last answer. All database work runs in one thread of
its own, but for what `Caller` books.
"""

import asyncio
import contextlib
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from decimal import Decimal
from functools import partial
from typing import Any, Final, Literal, cast

import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from harvester.accounts.models import User
from harvester.db import Database
from harvester.llm.answer import repair_message
from harvester.llm.caller import Caller, Cap
from harvester.llm.client import ChatMessage, Usage
from harvester.llm.errors import AskError, AskReason
from harvester.logging import place_of
from harvester.metadata.definition import FieldDef, SetDefinition
from harvester.metadata.models import RecordMetadata
from harvester.metadata.service import MetadataService
from harvester.metadata.vocabulary import Matcher
from harvester.queue.dispatcher import Dispatcher
from harvester.queue.timing import Alarm, Clock, Sleep
from harvester.records.models import Record
from harvester.rules import assign, mapping
from harvester.rules.candidates import (
    Candidate,
    Place,
)
from harvester.rules.drafts import Places, Words
from harvester.rules.models import RuleJob
from harvester.rules.news import MOST_WORDS, OpenWord, RuleNews, news_of, open_words
from harvester.rules.reading import Reading, samples_of
from harvester.selection.question import Language, Question
from harvester.selection.reading import CannotReadError, PageReader, Patience, RefusedError
from harvester.sources.errors import SourceBusyError, SourceNotFoundError
from harvester.sources.models import Page, Source
from harvester.sources.service import SourceService, SourceView

type Kind = Literal["places", "words"]
type State = Literal["waiting", "working", "done", "failed", "cancelled"]
# Why one has failed. The texts of the first ones are those of `ui.proposal_words.ask_error_text`.
type Reason = (
    AskReason | Literal["no_pages", "no_worker", "old_worker", "unreadable", "internal_error"]
)
type Step = Literal["waiting", "reading", "asking"]
type Said = Mapping[str, Mapping[str, str]]  # by field and folded word the value of an entry

CAP: Final = Cap(usd=Decimal("0.25"), tokens=300_000, calls=40)
MOST_SAMPLES: Final = 5  # that a user can name
READ_TIME: Final = timedelta(minutes=5)  # for all of them, without the time that they wait
LONGEST_WAIT: Final = timedelta(minutes=30)  # for pages of others, which go first
_OPEN: Final = ("waiting", "working")
_ANSWER_TOKENS: Final = 4000  # with what the model thinks
_LONGEST_ANSWER: Final = 20_000  # signs that are sent back to be repaired
_AFTER_CRASH: Final = 5.0  # seconds
_LOOK_EVERY: Final = timedelta(seconds=30)
# About, for the estimates: tokens of the rules, of a field, a place, a word and an entry.
_RULES_IN, _FIELD_IN, _PLACE_IN, _WORD_IN, _ENTRY_IN = 700, 70, 90, 12, 10
_ROW_OUT: Final = 12

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class JobView:
    id: int
    source_id: int
    kind: Kind
    state: State
    reason: Reason | None  # why it has failed
    step: Step
    done: int
    total: int
    waits: bool  # for its turn, while pages of others are read
    calls: int
    cost: Decimal  # USD; 0 without prices
    urls: tuple[str, ...]  # that the user has named
    tried: tuple[Place, ...]  # what `RulesService.try_places` was to look at
    places: Places
    words: Words

    @property
    def is_open(self) -> bool:
        return self.state in _OPEN


@dataclass
class _Job:
    """One that is not over."""

    id: int
    source_id: int
    kind: Kind
    by: int | None
    wanted: Mapping[str, Any]
    found: Mapping[str, Any]
    language: Language
    step: Step = "waiting"
    done: int = 0
    total: int = 0
    waits: bool = False


class _OverError(Exception):
    """The job was cancelled, or its source is gone."""


class _FailedError(Exception):
    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason: Reason = reason


class RulesService:
    def __init__(
        self,
        database: Database,
        sources: SourceService,
        metadata: MetadataService,
        dispatcher: Dispatcher,
        caller: Caller,
        now: Clock,
        *,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._database = database
        self._sources = sources
        self._metadata = metadata
        self._caller = caller
        self._now = now
        self._sleep = sleep
        self._reader = PageReader(database, dispatcher, self._in_thread, now, sleep)
        self._alarm = Alarm(now, sleep)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main: asyncio.Task[None] | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._tasks: dict[int, asyncio.Task[None]] = {}

    # For the server

    def start(self) -> None:
        if self._main is not None:
            raise RuntimeError("the jobs for rules have been started already")
        self._loop = asyncio.get_running_loop()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rules")
        self._main = asyncio.create_task(self._supervise(), name="rules")

    async def stop(self) -> None:
        """End within some seconds. The next start goes on with what is open."""
        main, self._main = self._main, None
        if main is None or self._executor is None:
            return
        tasks = [main, *self._tasks.values()]
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)
        await self._in_thread(lambda: None)  # a transaction that has begun is finished
        self._executor.shutdown(wait=False, cancel_futures=True)

    def wake(self) -> None:
        """Look at once at what there is to do."""
        if self._loop is not None and self._main is not None:
            with contextlib.suppress(RuntimeError):  # the loop has just been closed
                self._loop.call_soon_threadsafe(self._alarm.ring)

    # For the pages; these block

    def look(self, source_id: int, by: int, *, urls: Sequence[str] = (), ai: bool = True) -> int:
        """Find places on some pages of the source and choose one for each field without a rule.
        ``urls``: the pages, those of the source; none: some that differ. ``ai``: a model chooses,
        if there is one. `SourceBusyError` while another job of the kind is open."""
        wanted = {"urls": list(urls)[:MOST_SAMPLES], "ai": ai, "own": [], "chosen": None}
        return self._begin(source_id, by, "places", wanted)

    def try_places(self, source_id: int, by: int, chosen: Mapping[str, Place | None]) -> int:
        """See what is at the chosen places that the last look does not know, on the same pages.
        ``chosen`` is what the page shows then."""
        last = self.latest(source_id, "places")
        known = last.places if last is not None else Places()
        own = [one for one in chosen.values() if one is not None and known.at(one) is None]
        wanted = {
            "urls": [one.url for one in known.pages] or list(last.urls if last else ()),
            "ai": False,
            "own": [one.dump() for one in dict.fromkeys(own)],
            "chosen": {key: one and one.dump() for key, one in chosen.items()},
        }
        return self._begin(source_id, by, "places", wanted, found=known.dump())

    def ask_words(self, source_id: int, by: int) -> int:
        """Ask a model what the words of the source mean about which nobody has said it. What it
        has said before stays, and is not asked and paid again."""
        last = self.latest(source_id, "words")
        known = last.words.still_true(self._entries_of(source_id)) if last else Words()
        return self._begin(source_id, by, "words", {}, asdict(replace(known, ai_problem=None)))

    def _begin(
        self,
        source_id: int,
        by: int,
        kind: Kind,
        wanted: Mapping[str, Any],
        found: Mapping[str, Any] | None = None,
    ) -> int:
        with self._database.write() as session:
            source = session.get(Source, source_id)
            if source is None:
                raise SourceNotFoundError
            same = [RuleJob.source_id == source_id, RuleJob.kind == kind]
            is_open = session.scalar(select(RuleJob.id).where(*same, RuleJob.state.in_(_OPEN)))
            if source.removing_at is not None or is_open is not None:
                raise SourceBusyError
            session.execute(delete(RuleJob).where(*same))
            row = RuleJob(
                source_id=source_id,
                kind=kind,
                state="waiting",
                wanted=dict(wanted),
                progress={},
                found=dict(found or {}),
                created_by=by,
                created_at=self._now(),
            )
            session.add(row)
            session.flush()
            job_id = row.id
        _log.info("rule_job_begun", rule_job_id=job_id, source_id=source_id, kind=kind)
        self.wake()
        return job_id

    def cancel(self, source_id: int, kind: Kind) -> None:
        """Without effect if none is open. What was paid stays paid."""
        with self._database.write() as session:
            row = _last(session, source_id, kind)
            if row is None or row.state not in _OPEN:
                return
            row.state, row.finished_at = "cancelled", self._now()
        self.wake()

    def settle(self, source_id: int) -> None:
        """The user has saved places: from now on what is saved is shown, and no suggestion."""
        with self._database.write() as session:
            row = _last(session, source_id, "places")
            if row is not None and row.found and row.state not in _OPEN:
                row.found = {**row.found, "chosen": {}}

    def latest(self, source_id: int, kind: Kind) -> JobView | None:
        with self._database.read() as session:
            row = _last(session, source_id, kind)
            if row is None:
                return None
            progress, used = row.progress, self._caller.used(rule_job_id=row.id)
            return JobView(
                *(row.id, row.source_id, kind, cast(State, row.state)),
                reason=cast(Reason | None, row.reason),
                step=progress.get("step", "waiting"),
                done=progress.get("done", 0),
                total=progress.get("total", 0),
                waits=progress.get("waits", False),
                calls=used.calls,
                cost=used.cost,
                urls=tuple(row.wanted.get("urls", ())),
                tried=tuple(Place(*one) for one in row.wanted.get("own", ())),
                places=Places.load(row.found) if kind == "places" else Places(),
                words=Words(**row.found) if kind == "words" else Words(),
            )

    def samples(self, source_id: int) -> list[str]:
        """The pages that a look without named ones would read."""
        with self._database.read() as session:
            return samples_of(session, source_id)

    def open_words(self, source_id: int) -> dict[str, list[OpenWord]]:
        with self._database.read() as session:
            source = session.get(Source, source_id)
            if source is None:
                raise SourceNotFoundError
            words = open_words(session, source, self._is_entry(source))
        return words

    def _entries_of(self, source_id: int) -> Callable[[str, str], bool]:
        return self._is_entry(self._sources.get(source_id))

    def _is_entry(self, source: Source | SourceView) -> Callable[[str, str], bool]:
        """Whether the list of a field has a value, by the key of the field."""
        fields = fields_with_lists(self._metadata.get_set(source.metadata_set_id).definition)
        matchers: dict[str, Matcher] = {}

        def is_entry(key: str, value: str) -> bool:
            if key not in fields:
                return False
            if key not in matchers:  # only few of the lists are needed
                shown = SetDefinition(fields=(fields[key],))
                (one,) = self._metadata.vocabularies_for(shown).values()
                matchers[key] = Matcher(one)
            return matchers[key].match(value) is not None

        return is_entry

    def news(self, source_ids: Sequence[int] | None = None) -> dict[int, RuleNews]:
        with self._database.read() as session:
            return news_of(session, source_ids)

    def uncounted(self, source_id: int) -> int:
        """The records that were computed before anybody noted which words they leave out."""
        query = select(func.count()).select_from(RecordMetadata).join(Record)
        query = query.where(Record.source_id == source_id, RecordMetadata.state == "done")
        with self._database.read() as session:
            return session.scalar(query.where(RecordMetadata.words.is_(None))) or 0

    def price_of_look(self, fields: int) -> Decimal | None:
        """About what the choice of places costs in USD; None: nobody knows."""
        read = _RULES_IN + fields * _FIELD_IN + 50 * _PLACE_IN
        return self._caller.price(Usage(input=read, output=400 + fields * _ROW_OUT))

    def price_of_words(self, words: Sequence[tuple[int, int]]) -> Decimal | None:
        """``words``: for each field how many there are, and the entries of its list."""
        read = written = 0
        for count, entries in words:
            count = min(count, MOST_WORDS)
            calls = -(-count // mapping.WORDS_PER_CALL)
            read += calls * (_RULES_IN + min(entries, mapping.MOST_ENTRIES) * _ENTRY_IN)
            read += count * _WORD_IN
            written += calls * 200 + count * _ROW_OUT
        return self._caller.price(Usage(input=read, output=written))

    # The work

    async def _in_thread[**P, T](
        self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T:
        assert self._executor is not None  # noqa: S101 - set by `start`
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, partial(function, *args, **kwargs)
        )

    async def _supervise(self) -> None:
        while True:
            try:
                jobs = await self._in_thread(self._read)
            except Exception as error:  # such as a lock of the database
                _log.error("rule_jobs_not_read", **place_of(error))
                await self._sleep(_AFTER_CRASH)
                continue
            for one, task in self._tasks.items():
                if one not in jobs:
                    task.cancel()
            for one, job in jobs.items():
                if one not in self._tasks:
                    self._begin_task(job)
            await self._alarm.wait_until(self._now() + _LOOK_EVERY)

    def _begin_task(self, job: _Job) -> None:
        def ended(_: asyncio.Task[None]) -> None:
            del self._tasks[job.id]
            self._alarm.ring()

        self._tasks[job.id] = asyncio.create_task(self._lead(job), name=f"rules-{job.id}")
        self._tasks[job.id].add_done_callback(ended)

    def _read(self) -> dict[int, _Job]:
        query = select(RuleJob, User.language).outerjoin(User, User.id == RuleJob.created_by)
        with self._database.read() as session:
            return {
                row.id: _Job(
                    *(row.id, row.source_id, cast(Kind, row.kind), row.created_by),
                    *(row.wanted, row.found, cast(Language, language or "de")),
                )
                for row, language in session.execute(query.where(RuleJob.state.in_(_OPEN)))
            }

    async def _lead(self, job: _Job) -> None:
        reason: Reason
        try:
            await (self._find_places(job) if job.kind == "places" else self._find_meanings(job))
            return
        except (_OverError, SourceNotFoundError):
            return
        except (_FailedError, AskError) as error:
            reason = error.reason
        except Exception as error:
            _log.error("rule_job_crashed", rule_job_id=job.id, **place_of(error))
            reason = "internal_error"
        try:
            await self._in_thread(self._end, job, "failed", reason=reason)
        except _OverError:
            return
        except Exception as error:  # such as a full disk: it stays open and is begun again
            _log.error("rule_job_not_ended", rule_job_id=job.id, **place_of(error))
            await self._sleep(_AFTER_CRASH)

    def _row(self, session: Session, job: _Job) -> RuleJob:
        row = session.get(RuleJob, job.id)
        if row is None or row.state not in _OPEN:
            raise _OverError
        return row

    async def _tell(self, job: _Job, found: Mapping[str, Any] | None = None) -> None:
        """Store how far it is, and with ``found`` what there is by now."""
        progress = {"step": job.step, "done": job.done, "total": job.total, "waits": job.waits}

        def store() -> None:
            with self._database.write() as session:
                row = self._row(session, job)
                row.state, row.progress = "working", progress
                if found is not None:
                    row.found = dict(found)

        await self._in_thread(store)

    def _end(
        self,
        job: _Job,
        state: State,
        *,
        reason: Reason | None = None,
        found: Mapping[str, Any] | None = None,
    ) -> None:
        with self._database.write() as session:
            row = self._row(session, job)
            row.state, row.reason, row.finished_at = state, reason, self._now()
            if found is not None:
                row.found = dict(found)
        _log.info("rule_job_over", rule_job_id=job.id, state=state, reason=reason)

    # Where something is

    async def _find_places(self, job: _Job) -> None:
        source = await self._in_thread(self._sources.get, job.source_id)
        is_trial = job.wanted["chosen"] is not None
        urls = await self._in_thread(self._pages_for, job)
        if not urls:
            raise _FailedError("no_pages")
        job.step, job.total = "reading", len(urls)
        await self._tell(job)

        async def on_wait(waits: bool) -> None:
            if job.waits != waits:
                job.waits = waits
                await self._tell(job)

        reading = Reading(
            self._reader, source, Patience(self._now() + READ_TIME, LONGEST_WAIT, on_wait)
        )
        own = [Place(*one) for one in job.wanted["own"]]
        if not is_trial:
            own = list(dict.fromkeys(saved_places(source).values()))

        async def one_done() -> None:
            job.done += 1
            await self._tell(job)

        try:
            found = await reading.look(urls, own, one_done, names=not is_trial)
        except CannotReadError:
            raise _FailedError("no_worker") from None
        except RefusedError:  # not by what the user has typed: that is named as such
            raise _FailedError("old_worker") from None
        if not found.read:
            raise _FailedError("unreadable")
        if is_trial:
            before = Places.load(job.found)
            # As long as the pages are the same, what was found there before still holds.
            kept = before.candidates if before.read == found.read else ()
            tried = {one.place for one in found.candidates}
            candidates = [*(one for one in kept if one.place not in tried), *found.candidates]
            chosen = {key: one and Place(*one) for key, one in dict(job.wanted["chosen"]).items()}
            found = Places(
                found.pages, tuple(candidates), chosen, found.refused, before.by_ai, None
            )
        else:
            found = await self._assigned(job, source, found)
        await self._in_thread(self._end, job, "done", found=found.dump())

    def _pages_for(self, job: _Job) -> list[str]:
        """No worker reads an address that is none of the source."""
        with self._database.read() as session:
            if not (urls := job.wanted["urls"]):
                return samples_of(session, job.source_id)
            query = select(Page.url).where(Page.source_id == job.source_id, Page.url.in_(urls))
            known = set(session.scalars(query))
            return [one for one in dict.fromkeys(urls) if one in known]

    async def _assigned(self, job: _Job, source: SourceView, found: Places) -> Places:
        """With a place for the fields that have no rule yet."""
        fields, matchers = await self._in_thread(self._fields, source)
        free = [one for one in fields if one.key not in source.selectors]
        candidates = [one for one in found.candidates if one.kind != "own"]
        chosen: dict[str, Candidate] = assign.usual(free, candidates, matchers)
        problem: AskReason | None = None
        by_ai = False
        if job.wanted["ai"] and free and candidates:
            job.step, job.done, job.total = "asking", 0, 1
            await self._tell(job)
            state = await asyncio.to_thread(self._caller.state)
            if state.problem is None:
                question = assign.ask(free, candidates, matchers, job.language)
                read = partial(assign.read, fields=free, candidates=candidates, matchers=matchers)
                try:
                    said = await self._ask(job, question, read, "fields")
                except AskError as error:
                    said, problem = None, error.reason
                if said is not None:
                    by_ai = True
                    for key, one in said.items():
                        if one is not None:
                            chosen[key] = one
                        elif key != "title":  # what is called like the field is no guess
                            chosen.pop(key, None)
        return Places(
            found.pages,
            found.candidates,
            {key: one.place for key, one in chosen.items()},
            found.refused,
            by_ai,
            problem,
        )

    def _fields(self, source: SourceView) -> tuple[list[FieldDef], dict[str, Matcher]]:
        definition = self._metadata.get_set(source.metadata_set_id).definition
        fields = fields_for_places(definition, source.extension)
        lists = self._metadata.vocabularies_for(SetDefinition(fields=tuple(fields)))
        return fields, {key: Matcher(one) for key, one in lists.items()}

    # What words mean

    async def _find_meanings(self, job: _Job) -> None:
        words = Words(**job.found)
        fields, lists, waiting = await self._in_thread(self._words_for, job)
        size = mapping.WORDS_PER_CALL
        batches = [
            (key, some[start : start + size])
            for key, every in waiting.items()
            if (some := [one for one in every if one.key not in words.asked.get(key, ())])
            for start in range(0, len(some), size)
        ]
        job.step, job.total = "asking", len(batches)
        await self._tell(job)
        for key, batch in batches:
            texts = [one.text for one in batch]
            entries = await asyncio.to_thread(mapping.offered, texts, lists[key])
            question = mapping.ask(fields[key], texts, entries, job.language)
            read = partial(mapping.read, words=texts, entries=entries)
            try:
                said = await self._ask(job, question, read, "words")
            except AskError as error:
                if not (job.done and words.said):
                    raise
                words.ai_problem = error.reason  # with what there is
                break
            words.said.setdefault(key, {}).update(said or {})
            words.asked.setdefault(key, []).extend(one.key for one in batch)
            job.done += 1
            await self._tell(job, asdict(words))
        await self._in_thread(self._end, job, "done", found=asdict(words))

    def _words_for(self, job: _Job) -> tuple[dict[str, FieldDef], dict[str, Any], dict[str, Any]]:
        with self._database.read() as session:
            source = session.get(Source, job.source_id)
            if source is None:
                raise _OverError
            found = open_words(session, source, self._is_entry(source))
            definition = self._metadata.get_set(source.metadata_set_id).definition
        fields = fields_with_lists(definition)
        waiting = {key: some[:MOST_WORDS] for key, some in found.items() if key in fields}
        shown = SetDefinition(fields=tuple(fields[key] for key in waiting))
        lists = self._metadata.vocabularies_for(shown)
        return (
            fields,
            {key: lists[fields[key].vocabulary or ""].entries for key in waiting},
            waiting,
        )

    # A question

    async def _ask[T](
        self, job: _Job, question: Question, read: Callable[[str], T | None], about: str
    ) -> T | None:
        """Once more if the answer cannot be read; None: this one cannot, either."""
        messages, schema = question

        async def answer(messages: Sequence[ChatMessage]) -> str:
            done = await self._caller.ask(
                messages,
                schema,
                purpose="rules",
                max_tokens=_ANSWER_TOKENS,
                rule_job_id=job.id,
                source_id=job.source_id,
                cap=CAP,
            )
            return done.text

        text = await answer(messages)
        if (said := read(text)) is not None:
            return said
        repair = [
            {"role": "assistant", "content": text[:_LONGEST_ANSWER] or "(nothing)"},
            repair_message(["It was no JSON object with this field."], f"the field {about}"),
        ]
        return read(await answer([*messages, *repair]))


def _last(session: Session, source_id: int, kind: Kind) -> RuleJob | None:
    query = select(RuleJob).where(RuleJob.source_id == source_id, RuleJob.kind == kind)
    return session.scalar(query.order_by(RuleJob.id.desc()).limit(1))


def saved_places(source: SourceView) -> dict[str, Place]:
    return {key: Place(one["css"], one.get("attr") or "") for key, one in source.selectors.items()}


def fields_for_places(definition: SetDefinition, extension: str | None) -> list[FieldDef]:
    """The fields that a place on a page can fill."""
    given = any(one.key == extension and one.type_value for one in definition.extensions)
    return [
        one
        for one in definition.fields_for(extension)
        if one.active
        and "selector" in one.origins
        and one.type != "object"
        and not (given and one.key == definition.type_field)
    ]


def fields_with_lists(definition: SetDefinition) -> dict[str, FieldDef]:
    """All of them by their keys, also those of the extensions."""
    fields = [*definition.fields, *(one for more in definition.extensions for one in more.fields)]
    return {one.key: one for one in reversed(fields) if one.vocabulary and one.active}
