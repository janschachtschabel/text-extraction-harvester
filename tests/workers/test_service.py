"""The registry of workers."""

import asyncio
import sqlite3
import traceback
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from conftest import Clock, in_parallel
from fakes.worker import Answer, FakeWorker
from harvester.db import Database
from harvester.secrets import SecretBox, SecretUnreadableError
from harvester.workers.client import WorkerFeatures, WorkerInfo, WorkerLimits
from harvester.workers.errors import WorkerInputError, WorkerNotFoundError, WorkerProblem
from harvester.workers.models import Worker
from harvester.workers.service import (
    CheckResult,
    WorkerService,
    WorkerState,
    WorkerView,
    forget_keys,
    normalize_base_url,
    stores_keys,
)

KEY = "the-key-of-the-worker"


@pytest.fixture
def workers(database: Database, secrets: SecretBox, clock: Clock) -> WorkerService:
    return WorkerService(database, secrets, clock)


def add(workers: WorkerService, name: str = "One", **changes: Any) -> WorkerView:
    values = {"base_url": f"https://{name.lower()}.example.org", "key": KEY} | changes
    return workers.add(name, **values)


def only(workers: WorkerService) -> WorkerView:
    (view,) = workers.list_workers()
    return view


def info(role: str = "admin", *, unblock: bool = True, jobs: bool = True) -> WorkerInfo:
    return WorkerInfo(
        version="0.1.17",
        role="admin" if role == "admin" else "user",
        features=WorkerFeatures(jobs=jobs, browser=True, unblock=unblock),
        limits=WorkerLimits(batch_max_urls=1000, rate_limit_per_minute=60),
    )


# The address


@pytest.mark.parametrize(
    ("raw", "normal"),
    [
        ("https://example.org", "https://example.org"),
        ("  https://example.org/  ", "https://example.org"),
        ("HTTPS://Example.ORG:443", "https://example.org"),
        ("http://example.org:80/", "http://example.org"),
        ("http://example.org:8080", "http://example.org:8080"),
        ("https://example.org/v1", "https://example.org"),
        ("https://example.org/v1/", "https://example.org"),
        ("https://example.org/ui/", "https://example.org"),
        ("https://example.org/docs", "https://example.org"),
        ("https://example.org/docs#/default", "problem:url_query"),
        ("https://example.org/extract", "https://example.org/extract"),
        ("https://example.org/extract/v1/", "https://example.org/extract"),
        ("https://example.org/v10", "https://example.org/v10"),
        ("http://localhost:8080", "http://localhost:8080"),
        ("http://192.168.1.5:8080", "http://192.168.1.5:8080"),
        ("http://[::1]:8080", "http://[::1]:8080"),
        ("http://text_extraction:8080", "http://text_extraction:8080"),
        ("https://straße.example", "https://xn--strae-oqa.example"),
        ("example.org", "problem:url_scheme"),
        ("localhost:8080", "problem:url_scheme"),
        ("//example.org", "problem:url_scheme"),
        ("ftp://example.org", "problem:url_scheme"),
        ("javascript://example.org", "problem:url_scheme"),
        ("", "problem:url_scheme"),
        ("https://", "problem:url_host"),
        ("https:///v1", "problem:url_host"),
        ("https://:8080", "problem:url_host"),
        ("https://anna:geheim@example.org", "problem:url_credentials"),
        ("https://anna@example.org", "problem:url_credentials"),
        ("https://example.org?key=geheim", "problem:url_query"),
        ("https://example.org#top", "problem:url_query"),
        ("https://example.org:99999", "problem:url_invalid"),
        ("https://example.org:port", "problem:url_invalid"),
        ("https://exa mple.org", "problem:url_invalid"),
        ("https://example.org/a\nb", "problem:url_invalid"),
        ("https://a\\b", "problem:url_invalid"),
        ("https://256.1.1.1", "problem:url_invalid"),
        ("https://[::1", "problem:url_invalid"),
        ("https://example.org/" + "a" * 500, "problem:url_invalid"),
    ],
)
def test_normalize_base_url(raw: str, normal: str) -> None:
    if normal.startswith("problem:"):
        with pytest.raises(WorkerInputError) as caught:
            normalize_base_url(raw)
        assert caught.value.problem == normal.removeprefix("problem:")
        assert "geheim" not in "".join(traceback.format_exception(caught.value))
    else:
        assert normalize_base_url(raw) == normal
        assert normalize_base_url(normal) == normal


# Add, change, remove


