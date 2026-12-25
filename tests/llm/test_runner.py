"""Working through the jobs: calls, errors, the pace, the cap, and what happens meanwhile."""

import asyncio
import json
import os
import signal
import threading
import time
from collections import Counter
from collections.abc import Callable, Coroutine, Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from prometheus_client import REGISTRY
from sqlalchemy import select
from starlette.responses import Response
from structlog.testing import capture_logs

from fakes.llm import FakeLlm, Reply, failure
from full_disk import DiskOfDatabase
from harvester.db import Database
from harvester.llm import plan
from harvester.llm import runner as module
from harvester.llm.models import LlmAnswer, LlmProfile, LlmTask
from harvester.llm.plan import Planner
from harvester.llm.profiles import ProfileData
from harvester.secrets import SecretBox
from harvester.sources.models import Source
from harvester.sources.service import SourceMetadata
from llm.setting import (
    FIELDS,
    ONE,
    SHORT,
    TITLE,
    WITH_TYPES,
    LlmSetting,
    answered,
    llm_fake,
    page_of,
)
from llm.tools import field
from processes import environment, running, status_of, wait_for
from queue_tools import FastTime, SimulatedTime
from speed import WAIT, WHOLE, in_turns


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    yield from llm_fake()


@pytest.fixture
def setting(database: Database, secrets: SecretBox, llm: FakeLlm) -> LlmSetting:
    return LlmSetting(database, secrets, llm, SimulatedTime())


def order(setting: LlmSetting, source_id: int, **changes: Any) -> int:
    return setting.jobs.recompute(source_id, 1, **({"only": "all", "cap": None} | changes))


def run(test: Callable[[], Coroutine[Any, Any, None]], seconds: float = WHOLE) -> None:
    asyncio.run(asyncio.wait_for(test(), seconds))


def refuse(llm: FakeLlm, pages: set[str], code: str | None = None) -> None:
    """Have the endpoint refuse these pages with a 400."""
    usual = llm._answer
    llm._answer = lambda request, body: (  # type: ignore[method-assign]
        failure(400, code) if page_of(body) in pages else usual(request, body)
    )


# An answer


