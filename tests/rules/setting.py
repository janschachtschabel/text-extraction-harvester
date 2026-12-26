"""The jobs for rules with a worker that really applies selectors, and a scripted endpoint."""

import contextlib
import json
import re
from collections.abc import AsyncIterator, Mapping
from typing import Any

from sqlalchemy import select

from fakes.llm import FakeLlm, Reply
from fakes.worker import FakeWorker
from harvester.metadata.vocabulary import Vocabulary
from harvester.records.models import Record
from harvester.rules.service import JobView, Kind, RulesService
from harvester.sources.models import Page
from harvester.sources.service import FoundPage, SourceDraft, SourceMetadata
from updates.setting import Updates

ANNA = 1


class Rules(Updates):
    """See `updates.setting.Updates`."""

    rules: RulesService

    def _build(self) -> None:
        super()._build()
        self.rules = RulesService(
            *(self.database, self.sources, self.metadata, self.dispatcher, self.caller, self.time),
            sleep=self.time.sleep,
        )

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        async with super().running():
            self.rules.start()
            try:
                yield
            finally:
                await self.rules.stop()

    def source_with(self, fake: FakeWorker, pages: Mapping[str, str], **changes: Any) -> int:
        """A list with these pages, all of them selected."""
        fake.pages.update(pages)
        known: dict[str, Any] = {"pages_per_minute": 6000, "pages_at_once": 200}
        source_id = self.sources.create(SourceDraft("list", "Site", **(known | changes)), ANNA)
        self.sources.replace_list(source_id, [FoundPage(url, "file") for url in pages], ANNA)
        return source_id

    def use_fields(self, source_id: int, *fields: dict[str, Any], **lists: Vocabulary) -> int:
        """``lists`` are created with the keys that the fields name."""
        for key, one in lists.items():
            self.metadata.create_vocabulary(one.name, one.entries, closed=one.closed, key=key)
        set_id = self.use_set(source_id, *fields)
        self.sources.change_metadata(source_id, SourceMetadata(set_id), ANNA)
        return set_id

    async def over_with(self, source_id: int, kind: Kind) -> JobView:
        def is_over() -> bool:
            view = self.rules.latest(source_id, kind)
            return view is not None and not view.is_open

        await self.sees(is_over)
        view = self.rules.latest(source_id, kind)
        assert view is not None
        return view

    async def read_all(self, source_id: int) -> None:
        run_id = self.sources.start_run(source_id, ANNA, only_unread=False)
        self.dispatcher.wake()
        await self.simulate_until(lambda: self.store.runs(run_id=run_id)[0].finished_at, 7200)
        self.compute()

    def values(self, source_id: int, key: str) -> list[Any]:
        """What the records have in a field, in the order of the pages."""
        with self.database.read() as session:
            query = select(Record.id).join(Page, Page.id == Record.page_id)
            query = query.where(Record.source_id == source_id).order_by(Page.id)
            ids = list(session.scalars(query))
        values = self.records.values(ids)
        return [values[one][key].value if key in values.get(one, {}) else None for one in ids]


def asked(body: Mapping[str, Any]) -> str:
    """What the user message of a call says."""
    text = body["messages"][1]["content"]
    assert isinstance(text, str)
    return text


def number_of(body: Mapping[str, Any], part: str, wanted: str) -> int:
    """The number of the line between the marks ``part`` that begins with ``wanted``."""
    lines = asked(body).partition(f"<{part}>")[2].partition(f"</{part}>")[0]
    found = re.search(rf"^(\d+)\. {re.escape(wanted)}", lines, re.MULTILINE)
    assert found, f"{wanted} was not offered in {lines}"
    return int(found[1])


def assigning(llm: FakeLlm, places: Mapping[str, str | None]) -> None:
    """The model answers with these selectors by the labels of the fields."""

    def reply(body: dict[str, Any]) -> Reply:
        rows = [
            {
                "n": number_of(body, "fields", label),
                "place": css and number_of(body, "places", css),
            }
            for label, css in places.items()
        ]
        return Reply(json.dumps({"fields": rows}))

    llm.reply = reply


def meaning(llm: FakeLlm, words: Mapping[str, str | None]) -> None:
    """The model answers with these labels by the words; nothing about the others."""

    def reply(body: dict[str, Any]) -> Reply:
        text = asked(body).partition("<words>")[2]
        rows = [
            {
                "n": number_of(body, "words", word),
                "entry": label and number_of(body, "entries", label),
            }
            for word, label in words.items()
            if f". {word}\n" in text
        ]
        return Reply(json.dumps({"words": rows}))

    llm.reply = reply
