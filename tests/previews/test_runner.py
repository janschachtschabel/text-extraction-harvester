"""Taking the screenshots, at fake workers over real HTTP."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from fakes.worker import PICTURE, Answer, done, failed
from harvester import disk
from harvester.db import Database
from harvester.previews import runner as module
from harvester.previews import service
from harvester.previews.models import Preview
from harvester.previews.runner import PreviewRunner
from harvester.previews.service import PreviewService, Shot
from harvester.queue.limits import BURST_SECONDS
from harvester.records.service import store_result
from harvester.secrets import SecretBox
from harvester.sources.service import FoundPage
from previews.setting import SITE, Setting
from queue_tools import OPTIONS, Harness, urls
from speed import WHOLE

HTML = b"<!doctype html><title>Welcome</title>"


class Previews(Harness):
    """The queue with the previews beside it, on a simulated clock."""

    def __init__(self, database: Database, secrets: SecretBox, folder: Path) -> None:
        super().__init__(database, secrets, simulated=True, handler=store_result)
        self.setting = Setting(database, self.time, folder)
        self.runner = self._runner()

    def _runner(self) -> PreviewRunner:
        return PreviewRunner(
            self.setting.previews, self.dispatcher, now=self.time, sleep=self.time.sleep
        )

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        async with super().running():
            self.runner = self._runner()
            self.runner.start()
            try:
                yield
            finally:
                await self.runner.stop()

    async def all_done(self, seconds: float = 60) -> None:
        def none_waits() -> bool:
            with self.database.read() as session:
                waits = select(Preview.record_id).where(Preview.state == "waiting").limit(1)
                return session.scalar(waits) is None

        await self.simulate_until(none_waits, seconds)


@pytest.fixture
def previews(database: Database, secrets: SecretBox, tmp_path: Path) -> Previews:
    return Previews(database, secrets, tmp_path)


def run(test: Callable[[], Awaitable[None]], seconds: float = WHOLE) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(seconds):
            await test()

    asyncio.run(bounded())


def most_in_a_minute(times: list[float]) -> int:
    return max(sum(at <= one < at + 60 for one in times) for at in times)


def test_pictures_are_taken_and_kept(previews: Previews) -> None:
    setting = previews.setting

    async def test() -> None:
        with previews.fake() as fake:
            previews.register(fake)
            setting.add(3)
            async with previews.running():
                await previews.all_done()
                assert setting.states() == ["done"] * 3
                assert [one.read_bytes() for one in setting.files()] == [PICTURE] * 3
                assert {one["compliance"] for one in fake.screenshots} == {"enforce"}
                await previews.passes(100)
            assert len(fake.shots) == 3  # nothing twice

    run(test)


def test_a_contract_source_and_the_workers_that_can(previews: Previews) -> None:
    setting = previews.setting

    async def test() -> None:
        with previews.fake() as plain, previews.fake() as able, previews.fake() as blind:
            plain.features["unblock"] = False
            blind.features["browser"] = False
            setting.add(4, contract=True, contract_note="By mail")
            for name, fake in (("Plain", plain), ("Able", able), ("Blind", blind)):
                previews.register(fake, name)
            async with previews.running():
                await previews.all_done()
            assert setting.states() == ["done"] * 4
            assert (plain.shots, blind.shots) == ([], [])
            assert {(one["compliance"], one["unblock"]) for one in able.screenshots} == {
                ("ignore", True)
            }

    run(test)


def test_only_the_chosen_workers_take_pictures(previews: Previews) -> None:
    """Of two sources with the same website each has a choice of its own."""
    setting = previews.setting

    async def test() -> None:
        with previews.fake() as first, previews.fake() as second:
            first_id = previews.register(first, "One")
            second_id = previews.register(second, "Two")
            stuck, able = setting.add(2), setting.add(2, site=f"{SITE}other/")
            setting.sources.set_workers(stuck, [first_id])
            setting.sources.set_workers(able, [second_id])
            previews.workers.remove(first_id)
            async with previews.running():
                await previews.simulate_until(lambda: setting.states().count("done") == 2, 60)
                await previews.passes(10)
                assert setting.states() == ["waiting", "waiting", "done", "done"]
                setting.sources.set_workers(stuck, None)
                await previews.all_done()
            assert (len(first.shots), len(second.shots)) == (0, 4)

    run(test)


def test_an_agreement_that_ends_before_a_screenshot(
    previews: Previews, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What waits has been read from the database a moment before."""
    setting = previews.setting
    source_id = setting.add(3, contract=True, contract_note="By mail")
    begin = PreviewRunner._begin
    switched: list[bool] = []

    def beginning(self: PreviewRunner, *given: Any) -> None:
        if not switched:
            switched.append(True)
            setting.change(source_id)
        begin(self, *given)

    monkeypatch.setattr(PreviewRunner, "_begin", beginning)

    async def test() -> None:
        with previews.fake() as fake:
            previews.register(fake)
            async with previews.running():
                await previews.all_done()
            assert switched
            assert setting.states() == ["done"] * 3
            assert {one["compliance"] for one in fake.screenshots} == {"enforce"}

    run(test)


