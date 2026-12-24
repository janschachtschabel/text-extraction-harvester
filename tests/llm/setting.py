"""What the tests of the LLM jobs share: sources whose pages have been read, and the runner."""

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update

from fakes.llm import FakeLlm, Reply
from harvester.db import Database
from harvester.llm.estimate import Estimator
from harvester.llm.jobs import JobService, JobView
from harvester.llm.models import LlmAnswer, LlmTask
from harvester.llm.profiles import ProfileData, ProfileService
from harvester.llm.runner import LlmRunner
from harvester.metadata.definition import parse_definition
from harvester.metadata.runner import MetadataRunner
from harvester.metadata.service import MetadataService
from harvester.queue.models import Run, Task
from harvester.records.models import Record
from harvester.records.service import RecordService, store_result
from harvester.secrets import SecretBox
from harvester.sources.models import Page, Source
from harvester.sources.service import FoundPage, SourceDraft, SourceMetadata, SourceService
from harvester.workers.client import PageResult
from llm.tools import field
from queue_tools import FastTime, SimulatedTime, page_data
from sourcing import add_users
from speed import WAIT, WHOLE

TITLE = field("t", page_sources=["title"], origins=["page"])
SHORT = field("s", origins=["llm"])
FIELDS: dict[str, Any] = {"fields": [TITLE, SHORT]}
# With a type of content that only the model names, and more fields for one type.
WITH_TYPES: dict[str, Any] = {
    "fields": [TITLE, field("kind", "vocabulary", vocabulary="kinds")],
    "type_field": "kind",
    "extensions": [
        {
            **{"key": "event", "label": {"de": "Ereignis"}, "type_value": "e"},
            "fields": [field("place", origins=["llm"])],
        }
    ],
}
# 1,200 tokens in, 1,000 of them cached, 30 out, at the default prices.
ONE = Decimal("0.000045")


def answered(**fields: Any) -> Callable[[dict[str, Any]], Reply]:
    return lambda _: Reply(json.dumps(fields))


def page_of(body: dict[str, Any]) -> str:
    """The address of the page in a request, without the site."""
    text = str(body["messages"][1]["content"])
    return text.partition("Address: ")[2].split("\n")[0].rpartition("/")[2]