def test_a_new_worker(workers: WorkerService, clock: Clock) -> None:
    view = workers.add("  Server Süd ", "http://localhost:8080/v1/", f" {KEY} ")

    assert view == only(workers)
    assert (view.name, view.base_url) == ("Server Süd", "http://localhost:8080")
    assert (view.enabled, view.max_pages, view.ip_group) == (True, 20, None)
    # Nothing is sent to it before the first check.
    assert (view.state, view.state_since) == ("unreachable", clock())
    assert (view.version, view.role, view.last_error, view.last_seen_at) == (None,) * 4
    assert not view.can_unblock
    assert workers.client_data(view.id).base_url == view.base_url
    assert workers.client_data(view.id).key == KEY


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"name": " "}, "name_invalid"),
        ({"name": "a" * 65}, "name_invalid"),
        ({"name": "a\nb"}, "name_invalid"),
        ({"base_url": "example.org"}, "url_scheme"),
        ({"key": " "}, "key_missing"),
        ({"key": "two words"}, "key_invalid"),
        ({"key": "schlüssel"}, "key_invalid"),
        ({"key": "a" * 1025}, "key_invalid"),
        ({"max_pages": 0}, "max_pages_range"),
        ({"max_pages": 81}, "max_pages_range"),
        ({"ip_group": "a" * 65}, "group_invalid"),
        ({"name": "ONE"}, "name_taken"),
        ({"base_url": "https://One.example.org/v1/"}, "url_taken"),
    ],
)
def test_what_is_refused(workers: WorkerService, changes: dict[str, Any], problem: str) -> None:
    first = add(workers)
    second = add(workers, "Two")
    defaults: dict[str, Any] = {"max_pages": 20, "ip_group": None}
    given = {"name": "Three", "base_url": "https://three.example.org", "key": KEY} | changes

    with pytest.raises(WorkerInputError) as caught:
        workers.add(**given)
    assert caught.value.problem == problem
    if problem != "key_missing":
        with pytest.raises(WorkerInputError) as caught:
            workers.update(second.id, **(defaults | given))
        assert caught.value.problem == problem

    assert workers.list_workers() == [first, second]


def test_two_at_once_with_one_name(workers: WorkerService) -> None:
    results = in_parallel(
        [lambda n=n: add(workers, "One", base_url=f"http://host{n}") for n in range(4)]  # type: ignore[misc]
    )

    assert sum(isinstance(one, WorkerView) for one in results) == 1
    assert sum(isinstance(one, WorkerInputError) for one in results) == 3


def test_an_empty_key_keeps_the_old_one(workers: WorkerService) -> None:
    view = add(workers)
    workers.record_check(view.id, CheckResult(info=info(), address="192.0.2.1"))

    workers.update(view.id, "Uno", view.base_url, "", 5, " Rack 1 ")

    changed = only(workers)
    assert (changed.name, changed.max_pages, changed.group) == ("Uno", 5, "Rack 1")
    assert workers.client_data(view.id).key == KEY
    assert (changed.state, changed.version) == ("ready", "0.1.17")  # still the same worker


@pytest.mark.parametrize("change", [{}, {"base_url": "https://new.example"}])
def test_a_new_key_or_address_has_to_be_checked_again(
    workers: WorkerService, change: dict[str, str]
) -> None:
    view = add(workers)
    workers.record_check(view.id, CheckResult(info=info(), address="192.0.2.1"))

    given = {"base_url": view.base_url, "key": "a-new-key"} | change
    workers.update(view.id, "One", given["base_url"], given["key"], 20, None)

    changed = only(workers)
    assert changed.state == "unreachable"
    assert (changed.version, changed.role, changed.address) == (None, None, None)
    assert not changed.can_unblock
    data = workers.client_data(view.id)
    assert (data.key, data.base_url) == (given["key"], given["base_url"])


def test_the_stored_key_is_only_for_the_stored_address(workers: WorkerService) -> None:
    view = add(workers)
    for other in ("https://new.example", view.base_url + ":8443", view.base_url + "/sub"):
        with pytest.raises(WorkerInputError) as update:
            workers.update(view.id, "One", other, " ", 20, None)
        with pytest.raises(WorkerInputError) as check:
            workers.stored_key(view.id, other)
        assert update.value.problem == check.value.problem == "key_missing"
    assert only(workers).base_url == view.base_url

    same = f" {view.base_url.upper().replace('HTTPS', 'https')}/v1/ "
    assert workers.stored_key(view.id, same) == KEY
    workers.update(view.id, "Uno", same, "", 20, None)
    assert only(workers).name == "Uno"


