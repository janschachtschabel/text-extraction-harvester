"""Looking at a page of a source waits as long as the disk is full: that is no try of it."""

import asyncio
from collections.abc import Collection
from datetime import timedelta
from typing import Any, cast

from conftest import Clock
from harvester.db import Database
from harvester.queue.dispatcher import Dispatcher, NoWorkerError
from harvester.selection.reading import PageReader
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
    until = clock() + timedelta(minutes=2)
    page = case.pages[0]
    read = asyncio.run(reader.read(page.url, sources.get(source_id), until))
    assert read is not None
    assert (dispatcher.looks, dispatcher.read) == (0, [page.url])
