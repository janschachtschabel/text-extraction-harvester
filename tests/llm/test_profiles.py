"""The profiles of the language models."""

import asyncio
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import structlog
from sqlalchemy import update

from conftest import Clock, in_parallel
from fakes.llm import FakeLlm, Reply, failure
from harvester.db import Database
from harvester.llm import profiles as module
from harvester.llm.errors import (
    CheckProblem,
    LlmInputError,
    ProfileInUseError,
    ProfileNotFoundError,
)
from harvester.llm.models import LlmJob, LlmProfile, LlmUsage
from harvester.llm.profiles import (
    CheckResult,
    ProfileData,
    ProfileService,
    Spent,
    check,
    forget_keys,
    stores_keys,
)
from harvester.secrets import SecretBox, SecretUnreadableError
from harvester.sources.models import Source

KEY = "sk-secret-4711"
GOOD = CheckResult(mode="schema", seconds=0.8)


@pytest.fixture
def profiles(database: Database, secrets: SecretBox, clock: Clock) -> ProfileService:
    return ProfileService(database, secrets, clock)


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm(key=KEY) as fake:
        yield fake


def data(name: str = "One", **changes: Any) -> ProfileData:
    return replace(ProfileData(name=name), **changes)


def add_source(database: Database, clock: Clock, **values: Any) -> Source:
    with database.write() as session:
        source = Source(
            name="S",
            kind="website",
            overview_urls=[],
            max_pages=1,
            depth=1,
            scope="host",
            mode="auto",
            format="markdown",
            languages=[],
            contract=False,
            pages_per_minute=1,
            pages_at_once=1,
            created_at=clock(),
            updated_at=clock(),
            **values,
        )
        session.add(source)
    return source


def chosen(profiles: ProfileService, database: Database, source: Source) -> str | None:
    with database.read() as session:
        found = profiles.for_metadata(session, source)
    return None if found is None else found.name


# The rules


def test_the_first_profile_needs_only_a_key(profiles: ProfileService) -> None:
    view = profiles.create(data(), KEY)

    assert (view.base_url, view.model) == ("https://api.openai.com/v1", "gpt-6-luna")
    assert (view.reasoning_effort, view.calls_at_once, view.text_tokens) == ("none", 8, 8000)
    assert (view.price_input, view.price_cached, view.price_output) == (
        Decimal("0.1"),
        Decimal("0.01"),
        Decimal("0.5"),
    )
    assert (view.enabled, view.for_metadata, view.for_chat) == (True, True, True)
    assert (view.has_key, view.state, view.host) == (True, "unchecked", "api.openai.com")
    assert profiles.list() == [view]
    assert profiles.view(view.id) == view
    used = profiles.get(view.id)
    assert used.key == KEY
    assert used.price_cached == Decimal("0.01")
    assert KEY not in repr(used) + repr(view)


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"name": " "}, "name_invalid"),
        ({"name": "a\nb"}, "name_invalid"),
        ({"base_url": "api.openai.com"}, "url_scheme"),
        ({"base_url": "https://u:p@a.example"}, "url_credentials"),
        ({"model": ""}, "model_invalid"),
        ({"model": "a b"}, "model_invalid"),
        ({"model": "m" * 201}, "model_invalid"),
        ({"calls_at_once": 0}, "calls_range"),
        ({"calls_at_once": 65}, "calls_range"),
        ({"requests_per_minute": 0}, "requests_range"),
        ({"text_tokens": 499}, "tokens_range"),
        ({"text_tokens": 200_001}, "tokens_range"),
        ({"price_input": Decimal(-1)}, "price_input_invalid"),
        ({"price_cached": Decimal("NaN")}, "price_cached_invalid"),
        ({"price_output": Decimal(10_001)}, "price_output_invalid"),
        ({"price_input": None}, "price_input_missing"),
        ({"price_output": None}, "price_output_missing"),
    ],
)
def test_values_that_are_not_possible(
    profiles: ProfileService, changes: dict[str, Any], problem: str
) -> None:
    with pytest.raises(LlmInputError) as caught:
        profiles.create(data(**changes), KEY)
    assert caught.value.problem == problem
    assert profiles.list() == []


def test_the_address_keeps_its_version(profiles: ProfileService) -> None:
    for number, raw in enumerate(
        ("https://A.example/v1/", "https://a.example/v1/chat/completions", "https://a.example/v1")
    ):
        view = profiles.create(data(str(number), base_url=raw), KEY)
        assert view.base_url == "https://a.example/v1"