def test_unreadable_jobs_make_a_worker_faulty_that_answers(
    workers: WorkerService, clock: Clock
) -> None:
    view = add(workers)
    workers.record_check(view.id, CheckResult(info=info(), error="unreadable_jobs"))
    one = only(workers)
    assert (one.state, one.last_error, one.version) == ("faulty", "unreadable_jobs", "0.1.17")
    assert one.last_seen_at == clock()


def test_remove(workers: WorkerService) -> None:
    first = add(workers)

    workers.remove(first.id)

    assert workers.list_workers() == []
    # A late result of the removed worker must not reach its successor.
    assert add(workers).id != first.id


def test_an_unknown_worker(workers: WorkerService) -> None:
    for action in (
        lambda: workers.update(7, "One", "https://example.org", "", 20, None),
        lambda: workers.remove(7),
        lambda: workers.set_enabled(7, True),
        lambda: workers.client_data(7),
        lambda: workers.record_check(7, CheckResult(error="limited")),
    ):
        with pytest.raises(WorkerNotFoundError):
            action()


def test_switch_off_and_on(workers: WorkerService, clock: Clock) -> None:
    view = add(workers)
    workers.record_check(view.id, CheckResult(info=info()))
    clock.advance(minutes=1)

    workers.set_enabled(view.id, True)  # it is already on
    assert only(workers).state == "ready"
    workers.set_enabled(view.id, False)
    off = only(workers)
    assert (off.enabled, off.state, off.state_since) == (False, "off", clock())

    workers.record_check(view.id, CheckResult(info=info("user")))
    assert (only(workers).state, only(workers).role) == ("off", "user")

    workers.set_enabled(view.id, True)
    assert (only(workers).enabled, only(workers).state) == (True, "unreachable")


# Keys


def test_no_view_and_no_file_has_the_key(
    workers: WorkerService, secrets: SecretBox, tmp_path: Path, database: Database
) -> None:
    view = add(workers)

    assert KEY not in repr(view)
    with database.read() as session:
        sealed = session.scalars(select(Worker.key_sealed)).one()
    assert sealed not in repr(view)
    assert KEY not in repr(workers.client_data(view.id))
    for file in tmp_path.iterdir():
        assert KEY.encode() not in file.read_bytes()


def test_a_key_of_another_key_file(
    workers: WorkerService, database: Database, clock: Clock, tmp_path: Path
) -> None:
    view = add(workers)
    (tmp_path / "other").mkdir()
    others = WorkerService(database, SecretBox.open(tmp_path / "other"), clock)

    assert others.list_workers() == [view]
    with pytest.raises(SecretUnreadableError):
        others.client_data(view.id)


def test_stores_keys(workers: WorkerService, database: Database) -> None:
    assert not stores_keys(database)
    add(workers)
    assert stores_keys(database)


# The state


def test_the_state_follows_the_checks(workers: WorkerService, clock: Clock) -> None:
    view = add(workers)
    workers.record_check(view.id, CheckResult(info=info(), address="192.0.2.1"))
    ready = only(workers)
    assert (ready.state, ready.role, ready.address) == ("ready", "admin", "192.0.2.1")
    assert ready.can_unblock
    assert ready.limits.rate_limit_per_minute == 60
    assert ready.last_seen_at == ready.state_since == clock()
    since = clock()

    clock.advance(minutes=1)
    workers.record_check(view.id, CheckResult(info=info(unblock=False)))
    again = only(workers)
    assert (again.state_since, again.last_seen_at) == (since, clock())
    assert not again.can_unblock
    assert again.address == "192.0.2.1"  # not resolved this time
    seen = clock()

    failures: tuple[tuple[WorkerProblem, WorkerState], ...] = (
        ("limited", "limited"),
        ("unreachable", "unreachable"),
        ("unauthorized", "faulty"),
        ("forbidden", "faulty"),
        ("overloaded", "faulty"),
        ("refused", "faulty"),
        ("invalid_answer", "faulty"),
        ("key_unreadable", "faulty"),
    )
    for error, state in failures:
        clock.advance(minutes=1)
        workers.record_check(view.id, CheckResult(error=error))
        bad = only(workers)
        assert (bad.state, bad.last_error, bad.last_error_at) == (state, error, clock())
        assert (bad.last_seen_at, bad.version) == (seen, "0.1.17")

    workers.record_check(view.id, CheckResult(info=info()))
    good = only(workers)
    assert (good.state, good.last_error) == ("ready", "key_unreadable")  # the last one stays


