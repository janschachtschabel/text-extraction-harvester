"""What the tests of the updates share: the whole way of an update, on a simulated clock."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import asdict
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, update

from fakes.llm import FakeLlm
from fakes.site import Entry, FakePage, FakeSite
from fakes.worker import Outcome, done
from harvester.db import Database
from harvester.llm.caller import Caller
from harvester.llm.jobs import JobService
from harvester.llm.profiles import ProfileData, ProfileService
from harvester.llm.runner import LlmRunner
from harvester.metadata.definition import parse_definition
from harvester.metadata.runner import MetadataRunner
from harvester.metadata.service import MetadataService
from harvester.proposals.service import ProposalService
from harvester.records.service import RecordService, store_result
from harvester.secrets import SecretBox
from harvester.selection.service import SelectionService
from harvester.sources.discovery import DiscoveryService
from harvester.sources.models import Page, Source
from harvester.sources.service import FoundPage, SourceDraft, SourceMetadata, SourceService
from harvester.updates.models import Change
from harvester.updates.service import UpdateService, UpdateView
from queue_tools import Harness, SimulatedTime
from sourcing import add_users

HOST = "example.org"
HOME = f"https://{HOST}/"
SITEMAP = f"{HOME}sitemap.xml"
BERLIN = ZoneInfo("Europe/Berlin")


def site(dates: Mapping[str, str | None], **changes: Any) -> FakeSite:
    """A website whose sitemap names these paths, each with its date."""
    entries: list[Entry] = [
        {"loc": f"{HOME}{path}", "lastmod": date, "title": path} for path, date in dates.items()
    ]
    return FakeSite({HOME: FakePage("Home")}, sitemaps={SITEMAP: entries}, **changes)


def text(content: str, title: str = "Titel", **data: Any) -> list[Outcome]:
    words = len(content.split())
    known = {"metadata": {"title": title}, "language": "de"}
    return [done(content=content, title=title, word_count=words, **(known | data))]


class Updates(Harness):
    """Everything that an update needs. ``fake_llm``: with it the language models run, too."""

    def __init__(
        self, database: Database, secrets: SecretBox, fake_llm: FakeLlm | None = None
    ) -> None:
        super().__init__(database, secrets, handler=store_result, simulated=True)
        add_users(database)
        self.sources = SourceService(database, self.time, queue=self.store)
        self.metadata = MetadataService(database, self.time)
        self.metadata.sync_builtin()
        self.records = RecordService(database, self.metadata, self.time)
        self.profiles = ProfileService(database, secrets, self.time)
        self.fake_llm = fake_llm
        if fake_llm is not None:
            self.profiles.create(ProfileData("One", base_url=fake_llm.url), fake_llm.key)
        self.has_room: Callable[[], bool] = lambda: True  # on the disk
        self.keep: dict[str, Any] = {}  # `keep_tasks` and `keep_changes`
        self._build()

    def _build(self) -> None:
        named: dict[str, Any] = {"now": self.time, "sleep": self.time.sleep}
        self.discoveries = DiscoveryService(self.database, self.sources, self.dispatcher, **named)
        self.computing = MetadataRunner(self.database, self.metadata, self.time)
        self.models = LlmRunner(self.database, self.profiles, self.computing, **named)
        self.jobs = JobService(self.database, self.time, on_change=self.models.wake)
        self.updates = UpdateService(
            *(self.database, self.sources, self.discoveries, self.jobs, self.time, BERLIN),
            sleep=self.time.sleep,
            on_run=self.dispatcher.wake,
            **self.keep,
            has_room=lambda: self.has_room(),
        )
        self.caller = Caller(self.database, self.profiles, **named)
        self.proposals = ProposalService(
            *(self.database, self.time, self.sources, self.discoveries, self.metadata),
            self.updates,
        )
        self.judgements = SelectionService(
            *(self.database, self.sources, self.dispatcher, self.caller, self.proposals),
            *(self.time,),
            sleep=self.time.sleep,
        )

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Run it all; the next time begins like a new process."""
        async with super().running():
            self._build()
            self.discoveries.start()
            if self.fake_llm is not None:
                self.computing.start()
                self.models.start()
                self.updates.judges = self.judgements
                self.judgements.start()
            self.updates.start()
            try:
                yield
            finally:
                await self.updates.stop()
                await self.judgements.stop()
                await self.discoveries.stop()
                await self.models.stop()
                if self.fake_llm is not None:
                    await asyncio.to_thread(self.computing.stop)

    # Sources

    def website(self, **changes: Any) -> int:
        """Its pages are all taken, also those that are found later."""
        known: dict[str, Any] = {"start_url": HOME, "pages_per_minute": 6000, "pages_at_once": 200}
        source_id = self.sources.create(SourceDraft("website", **(known | changes)), 1)
        with self.database.write() as session:
            self.sources.add_found(session, source_id, [FoundPage(HOME, "link")])
        self.sources.decide_node(source_id, f"{HOST}/", "", take=True)
        return source_id

    def list_of(self, *paths: str, name: str = "List") -> int:
        draft = SourceDraft("list", name, pages_per_minute=6000, pages_at_once=200)
        source_id = self.sources.create(draft, 1)
        found = [FoundPage(f"https://{name.lower()}.example/{path}", "file") for path in paths]
        self.sources.replace_list(source_id, found, 1)
        return source_id

    def use_set(self, source_id: int, *fields: dict[str, Any]) -> int:
        definition = parse_definition({"fields": list(fields)})
        set_id = self.metadata.create(definition, f"S{source_id}", "", 1)
        self.sources.change_metadata(source_id, SourceMetadata(set_id), 1)
        return set_id

    def set_source(self, source_id: int, **values: Any) -> None:
        with self.database.write() as session:
            session.execute(update(Source).where(Source.id == source_id).values(**values))

    def compute(self) -> None:
        assert not self.computing._stopping.is_set(), "it would never come to an end"
        while self.computing._compute_some():
            pass

    # What there is

    def view(self, update_id: int) -> UpdateView:
        return self.updates.get(update_id)

    def discovery_of(self, update_id: int) -> int | None:
        return self.view(update_id).discovery_id

    def figures(self, update_id: int) -> dict[str, int]:
        """Those that are not 0."""
        return {name: one for name, one in asdict(self.view(update_id).figures).items() if one}

    def of(self, source_id: int) -> list[tuple[str, str]]:
        """The updates of a source, the first one first."""
        found = self.updates.list(source_id, limit=1000)
        return [(one.trigger, one.state) for one in reversed(found)]

    def pages(self, source_id: int = 1) -> dict[str, Page]:
        with self.database.read() as session:
            query = select(Page).where(Page.source_id == source_id).order_by(Page.id)
            return {one.url.split("/", 3)[3]: one for one in session.scalars(query)}

    def changes(self) -> list[tuple[str, str, Any, Any]]:
        """Path, key, and both sides, without where a value comes from."""

        def bare(side: Any) -> Any:
            return side["value"] if isinstance(side, dict) and "value" in side else side

        with self.database.read() as session:
            rows = session.scalars(select(Change).order_by(Change.record_id, Change.key)).all()
        urls = {one.record_id: self.records.get(one.record_id).url for one in rows}
        return [
            (urls[one.record_id].split("/", 3)[3], one.key, bare(one.old), bare(one.new))
            for one in rows
        ]

    def jump(self, **span: float) -> None:
        """Set the clock forward, as when the computer has slept. Much quicker than to let the
        time pass, in which the workers are looked at every minute."""
        assert isinstance(self.time, SimulatedTime)
        self.time._now += timedelta(**span)

    async def later(self, **span: float) -> None:
        self.jump(**span)
        await self.passes(5)

    async def over(self, update_id: int, seconds: float = 7200) -> UpdateView:
        await self.simulate_until(lambda: self.view(update_id).finished_at, seconds)
        return self.view(update_id)

    async def update(self, source_id: int, **options: Any) -> UpdateView:
        return await self.over(self.updates.begin(source_id, 1, **options))

    async def sees(self, condition: Callable[[], object], seconds: float = 7200) -> None:
        await self.simulate_until(condition, seconds)