def test_no_prices_at_all_are_fine(profiles: ProfileService) -> None:
    none: dict[str, Any] = {"price_input": None, "price_cached": None, "price_output": None}
    assert profiles.create(data(**none), KEY).price_input is None


def test_a_key(profiles: ProfileService) -> None:
    with pytest.raises(LlmInputError, match="key_invalid"):
        profiles.create(data(), "with space")
    view = profiles.create(data(), " ")
    assert (view.has_key, view.state) == (False, "no_key")
    with pytest.raises(LlmInputError, match="key_missing"):
        profiles.get(view.id)
    # Without a key there is nothing that could go to a wrong address.
    profiles.update(view.id, data(base_url="https://b.example/v1"))
    profiles.update(view.id, data(base_url="https://b.example/v1"), KEY)
    assert profiles.get(view.id).key == KEY


def test_a_name_is_there_once(profiles: ProfileService) -> None:
    first = profiles.create(data(), KEY)
    second = profiles.create(data("Two"), KEY)
    for call in (
        lambda: profiles.create(data("ONE"), KEY),
        lambda: profiles.update(second.id, data("one")),
    ):
        with pytest.raises(LlmInputError, match="name_taken"):
            call()
    profiles.update(first.id, data("ONE"))


def test_the_stored_key_goes_to_no_other_address(profiles: ProfileService) -> None:
    view = profiles.create(data(), KEY)
    moved = data(base_url="https://elsewhere.example/v1")

    for call in (
        lambda: profiles.update(view.id, moved),
        lambda: profiles.draft(moved, "", view.id),
    ):
        with pytest.raises(LlmInputError, match="key_missing"):
            call()

    assert profiles.draft(data(model="other"), "", view.id).key == KEY
    profiles.update(view.id, moved, "sk-new")
    assert profiles.get(view.id).key == "sk-new"


def test_what_a_check_found_out_counts_for_what_was_checked(
    profiles: ProfileService, clock: Clock
) -> None:
    view = profiles.create(data(), KEY)
    used = profiles.get(view.id)
    result = CheckResult(mode="json", seconds=1.5, sends_effort=False, limit_name="max_tokens")
    assert profiles.record_check(view.id, result, used)

    view = profiles.view(view.id)
    assert (view.state, view.check, view.checked_at) == ("ready", result, clock())
    known = profiles.get(view.id)
    assert (known.mode, known.sends_effort, known.limit_name) == ("json", False, "max_tokens")

    profiles.update(view.id, data(calls_at_once=2, price_input=Decimal(3)))
    assert profiles.view(view.id).state == "ready"
    for change, key in (
        (data(model="x"), ""),
        (data(model="x", reasoning_effort="low"), ""),
        (data(model="x", reasoning_effort="low"), "sk-another"),
    ):
        profiles.record_check(view.id, result, profiles.get(view.id))
        profiles.update(view.id, change, key)
        assert profiles.view(view.id).state == "unchecked"
        assert profiles.get(view.id).mode is None
    # A late result of a check from before the change.
    assert not profiles.record_check(view.id, result, used)
    assert profiles.view(view.id).state == "unchecked"


def test_a_failed_check_keeps_the_mode_that_worked(profiles: ProfileService) -> None:
    """The endpoint may be down for a moment."""
    view = profiles.create(data(), KEY)
    used = profiles.get(view.id)
    found = CheckResult(mode="plain", limit_name="max_tokens", seconds=1)
    profiles.record_check(view.id, found, used)
    profiles.record_check(view.id, CheckResult(problem="server"), used)

    assert profiles.view(view.id).state == "faulty"
    known = profiles.get(view.id)
    assert (known.mode, known.limit_name) == ("plain", "max_tokens")


def test_which_profile_a_source_uses(
    profiles: ProfileService, database: Database, clock: Clock
) -> None:
    source = add_source(database, clock)
    assert chosen(profiles, database, source) is None
    one = profiles.create(data(), KEY)
    two = profiles.create(data("Two"), KEY)
    assert (two.for_metadata, two.for_chat) == (False, False)
    own = add_source(database, clock, llm_profile_id=two.id)
    assert chosen(profiles, database, source) == "One"
    assert chosen(profiles, database, own) == "Two"

    profiles.use_for(two.id, "metadata")
    assert chosen(profiles, database, source) == "Two"
    assert [(v.name, v.for_metadata, v.for_chat) for v in profiles.list()] == [
        ("One", False, True),
        ("Two", True, False),
    ]

    # Another one would not be what the user has chosen.
    profiles.set_enabled(two.id, False)
    assert profiles.view(two.id).state == "off"
    assert chosen(profiles, database, source) is None
    assert chosen(profiles, database, own) is None
    profiles.set_enabled(two.id, True)
    with database.write() as session:
        session.execute(update(LlmProfile).values(api_key="broken"))
    assert chosen(profiles, database, own) is None
    with pytest.raises(SecretUnreadableError):
        profiles.get(one.id)