class LlmSetting:
    def __init__(
        self,
        database: Database,
        secrets: SecretBox,
        fake: FakeLlm,
        clock: SimulatedTime | FastTime,
        definition: dict[str, Any] = FIELDS,
        **profile: Any,
    ) -> None:
        self.database, self.fake, self.time = database, fake, clock
        self.has_room: Callable[[], bool] = lambda: True  # on the disk
        fake.reply = answered(f1="Kurz")
        add_users(database)
        self.metadata = MetadataService(database, clock)
        self.metadata.sync_builtin()
        self.metadata.import_vocabulary("kinds.csv", b"value;de;en\ne;Tagung;Event\no;Ort;Place")
        self.set_id = self.metadata.create(parse_definition(definition), "S", "", 1)
        self.sources = SourceService(database, clock)
        self.records = RecordService(database, self.metadata, clock)
        self.profiles = ProfileService(database, secrets, clock)
        data = ProfileData("One", base_url=fake.url, **profile)
        self.profile_id = self.profiles.create(data, fake.key).id
        self.computing = MetadataRunner(database, self.metadata, clock)
        self.jobs = JobService(database, clock)
        self.estimates = Estimator(database, self.metadata, self.profiles)
        self.runner = self.new_runner()

    def new_runner(self) -> LlmRunner:
        return LlmRunner(
            *(self.database, self.profiles, self.computing),
            now=self.time,
            sleep=self.time.sleep,
            has_room=lambda: self.has_room(),
        )

    # Sources

    def add(self, pages: int = 1, *, name: str = "L", enabled: bool = True, **result: Any) -> int:
        """A list whose pages have been read, before its LLM was switched on, and computed."""
        source_id = self.sources.create(SourceDraft("list", name), 1)
        found = [FoundPage(f"https://{name.lower()}.example/{n}", "file") for n in range(pages)]
        self.sources.replace_list(source_id, found, 1)
        self.sources.change_metadata(source_id, SourceMetadata(self.set_id), 1)
        self.read(source_id, **result)
        self.compute()
        self.set_source(source_id, llm_enabled=enabled)
        return source_id

    def set_source(self, source_id: int, **values: Any) -> None:
        with self.database.write() as session:
            session.execute(update(Source).where(Source.id == source_id).values(**values))

    def read(
        self,
        source_id: int,
        pages: slice = slice(None),
        run_id: int | None = None,
        **changes: Any,
    ) -> int:
        """Store results as the queue does; returns the run, which is over."""
        known = {"language": "de", "content": "Ein Text.", "metadata": {"title": "Titel"}}
        data = page_data(**(known | changes))
        with self.database.write() as session:
            if run_id is None:
                run = Run(
                    **{"title": "R", "kind": "harvest", "state": "finished", "contract": False},
                    **{"options": {"format": "markdown"}, "pages_per_minute": 1},
                    **{"pages_at_once": 1, "created_at": self.time(), "source_id": source_id},
                )
                session.add(run)
                session.flush()
                run_id = run.id
            query = select(Page.id).where(Page.source_id == source_id).order_by(Page.id)
            for page_id in session.scalars(query).all()[pages]:
                task = Task(run_id=run_id, page_id=page_id, finished_at=self.time())
                store_result(session, task, PageResult(status="success", data=data))
        return run_id

    def compute(self) -> None:
        runner = MetadataRunner(self.database, self.metadata, self.time)
        while runner._compute_some():
            pass

    def change_set(self, definition: dict[str, Any]) -> None:
        edits = self.metadata.get_set(self.set_id).edits
        made = parse_definition(definition)
        self.metadata.save(self.set_id, made, "S", "", expected_edits=edits)

    # What there is

    def job(self, job_id: int = 1) -> JobView:
        return self.jobs.get(job_id)

    def counts(self, job_id: int = 1) -> tuple[int, int, int, int]:
        view = self.job(job_id)
        return view.done, view.skipped, view.failed, view.waiting

    def tasks(self, job_id: int = 1) -> list[tuple[str, str | None]]:
        with self.database.read() as session:
            query = select(LlmTask).where(LlmTask.job_id == job_id).order_by(LlmTask.record_id)
            return [(one.state, one.error) for one in session.scalars(query)]

    def answers(self) -> list[LlmAnswer]:
        with self.database.read() as session:
            query = select(LlmAnswer).order_by(LlmAnswer.record_id, LlmAnswer.stage)
            return list(session.scalars(query))

    def record_ids(self, source_id: int) -> list[int]:
        with self.database.read() as session:
            query = select(Record.id).where(Record.source_id == source_id).order_by(Record.id)
            return list(session.scalars(query))

    def values(self, record_id: int = 1) -> dict[str, Any]:
        self.compute()
        fields = self.records.get(record_id).metadata.fields
        return {one.field.key: one.value.value for one in fields if one.value}

    def asked(self) -> list[str]:
        """The pages of all calls."""
        return [page_of(body) for body in self.fake.bodies]

    # Running

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Run the service; the next time begins like a new process."""
        self.computing = MetadataRunner(self.database, self.metadata, self.time)
        self.runner = self.new_runner()
        async with self.time.running():
            self.computing.start()
            self.runner.start()
            try:
                yield
            finally:
                await self.runner.stop()
                await asyncio.to_thread(self.computing.stop)

    async def until(self, condition: Callable[[], object], seconds: float = WAIT) -> None:
        """Wait until it holds, in real seconds."""
        deadline = time.monotonic() + seconds
        while not condition():
            assert time.monotonic() < deadline, f"not in time: {self.summary()}"
            await asyncio.sleep(0.005)

    async def over(self, *job_ids: int, seconds: float = WAIT) -> None:
        """Until the jobs are done, paused or stopped."""
        ids = job_ids or (1,)
        await self.until(lambda: all(self.job(one).state != "active" for one in ids), seconds)

    def summary(self) -> Sequence[object]:
        with self.database.read() as session:
            sources = session.scalars(select(Source.id)).all()
        return [job for one in sources for job in self.jobs.list(one)]

    def work(self, *job_ids: int) -> None:
        async def test() -> None:
            async with self.running():
                await self.over(*job_ids)
                await self.time.sleep(1)  # what follows is later, also by a clock that stands still

        asyncio.run(asyncio.wait_for(test(), WHOLE))


def llm_fake() -> Iterator[FakeLlm]:
    with FakeLlm() as fake:
        yield fake
