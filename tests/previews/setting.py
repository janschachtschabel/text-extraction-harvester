"""What the tests of the previews share: sources whose pages have been read."""

from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from harvester.db import Database
from harvester.metadata.models import RecordMetadata
from harvester.metadata.runner import MetadataRunner
from harvester.metadata.service import MetadataService
from harvester.previews.models import Preview
from harvester.previews.service import PreviewService
from harvester.queue.models import Run, Task
from harvester.records.models import Record
from harvester.records.service import RecordService, store_result
from harvester.sources.models import Page
from harvester.sources.service import FoundPage, SourceDraft, SourceService
from harvester.workers.client import PageResult
from queue_tools import page_data
from sourcing import add_users

SITE = "https://example.org/"
IMAGE = "https://example.org/own.png"


class Setting:
    def __init__(self, database: Database, clock: Callable[[], datetime], folder: Path) -> None:
        self.database, self.clock, self.folder = database, clock, folder / "previews"
        add_users(database)
        self.previews = PreviewService(database, folder, clock)
        self.sources = SourceService(database, clock)
        self.metadata = MetadataService(database, clock)
        self.metadata.sync_builtin()
        self.records = RecordService(database, self.metadata, clock)
        self.runner = MetadataRunner(database, self.metadata, clock)

    def add(self, count: int = 1, *, site: str = SITE, **draft: Any) -> int:
        """A list whose pages have been read, none of which names an image."""
        source_id = self.sources.create(SourceDraft("list", **({"name": "L"} | draft)), 1)
        self.sources.replace_list(
            source_id, [FoundPage(f"{site}{n}", "file") for n in range(count)], 1
        )
        self.read(source_id)
        return source_id

    def read(
        self,
        source_id: int,
        *,
        image: str | None = None,
        text: str = "Text",
        status: str = "success",
        **changes: Any,
    ) -> None:
        """All pages of the source once more, as the queue stores them."""
        metadata = {"images": [{"url": image}]} if image else {}
        data = page_data(content=text, metadata=changes.pop("metadata", metadata), **changes)
        with self.database.write() as session:
            run = Run(
                **{"title": "R", "kind": "harvest", "state": "finished", "contract": False},
                **{"options": {"format": "markdown"}, "pages_per_minute": 1, "pages_at_once": 1},
                created_at=self.clock(),
            )
            session.add(run)
            session.flush()
            for page_id in session.scalars(
                select(Page.id).where(Page.source_id == source_id)
            ).all():
                task = Task(run_id=run.id, page_id=page_id, finished_at=self.clock())
                result = PageResult.model_validate({"status": status, "data": data})
                store_result(session, task, result)

    def change(self, source_id: int, **draft: Any) -> None:
        self.sources.update(source_id, SourceDraft("list", **({"name": "L"} | draft)), 1)

    def rows(self) -> Sequence[Preview]:
        with self.database.read() as session:
            return session.scalars(select(Preview).order_by(Preview.record_id)).all()

    def states(self) -> list[str]:
        return [row.state for row in self.rows()]

    def files(self) -> list[Path]:
        return sorted(one for one in self.folder.rglob("*") if one.is_file())

    def record_ids(self) -> list[int]:
        with self.database.read() as session:
            return list(session.scalars(select(Record.id).order_by(Record.id)))

    def compute(self) -> None:
        while self.runner._compute_some():
            pass

    def due(self) -> set[int]:
        with self.database.read() as session:
            query = select(RecordMetadata.record_id).where(RecordMetadata.state == "due")
            return set(session.scalars(query))
