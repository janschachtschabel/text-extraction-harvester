"""A website with pages, a scripted model behind real HTTP, and the chats of Ben (2)."""

import asyncio
import contextlib
import itertools
import json
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update

from conftest import Clock
from fakes.chat import Script, Step
from fakes.llm import FakeLlm
from fakes.site import FakePage, FakeSite
from fakes.worker import FakeWorker
from harvester.app import create_public_app
from harvester.chat.models import Chat, ChatMessage
from harvester.chat.service import ChatService, ChatView, MessageView
from harvester.db import Base, Database
from harvester.llm.profiles import ProfileData
from harvester.proposals.kinds import Among
from harvester.proposals.models import Proposal
from harvester.secrets import SecretBox
from harvester.selection.errors import JudgementNotFoundError, JudgementOpenError
from harvester.selection.models import Judgement
from harvester.selection.service import SelectionService
from harvester.settings import Settings
from harvester.sources.models import Page, Source
from harvester.sources.service import FoundPage, SourceDraft
from queue_tools import FastTime
from sourcing import add_users
from speed import WAIT, WHOLE

SITE = "https://e.example"
ANNA, BEN = 1, 2
PATHS = ("/blog/1", "/blog/2", "/blog/3", "/shop/1", "/shop/2", "/impressum")


@dataclass(frozen=True)
class Judged:
    """As much of a `JudgementView` as the chat needs."""

    reason: str | None
    proposal_id: int | None


