"""Contract mode follows its source at once, whatever has begun before: once it is switched off, no
request leaves that ignores the rules of the website."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from fakes.worker import FakeWorker, done, failed
from harvester.db import Database
from harvester.queue.dispatcher import AgreementOverError
from harvester.queue.scheduler import Batch, Scheduler
from harvester.secrets import SecretBox
from harvester.sources.service import FoundPage, SourceDraft, SourceService
from harvester.workers.client import WorkerClient
from queue_tools import OPTIONS, Harness, urls
from sourcing import add_users
from speed import WHOLE


class Agreement(Harness):
    """The harness of the queue with a list of pages, about whose website there is an agreement."""

    def __init__(self, database: Database, secrets: SecretBox) -> None:
        super().__init__(database, secrets, simulated=True)
        add_users(database)
        self.sources = SourceService(
            database, self.time, queue=self.store, on_agreement=lambda: self.dispatcher.wake()
        )
        self.source_id = self.sources.create(self.draft(True), 1)

    def draft(self, contract: bool) -> SourceDraft:
        note = "Mail" if contract else None
        return SourceDraft(
            "list", name="L", contract=contract, contract_note=note, pages_per_minute=600
        )

    def begin(self, count: int) -> int:
        pages = [FoundPage(url, "file") for url in urls(count)]
        self.sources.replace_list(self.source_id, pages, 1)
        return self.sources.start_run(self.source_id, 1, only_unread=False)

    def switch(self, on: bool) -> None:
        self.sources.update(self.source_id, self.draft(on), 1)


@pytest.fixture
def agreement(database: Database, secrets: SecretBox) -> Agreement:
    return Agreement(database, secrets)


def run(test: Callable[[], Awaitable[None]]) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(WHOLE):
            await test()

    asyncio.run(bounded())


def modes(fake: FakeWorker, start: int = 0) -> list[tuple[str, bool]]:
    return [(one["compliance"], one.get("unblock", False)) for one in fake.batches[start:]]


def test_an_open_run_goes_on_by_the_rules(agreement: Agreement) -> None:
    async def test() -> None:
        with agreement.fake() as fake:
            agreement.register(fake, max_pages=8)
            fake.hold()
            run_id = agreement.begin(20)
            async with agreement.running():
                await agreement.until(lambda: agreement.counts(run_id).get("sent"))
                await agreement.passes(30)
                sent, jobs = len(fake.batches), fake.job_ids
                assert sent
                assert set(modes(fake)) == {("ignore", True)}
                await asyncio.to_thread(agreement.switch, False)
                # The pages at the worker are not waited for: it still holds them.
                await agreement.until(lambda: not set(jobs) & set(fake.job_ids))
                fake.release()
                await agreement.until(lambda: agreement.finished(run_id))
            assert agreement.counts(run_id) == {"done": 20}
            assert set(modes(fake, sent)) == {("enforce", False)}
            read = [url for body in fake.batches[sent:] for url in body["urls"]]
            assert sorted(read) == sorted(urls(20))  # also those that were sent before
            (view,) = agreement.store.runs(run_id=run_id)
            assert not view.contract

    run(test)


def test_a_run_that_was_paused(agreement: Agreement) -> None:
    async def test() -> None:
        with agreement.fake() as fake:
            agreement.register(fake)
            run_id = agreement.begin(3)
            agreement.store.pause(run_id)
            agreement.switch(False)
            agreement.store.resume(run_id)
            async with agreement.running():
                await agreement.until(lambda: agreement.finished(run_id))
            assert set(modes(fake)) == {("enforce", False)}

    run(test)


def test_an_open_run_follows_a_new_agreement(agreement: Agreement) -> None:
    async def test() -> None:
        with agreement.fake() as fake:
            agreement.register(fake)
            agreement.switch(False)
            run_id = agreement.begin(3)
            agreement.switch(True)
            async with agreement.running():
                await agreement.until(lambda: agreement.finished(run_id))
            assert set(modes(fake)) == {("ignore", True)}

    run(test)


@pytest.mark.parametrize(
    ("before", "after", "mode"),
    [(True, False, ("enforce", False)), (False, True, ("ignore", True))],
)
def test_another_attempt_after_the_run(
    agreement: Agreement, before: bool, after: bool, mode: tuple[str, bool]
) -> None:
    async def test() -> None:
        with agreement.fake() as fake:
            agreement.register(fake)
            fake.outcomes[urls(1)[0]] = [failed("blocked_by_robots"), done()]
            agreement.switch(before)
            run_id = agreement.begin(1)
            async with agreement.running():
                await agreement.until(lambda: agreement.finished(run_id))
                await asyncio.to_thread(agreement.switch, after)
                assert await asyncio.to_thread(agreement.store.retry_failed, run_id) == 1
                agreement.dispatcher.wake()
                await agreement.until(lambda: agreement.finished(run_id))
            assert modes(fake)[1:] == [mode]
            assert agreement.store.runs(run_id=run_id)[0].contract is after

    run(test)


def test_a_run_whose_source_is_gone_has_no_agreement(agreement: Agreement) -> None:
    run_id = agreement.store.create_run("Run", ["https://a.example/"], OPTIONS, contract=True)
    with agreement.database.write() as session:
        session.connection().exec_driver_sql("UPDATE tasks SET state = 'failed'")
        session.connection().exec_driver_sql("UPDATE runs SET state = 'finished'")
    assert agreement.store.retry_failed(run_id) == 1
    assert not agreement.store.runs(run_id=run_id)[0].contract


def test_a_run_that_begins_while_the_agreement_ends(agreement: Agreement) -> None:
    """Whoever begins it has read the source a moment before."""
    agreement.switch(False)
    run_id = agreement.store.create_run(
        "Run", urls(1), OPTIONS, contract=True, source_id=agreement.source_id
    )
    assert not agreement.store.runs(run_id=run_id)[0].contract


def test_a_batch_that_is_just_about_to_leave(
    agreement: Agreement, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pages are written down as sent already, and the order is not at the worker yet."""
    send = Scheduler._send
    switched: list[bool] = []

    def sending(self: Scheduler, *given: Any) -> list[Batch]:
        batches = send(self, *given)
        if batches and not switched:
            switched.append(True)
            agreement.switch(False)
        return batches

    monkeypatch.setattr(Scheduler, "_send", sending)

    async def test() -> None:
        with agreement.fake() as fake:
            agreement.register(fake)
            run_id = agreement.begin(5)
            async with agreement.running():
                await agreement.until(lambda: agreement.finished(run_id))
            assert switched
            assert agreement.counts(run_id) == {"done": 5}
            assert set(modes(fake)) == {("enforce", False)}

    run(test)