def test_a_worker_without_jobs_is_of_no_use(workers: WorkerService) -> None:
    view = add(workers)

    workers.record_check(view.id, CheckResult(info=info(jobs=False)))

    assert (only(workers).state, only(workers).last_error) == ("faulty", "jobs_off")


def test_a_good_call_without_info(workers: WorkerService, clock: Clock) -> None:
    view = add(workers)
    workers.record_check(view.id, CheckResult(info=info()))
    clock.advance(minutes=1)

    workers.record_check(view.id, CheckResult())

    assert only(workers).last_seen_at == clock()
    assert (only(workers).state, only(workers).version) == ("ready", "0.1.17")


@pytest.mark.parametrize("change", [{"key": "a-new-key"}, {"base_url": "https://new.example"}])
def test_a_check_of_the_old_key_or_address_does_not_count(
    workers: WorkerService, change: dict[str, str]
) -> None:
    view = add(workers)
    used = workers.client_data(view.id)
    given = {"base_url": view.base_url, "key": KEY} | change
    workers.update(view.id, "Uno", given["base_url"], given["key"], 20, None)

    assert workers.record_check(view.id, CheckResult(error="unauthorized"), used) is None
    assert (only(workers).state, only(workers).last_error) == ("unreachable", None)

    present = workers.client_data(view.id)
    assert workers.record_check(view.id, CheckResult(info=info()), present) == "ready"
    assert only(workers).state == "ready"


@pytest.mark.parametrize(
    ("features", "enforced"),
    [
        (WorkerFeatures(), False),
        (WorkerFeatures(compliance_default="report"), False),
        (WorkerFeatures(compliance_default="enforce"), True),
        (WorkerFeatures(compliance_default="ignore", compliance_choice=True), True),
    ],
)
def test_whether_robots_are_respected(
    workers: WorkerService, features: WorkerFeatures, enforced: bool
) -> None:
    view = add(workers)
    assert not view.enforces_robots
    workers.record_check(
        view.id,
        CheckResult(
            info=WorkerInfo(version="1", role="user", features=features, limits=WorkerLimits())
        ),
    )

    assert only(workers).enforces_robots == enforced


def test_forget_the_keys(workers: WorkerService, database: Database, clock: Clock) -> None:
    first, second = add(workers), add(workers, "Two")
    workers.set_enabled(second.id, False)

    assert forget_keys(database, clock()) == 2

    assert not stores_keys(database)
    one, two = workers.list_workers()
    assert (one.state, one.last_error) == ("faulty", "key_unreadable")
    assert two.state == "off"
    with pytest.raises(SecretUnreadableError):
        workers.client_data(first.id)
    workers.update(first.id, "One", first.base_url, KEY, 20, None)
    assert workers.client_data(first.id).key == KEY
    assert stores_keys(database)


def test_the_group(workers: WorkerService) -> None:
    view = add(workers)
    assert view.group == f"worker-{view.id}"

    workers.record_check(view.id, CheckResult(info=info(), address="192.0.2.1"))
    assert only(workers).group == "192.0.2.1"

    workers.update(view.id, "One", view.base_url, "", 20, "Rack 1")
    assert only(workers).group == "Rack 1"


# The check


def test_check(workers: WorkerService) -> None:
    with FakeWorker(role="user") as worker:
        wrong = asyncio.run(workers.check(worker.url.replace("127.0.0.1", "localhost"), KEY))
        assert (wrong.error, wrong.status) == ("unauthorized", 401)
        assert wrong.address == "127.0.0.1"

        good = asyncio.run(workers.check(f"{worker.url}/v1/", f" {worker.key} "))
        assert good.info
        assert (good.info.role, good.error, good.address) == ("user", None, "127.0.0.1")

        worker.answer = Answer(503, headers={"Retry-After": "9"})
        busy = asyncio.run(workers.check(worker.url, worker.key))
        assert (busy.info, busy.error, busy.retry_after) == (None, "overloaded", 9)

    down = asyncio.run(workers.check("https://no-such-host.invalid", KEY))
    assert (down.error, down.address) == ("unreachable", None)
    with pytest.raises(WorkerInputError):
        asyncio.run(workers.check("example.org", KEY))


def test_the_database_refuses_an_unknown_state(database: Database, tmp_path: Path) -> None:
    connection = sqlite3.connect(tmp_path / "harvester.db")
    checks = connection.execute("SELECT sql FROM sqlite_master WHERE name = 'workers'").fetchone()
    connection.close()
    assert "busy" not in checks[0]  # derived from the pages in work
    for state in ("ready", "limited", "faulty", "unreachable", "off"):
        assert f"'{state}'" in checks[0]
