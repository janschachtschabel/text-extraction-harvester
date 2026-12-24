"""A selection service with a scripted endpoint, and sources with the pages of the cases."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import select

from fakes.llm import FakeLlm
from harvester.app import create_public_app
from harvester.db import Database
from harvester.llm.caller import Caller
from harvester.llm.profiles import ProfileData, ProfileService
from harvester.proposals.kinds import Selection
from harvester.proposals.models import Proposal
from harvester.proposals.service import ProposalService
from harvester.queue.dispatcher import NoWorkerError
from harvester.secrets import SecretBox
from harvester.selection.service import JudgementView, SelectionService
from harvester.settings import Settings
from harvester.sources.models import Page
from harvester.sources.service import FoundPage, SourceDraft, SourceService
from queue_tools import FastTime
from selection.cases import Case
from sourcing import add_users
from speed import WHOLE

ANNA = 1


class NoWorkers:
    """Stands in for the queue: there is no worker."""

    def pick(self, *_: object, **__: object) -> Any:
        raise NoWorkerError("no_worker")


class Judges:
    def __init__(
        self,
        database: Database,
        secrets: SecretBox,
        llm: FakeLlm,
        folder: Path,
        dispatcher: Any = None,
        time: Any = None,
        **profile: Any,
    ) -> None:
        self.database, self.llm = database, llm
        self.has_room: Callable[[], bool] = lambda: True  # on the disk
        self.time = time or FastTime(100)
        add_users(database)
        app = create_public_app(Settings(data_dir=folder), database, secrets, now=self.time)
        self.sources: SourceService = app.state.sources
        self.proposals: ProposalService = app.state.proposals
        self.profiles = ProfileService(database, secrets, self.time)
        self.profile_id = self.profiles.create(
            ProfileData("One", base_url=llm.url, **profile), llm.key
        ).id
        self.caller = Caller(
            database,
            self.profiles,
            self.time,
            sleep=self.time.sleep,
            has_room=lambda: self.has_room(),
        )
        self.dispatcher: Any = dispatcher or NoWorkers()
        self.service = self.new_service()

    def new_service(self) -> SelectionService:
        """As after a restart."""
        return SelectionService(
            *(self.database, self.sources, self.dispatcher, self.caller, self.proposals),
            *(self.time,),
            sleep=self.time.sleep,
        )

    def website(self, pages: Iterable[FoundPage], start_url: str = "https://e.example") -> int:
        source_id = self.sources.create(SourceDraft("website", start_url=start_url), ANNA)
        self.find(source_id, pages)
        return source_id

    def find(self, source_id: int, pages: Iterable[FoundPage]) -> None:
        found = list(pages)
        for start in range(0, len(found), 1000):
            with self.database.write() as session:
                self.sources.add_found(session, source_id, found[start : start + 1000])

    def of_case(self, case: Case) -> int:
        return self.website(case.found(), case.start_url)

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        self.service = self.new_service()
        self.service.start()
        try:
            yield
        finally:
            await self.service.stop()

    async def over(self, judgement_id: int) -> JudgementView:
        """Wait for its end, and tell it."""
        while True:
            view = await asyncio.to_thread(self.service.get, judgement_id)
            if view.finished_at is not None:
                return view
            await asyncio.sleep(0.01)

    def judge(self, source_id: int, wish: str = "alle Artikel", **more: Any) -> JudgementView:
        """One judgement from its begin to its end."""

        async def test() -> JudgementView:
            async with self.running():
                one = await asyncio.to_thread(self.service.begin, source_id, ANNA, wish, **more)
                return await self.over(one)

        return asyncio.run(asyncio.wait_for(test(), WHOLE))

    def selection(self, proposal_id: int | None) -> Selection:
        assert proposal_id is not None
        payload = self.proposals.get(proposal_id, ANNA).payload
        assert isinstance(payload, Selection)
        return payload

    def pages(self, source_id: int) -> list[Page]:
        with self.database.read() as session:
            return list(session.scalars(select(Page).where(Page.source_id == source_id)))

    def decisions(self, source_id: int, of: Callable[[Page], str] | None = None) -> dict[str, str]:
        """The decisions by the paths of the pages."""
        named = of or (lambda page: "/" + page.url.split("/", 3)[-1])
        return {named(page): page.decision for page in self.pages(source_id)}

    def kinds(self) -> list[tuple[str, str]]:
        with self.database.read() as session:
            rows = session.execute(select(Proposal.kind, Proposal.state).order_by(Proposal.id))
            return [(kind, state) for kind, state in rows]
