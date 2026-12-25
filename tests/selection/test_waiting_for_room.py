"""Looking at a page of a source waits as long as the disk is full, and while others have their
turn: that is no try of it."""

import asyncio
from collections.abc import Collection
from datetime import timedelta
from typing import Any, cast

import pytest

from conftest import Clock
from harvester.db import Database
from harvester.queue.dispatcher import (
    AgreementOverError,
    Dispatcher,
    NoWorkerError,
    SiteBusyError,
)
from harvester.queue.scheduler import BEHIND_PAGES
from harvester.selection.reading import CannotReadError, PageReader, Patience
from harvester.selection.service import LONGEST_WAIT, VISIT_TIME
from harvester.sources.service import SourceDraft, SourceService
from selection.cases import CASES, CaseDispatcher
from sourcing import add_users


class SmallDispatcher(CaseDispatcher):
    """Its disk is full at the first looks."""

    looks = 1000  # with 2 s between them: longer than the reading may take otherwise

    def pick(self, needs: Any = None, *, avoid: Collection[int] = ()) -> Any:
        self.looks -= 1
        if self.looks > 0:
            raise NoWorkerError("disk_full")
        return super().pick(needs, avoid=avoid)


class BusyDispatcher(CaseDispatcher):
    """Reads pages of a run of the same website at first."""

    turns = 100  # with 5 s between them: longer than the reading may take otherwise
    clock: Clock

    async def call(self, *given: Any, **more: Any) -> Any:
        self.turns -= 1
        if self.turns >= 0:
            raise SiteBusyError(self.clock() + BEHIND_PAGES)
        return await super().call(*given, **more)


@pytest.mark.parametrize("turns", [100, 100_000])
def test_waiting_for_others_is_no_try(database: Database, clock: Clock, turns: int) -> None:
    case = CASES["school"]
    add_users(database)
    sources = SourceService(database, clock)
    source_id = sources.create(SourceDraft("website", start_url=case.start_url), 1)
    dispatcher, told, began = BusyDispatcher(case), list[bool](), clock()
    dispatcher.turns, dispatcher.clock = turns, clock

    async def in_thread(function: Any, *given: Any) -> Any:
        return function(*given)

    async def sleep(seconds: float) -> None:
        clock.advance(seconds=seconds)

    async def on_wait(waits: bool) -> None:
        told.append(waits)

    reader = PageReader(database, cast(Dispatcher, dispatcher), cast(Any, in_thread), clock, sleep)
    patience = Patience(clock() + VISIT_TIME, LONGEST_WAIT, on_wait)
    url = case.pages[0].url
    reading = reader.read(url, sources.get(source_id), patience)
    if turns == 100:
        assert asyncio.run(reading) is not None
        assert (dispatcher.read, told) == ([url], [True] * 100 + [False])
        assert patience.until == began + VISIT_TIME + 100 * BEHIND_PAGES
    else:  # but nobody waits for ever
        with pytest.raises(CannotReadError):
            asyncio.run(reading)
        assert (dispatcher.read, clock() - began) == ([], LONGEST_WAIT)


def test_a_page_is_read_when_there_is_room_again(database: Database, clock: Clock) -> None:
    case = CASES["school"]
    add_users(database)
    sources = SourceService(database, clock)
    source_id = sources.create(SourceDraft("website", start_url=case.start_url), 1)
    dispatcher = SmallDispatcher(case)

    async def in_thread(function: Any, *given: Any) -> Any:
        return function(*given)

    async def sleep(seconds: float) -> None:
        clock.advance(seconds=seconds)

    reader = PageReader(database, cast(Dispatcher, dispatcher), cast(Any, in_thread), clock, sleep)
    patience = Patience(clock() + timedelta(minutes=2), timedelta(0))
    page = case.pages[0]
    read = asyncio.run(reader.read(page.url, sources.get(source_id), patience))
    assert read is not None
    assert (dispatcher.looks, dispatcher.read) == (0, [page.url])


class LateDispatcher(CaseDispatcher):
    """The agreement with the website ends while the first call waits."""

    is_over = False

    async def call(self, *given: Any, **more: Any) -> Any:
        self.is_over = True
        if more["agreement"] is not None:
            raise AgreementOverError
        return await super().call(*given, **more)

    async def extract(self, url: str, options: Any, *, enforce: bool = False) -> Any:
        assert not options.contract
        return await super().extract(url, options, enforce=enforce)


def test_an_agreement_that_ends_meanwhile(database: Database, clock: Clock) -> None:
    case = CASES["school"]
    add_users(database)
    sources = SourceService(database, clock)
    draft = SourceDraft("website", start_url=case.start_url, contract=True, contract_note="Mail")
    source = sources.get(sources.create(draft, 1))
    dispatcher = LateDispatcher(case)

    async def in_thread(function: Any, *given: Any) -> Any:
        return function(*given)

    async def sleep(seconds: float) -> None:
        clock.advance(seconds=seconds)

    reader = PageReader(database, cast(Dispatcher, dispatcher), cast(Any, in_thread), clock, sleep)
    url = case.pages[0].url
    patience = Patience(clock() + timedelta(minutes=2), timedelta(0))
    assert asyncio.run(reader.read(url, source, patience)) is not None
    assert (dispatcher.is_over, dispatcher.read) == (True, [url])