def test_without_a_browser_they_wait(previews: Previews) -> None:
    setting = previews.setting

    async def test() -> None:
        with previews.fake() as fake:
            fake.features["browser"] = False
            previews.register(fake)
            setting.add(3)
            async with previews.running():
                await previews.passes(120)
                assert {(one.state, one.attempts) for one in setting.rows()} == {("waiting", 0)}
                assert fake.shots == []
                fake.features["browser"] = True
                previews.dispatcher.wake()
                await previews.all_done(120)

    run(test)


@pytest.mark.parametrize("answer", [Answer(200, HTML, {"content-type": "text/html"}), None])
def test_an_answer_that_is_no_picture(previews: Previews, answer: Answer | None) -> None:
    setting = previews.setting

    async def test() -> None:
        with previews.fake() as fake:
            previews.register(fake)
            if answer is None:
                fake.pictures[f"{SITE}0"] = b"RIFF" + bytes(5_000_001)
            else:
                fake.answers["GET", "/v1/jobs/{id}/artifacts/{name}"] = answer
            setting.add()
            async with previews.running():
                await previews.all_done(400)
            (row,) = setting.rows()
            assert (row.state, row.error, row.attempts) == ("failed", "worker_invalid_answer", 3)
            assert setting.files() == []

    run(test)


def test_what_becomes_of_failures(previews: Previews) -> None:
    setting = previews.setting

    async def test() -> None:
        with previews.fake() as fake:
            previews.register(fake)
            fake.shot_outcomes = {
                f"{SITE}0": [failed("timeout", retryable=True), done()],
                f"{SITE}1": [failed("bot_protection", retryable=True)],
                f"{SITE}2": [failed("target_http_error", upstream_status=404)],
                f"{SITE}3": [done(screenshot=None)],
            }
            setting.add(4)
            async with previews.running():
                await previews.all_done(100)
            assert [(one.state, one.error) for one in setting.rows()] == [
                ("done", None),
                ("failed", "bot_protection"),
                ("failed", "target_http_error"),
                ("failed", "no_picture"),
            ]
            assert len(fake.shots) == 5

    run(test)


def test_a_website_that_asks_for_a_pause(previews: Previews) -> None:
    """It counts for the pages of a run, too."""
    setting = previews.setting

    async def test() -> None:
        with previews.fake() as fake:
            previews.register(fake)
            busy = failed("target_http_error", retryable=True, upstream_status=429, retry_after=200)
            fake.shot_outcomes[f"{SITE}0"] = [busy, done()]
            setting.add(pages_at_once=1)
            async with previews.running():
                await previews.simulate_until(lambda: fake.shots, 30)
                await previews.passes(5)
                previews.store.create_run(
                    "R", urls(1), OPTIONS, pages_per_minute=60, pages_at_once=1
                )
                previews.dispatcher.wake()
                await previews.all_done(300)
            first, *others = fake.page_times("example.org")
            assert len(others) == 2
            assert min(others) >= first + 200

    run(test)


def test_a_full_disk(previews: Previews, monkeypatch: pytest.MonkeyPatch) -> None:
    setting = previews.setting

    async def test() -> None:
        with previews.fake() as fake:
            previews.register(fake)
            setting.add(5)
            async with previews.running():
                monkeypatch.setattr(disk, "KEEP_FREE", 10**18)
                await previews.passes(200)
                assert fake.shots == []  # nothing is taken that has no place
                monkeypatch.undo()

                def full(*_: object) -> None:
                    raise service.DiskFullError

                monkeypatch.setattr(PreviewService, "keep", full)
                await previews.simulate_until(lambda: fake.shots, 100)
                await previews.passes(30)
                assert len(fake.shots) <= module.AT_ONCE
                monkeypatch.undo()
                await previews.all_done(200)
            assert setting.states() == ["done"] * 5
            assert {one.attempts for one in setting.rows()} == {0}

    run(test)