def test_two_become_the_first_at_once(profiles: ProfileService) -> None:
    in_parallel([lambda n=n: profiles.create(data(str(n)), KEY) for n in range(4)])  # type: ignore[misc]
    assert sum(view.for_metadata for view in profiles.list()) == 1


def add_job(database: Database, clock: Clock, source: Source, **values: Any) -> None:
    with database.write() as session:
        session.add(LlmJob(source_id=source.id, kind="run", created_at=clock(), **values))


def test_remove(profiles: ProfileService, database: Database, clock: Clock) -> None:
    one, two = profiles.create(data(), KEY), profiles.create(data("Two"), KEY)
    source = add_source(database, clock, llm_profile_id=one.id)
    with pytest.raises(ProfileInUseError) as caught:
        profiles.remove(one.id)
    assert caught.value.by == "source"

    add_job(database, clock, source, profile_id=two.id, state="paused")
    with pytest.raises(ProfileInUseError) as caught:
        profiles.remove(two.id)
    assert caught.value.by == "job"
    with database.write() as session:
        session.execute(update(LlmJob).values(state="stopped"))
    profiles.remove(two.id)

    assert [view.name for view in profiles.list()] == ["One"]
    with database.read() as session:
        assert session.get_one(LlmJob, 1).profile_id is None


def test_a_profile_that_does_not_exist(profiles: ProfileService) -> None:
    for call in (
        lambda: profiles.view(7),
        lambda: profiles.get(7),
        lambda: profiles.update(7, data()),
        lambda: profiles.remove(7),
        lambda: profiles.set_enabled(7, True),
        lambda: profiles.use_for(7, "chat"),
    ):
        with pytest.raises(ProfileNotFoundError):
            call()


def test_what_it_cost_this_month(
    profiles: ProfileService, database: Database, clock: Clock
) -> None:
    one, two = profiles.create(data(), KEY), profiles.create(data("Two"), KEY)
    source = add_source(database, clock)
    assert profiles.spent_this_month() == {}
    used = {"tokens_input": 100, "tokens_output": 10}
    clock.advance(days=-24)  # the last of November
    add_job(database, clock, source, profile_id=one.id, done=9, cost=Decimal(9), **used)
    clock.advance(days=24)
    for cost in ("0.1", "0.2"):
        add_job(database, clock, source, profile_id=one.id, done=3, cost=Decimal(cost), **used)
    add_job(database, clock, source, profile_id=two.id, done=1, cost=None, **used)

    for days, price, profile in ((-24, 5, one), (0, 1, one), (0, None, two)):
        with database.write() as session:
            session.add(
                LlmUsage(
                    **{"profile_id": profile.id, "purpose": "chat", "tokens_cached": 0},
                    **{"cost": None if price is None else Decimal(price), **used},
                    at=clock() + timedelta(days=days),
                )
            )

    spent = profiles.spent_this_month()
    assert round(spent[one.id].cost, 10) == Decimal("1.3")
    assert replace(spent[one.id], cost=Decimal(0)) == Spent(6, 300, 30, Decimal(0), False)
    assert spent[two.id] == Spent(1, 200, 20, Decimal(0), True)


def test_the_keys_as_a_whole(profiles: ProfileService, database: Database, tmp_path: Path) -> None:
    profiles.create(data("Empty"))
    assert not stores_keys(database)
    view = profiles.create(data(), KEY)
    assert stores_keys(database)
    for file in tmp_path.glob("harvester.db*"):
        assert KEY.encode() not in file.read_bytes()

    assert forget_keys(database) == 1
    assert not stores_keys(database)
    assert profiles.view(view.id).state == "no_key"


def test_nothing_secret_is_logged(profiles: ProfileService) -> None:
    with structlog.testing.capture_logs() as lines:
        view = profiles.create(data(), KEY)
        profiles.update(view.id, data(model="x"), KEY)
        profiles.set_enabled(view.id, False)
        profiles.use_for(view.id, "metadata")
        profiles.record_check(view.id, GOOD, profiles.get(view.id))
        profiles.remove(view.id)
    assert len(lines) >= 5
    assert KEY not in json.dumps(lines)