def test_empty_fields_are_filled(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(3)
    order(setting, source_id)
    setting.work()

    job = setting.job()
    assert (job.state, job.records, job.done, job.calls) == ("done", 3, 3, 3)
    assert (job.tokens_input, job.tokens_cached, job.tokens_output) == (3600, 3000, 90)
    assert job.cost == 3 * ONE
    assert job.finished_at is not None
    assert setting.values() == {"t": "Titel", "s": "Kurz"}
    (value,) = (one.value for one in setting.records.get(1).metadata.fields if one.field.key == "s")
    assert value is not None
    assert (value.origin, value.detail) == ("llm", "gpt-6-luna-2026-11-01")
    answer = setting.answers()[0]
    assert (answer.stage, answer.profile_id, answer.cost) == ("base", setting.profile_id, ONE)
    assert (answer.set_id, answer.set_version) == (setting.set_id, 1)
    assert sorted(setting.asked()) == ["0", "1", "2"]
    assert setting.profiles.spent_this_month()[setting.profile_id].cost == 3 * ONE


def test_nothing_is_empty(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(2)
    fixed = SourceMetadata(setting.set_id, fixed_values={"s": "Fest"})
    setting.change_set({"fields": [TITLE, field("s")]})
    setting.sources.change_metadata(source_id, fixed, 1)
    order(setting, source_id)
    setting.work()
    assert (setting.job().state, setting.counts()) == ("done", (0, 2, 0, 0))
    assert llm.bodies == []
    assert setting.values() == {"t": "Titel", "s": "Fest"}


def test_what_was_left_out_is_kept_as_a_note(setting: LlmSetting) -> None:
    setting.change_set({"fields": [TITLE, field("s", origins=["llm"], quote=True)]})
    source_id = setting.add(1)
    setting.fake.reply = answered(f1={"value": "Erfunden", "quote": "Das steht dort nicht"})
    order(setting, source_id)
    setting.work()
    said = setting.answers()[0].answer["s"]
    assert said["value"] is None
    assert "nicht auf der Seite" in said["note"]
    assert setting.values() == {"t": "Titel"}
    notes = {one.field.key: one.note for one in setting.records.get(1).metadata.fields}
    assert notes["s"] == said["note"]


def test_the_type_brings_a_second_question(
    database: Database, secrets: SecretBox, llm: FakeLlm
) -> None:
    setting = LlmSetting(database, secrets, llm, SimulatedTime(), WITH_TYPES)
    llm.reply = lambda body: answered(
        f1=("Ort" if page_of(body) == "1" else "Tagung") if "Tagung" in str(body) else "Bonn"
    )(body)
    source_id = setting.add(2)
    order(setting, source_id)
    setting.work()
    assert (setting.job().calls, setting.counts()) == (3, (2, 0, 0, 0))
    assert setting.values(1) == {"t": "Titel", "kind": "e", "place": "Bonn"}
    assert setting.values(2) == {"t": "Titel", "kind": "o"}
    assert [one.stage for one in setting.answers()] == ["base", "extension", "base"]

    # With the type for all pages it is one question.
    setting.sources.change_metadata(source_id, SourceMetadata(setting.set_id, "event"), 1)
    llm.reply = answered(f1=None, f2="Ulm")
    llm.bodies.clear()
    order(setting, source_id)
    setting.work(2)
    assert setting.job(2).calls == 2
    assert setting.values(2) == {"t": "Titel", "kind": "e", "place": "Ulm"}


def test_the_same_question_is_never_paid_twice(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(3)
    order(setting, source_id)
    setting.work()
    order(setting, source_id)
    setting.work(2)
    assert setting.counts(2) == (0, 3, 0, 0)
    assert (setting.job(2).calls, setting.job(2).cost) == (0, Decimal(0))

    # Another text of a field: no call by itself, and none for fields that are full.
    changed = field("s", origins=["llm"], instruction={"de": "Anders."})
    setting.change_set({"fields": [TITLE, changed]})
    setting.compute()
    setting.read(source_id)
    order(setting, source_id, only="missing")
    setting.work(3)
    assert len(llm.bodies) == 3
    assert setting.records.stale_count(source_id) == 0  # but they are of the new version

    order(setting, source_id)
    setting.work(4)
    assert len(llm.bodies) == 6

    # An empty field is asked for once with this question.
    setting.change_set({"fields": [TITLE, changed, field("n", origins=["llm"])]})
    order(setting, source_id, only="missing")
    setting.work(5)
    order(setting, source_id, only="missing")
    setting.work(6)
    assert len(llm.bodies) == 9


def test_new_pages_of_a_run(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(2)
    setting.read(source_id, slice(0, 1), content="Neu.")
    setting.work()
    assert setting.asked() == ["0"]
    assert setting.job().state == "done"


def test_a_new_text_and_the_old_answer(setting: LlmSetting) -> None:
    """Until the model has read the new text, what needed a quote from the old one is gone."""
    setting.change_set({"fields": [TITLE, SHORT, field("q", origins=["llm"], quote=True)]})
    source_id = setting.add(1)
    setting.fake.reply = answered(f1="Kurz", f2={"value": "Ein Text", "quote": "Ein Text"})
    order(setting, source_id)
    setting.work()
    assert setting.values() == {"t": "Titel", "s": "Kurz", "q": "Ein Text"}
    setting.read(source_id, content="Etwas anderes.")
    assert setting.values() == {"t": "Titel", "s": "Kurz"}
    setting.read(source_id)
    assert setting.values()["q"] == "Ein Text"


def test_an_unreadable_answer_is_repaired_once(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(2)
    llm.reply = lambda body: Reply(
        "Nein." if page_of(body) == "0" or len(body["messages"]) == 2 else '{"f1": "Kurz"}'
    )
    order(setting, source_id)
    setting.work()
    assert setting.tasks() == [("failed", "no_json"), ("done", None)]
    assert (setting.job().calls, setting.job().cost) == (4, 4 * ONE)
    repair = [body["messages"] for body in llm.bodies if len(body["messages"]) == 4]
    assert len(repair) == 2
    assert repair[0][2] == {"role": "assistant", "content": "Nein."}


def test_each_question_begins_alone(setting: LlmSetting, llm: FakeLlm) -> None:
    """A German and an English page have two questions, and each finds its own cache."""
    source_id = setting.add(12)
    setting.read(source_id, slice(6, 12), language="en", content="A text.")
    setting.compute()
    setting.jobs.stop(1)
    llm.latency = 0.05
    done: Counter[str] = Counter()
    early: list[str] = []
    first: set[str] = set()

    def reply(body: dict[str, Any]) -> Reply:
        done[body["messages"][0]["content"]] += 1
        return Reply('{"f1": "Kurz"}')

    llm.reply = reply
    received = llm._completions

    async def seen(request: Any) -> Any:
        system = (await request.json())["messages"][0]["content"]
        if not done[system]:
            early.append(system)
            first.add(system)
        return await received(request)

    llm._app.routes[0].app = _as_app(seen)  # type: ignore[attr-defined]
    order(setting, source_id)
    setting.work(2)
    assert len(done) == 2
    assert sorted(early) == sorted(first)
    assert llm.most_at_once > 2


def _as_app(function: Any) -> Any:
    from starlette.routing import request_response

    return request_response(function)


# Errors


def test_too_many_calls(setting: LlmSetting, llm: FakeLlm) -> None:
    """The whole profile waits as long as the endpoint says, then goes on with half as many."""
    source_id = setting.add(40)
    order(setting, source_id)
    pauses: list[float] = []

    async def test() -> None:
        async with setting.running():
            await setting.until(lambda: len(llm.bodies) >= 2)
            llm.failures = [failure(429, retry_after="30")]
            await setting.until(lambda: not llm.failures)
            calls, began = len(llm.bodies), setting.time.timestamp()
            await setting.until(lambda: len(llm.bodies) > calls + 8)
            pauses.append(setting.time.timestamp() - began)
            await setting.over()

    run(test)
    assert pauses[0] >= 29
    assert setting.counts() == (40, 0, 0, 0)
    assert setting.job().cost == 40 * ONE


def test_the_pace_of_a_profile() -> None:
    lane = module.Lane(8)
    now = SimulatedTime()()

    def rest() -> float:
        assert lane.rests_until is not None
        return (lane.rests_until - now).total_seconds()

    for number, (limit, wait) in enumerate(((4, 5), (2, 10), (1, 20), (1, 40), (1, 80))):
        lane.slow_down(lane.generation, None, now)
        assert (lane.limit, rest()) == (limit, wait), number
    for _ in range(5):
        lane.slow_down(lane.generation, None, now)
    assert rest() == 300

    # Calls that were in the air slow down nothing again, but a longer wait counts.
    old, lane.limit = lane.generation - 1, 4
    lane.slow_down(old, None, now)
    assert (lane.limit, rest()) == (4, 300)
    lane.slow_down(old, 900, now)
    assert (lane.limit, rest()) == (4, 900)

    for _ in range(19):
        lane.went_well(lane.generation, now)
    assert lane.limit == 4
    lane.went_well(lane.generation, now)
    assert lane.limit == 5
    for _ in range(200):
        lane.went_well(lane.generation, now)
    assert lane.limit == 8
    lane.slow_down(lane.generation, None, now)
    assert lane.limit == 4


def test_a_request_that_is_always_too_large(setting: LlmSetting, llm: FakeLlm) -> None:
    """The record fails after some attempts, and all others are done."""
    source_id = setting.add(5)
    order(setting, source_id)
    usual = llm._answer
    llm._answer = lambda request, body: (  # type: ignore[method-assign]
        failure(429, "rate_limit_exceeded") if page_of(body) == "2" else usual(request, body)
    )
    setting.work()
    assert (setting.job().state, setting.counts()) == ("done", (4, 0, 1, 0))
    assert setting.tasks()[2] == ("failed", "rate_limit")
    assert Counter(setting.asked())["2"] == module.LIMITED_ATTEMPTS


def test_only_429_pauses_the_job(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(5)
    order(setting, source_id)
    llm.failures = [failure(429) for _ in range(500)]
    setting.work()
    assert (setting.job().state, setting.job().reason) == ("paused", "rate_limit")
    assert setting.counts() == (0, 0, 0, 5)
    llm.failures = []
    setting.jobs.resume(1)
    setting.work()
    assert setting.counts() == (5, 0, 0, 0)


def test_three_attempts_after_an_error_of_the_endpoint(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(3)
    order(setting, source_id)
    usual, times = llm._answer, []

    def answer(request: Any, body: dict[str, Any]) -> Any:
        if page_of(body) != "1":
            return usual(request, body)
        times.append(setting.time.timestamp())
        return failure(500)

    llm._answer = answer  # type: ignore[method-assign]
    setting.work()
    assert (setting.job().state, setting.counts()) == ("done", (2, 0, 1, 0))
    assert setting.tasks()[1] == ("failed", "server")
    first, second, third = times
    assert 10 <= second - first < 13
    assert 60 <= third - second < 63


def test_an_endpoint_that_is_gone(setting: LlmSetting, llm: FakeLlm) -> None:
    """Not every record fails: the job waits for a user, and then nothing is missing."""
    source_id = setting.add(6)
    order(setting, source_id)
    llm.die()
    setting.work()
    assert (setting.job().state, setting.job().reason) == ("paused", "unreachable")
    assert setting.counts() == (0, 0, 0, 6)
    llm.revive()
    setting.jobs.resume(1)
    setting.work()
    assert setting.counts() == (6, 0, 0, 0)


@pytest.mark.parametrize(
    ("status", "code", "reason"),
    [
        (401, "invalid_api_key", "auth"),
        (429, "insufficient_quota", "quota"),
        (404, "model_not_found", "not_found"),
        (400, None, "bad_request"),
    ],
)
def test_what_only_a_user_can_solve(
    setting: LlmSetting, llm: FakeLlm, status: int, code: str | None, reason: str
) -> None:
    source_id = setting.add(30)
    order(setting, source_id)
    usual, good = llm._answer, 0 if reason == "bad_request" else 10

    def answer(request: Any, body: dict[str, Any]) -> Any:
        nonlocal good
        if good <= 0:
            return failure(status, code)
        good -= 1
        return usual(request, body)

    llm._answer = answer  # type: ignore[method-assign]
    setting.work()
    job = setting.job()
    assert (job.state, job.reason) == ("paused", reason)
    assert job.done in (0, 10)
    assert (job.failed, job.waiting) == (0, 30 - job.done)
    assert len(llm.bodies) <= 10 + 8

    good = 1000
    setting.jobs.resume(1)
    setting.work()
    assert (setting.job().state, setting.counts()) == ("done", (30, 0, 0, 0))
    assert (setting.job().calls, setting.job().cost) == (30, 30 * ONE)


def test_a_page_that_the_endpoint_does_not_take(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(6)
    order(setting, source_id)
    usual = llm._answer
    llm._answer = lambda request, body: (  # type: ignore[method-assign]
        failure(400, "context_length_exceeded")
        if page_of(body) in ("0", "4")
        else usual(request, body)
    )
    setting.work()
    assert (setting.job().state, setting.counts()) == ("done", (4, 0, 2, 0))
    assert setting.tasks()[0] == ("failed", "too_large")


def test_only_the_record_that_is_too_large_fails(setting: LlmSetting, llm: FakeLlm) -> None:
    refuse(llm, {"0", "1"}, "context_length_exceeded")
    order(setting, setting.add(10))
    setting.work()
    assert (setting.job().state, setting.counts()) == ("done", (8, 0, 2, 0))
    assert setting.tasks()[0] == ("failed", "too_large")
    assert Counter(setting.asked())["0"] == 1
    # Also when there is no other one.
    refuse(llm, {"0"}, "context_length_exceeded")
    order(setting, setting.add(1, name="M"))
    setting.work(2)
    assert (setting.job(2).state, setting.job(2).error) == ("done", "too_large")


@pytest.mark.parametrize("bad", [{"0", "1"}, {"3"}, {"8", "9"}, {"0", "2", "4", "6", "8"}])
def test_pages_that_are_refused_do_not_hold_up_the_others(
    setting: LlmSetting, llm: FakeLlm, bad: set[str]
) -> None:
    refuse(llm, bad)
    order(setting, setting.add(10))
    llm.latency = 0.005
    setting.work()
    assert (setting.job().state, setting.counts()) == ("done", (10 - len(bad), 0, len(bad), 0))
    assert setting.job().error == "bad_request"
    assert max(Counter(setting.asked()).values()) <= 2


def test_three_refusals_pause_and_then_the_others_come_first(
    setting: LlmSetting, llm: FakeLlm
) -> None:
    refuse(llm, {"0", "1", "2"})
    order(setting, setting.add(10))
    setting.work()
    assert (setting.job().state, setting.job().reason) == ("paused", "bad_request")
    assert (setting.counts(), setting.asked()) == ((0, 0, 0, 10), ["0", "1", "2"])
    setting.jobs.resume(1)
    setting.work()
    assert (setting.job().state, setting.counts()) == ("done", (7, 0, 3, 0))
    assert set(setting.asked()[3:10]) == {str(one) for one in range(3, 10)}


@pytest.mark.parametrize("pages", [1, 2])
def test_a_small_job_whose_pages_are_all_refused(
    setting: LlmSetting, llm: FakeLlm, pages: int
) -> None:
    refuse(llm, {"0", "1"})
    order(setting, setting.add(pages))
    setting.work()
    assert (setting.job().state, setting.job().reason) == ("paused", "bad_request")
    assert setting.counts() == (0, 0, 0, pages)
    llm._answer = type(llm)._answer.__get__(llm)  # type: ignore[method-assign]
    setting.jobs.resume(1)
    setting.work()
    assert setting.counts() == (pages, 0, 0, 0)


@pytest.mark.parametrize("problem", ["bad_request", "too_large", "cut_off"])
def test_a_second_question_that_is_refused(
    database: Database, secrets: SecretBox, llm: FakeLlm, problem: str
) -> None:
    """The record has its first part, and the others go on."""
    setting = LlmSetting(database, secrets, llm, SimulatedTime(), WITH_TYPES)
    usual = llm._answer

    def answer(request: Any, body: dict[str, Any]) -> Any:
        if "Tagung" in str(body):
            llm.reply = answered(f1="Tagung" if page_of(body) < "4" else "Ort")
        elif problem == "cut_off":
            llm.reply = lambda _: Reply("{", finish_reason="length")
        else:
            return failure(400, "context_length_exceeded" if problem == "too_large" else None)
        return usual(request, body)

    llm._answer = answer  # type: ignore[method-assign]
    order(setting, setting.add(10))
    setting.work()
    assert (setting.job().state, setting.counts()) == ("done", (10, 0, 0, 0))
    assert setting.tasks()[0] == ("done", problem)
    assert setting.tasks()[9] == ("done", None)
    assert setting.values(1) == {"t": "Titel", "kind": "e"}


@pytest.mark.parametrize(
    "reply", [Reply("{", finish_reason="length"), Reply("Nein."), Reply(refusal="No.")]
)
def test_answers_that_are_all_no_use_pause_the_job(
    setting: LlmSetting, llm: FakeLlm, reply: Reply
) -> None:
    source_id = setting.add(100)
    llm.reply = lambda _: reply
    order(setting, source_id)
    setting.work()
    job = setting.job()
    assert (job.state, job.reason) == ("paused", "useless")
    assert module.USELESS <= job.calls <= module.USELESS + 2 * 8
    assert job.calls == len(llm.bodies)
    llm.reply = answered(f1="Kurz")
    setting.jobs.resume(1)
    setting.work()
    assert setting.job().state == "done"
    assert setting.job().done + setting.job().failed == 100


def test_some_answers_that_are_no_use_pause_nothing(setting: LlmSetting, llm: FakeLlm) -> None:
    llm.reply = lambda body: Reply(
        '{"f1": "Kurz"}', finish_reason="stop" if int(page_of(body)) % 10 == 0 else "length"
    )
    order(setting, setting.add(100))
    setting.work()
    assert (setting.job().state, setting.counts()) == ("done", (10, 0, 90, 0))


def test_an_unreadable_answer_is_not_paid_twice_after_a_pause(
    setting: LlmSetting, llm: FakeLlm
) -> None:
    order(setting, setting.add(1))
    llm.reply = lambda body: Reply("Nein." if len(body["messages"]) == 2 else '{"f1": "Kurz"}')

    async def test() -> None:
        async with setting.running():
            usual = llm._answer
            llm._answer = lambda request, body: (  # type: ignore[method-assign]
                usual(request, body) if len(body["messages"]) == 2 else failure(401)
            )
            await setting.over()
            assert setting.job().reason == "auth"
            llm._answer = usual  # type: ignore[method-assign]
            setting.jobs.resume(1)
            setting.runner.wake()
            await setting.over()

    run(test)
    assert (setting.counts(), setting.job().calls) == ((1, 0, 0, 0), 2)


def test_answers_that_are_no_use_are_paid(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(3)
    ways: dict[str, Any] = {"0": {"refusal": "No."}, "1": {"finish_reason": "length"}, "2": {}}
    llm.reply = lambda body: Reply('{"f1": "Kurz"}', **ways[page_of(body)])
    order(setting, source_id)
    setting.work()
    assert setting.tasks() == [("failed", "refused"), ("failed", "cut_off"), ("done", None)]
    assert (setting.job().calls, setting.job().cost) == (3, 3 * ONE)
    assert setting.job().error == "refused"


@pytest.mark.parametrize("problem", ["no_key", "profile_off", "source_off", "key_unreadable"])
def test_a_profile_that_cannot_be_used(
    setting: LlmSetting, llm: FakeLlm, problem: str, tmp_path: Path
) -> None:
    source_id = setting.add(1)
    order(setting, source_id)
    if problem == "source_off":
        setting.set_source(source_id, llm_enabled=False)
    elif problem == "profile_off":
        setting.profiles.set_enabled(setting.profile_id, False)
    else:
        key = None if problem == "no_key" else "nonsense"
        with setting.database.write() as session:
            session.get_one(LlmProfile, setting.profile_id).api_key = key
    setting.work()
    assert (setting.job().state, setting.job().reason) == ("paused", problem)
    assert llm.bodies == []


def test_another_profile_after_a_wrong_key(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(6)
    wrong = setting.profiles.create(ProfileData("Two", base_url=llm.url), "sk-wrong").id
    setting.set_source(source_id, llm_profile_id=wrong)
    order(setting, source_id)

    async def test() -> None:
        async with setting.running():
            await setting.over()
            assert setting.job().reason == "auth"
            setting.set_source(source_id, llm_profile_id=setting.profile_id)
            setting.jobs.resume(1)
            setting.runner.wake()
            await setting.over()

    run(test)
    assert (setting.job().state, setting.counts()) == ("done", (6, 0, 0, 0))
    assert setting.job().profile_id == setting.profile_id


# The cap


def test_the_cap(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(60)
    llm.latency = 0.01
    order(setting, source_id, cap=20 * ONE)
    setting.work()
    job = setting.job()
    assert (job.state, job.reason) == ("paused", "cap")
    assert job.cost is not None
    assert 15 * ONE <= job.cost <= 20 * ONE
    assert job.cost == job.calls * ONE == len(llm.bodies) * ONE

    # Answers that cost more than all before: at most the open calls go above it.
    llm.reply = lambda _: Reply('{"f1": "Kurz"}', output=3000)
    setting.jobs.resume(1, 40 * ONE)
    setting.work()
    job = setting.job()
    assert (job.state, job.reason) == ("paused", "cap")
    assert job.cost is not None
    assert job.cost <= 40 * ONE + 8 * Decimal("0.00153")

    setting.jobs.resume(1, Decimal(1))
    setting.work()
    assert (setting.job().state, setting.counts()) == ("done", (60, 0, 0, 0))
    assert len(llm.bodies) == 60


def test_the_cap_holds_without_a_word_about_the_usage(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(60)
    llm.latency = 0.01
    llm.reply = lambda _: Reply('{"f1": "Kurz"}', tells_usage=False)
    order(setting, source_id, cap=20 * ONE)
    setting.work()
    job = setting.job()
    assert (job.state, job.reason) == ("paused", "cap")
    assert job.cost is not None
    assert 0 < job.cost <= 20 * ONE


def test_the_cap_counts_nothing_without_prices(
    database: Database, secrets: SecretBox, llm: FakeLlm
) -> None:
    nothing: dict[str, Any] = dict.fromkeys(("price_input", "price_cached", "price_output"))
    setting = LlmSetting(database, secrets, llm, SimulatedTime(), **nothing)
    order(setting, setting.add(5), cap=Decimal("0.000001"))
    setting.work()
    job = setting.job()
    assert (job.state, job.cost, job.tokens_input) == ("done", None, 6000)


def test_a_raise_while_it_works(setting: LlmSetting, llm: FakeLlm) -> None:
    order(setting, setting.add(10), cap=9 * ONE)
    llm.latency = 0.02

    async def test() -> None:
        async with setting.running():
            await setting.until(lambda: len(llm.bodies) >= 1)
            await asyncio.to_thread(setting.jobs.resume, 1, Decimal(1))
            setting.runner.wake()
            await setting.over()

    run(test)
    assert setting.job().state in ("done", "paused")
    if setting.job().state == "paused":  # it was faster than the raise
        assert setting.job().cap == Decimal(1)


# What happens meanwhile


def meanwhile(setting: LlmSetting, action: Callable[[], object]) -> None:
    """Do something while the first call is open."""

    async def test() -> None:
        async with setting.running():
            await setting.until(lambda: setting.fake.bodies)
            await asyncio.to_thread(action)
            await setting.over()

    setting.fake.latency = 1.5
    run(test)


def test_a_page_is_read_again(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(1)
    order(setting, source_id)
    llm.reply = lambda body: Reply(
        json.dumps({"f1": "Neu" if "Neuer Text" in str(body["messages"]) else "Alt"})
    )
    run_id: list[int] = []
    meanwhile(setting, lambda: run_id.append(setting.read(source_id, content="Neuer Text.")))
    setting.work(1, 2)
    assert setting.values()["s"] == "Neu"
    assert len(llm.bodies) == 2
    assert (setting.job(1).cost, setting.job(2).cost) in ((2 * ONE, 0), (ONE, ONE))


def test_a_page_is_read_again_and_is_the_same(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(1)
    order(setting, source_id)
    meanwhile(setting, lambda: setting.read(source_id))
    assert (len(llm.bodies), setting.counts()) == (1, (1, 0, 0, 0))


def test_a_value_is_corrected(setting: LlmSetting) -> None:
    order(setting, setting.add(1))
    meanwhile(setting, lambda: setting.records.set_manual(1, "s", "Von Hand", 1))
    assert setting.values()["s"] == "Von Hand"
    setting.records.clear_manual(1, "s")
    assert setting.values()["s"] == "Kurz"


def test_a_source_is_removed(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id, other = setting.add(3), setting.add(2, name="M")
    order(setting, source_id)

    def remove() -> None:
        setting.sources.remove(source_id, 1)
        order(setting, other)

    async def test() -> None:
        async with setting.running():
            await setting.until(lambda: llm.bodies)
            await asyncio.to_thread(remove)
            await setting.over(2)

    llm.latency = 1
    run(test)
    assert setting.job(2).state == "done"
    assert len(setting.answers()) == 2


def test_a_user_stops(setting: LlmSetting, llm: FakeLlm) -> None:
    """The answers of open calls are paid, so they are kept."""
    order(setting, setting.add(30))

    async def test() -> None:
        async with setting.running():
            await setting.until(lambda: len(llm.bodies) >= 5)
            await asyncio.to_thread(setting.jobs.stop, 1)
            setting.runner.wake()
            await setting.until(lambda: setting.job().calls == len(llm.bodies))
            seen = len(llm.bodies)
            await asyncio.sleep(1)
            assert len(llm.bodies) == seen

    llm.latency = 0.5
    run(test)
    job = setting.job()
    assert (job.state, job.done) == ("stopped", len(llm.bodies))
    assert len(setting.answers()) == job.done < 30
    assert job.cost == job.done * ONE


def test_the_container_stops(database: Database, secrets: SecretBox, llm: FakeLlm) -> None:
    """With 8 calls open that take a minute. Only these are asked again."""
    setting = LlmSetting(database, secrets, llm, FastTime(1))
    order(setting, setting.add(30))
    took: list[float] = []

    answered_ones: list[int] = []

    def reply(_: dict[str, Any]) -> Reply:
        answered_ones.append(1)
        if len(answered_ones) == 9:
            llm.latency = 60
        return Reply('{"f1": "Kurz"}')

    llm.reply = reply

    async def test() -> None:
        async with setting.running():
            await setting.until(lambda: llm.latency == 60 and llm._at_once == 8)
            await setting.until(lambda: setting.job().done >= 9)
            began = time.monotonic()
            await setting.runner.stop()
            took.append(time.monotonic() - began)

    run(test)
    assert took[0] < 10  # not until the answers are here
    job = setting.job()
    assert (job.state, job.waiting) == ("active", 30 - job.done)
    assert {state for state, _ in setting.tasks()} == {"done", "waiting"}
    llm.latency, llm.reply = 0, answered(f1="Kurz")
    setting.work()
    assert setting.counts() == (30, 0, 0, 0)
    assert setting.job().cost == 30 * ONE
    again = Counter(setting.asked())
    assert sum(again.values()) <= 30 + 8


def test_an_answer_that_has_just_come_is_kept(
    setting: LlmSetting, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    order(setting, setting.add(1))
    settle = module.LlmRunner._settle

    def slow(self: Any, *given: Any) -> Any:
        time.sleep(0.5)
        return settle(self, *given)

    monkeypatch.setattr(module.LlmRunner, "_settle", slow)

    async def test() -> None:
        async with setting.running():
            await setting.until(lambda: setting.runner._unsettled or setting.runner._settling)

    run(test)
    assert setting.job().done == 1


def test_a_locked_database_loses_no_answer(
    setting: LlmSetting, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.exc import OperationalError

    order(setting, setting.add(12))
    settle, broken = module.LlmRunner._settle, [2]

    def locked(self: Any, *given: Any) -> Any:
        if len(llm.bodies) > 3 and broken[0]:
            broken[0] -= 1
            raise OperationalError("", None, Exception("locked"))
        return settle(self, *given)

    monkeypatch.setattr(module.LlmRunner, "_settle", locked)
    setting.work()
    assert broken == [0]
    assert (setting.counts(), len(llm.bodies)) == ((12, 0, 0, 0), 12)


def test_nothing_is_asked_while_the_disk_is_full(setting: LlmSetting, llm: FakeLlm) -> None:
    order(setting, setting.add(12))
    setting.has_room = lambda: False

    async def test() -> None:
        async with setting.running():
            await setting.time.sleep(300)
            assert llm.bodies == []
            assert setting.counts() == (0, 0, 0, 12)
            setting.has_room = lambda: True
            await setting.until(lambda: setting.job().state == "done")

    asyncio.run(asyncio.wait_for(test(), WHOLE))
    assert (setting.counts(), len(llm.bodies)) == ((12, 0, 0, 0), 12)


def test_a_disk_that_becomes_full_loses_no_answer(
    database: Database, secrets: SecretBox, llm: FakeLlm
) -> None:
    """What was on its way is paid. It waits here, and nothing more is asked."""
    # One call a second: the clock stands still during a call, and what is stored needs it.
    setting = LlmSetting(database, secrets, llm, SimulatedTime(), requests_per_minute=60)
    order(setting, setting.add(60))
    disk = DiskOfDatabase(database)
    llm.reply = answered(f1="Kurz " * 5_000)

    async def test() -> None:
        async with setting.running():
            await setting.until(lambda: llm.bodies)
            disk.full = True
            await setting.time.sleep(300)
            asked = len(llm.bodies)
            assert asked < 60
            await setting.time.sleep(300)
            assert len(llm.bodies) == asked
            disk.full = False
            await setting.until(lambda: setting.job().state == "done")

    asyncio.run(asyncio.wait_for(test(), WHOLE))
    assert (setting.counts(), len(llm.bodies)) == ((60, 0, 0, 0), 60)


def test_a_record_that_breaks_the_question(
    setting: LlmSetting, monkeypatch: pytest.MonkeyPatch
) -> None:
    order(setting, setting.add(3))
    usual = Planner.plan

    def broken(self: Any, reading: Any, *given: Any) -> Any:
        if reading.record_id == 2:
            raise RuntimeError("no")
        return usual(self, reading, *given)

    monkeypatch.setattr(Planner, "plan", broken)
    setting.work()
    assert setting.tasks() == [("done", None), ("failed", "internal_error"), ("done", None)]


def test_an_answer_that_cannot_be_stored(
    setting: LlmSetting, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is paid, its record fails, and all others go on."""
    order(setting, setting.add(12))
    keep = module.LlmRunner._keep

    def broken(self: Any, session: Any, one: Any, call: Any) -> bool:
        if call.record_id == 2:
            raise OverflowError("too large")
        return keep(self, session, one, call)

    monkeypatch.setattr(module.LlmRunner, "_keep", broken)
    setting.work()
    assert (setting.job().state, setting.counts()) == ("done", (11, 0, 1, 0))
    assert setting.tasks()[1] == ("failed", "internal_error")
    assert (setting.job().calls, len(llm.bodies)) == (12, 12)


def test_a_record_that_cannot_even_fail_is_asked_once(
    setting: LlmSetting, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    order(setting, setting.add(5))
    store = module.LlmRunner._store

    def broken(self: Any, session: Any, one: Any) -> Any:
        if one.result.call and one.result.call.record_id == 2:
            raise ValueError("no")
        return store(self, session, one)

    monkeypatch.setattr(module.LlmRunner, "_store", broken)

    async def test() -> None:
        async with setting.running():
            await setting.over()

    run(test)
    assert (setting.job().reason, setting.counts()) == ("internal_error", (4, 0, 0, 1))
    assert Counter(setting.asked())["2"] == Counter(setting.asked())["1"] == 1


def test_a_profile_without_a_client(
    setting: LlmSetting, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id, other = setting.add(2), setting.add(2, name="M")
    wrong = setting.profiles.create(ProfileData("Two", base_url=llm.url), llm.key).id
    setting.set_source(source_id, llm_profile_id=wrong)
    order(setting, source_id)
    order(setting, other)
    new_runner = setting.new_runner

    def with_broken_client() -> module.LlmRunner:
        runner = new_runner()
        factory = runner._client_factory

        def broken(profile: Any) -> Any:
            if profile.id == wrong:
                raise ValueError("no")
            return factory(profile)

        runner._client_factory = broken
        return runner

    monkeypatch.setattr(setting, "new_runner", with_broken_client)
    setting.work(1, 2)
    assert (setting.job(1).reason, setting.job(2).state) == ("internal_error", "done")


def test_a_strange_endpoint_stops_nobody(setting: LlmSetting, llm: FakeLlm) -> None:
    body = {
        "choices": [{"message": {"content": '{"f1": "K\\ud800"}'}, "finish_reason": "stop"}],
        "model": "x\ud800",
        "usage": {"prompt_tokens": 10**20, "completion_tokens": 1},
    }
    llm._answer = lambda *_: Response(  # type: ignore[method-assign]
        json.dumps(body), media_type="application/json"
    )
    order(setting, setting.add(3))
    setting.work()
    assert (setting.job().state, setting.counts(), len(llm.bodies)) == ("done", (3, 0, 0, 0), 3)


@pytest.mark.parametrize("where", ["recipe", "read_records"])
def test_a_source_or_record_that_cannot_be_read(
    setting: LlmSetting, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    first, second = setting.add(3), setting.add(3, name="M")
    order(setting, first)
    order(setting, second)
    if where == "recipe":
        recipe = type(setting.metadata).recipe

        def broken_recipe(self: Any, session: Any, source: Source) -> Any:
            if source.id == first and not isinstance(session, str) and "llm" in _thread():
                raise ValueError("no")
            return recipe(self, session, source)

        monkeypatch.setattr(type(setting.metadata), "recipe", broken_recipe)
    else:
        read_records = plan.read_records

        def broken_records(session: Any, recipe: Any, ids: Any) -> Any:
            if 2 in ids:
                raise ValueError("no")
            return read_records(session, recipe, ids)

        monkeypatch.setattr(module, "read_records", broken_records)
    setting.work(1, 2)
    assert (setting.job(2).state, setting.counts(2)) == ("done", (3, 0, 0, 0))
    if where == "recipe":
        assert (setting.job(1).state, setting.job(1).reason) == ("paused", "internal_error")
    else:
        assert (setting.job(1).state, setting.counts(1)) == ("done", (2, 0, 1, 0))


def _thread() -> str:
    return threading.current_thread().name


# Several jobs


def test_two_sources_share_a_profile(setting: LlmSetting, llm: FakeLlm) -> None:
    first, second = setting.add(60), setting.add(20, name="M")
    order(setting, first)
    order(setting, second)
    llm.latency = 0.01
    setting.work(1, 2)
    hosts = ["m.example" in str(body["messages"][1]) for body in llm.bodies]
    assert sum(hosts[:44]) >= 18  # the small one is done after about 40 calls
    assert llm.most_at_once <= 8


def test_a_paused_job_does_not_hold_up_another(setting: LlmSetting, llm: FakeLlm) -> None:
    first, second = setting.add(10), setting.add(10, name="M")
    order(setting, first, cap=Decimal("0.0000001"))
    order(setting, second)
    setting.work(1, 2)
    assert (setting.job(1).reason, setting.job(2).state) == ("cap", "done")


def test_two_jobs_with_the_same_records(setting: LlmSetting, llm: FakeLlm) -> None:
    source_id = setting.add(8)
    setting.read(source_id, content="Neu.")
    setting.compute()
    order(setting, source_id)
    llm.latency = 0.02
    setting.work(1, 2)
    assert len(llm.bodies) == 8


def test_requests_per_minute(database: Database, secrets: SecretBox, llm: FakeLlm) -> None:
    setting = LlmSetting(database, secrets, llm, SimulatedTime(), requests_per_minute=30)
    order(setting, setting.add(20))
    times: list[float] = []

    def reply(body: dict[str, Any]) -> Reply:
        times.append(setting.time.timestamp())
        return Reply('{"f1": "Kurz"}')

    llm.reply = reply
    setting.work()
    assert times[-1] - times[0] >= 19 * 2 - 1
    assert times[-1] - times[0] < 80


# The rest


def test_the_metrics(setting: LlmSetting, llm: FakeLlm) -> None:
    def value(name: str, **labels: str) -> float:
        return REGISTRY.get_sample_value(name, labels) or 0

    def values() -> list[float]:
        return [
            value("harvester_llm_calls_total", result="done"),
            value("harvester_llm_calls_total", result="server"),
            value("harvester_llm_tokens_total", kind="input"),
            value("harvester_llm_tokens_total", kind="cached"),
            value("harvester_llm_tokens_total", kind="output"),
            value("harvester_llm_cost_usd_total"),
        ]

    before = values()
    llm.failures = [failure(500)]
    order(setting, setting.add(2))
    setting.work()
    grown = [after - one for after, one in zip(values(), before, strict=True)]
    assert grown == pytest.approx([2, 1, 2400, 2000, 60, float(2 * ONE)])


def test_no_log_line_has_a_text_or_the_key(setting: LlmSetting, llm: FakeLlm) -> None:
    llm.failures = [failure(500, message="Ganz geheim"), failure(400, message="Ganz geheim")]
    llm.reply = answered(f1="Ganz geheim")
    source_id = setting.add(2, content="Ganz geheim.")
    with capture_logs() as logs:
        order(setting, source_id)
        setting.work()
    assert logs
    assert "geheim" not in str(logs)
    assert llm.key not in str(logs)


def test_healthy(setting: LlmSetting) -> None:
    assert not setting.runner.healthy

    async def test() -> None:
        async with setting.running():
            await setting.until(lambda: setting.runner.healthy)
        assert not setting.runner.healthy

    run(test)


def answer_all(setting: LlmSetting, source_id: int) -> None:
    """Store the answers without the calls."""
    planner, profile = Planner(), setting.profiles.get(setting.profile_id)
    values = {"question_hash": "q", "answer": {}, "model": "m", "set_id": 1, "set_version": 1}
    values |= dict.fromkeys(("tokens_input", "tokens_cached", "tokens_output"), 1)
    with setting.database.write() as session:
        recipe = setting.metadata.recipe(session, session.get_one(Source, source_id))
        for one in plan.read_records(session, recipe, setting.record_ids(source_id)):
            ask = planner.plan(one, recipe, profile)
            assert isinstance(ask, plan.Ask)
            known = {"request_hash": ask.request_hash, "content_hash": one.content_hash}
            row = {"record_id": one.record_id, "stage": "base", "at": setting.time()}
            session.add(LlmAnswer(**row, **known, **values))


@pytest.mark.xdist_group("measured")
def test_records_that_need_no_call_go_fast(
    database: Database, secrets: SecretBox, llm: FakeLlm
) -> None:
    """All have their answer already, as with a second "Neu berechnen"."""
    setting = LlmSetting(database, secrets, llm, FastTime(1), calls_at_once=1)
    source_id = setting.add(4000, content="Wort " * 300)
    answer_all(setting, source_id)
    setting.compute()
    took: list[float] = []

    async def test() -> None:
        async with setting.running():
            await asyncio.to_thread(order, setting, source_id)
            began, worked = time.monotonic(), time.process_time()
            await setting.over()
            took.extend((time.monotonic() - began, time.process_time() - worked))

    run(test)
    print(f"{4000 / took[0]:.0f} records a second, {took[1]:.1f} s of work")
    assert setting.counts() == (0, 4000, 0, 0)
    assert llm.bodies == []
    assert took[1] < 4
    assert took[0] < 20  # and it does not wait between them


@pytest.mark.xdist_group("measured")
def test_1000_records_while_a_harvest_writes(
    database: Database, secrets: SecretBox, llm: FakeLlm
) -> None:
    setting = LlmSetting(database, secrets, llm, FastTime(1))
    source_id, other = setting.add(1000, content="Wort " * 1000), setting.add(20, name="M")
    setting.set_source(other, llm_enabled=False)
    llm.latency = 0.05
    waits: list[float] = []
    took: list[float] = []

    async def harvest() -> None:
        for number in range(100_000):
            began = time.monotonic()
            await asyncio.to_thread(setting.read, other, slice(0, 5), content=f"Text {number}")
            waits.append(time.monotonic() - began)
            await asyncio.sleep(0.05)

    async def test() -> None:
        async with setting.running():
            writing = asyncio.create_task(harvest())
            began = time.monotonic()
            await asyncio.to_thread(order, setting, source_id)
            await setting.over()
            took.append(time.monotonic() - began)
            writing.cancel()

    run(test)
    print(f"{took[0]:.1f} s; a result waits {max(waits):.2f} s at most, {len(waits)} times")
    assert setting.counts() == (1000, 0, 0, 0)
    assert setting.job().cost == 1000 * ONE
    assert took[0] < 40  # one after the other, the answers alone take 50 seconds
    assert in_turns(waits, took[0])


def test_the_real_process(
    database: Database, secrets: SecretBox, llm: FakeLlm, tmp_path: Path
) -> None:
    """It asks, ends in time with calls open, and goes on after the next start."""
    setting = LlmSetting(database, secrets, llm, FastTime(1))
    order(setting, setting.add(20))
    env = environment(DATA_DIR=str(tmp_path), SHUTDOWN_DRAIN_SECONDS="0")
    given: list[int] = []

    def reply(_: dict[str, Any]) -> Reply:
        given.append(1)
        if len(given) == 9:
            llm.latency = 2 * WAIT
        return Reply('{"f1": "Kurz"}')

    usual, llm.reply = llm.reply, reply
    with (tmp_path / "log").open("w") as log:
        with running(env, log) as process:
            wait_for(env["INTERNAL_PORT"], "/ready", 200)
            deadline = time.monotonic() + WAIT
            while setting.job().done < 9 or llm._at_once < 8:
                assert time.monotonic() < deadline
                time.sleep(0.05)
            began = time.monotonic()
            os.kill(process.pid, signal.SIGTERM)
            assert process.wait(WAIT) == 0
            assert time.monotonic() - began < 20
        llm.latency, llm.reply = 0, usual
        with running(env, log):
            wait_for(env["INTERNAL_PORT"], "/ready", 200)
            deadline = time.monotonic() + WAIT
            while setting.job().state != "done":
                assert time.monotonic() < deadline
                assert status_of(env["INTERNAL_PORT"], "/ready") == 200
                time.sleep(0.05)
    assert setting.counts() == (20, 0, 0, 0)
    with database.read() as session:
        assert len(session.scalars(select(LlmAnswer)).all()) == 20
        assert {one.state for one in session.scalars(select(LlmTask))} == {"done"}
        assert session.scalars(select(Source.llm_enabled)).all() == [True]
    assert FIELDS["fields"] == [TITLE, SHORT]