def test_a_plan_from_before_the_agreement(
    agreement: Agreement, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It may have chosen a worker that cannot do contract mode."""
    send = Scheduler._send
    switched: list[bool] = []

    def sending(self: Scheduler, *given: Any) -> list[Batch]:
        if not switched:
            switched.append(True)
            agreement.switch(True)
        return send(self, *given)

    async def test() -> None:
        with agreement.fake(role="user") as plain, agreement.fake() as able:
            agreement.register(plain, "Plain")
            agreement.switch(False)
            run_id = agreement.begin(5)
            monkeypatch.setattr(Scheduler, "_send", sending)
            async with agreement.running():
                await agreement.until(lambda: switched)
                await agreement.passes(5)
                agreement.register(able, "Able")
                agreement.dispatcher.wake()
                await agreement.until(lambda: agreement.finished(run_id))
            assert plain.batches == []
            assert set(modes(able)) == {("ignore", True)}

    run(test)


def test_a_single_call_that_has_waited(agreement: Agreement) -> None:
    async def shoot(client: WorkerClient) -> object:
        return await client.screenshot("https://example.org/", contract=True)

    async def test() -> None:
        with agreement.fake() as fake:
            worker_id = agreement.register(fake)
            async with agreement.running():
                await agreement.until(lambda: agreement.state() == "ready")
                await agreement.passes(5)
                call = agreement.dispatcher.call
                await call(shoot, worker_id=worker_id, agreement=agreement.source_id)
                await asyncio.to_thread(agreement.switch, False)
                with pytest.raises(AgreementOverError):
                    await call(shoot, worker_id=worker_id, agreement=agreement.source_id)
            assert len(fake.screenshots) == 1

    run(test)