# The check


def run_check(profiles: ProfileService, llm: FakeLlm, **changes: Any) -> CheckResult:
    draft = profiles.draft(data(**{"base_url": llm.url} | changes), KEY)
    return asyncio.run(check(draft))


def test_a_check_of_openai(profiles: ProfileService, llm: FakeLlm) -> None:
    result = run_check(profiles, llm)

    assert (result.problem, result.mode, result.sends_effort) == (None, "schema", True)
    assert result.limit_name == "max_completion_tokens"
    assert result.seconds is not None
    assert 0 <= result.seconds < 60
    assert result.tools == "native"
    first, second = llm.bodies
    assert "tools" not in first
    assert "response_format" not in second


@pytest.mark.parametrize("names_it", [True, False])
@pytest.mark.parametrize(
    ("refused", "expected"),
    [
        ({"json_schema"}, ("json", True, "max_completion_tokens")),
        ({"json_schema", "json_object"}, ("plain", True, "max_completion_tokens")),
        ({"response_format"}, ("plain", True, "max_completion_tokens")),
        ({"reasoning_effort"}, ("schema", False, "max_completion_tokens")),
        ({"max_completion_tokens"}, ("schema", True, "max_tokens")),
        (
            {"json_schema", "reasoning_effort", "max_completion_tokens"},
            ("json", False, "max_tokens"),
        ),
    ],
)
def test_a_check_of_an_older_server(
    profiles: ProfileService,
    llm: FakeLlm,
    refused: set[str],
    expected: tuple[str, bool, str],
    names_it: bool,
) -> None:
    llm.refused, llm.names_it = refused, names_it

    result = run_check(profiles, llm)

    assert result.problem is None
    assert (result.mode, result.sends_effort, result.limit_name) == expected
    if names_it:
        assert len(llm.bodies) <= 4 + 1  # and the one about the tools


def test_a_server_that_ignores_what_it_does_not_know(
    profiles: ProfileService, llm: FakeLlm
) -> None:
    """It answers, so only the form of the answer tells."""
    llm.ignored = {"json_schema"}
    assert run_check(profiles, llm).mode == "json"
    llm.ignored = {"json_schema", "json_object"}
    assert run_check(profiles, llm).mode == "plain"
    llm.ignored |= {"text"}
    assert run_check(profiles, llm) == CheckResult(problem="no_json")


def test_a_model_that_thinks_aloud(profiles: ProfileService, llm: FakeLlm) -> None:
    answer = json.dumps({"capital": "Paris", "country": "France"})
    llm.refused = {"response_format"}
    llm.reply = lambda _: Reply(f"<think>Is it {{Lyon}}?</think>\n{answer}")
    assert run_check(profiles, llm).mode == "plain"


@pytest.mark.parametrize(
    ("status", "code", "problem", "calls"),
    [
        (401, None, "auth", 1),
        (429, "insufficient_quota", "quota", 1),
        (429, None, "rate_limit", 1),
        (404, None, "not_found", 1),
        (400, None, "bad_request", 12),
        (500, None, "server", 3),  # some fail like this at a schema that they do not know
    ],
)
def test_a_check_that_fails(
    profiles: ProfileService,
    llm: FakeLlm,
    status: int,
    code: str | None,
    problem: CheckProblem,
    calls: int,
) -> None:
    llm.failures = [failure(status, code) for _ in range(20)]
    assert run_check(profiles, llm) == CheckResult(problem=problem)
    assert len(llm.bodies) == calls


def test_a_check_with_a_nested_answer(profiles: ProfileService, llm: FakeLlm) -> None:
    llm.reply = lambda _: Reply('{"capital": ' + "[" * 50_000 + "}")
    assert run_check(profiles, llm).problem == "no_json"


def weather(**arguments: Any) -> dict[str, Any]:
    return {"name": "weather", "arguments": json.dumps(arguments)}


def test_check_finds_tools(profiles: ProfileService, llm: FakeLlm) -> None:
    assert run_check(profiles, llm).tools == "native"
    llm.refused = {"tools"}
    for names_it in (True, False):
        llm.names_it = names_it
        found = run_check(profiles, llm)
        assert (found.problem, found.mode, found.tools) == (None, "schema", "steps")
    llm.refused, llm.ignored = set(), {"tools"}
    found = run_check(profiles, llm)
    assert (found.problem, found.tools) == (None, "steps")


