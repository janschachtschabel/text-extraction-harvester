"""Admins manage workers."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from conftest import Clock
from fakes.worker import Answer, FakeWorker
from harvester.db import Database
from harvester.queue.dispatcher import Dispatcher
from harvester.workers.service import CheckResult, WorkerService
from queue_tools import OPTIONS, ready_worker, urls
from ui.conftest import browse, error_at, text_of
from ui.queue_data import fill, info, queue_of, set_task, workers_of

KEY = "raw-worker-key-4711"
HTMX = {"hx-request": "true"}


@pytest.fixture
def workers(app: FastAPI) -> WorkerService:
    return workers_of(app)


@pytest.fixture
def fake() -> Iterator[FakeWorker]:
    with FakeWorker(key=KEY) as worker:
        yield worker


@pytest.fixture
def wakes(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """One entry for every call of ``Dispatcher.wake``."""
    calls: list[bool] = []
    monkeypatch.setattr(Dispatcher, "wake", lambda _: calls.append(True))
    return calls


def entry(fake: FakeWorker, action: str, **changes: str) -> dict[str, str]:
    data = {"name": "One", "base_url": fake.url, "key": KEY, "max_pages": "20", "ip_group": ""}
    return data | {"action": action} | changes


def kept(page: str) -> str:
    found = re.search(r'name="kept" value="([^"]+)"', page)
    assert found
    return found[1]


def card(page: str, worker_id: int = 1) -> str:
    found = re.search(rf'<article[^>]*id="worker-{worker_id}".*?</article>', page, re.DOTALL)
    assert found
    return text_of(found[0])


# Who may do this


def test_only_admins(anna: TestClient, ben: TestClient, workers: WorkerService) -> None:
    ready_worker(workers)
    for path in ("/workers", "/workers/live", "/workers/new", "/workers/1/edit"):
        assert ben.get(path).status_code == 403
    for path in ("/workers", "/workers/1", "/workers/1/check", "/workers/1/enabled"):
        assert ben.post(path).status_code == 403
    assert ben.post("/workers/1/remove", data={"sure": "yes"}).status_code == 403
    assert len(workers.list_workers()) == 1
    assert 'href="/workers"' not in ben.get("/").text
    assert 'href="/workers"' in anna.get("/").text


def test_a_worker_that_does_not_exist(anna: TestClient) -> None:
    for one in ("7", "x", "9" * 30):
        assert anna.get(f"/workers/{one}/edit").status_code == 404
        for action in ("", "/check", "/enabled", "/remove"):
            data = {"enabled": "true", "sure": "yes", "max_pages": "1", "key": "k"}
            data |= {"action": "save", "name": "a", "base_url": "https://a.example"}
            assert anna.post(f"/workers/{one}{action}", data=data).status_code == 404


# Adding one


def test_check_then_save(
    anna: TestClient, fake: FakeWorker, workers: WorkerService, wakes: list[bool]
) -> None:
    assert "Check connection" in text_of(anna.get("/workers/new").text)

    checked = anna.post("/workers", data=entry(fake, "check"))

    assert checked.status_code == 200
    page = text_of(checked.text)
    assert "The connection works" in page
    assert fake.version in page
    assert "Reads text in pictures" in page
    assert workers.list_workers() == []
    assert KEY not in checked.text
    assert f'value="{fake.url}"' in checked.text

    data = entry(fake, "save", key="", kept=kept(checked.text))
    saved = anna.post("/workers", data=data)

    assert saved.status_code == 303
    assert saved.headers["location"] == "/workers?done=added#worker-1"
    (worker,) = workers.list_workers()
    assert (worker.name, worker.state) == ("One", "ready")  # with what the check found out
    assert workers.client_data(1).key == KEY
    assert wakes == [True]
    assert "Added" in text_of(anna.get("/workers?done=added").text)


def test_a_failed_check_can_be_saved(
    anna: TestClient, fake: FakeWorker, workers: WorkerService
) -> None:
    checked = anna.post("/workers", data=entry(fake, "check", key="wrong"))
    page = text_of(checked.text)
    assert "does not accept this key" in page
    assert "Save anyway" in page

    anna.post("/workers", data=entry(fake, "save", key="", kept=kept(checked.text)))

    assert workers.list_workers()[0].last_error == "unauthorized"


def test_what_a_check_says(anna: TestClient, fake: FakeWorker) -> None:
    fake.role = "user"
    fake.features |= {"compliance_choice": False, "compliance_default": "ignore"}
    checked = anna.post("/workers", data=entry(fake, "check")).text
    page = text_of(checked)
    assert "ull extraction" not in page  # hardly anybody needs it, so it is no news here
    # What the news asks for is right below them, and the rest is folded away.
    news = checked.partition('id="result"')[2].partition("</section>")[0]
    assert '<button form="worker" name="action" value="save">' in news.partition("<details")[0]
    assert "Version" in news.partition("<details")[2]
    assert '<form id="worker"' in checked
    assert "robots.txt" in page

    fake.features["jobs"] = False
    page = text_of(anna.post("/workers", data=entry(fake, "check")).text)
    assert "The connection works" not in page
    assert "JOBS_ENABLED" in page

    fake.answer = Answer(200, b"<h1>Hello</h1>", {"content-type": "text/html"})
    page = text_of(anna.post("/workers", data=entry(fake, "check")).text)
    assert "no text-extraction service" in page

    fake.die()
    page = text_of(anna.post("/workers", data=entry(fake, "check")).text)
    assert "does not answer" in page
    assert "localhost" in page  # which means the harvester itself in a container


def test_an_address_without_https(
    anna: TestClient, fake: FakeWorker, workers: WorkerService
) -> None:
    bare = fake.url.removeprefix("http://")
    page = anna.post("/workers", data=entry(fake, "check", base_url=f" {bare} ")).text
    assert f'value="https://{bare}"' in page
    assert "write http:// before it" in text_of(page)  # the fake has no encryption
    assert fake.calls == []
    page = anna.post("/workers", data=entry(fake, "check", base_url=f"https://{bare}")).text
    assert "write http:// before it" not in text_of(page)

    anna.post("/workers", data=entry(fake, "save", base_url="extract.example.org"))
    assert workers.list_workers()[0].base_url == "https://extract.example.org"


@pytest.mark.parametrize(
    ("changes", "field", "message"),
    [
        ({"name": ""}, "name", "Enter a name"),
        ({"base_url": "ftp://localhost:8080"}, "base_url", "https://"),
        ({"base_url": ""}, "base_url", "https://"),
        ({"base_url": "https://u:p@a.example"}, "base_url", "password"),
        ({"base_url": "https://a.example/?x=1"}, "base_url", "question mark"),
        ({"key": ""}, "key", "Enter the key"),
        ({"key": "ä b"}, "key", "key"),
        ({"max_pages": "81"}, "max_pages", "1 to 80"),
        ({"max_pages": "²"}, "max_pages", "1 to 80"),
        ({"max_pages": "9" * 5000}, "max_pages", "1 to 80"),
        ({"ip_group": "g" * 65}, "ip_group", "64"),
    ],
)
def test_mistakes(
    anna: TestClient,
    fake: FakeWorker,
    workers: WorkerService,
    changes: dict[str, str],
    field: str,
    message: str,
) -> None:
    answer = anna.post("/workers", data=entry(fake, "save", **changes))

    assert answer.status_code == 422
    assert message in error_at(answer.text, field)
    assert workers.list_workers() == []
    assert KEY not in answer.text


def test_a_mistake_does_not_lose_the_key(
    anna: TestClient, fake: FakeWorker, workers: WorkerService
) -> None:
    answer = anna.post("/workers", data=entry(fake, "save", name=""))
    data = entry(fake, "save", key="", kept=kept(answer.text))
    assert anna.post("/workers", data=data).status_code == 303
    assert workers.client_data(1).key == KEY

    answer = anna.post("/workers", data=entry(fake, "save", name="ONE", base_url="https://b.de"))
    assert answer.status_code == 409
    assert "already" in error_at(answer.text, "name")
    answer = anna.post("/workers", data=entry(fake, "save", name="Two"))
    assert "already" in error_at(answer.text, "base_url")


def test_a_kept_key_belongs_to_one_admin_for_a_while(
    app: FastAPI, anna: TestClient, fake: FakeWorker, clock: Clock
) -> None:
    accounts = app.state.accounts
    _, start = accounts.create_user("Eva", "admin")
    eva = browse(app, token=accounts.change_password(2, start, "yet another horse"))
    token = kept(anna.post("/workers", data=entry(fake, "check")).text)
    data = entry(fake, "save", key="", kept=token)

    assert "Enter the key" in error_at(eva.post("/workers", data=data).text, "key")
    clock.advance(minutes=16)
    assert "Enter the key" in error_at(anna.post("/workers", data=data).text, "key")


# Changing one


def test_edit(
    anna: TestClient, fake: FakeWorker, workers: WorkerService, wakes: list[bool]
) -> None:
    anna.post("/workers", data=entry(fake, "save"))
    page = anna.get("/workers/1/edit").text
    assert 'value="One"' in page
    assert KEY not in page

    checked = anna.post("/workers/1", data=entry(fake, "check", key=""))  # with the stored key
    assert "The connection works" in text_of(checked.text)
    data = entry(fake, "save", key="", name="Uno", max_pages="5", ip_group="rack")
    data["kept"] = kept(checked.text)
    answer = anna.post("/workers/1", data=data)

    assert answer.headers["location"] == "/workers?done=changed#worker-1"
    (worker,) = workers.list_workers()
    assert (worker.name, worker.max_pages, worker.group) == ("Uno", 5, "rack")
    assert worker.state == "ready"
    assert workers.client_data(1).key == KEY
    assert len(wakes) == 2


@pytest.mark.parametrize("action", ["check", "save"])
def test_the_stored_key_goes_to_no_other_address(
    anna: TestClient, fake: FakeWorker, workers: WorkerService, action: str
) -> None:
    anna.post("/workers", data=entry(fake, "save"))
    assert "address stays the same" in text_of(anna.get("/workers/1/edit").text)
    # Also not after a check with the stored key, which leaves a token without a key.
    token = kept(anna.post("/workers/1", data=entry(fake, "check", key="")).text)

    with FakeWorker(key=KEY) as other:
        for given in ("", token):
            data = entry(other, action, key="", kept=given)
            answer = anna.post("/workers/1", data=data)
            assert answer.status_code == 422
            assert "Enter the key" in error_at(answer.text, "key")
            assert f'value="{other.url}"' in answer.text
        anna.post("/workers/1/check")
        assert other.calls == []
        assert workers.list_workers()[0].base_url == fake.url

        # A key that was typed for it may go there.
        assert anna.post("/workers/1", data=entry(other, action)).status_code != 422


def test_a_kept_key_is_dropped_when_it_is_no_longer_needed(
    app: FastAPI, anna: TestClient, fake: FakeWorker, clock: Clock
) -> None:
    memory = app.state.kept_keys

    def check() -> str:
        return kept(anna.post("/workers", data=entry(fake, "check")).text)

    token = check()
    anna.post("/workers", data=entry(fake, "save", key="", kept=token))
    assert memory.find(1, token) is None

    token = check()
    clock.advance(minutes=16)
    assert memory.find(1, "another") is None
    assert memory._kept == {}

    other = memory.keep(2, "https://a.example", "k", None)
    token = check()
    anna.post("/logout")
    assert memory.find(1, token) is None
    assert memory.find(2, other) is not None


def test_a_new_kept_key_replaces_the_one_before(
    app: FastAPI, anna: TestClient, fake: FakeWorker
) -> None:
    memory = app.state.kept_keys
    token = kept(anna.post("/workers", data=entry(fake, "check")).text)
    for changes in ({"action": "check"}, {"action": "save", "name": ""}):
        data = entry(fake, "check", key="", kept=token) | changes
        new = kept(anna.post("/workers", data=data).text)
        assert list(memory._kept) == [new] != [token]
        token = new


def test_a_check_of_another_address_is_not_recorded(
    anna: TestClient, fake: FakeWorker, workers: WorkerService
) -> None:
    checked = anna.post("/workers", data=entry(fake, "check"))
    data = entry(fake, "save", key="", kept=kept(checked.text), base_url="https://b.example")
    anna.post("/workers", data=data)

    assert workers.list_workers()[0].state == "unreachable"
    assert "Not checked yet" in card(anna.get("/workers").text)


def test_check_now(
    anna: TestClient, fake: FakeWorker, workers: WorkerService, wakes: list[bool]
) -> None:
    anna.post("/workers", data=entry(fake, "save"))
    answer = anna.post("/workers/1/check")
    assert answer.status_code == 303
    page = text_of(anna.get(answer.headers["location"]).text)
    assert "One: The connection works." in page
    assert workers.list_workers()[0].state == "ready"

    fake.key = "another"
    answer = anna.post("/workers/1/check")
    page = anna.get(answer.headers["location"]).text
    assert "One: The worker does not accept this key." in text_of(page)
    shown = card(page)
    assert "Does not work" in shown
    assert "does not accept this key" in shown
    assert len(wakes) == 3


def test_check_now_of_a_worker_that_is_off(
    anna: TestClient, fake: FakeWorker, workers: WorkerService
) -> None:
    anna.post("/workers", data=entry(fake, "save"))
    anna.post("/workers/1/enabled", data={"enabled": "false"})
    page = anna.get(anna.post("/workers/1/check").headers["location"]).text
    assert "One: The connection works." in text_of(page)
    assert "Switched off" in card(page)
    fake.features["jobs"] = False
    page = anna.get(anna.post("/workers/1/check").headers["location"]).text
    assert "JOBS_ENABLED" in text_of(page)

    for query in ("checked=9&result=good", "checked=1&result=nonsense", "checked=x", "result=good"):
        assert "One:" not in text_of(anna.get(f"/workers?{query}").text)


def test_switch_off_and_on(anna: TestClient, workers: WorkerService, wakes: list[bool]) -> None:
    ready_worker(workers)
    assert anna.post("/workers/1/enabled", data={"enabled": "false"}).status_code == 303
    assert "Switched off" in card(anna.get("/workers").text)
    anna.post("/workers/1/enabled", data={"enabled": "true"})
    assert workers.list_workers()[0].enabled
    assert len(wakes) == 2
    assert anna.post("/workers/1/enabled", data={"enabled": "maybe"}).status_code == 422


def test_remove_asks_first(anna: TestClient, workers: WorkerService, wakes: list[bool]) -> None:
    ready_worker(workers)
    answer = anna.post("/workers/1/remove", data={"sure": ""})
    assert answer.status_code == 200
    assert "Remove One?" in text_of(answer.text)
    assert "Another worker takes over the pages" in text_of(answer.text)
    assert len(workers.list_workers()) == 1

    answer = anna.post("/workers/1/remove", data={"sure": "yes"})
    assert answer.headers["location"] == "/workers?done=removed"
    assert workers.list_workers() == []
    assert wakes == [True]


# What the cards show


def test_a_card(
    app: FastAPI, anna: TestClient, workers: WorkerService, database: Database, clock: Clock
) -> None:
    ready_worker(workers, max_pages=2)
    queue_of(app).create_run("R", urls(4), OPTIONS)
    begun = clock()
    clock.advance(seconds=5)
    for task, state in ((1, "done"), (2, "failed")):
        code = "timeout" if state == "failed" else None
        set_task(database, task, state=state, worker_id=1, sent_at=begun, finished_at=clock())
        set_task(database, task, error_code=code)
    clock.advance(minutes=3)

    shown = card(anna.get("/workers").text)
    assert "Ready for 3 minutes" in shown
    assert "0 of 2" in shown
    assert "Finished today 2" in shown
    assert "0.2" in shown
    assert "5 seconds" in shown
    assert "50%" in shown
    assert "took too long" in shown
    assert "192.0.2.1" in shown
    assert "0.1.17" in shown

    for task in (3, 4):
        set_task(database, task, state="sent", worker_id=1, sent_at=clock())
    assert "Fully busy" in card(anna.get("/workers").text)


def test_the_filled_page(app: FastAPI, anna: TestClient, database: Database, clock: Clock) -> None:
    fill(app, database, clock)
    page = anna.get("/workers").text
    assert "Counts as one address for websites, together with Hetzner Zweitdienst" in card(page, 1)
    assert "together with Hetzner Falkenstein" in card(page, 2)
    assert "Not full extraction. You need that only for websites that have agreed" in card(page, 2)
    assert "Not full" not in card(page, 1)
    assert "robots.txt" in card(page, 2)
    assert "robots.txt" not in card(page, 1)
    assert "together" not in card(page, 3)
    assert "Not reachable" in card(page, 3)


def test_a_worker_with_a_problem_comes_first(
    app: FastAPI, anna: TestClient, database: Database, clock: Clock
) -> None:
    fill(app, database, clock)
    order = re.findall(r'<article[^>]*id="worker-(\d)"', anna.get("/workers").text)
    assert order == ["3", "1", "2"]


def test_no_worker_yet(anna: TestClient) -> None:
    page = anna.get("/workers")
    assert "no worker yet" in text_of(page.text)
    assert 'href="/workers/new"' in page.text


def test_the_live_part(anna: TestClient, workers: WorkerService) -> None:
    ready_worker(workers)
    part = anna.get("/workers/live", headers=HTMX)
    assert part.status_code == 200
    assert "<html" not in part.text
    assert card(part.text) == card(anna.get("/workers").text)
    assert anna.get("/workers/live").headers["location"] == "/workers"


def test_only_what_the_harvester_uses_is_named(anna: TestClient, app: FastAPI) -> None:
    """A worker may write down videos, but the harvester never asks for it."""
    worker = workers_of(app).add("One", "https://extract.example", "k" * 20)
    found = info(transcribe=True, ocr=True)
    workers_of(app).record_check(worker.id, CheckResult(info=found, address="203.0.113.7"))
    shown = text_of(anna.get("/workers").text)
    assert "Reads text in pictures" in shown
    assert "video" not in shown.lower()


def test_no_key_and_no_markup_in_an_answer(
    app: FastAPI, anna: TestClient, workers: WorkerService, tmp_path: Path
) -> None:
    name = "<script>alert(1)</script>"
    worker = workers.add(name, "https://a.example", KEY, ip_group="<b>g</b>")
    found = info().model_copy(update={"version": "<img src=x>"})
    workers.record_check(worker.id, CheckResult(info=found, address="192.0.2.1"))
    sealed = workers.client_data(worker.id).sealed

    for path in ("/workers", "/workers/live", "/workers/1/edit", "/", "/jobs"):
        page = anna.get(path, headers=HTMX if path.endswith("live") else {}).text
        assert KEY not in page
        assert sealed not in page
        for markup in ("<script>alert", "<b>g", "<img src=x"):
            assert markup not in page