class FakeSelection:
    """Judges at once: the blog is right, all else is not. With ``waits`` a test says when."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self.waits = False
        self.held: threading.Event | None = None  # `begin` returns when this is set
        self.begun: list[tuple[int, str, str]] = []
        self.cancelled: list[int] = []

    def begin(
        self,
        source_id: int,
        by: int | None,
        wish: str,
        *,
        among: Among = "all",
        chat_id: int | None = None,
    ) -> int:
        state = self._app.state
        is_open = (Judgement.source_id == source_id, Judgement.state == "waiting")
        with state.database.write() as session:
            if (other := session.scalar(select(Judgement.id).where(*is_open))) is not None:
                raise JudgementOpenError(other)
            self.begun.append((source_id, wish, among))
            row = Judgement(
                **{"source_id": source_id, "chat_id": chat_id, "among": among, "wish": wish},
                **{"automatic": False, "created_by": by, "created_at": state.now()},
            )
            session.add(row)
        if not self.waits:
            self.finish(row.id)
        if self.held is not None:
            assert self.held.wait(WAIT)
        return row.id

    def finish(self, judgement_id: int, state: str = "done", reason: str | None = None) -> None:
        with self._app.state.database.write() as session:
            row = session.get_one(Judgement, judgement_id)
            row.state, row.reason = "done" if state == "nothing" else state, reason
            if state != "done":
                return
            url = session.get_one(Source, row.source_id).start_url or ""
            host = url.split("/")[2]
            lines = [
                *({"number": 1, "node": f"{host}/blog/", "verdict": "take", "choice": "take"},),
                *({"number": 2, "node": f"{host}/", "verdict": "leave", "choice": "leave"},),
            ]
            lines = [one | {"pages": 3} for one in lines]
            self._app.state.proposals.add(
                *(session, "selection", {"wish": row.wish, "among": row.among, "lines": lines}),
                source_id=row.source_id,
                by=row.created_by,
                chat_id=row.chat_id,
                judgement_id=row.id,
            )

    def get(self, judgement_id: int) -> Judged:
        with self._app.state.database.read() as session:
            row = session.get(Judgement, judgement_id)
            if row is None:
                raise JudgementNotFoundError
            query = select(Proposal.id).where(Proposal.judgement_id == judgement_id)
            return Judged(row.reason, session.scalar(query))

    def cancel(self, judgement_id: int) -> None:
        with self._app.state.database.write() as session:
            row = session.get(Judgement, judgement_id)
            if row is None:
                raise JudgementNotFoundError
            self.cancelled.append(judgement_id)
            if row.state == "waiting":
                row.state = "cancelled"


class Stage:
    def __init__(self, app: FastAPI, llm: FakeLlm, clock: Callable[[], datetime]) -> None:
        self.app, self.llm, self.clock = app, llm, clock
        self.database: Database = app.state.database
        self.selection = FakeSelection(app)
        self.script = Script()
        self._once = itertools.count(1)
        app.state.llm_caller._sleep = self._sleep
        app.state.llm_profiles.create(ProfileData("One", base_url=llm.url), llm.key)
        self.source_id: int = app.state.sources.create(
            SourceDraft("website", name="Site", start_url=SITE), BEN
        )
        self.find(self.source_id, *PATHS)
        self.chats = self.renew()
        self.chat_id = self.chats.create(BEN, self.source_id)

    def renew(self) -> ChatService:
        """As after a new start of the process."""
        state = self.app.state
        self.chats = ChatService(
            *(state.database, state.llm_caller, state.proposals, self.selection, state.sources),
            *(state.discoveries, state.records, state.metadata, state.updates),
            *(state.statistics, state.dispatcher, state.llm_estimates, self.clock),
            workers=state.workers,
            jobs=state.jobs,
            sleep=self._sleep,
        )
        state.proposals.on_decided = self.chats.note
        return self.chats

    async def _sleep(self, seconds: float) -> None:
        await asyncio.sleep(min(seconds, 0.01))

    def find(self, source_id: int, *paths: str, titles: Sequence[str] = ()) -> None:
        sources = self.app.state.sources
        pages = [
            FoundPage(SITE + path, "link", title)
            for path, title in itertools.zip_longest(paths, titles)
        ]
        with self.database.write() as session:
            sources.add_found(session, source_id, pages)

    def play(self, *steps: Step) -> Script:
        self.script = self.llm.reply = Script(*steps)
        return self.script

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        self.renew()
        self.chats.start()
        try:
            yield
        finally:
            await self.chats.stop_all()

    async def until(self, condition: Callable[[], object], seconds: float = WAIT) -> None:
        async with asyncio.timeout(seconds):
            # To a bool in the thread: the empty list that it looks at may be filled a moment later.
            while not await asyncio.to_thread(lambda: bool(condition())):  # noqa: ASYNC110
                await asyncio.sleep(0.005)

    def send(
        self, text: str = "Hallo", once: str | None = None, chat_id: int | None = None
    ) -> None:
        self.chats.send(chat_id or self.chat_id, BEN, text, once or f"once-{next(self._once)}")

    async def ask(self, text: str = "Hallo", chat_id: int | None = None) -> None:
        """Send it and wait for the end of the answer."""
        await asyncio.to_thread(self.send, text, None, chat_id)
        await self.idle(chat_id)

    async def idle(self, chat_id: int | None = None) -> None:
        await self.until(lambda: self.view(chat_id).state == "idle")

    def talk(self, *steps: Step, text: str = "Hallo") -> list[MessageView]:
        """One answer after the script, all of which has to be used; returns all messages."""
        self.play(*steps)

        async def test() -> None:
            async with self.running():
                await self.ask(text)

        run(test())
        self.script.done()
        return self.messages()

    def view(self, chat_id: int | None = None) -> ChatView:
        return self.chats.get(chat_id or self.chat_id, BEN)

    def messages(self, chat_id: int | None = None) -> list[MessageView]:
        return list(self.chats.messages(chat_id or self.chat_id, BEN))

    def results(self) -> list[str]:
        """What the model has read of its tools."""
        with self.database.read() as session:
            query = select(ChatMessage.content).where(ChatMessage.role == "tool")
            return [json.loads(one)["text"] for one in session.scalars(query)]

    def cards(self) -> list[Any]:
        """The `ProposalView` of each."""
        return [
            self.app.state.proposals.get(one.proposal_id, BEN)
            for one in self.messages()
            if one.proposal_id is not None
        ]

    def decisions(self) -> dict[str, str]:
        with self.database.read() as session:
            query = select(Page.url, Page.decision).where(Page.source_id == self.source_id)
            return {url.removeprefix(SITE): one for url, one in session.execute(query)}

    def snapshot(self, *without: str) -> dict[str, list[Any]]:
        """All that is stored, but what a chat may write."""
        own = {"chats", "chat_messages", "proposals", "judgements", "llm_usage", *without}
        with self.database.read() as session:
            return {
                table.name: [tuple(row) for row in session.execute(select(table))]
                for table in Base.metadata.sorted_tables
                if table.name not in own
            }

    def set_chat(self, **values: Any) -> None:
        with self.database.write() as session:
            session.execute(update(Chat).where(Chat.id == self.chat_id).values(**values))


def run(test: Awaitable[None], seconds: float = WHOLE) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(seconds):
            await test

    asyncio.run(bounded())


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        yield fake


@pytest.fixture
def app(database: Database, secrets: SecretBox, clock: Clock, tmp_path: Path) -> FastAPI:
    add_users(database)
    return create_public_app(Settings(data_dir=tmp_path), database, secrets, now=clock)


@pytest.fixture
def stage(app: FastAPI, llm: FakeLlm, clock: Clock) -> Stage:
    return Stage(app, llm, clock)


class LiveStage(Stage):
    """With a dispatcher and searches for pages at work, on a fast clock, and a worker that knows
    ``example.org``."""

    def __init__(self, app: FastAPI, llm: FakeLlm, clock: FastTime, worker: FakeWorker) -> None:
        super().__init__(app, llm, clock)
        self.worker = worker
        for one in (app.state.dispatcher, app.state.discoveries):
            one._sleep = clock.sleep
        app.state.workers.add("One", worker.url, worker.key)

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        state = self.app.state
        state.dispatcher.start()
        state.discoveries.start()
        try:
            async with super().running():
                await self.until(lambda: state.workers.list_workers()[0].state == "ready")
                yield
        finally:
            await state.discoveries.stop()
            await state.dispatcher.stop()

    def asked(self) -> list[tuple[str, str]]:
        """What the worker was asked beside whether it is well."""
        return [
            (one.method, one.path)
            for one in self.worker.calls
            if one.path not in ("/v1/info", "/health", "/v1/version")
        ]


class RealStage(Stage):
    """With the real judgements. A new start is one for them, too."""

    def renew(self) -> ChatService:
        state = self.app.state
        self.selection: Any = SelectionService(
            *(state.database, state.sources, state.dispatcher, state.llm_caller, state.proposals),
            self.clock,
            sleep=self._sleep,
        )
        return super().renew()

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        async with super().running():
            self.selection.start()
            try:
                yield
            finally:
                await self.selection.stop()


HOME = "https://example.org/"
WEBSITE = FakeSite(
    {
        HOME: FakePage("Home", [(f"{HOME}blog/{n}", f"Artikel {n}") for n in (1, 2, 3)]),
        **{f"{HOME}blog/{n}": FakePage(f"Artikel {n}") for n in (1, 2, 3)},
    }
)


@pytest.fixture
def live(
    database: Database, secrets: SecretBox, llm: FakeLlm, tmp_path: Path
) -> Iterator[LiveStage]:
    add_users(database)
    clock = FastTime(60)
    app = create_public_app(Settings(data_dir=tmp_path), database, secrets, now=clock)
    with FakeWorker(clock=clock.timestamp) as worker:
        worker.sites["example.org"] = WEBSITE
        yield LiveStage(app, llm, clock, worker)