@pytest.mark.parametrize(
    "functions",
    [
        [{"name": "other", "arguments": '{"city": "Paris"}'}],
        [weather(town="Paris")],
        [weather(city=3)],
        [{"name": "weather", "arguments": "Paris"}],
        [{"name": "weather", "arguments": "[" * 50_000}],
        [weather(city="Paris"), weather(city="Lyon")],
    ],
)
def test_a_call_that_does_not_fit_is_none(
    profiles: ProfileService, llm: FakeLlm, functions: list[dict[str, Any]]
) -> None:
    capital = Reply(json.dumps({"capital": "Paris", "country": "France"}))
    calls = tuple({"type": "function", "function": one} for one in functions)
    llm.reply = lambda body: Reply(tool_calls=calls) if "tools" in body else capital
    assert run_check(profiles, llm).tools == "steps"


@pytest.mark.parametrize("status", [429, 500, 503, 504])
def test_trouble_that_passes_says_nothing_about_tools(
    profiles: ProfileService, llm: FakeLlm, status: int
) -> None:
    def fails_later(_: dict[str, Any]) -> Reply:
        llm.failures = [failure(status)]
        return Reply(json.dumps({"capital": "Paris", "country": "France"}))

    llm.reply = fails_later
    found = run_check(profiles, llm)
    assert (found.problem, found.mode, found.tools) == (None, "schema", None)


def test_a_slow_answer_about_tools_does_not_fail_the_check(
    profiles: ProfileService, llm: FakeLlm, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "_TOOL_SECONDS", 0.05)

    def slow_later(body: dict[str, Any]) -> Reply:
        llm.latency = 0.5
        return Reply(json.dumps({"capital": "Paris", "country": "France"}))

    llm.reply = slow_later
    assert (run_check(profiles, llm).problem, run_check(profiles, llm).tools) == (None, None)


def test_which_profile_the_chat_uses(profiles: ProfileService, database: Database) -> None:
    def asks() -> tuple[str | None, object]:
        with database.read() as session:
            found, why = profiles.for_chat(session), profiles.chat(session)
        return None if found is None else found.name, None if found else why

    assert asks() == (None, "no_profile")
    one, two = profiles.create(data()), profiles.create(data("Two"), KEY)
    assert asks() == (None, "no_key")  # the other one does not take its place
    profiles.use_for(two.id, "chat")
    assert asks() == ("Two", None)
    assert [view.for_metadata for view in profiles.list()] == [True, False]
    profiles.set_enabled(two.id, False)
    assert asks() == (None, "profile_off")
    profiles.set_enabled(two.id, True)
    with database.write() as session:
        session.execute(update(LlmProfile).values(api_key="broken"))
    assert asks() == (None, "key_unreadable")
    profiles.remove(two.id)
    assert asks() == (None, "no_profile")
    assert profiles.view(one.id).for_chat is False


def test_what_a_call_has_shown_about_tools(profiles: ProfileService) -> None:
    view = profiles.create(data(), KEY)
    used = profiles.get(view.id)
    assert used.tools is None
    assert not profiles.note_tools(used, "steps")  # it would look like a check
    assert profiles.view(view.id).state == "unchecked"
    profiles.record_check(view.id, replace(GOOD, tools="native"), used)
    assert profiles.get(view.id).tools == "native"
    assert profiles.note_tools(used, "steps")
    assert profiles.view(view.id).check == replace(GOOD, tools="steps")
    profiles.record_check(view.id, CheckResult(problem="server"), used)
    assert profiles.get(view.id).tools == "steps"
    profiles.update(view.id, data(model="x"))
    profiles.record_check(view.id, GOOD, profiles.get(view.id))
    assert not profiles.note_tools(used, "steps")  # it was another model
    profiles.remove(view.id)
    assert not profiles.note_tools(used, "steps")


def test_a_check_from_before_there_were_tools(
    profiles: ProfileService, database: Database, clock: Clock
) -> None:
    view = profiles.create(data(), KEY)
    old = {"problem": None, "seconds": 1.0, "sends_effort": True, "limit_name": "max_tokens"}
    with database.write() as session:
        row = session.get_one(LlmProfile, view.id)
        row.mode, row.check_result, row.checked_at = "json", old, clock()
    assert (profiles.view(view.id).state, profiles.get(view.id).tools) == ("ready", None)


def test_a_check_needs_a_key(profiles: ProfileService) -> None:
    with pytest.raises(LlmInputError, match="key_missing"):
        profiles.draft(data(), "")