def test_an_error_does_not_hold_up_the_others(
    previews: Previews, monkeypatch: pytest.MonkeyPatch
) -> None:
    setting = previews.setting
    keep = PreviewService.keep

    def broken(self: PreviewService, shot: Shot, content: bytes) -> None:
        if shot.url == f"{SITE}0":
            raise RuntimeError("a mistake")
        keep(self, shot, content)

    monkeypatch.setattr(PreviewService, "keep", broken)

    async def test() -> None:
        with previews.fake() as fake:
            previews.register(fake)
            setting.add(3)
            async with previews.running():
                await previews.all_done(600)
            first, *others = setting.rows()
            assert (first.state, first.error, first.attempts) == ("failed", "internal_error", 3)
            assert {one.state for one in others} == {"done"}

    run(test)


def test_the_pages_of_a_paused_website_do_not_hold_up_the_others(
    previews: Previews, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "_WINDOW", 5)
    setting = previews.setting

    async def test() -> None:
        with previews.fake() as fake:
            previews.register(fake)
            source_id = setting.add(12, pages_per_minute=1, pages_at_once=1)
            setting.sources.replace_list(
                source_id, [FoundPage(f"https://example.net/{n}", "file") for n in range(3)], 1
            )
            setting.read(source_id)
            async with previews.running():
                await previews.simulate_until(lambda: len(fake.page_times("example.net")) == 1, 30)

    run(test)


def test_a_restart_goes_on(previews: Previews) -> None:
    setting = previews.setting

    async def test() -> None:
        with previews.fake() as fake:
            previews.register(fake)
            setting.add(20, pages_per_minute=60, pages_at_once=2)
            async with previews.running():
                await previews.simulate_until(lambda: len(fake.shots) >= 5, 60)
            async with previews.running():
                await previews.all_done(100)
            assert setting.states() == ["done"] * 20
            assert len(fake.shots) <= 20 + 2

    run(test)


def test_the_files_of_a_removed_source_go(
    previews: Previews, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert timedelta(days=1) == module.SWEEP_EVERY
    monkeypatch.setattr(module, "SWEEP_EVERY", timedelta(minutes=10))
    setting = previews.setting

    async def test() -> None:
        with previews.fake() as fake:
            previews.register(fake)
            first, second = setting.add(2), setting.add(1)
            async with previews.running():
                await previews.all_done()
                assert len(setting.files()) == 3
                setting.sources.remove(first, 1)
                previews.runner.sweep_soon()
                await previews.simulate_until(lambda: len(setting.files()) == 1, 10)
                setting.previews.remove(second)
                await previews.simulate_until(lambda: setting.files() == [], 700)

    run(test)


@pytest.mark.xdist_group("measured")
def test_1000_previews_while_a_run_goes_on(previews: Previews) -> None:
    """The run is as fast as alone, and the previews are done, too."""
    setting = previews.setting

    async def test() -> None:
        with previews.fake(latency=2) as fake:
            previews.register(fake, max_pages=80)
            setting.add(500, site="https://one.example/", pages_per_minute=360, pages_at_once=20)
            setting.add(500, site="https://two.example/", pages_per_minute=360, pages_at_once=20)
            pages = urls(300, "one.example") + urls(300, "run.example")
            async with previews.running():
                began = previews.time.timestamp()
                run_id = previews.store.create_run(
                    "Run", pages, OPTIONS, pages_per_minute=360, pages_at_once=20
                )
                previews.dispatcher.wake()
                await previews.simulate_until(lambda: previews.finished(run_id), 300)
                took = previews.time.timestamp() - began
                early = [one for one in fake.shots if one.host == "one.example"]
                await previews.all_done(600)

            assert took <= 300 / 360 * 60 * 1.2
            assert len(early) <= 60  # a burst before the run; its own pages went first
            assert setting.states() == ["done"] * 1000
            assert len(fake.shots) == 1000
            for host in ("one.example", "two.example", "run.example"):
                allowed = 360 + 360 * BURST_SECONDS / 60
                assert most_in_a_minute(sorted(fake.page_times(host))) <= allowed

    run(test)


def test_two_at_once_at_a_worker(database: Database, secrets: SecretBox, tmp_path: Path) -> None:
    fast = Harness(database, secrets, scale=20)
    setting = Setting(database, fast.time, tmp_path)

    async def test() -> None:
        with fast.fake() as fake:
            fake.shot_seconds = 0.5
            fast.register(fake)
            setting.add(8, pages_per_minute=600, pages_at_once=20)
            async with fast.running():
                runner = PreviewRunner(
                    setting.previews, fast.dispatcher, now=fast.time, sleep=fast.time.sleep
                )
                runner.start()
                await fast.until(lambda: set(setting.states()) == {"done"})
                await runner.stop()
            assert fake.most_shots == 2

    run(test)
