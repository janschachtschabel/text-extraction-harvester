"""The jobs of all kinds as all users see and steer them, and their single pages."""

import re
from datetime import timedelta
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from starlette.testclient import TestClient

from conftest import Clock
from harvester.accounts.service import AccountService
from harvester.db import Database
from harvester.llm.models import LlmJob
from harvester.queue.dispatcher import Dispatcher
from harvester.queue.models import SitePause
from harvester.queue.store import QueueStore, TaskFilter
from harvester.selection.models import Judgement
from harvester.sources.errors import SourceBusyError
from harvester.sources.models import Discovery
from harvester.ui.i18n import CATALOGUES
from harvester.updates.models import Update
from harvester.workers.service import CheckResult
from queue_tools import OPTIONS, ready_worker, urls
from ui.conftest import browse, set_cookie, sheet_of, text_of
from ui.queue_data import LONG_URL, fill, queue_of, set_task, workers_of
from ui.source_data import add_discovery, add_list, add_website, sources_of

HTMX = {"hx-request": "true"}


@pytest.fixture
def queue(app: FastAPI) -> QueueStore:
    return queue_of(app)


@pytest.fixture
def wakes(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """One entry for every call of ``Dispatcher.wake``."""
    calls: list[bool] = []
    monkeypatch.setattr(Dispatcher, "wake", lambda _: calls.append(True))
    return calls


@pytest.fixture
def full(app: FastAPI, database: Database, clock: Clock) -> None:
    fill(app, database, clock)


def job_row(page: str, name: str) -> str:
    """The row of a job, as "job-reading-3"."""
    found = re.search(rf'<tr[^>]*id="{name}".*?</tr>', page, re.DOTALL)
    assert found, name
    return text_of(found[0])


def run_row(page: str, run_id: int) -> str:
    return job_row(page, f"job-reading-{run_id}")


def rows(page: str) -> list[str]:
    """The single pages."""
    page = page[page.index('class="users tasks"') :] if 'class="users tasks"' in page else ""
    body = page.partition("<tbody")[2].partition("</tbody>")[0]
    return [text_of(row) for row in re.findall(r"<tr\b.*?</tr>", body, re.DOTALL)]


# The runs


def test_nothing_to_do(ben: TestClient) -> None:
    page = ben.get("/jobs").text
    assert "nothing to do" in text_of(page)
    assert 'hx-get="/jobs/live"' in page  # the first job shows up by itself


def test_the_jobs(full: None, anna: TestClient, ben: TestClient) -> None:
    page = ben.get("/jobs").text
    active = run_row(page, 3)
    assert "Lernportal Mathematik Read pages Running 21 of 35 pages finished" in active
    assert "7 not read" in active
    assert re.search(r'<progress[^>]*max="35"[^>]*value="21"', page)
    assert "Paused" in run_row(page, 2)
    assert "Finished" in run_row(page, 1)
    assert "3 jobs are running or waiting" in text_of(page)
    # The open ones first.
    order = re.findall(r'<tr[^>]*id="job-reading-(\d)"', page)
    assert order == ["4", "3", "2", "1"]


def test_the_details_of_a_reading(full: None, ben: TestClient) -> None:
    page = ben.get("/jobs").text
    assert 'id="job-reading-3-details" href="/jobs?run=3"' in page
    page = ben.get("/jobs?run=3").text
    assert "job-reading-2" not in page
    for text in ("14 read", "7 not read", "6 in work", "8 waiting", "Why were pages not read?"):
        assert text in text_of(page), text
    assert 'href="/jobs?run=3&amp;state=failed&amp;error=timeout#pages"' in page
    assert "not here any more" in text_of(ben.get("/jobs?run=99").text)


def test_each_kind_with_its_buttons(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, queue: QueueStore
) -> None:
    """What cannot pause has no such button."""
    source_id = add_website(app, database)
    other = add_list(app, urls(3), name="List")
    now = clock()
    with database.write() as session:
        session.add_all(
            [
                Discovery(source_id=source_id, state="running", stage={}, found=7, created_at=now),
                Judgement(
                    **{"source_id": source_id, "state": "judging", "among": "all", "wish": "x"},
                    **{"progress": {"step": "groups", "total": 4}, "automatic": False},
                    created_at=now,
                ),
                LlmJob(
                    **{"source_id": other, "state": "active", "kind": "recompute"},
                    **{"records": 3, "created_at": now},
                ),
                Update(
                    **{"source_id": other, "state": "waiting", "trigger": "user"},
                    **{"read_all": False, "counts": {}, "created_at": now},
                ),
            ]
        )
    page = ben.get("/jobs").text
    assert "School Find pages Running 7 pages found." in job_row(page, "job-search-1")
    assert "School AI chooses pages Running Looks at 4 areas" in job_row(page, "job-choosing-1")
    assert "List AI fills metadata Running 0 of" in job_row(page, "job-describing-1")
    assert "List Update Waiting" in job_row(page, "job-update-1")
    kinds = {"search": False, "choosing": False, "describing": True, "update": False}
    for kind, can_pause in kinds.items():
        assert (f'action="/jobs/{kind}/1/pause"' in page) == can_pause
        assert f'action="/jobs/{kind}/1/stop"' in page
    # One click for what can be begun again, a question for the rest.
    assert ben.post("/jobs/search/1/stop", data={}).headers["location"] == "/jobs"
    assert "Stopped" in job_row(ben.get("/jobs").text, "job-search-1")
    for kind in ("describing", "update"):
        assert "Stop “" in text_of(ben.post(f"/jobs/{kind}/1/stop", data={"sure": ""}).text)
        ben.post(f"/jobs/{kind}/1/stop", data={"sure": "yes"})
        assert "Stopped" in job_row(ben.get("/jobs").text, f"job-{kind}-1")
    ben.post("/jobs/choosing/1/stop", data={})
    assert "No job is running" in text_of(ben.get("/jobs").text)
    failed = {"state": "failed", "error_code": "timeout"}
    add_discovery(database, clock, source_id, **failed)
    assert CATALOGUES["en"]["error.timeout.what"] in job_row(ben.get("/jobs").text, "job-search-2")


def test_why_nothing_moves(
    app: FastAPI, anna: TestClient, ben: TestClient, queue: QueueStore, database: Database
) -> None:
    workers = workers_of(app)
    queue.create_run("R", urls(2), OPTIONS)

    def why(client: TestClient = ben) -> str:
        return run_row(client.get("/jobs").text, 1)

    assert "no worker" in why()
    assert "Tell an admin" in why()
    assert "To the workers" in why(anna)
    worker = ready_worker(workers, unblock=False)
    assert "Running 0 of 2 pages finished begun" in why()  # there is nothing to tell
    queue.create_run("C", urls(1), OPTIONS, contract=True)
    assert "full extraction" in run_row(ben.get("/jobs").text, 2)
    workers.record_check(worker.id, CheckResult(error="unreachable"))
    assert "No worker is ready" in why()


def test_a_break_of_a_website(
    app: FastAPI, ben: TestClient, queue: QueueStore, database: Database, clock: Clock
) -> None:
    ready_worker(workers_of(app))
    queue.create_run("R", urls(1), OPTIONS)
    until = clock() + timedelta(minutes=5, seconds=10)
    with database.write() as session:
        session.add(SitePause(host="example.org", until=until, step=1))
    page = ben.get("/jobs").text
    assert "example.org has asked for a break. It goes on in 5 minutes ." in run_row(page, 1)
    with database.write() as session:
        cause = "https://www.example.org/slow?a=<b>"
        session.get_one(SitePause, "example.org").causes = ["https://example.org/1", cause]
    named = f"www.example.org has asked for a break, at this page: {cause}. It goes on in"
    assert named in run_row(ben.get("/jobs").text, 1)
    assert 'title="2026-12-24, 11:35 (Europe/Berlin)">in 5 minutes</time>' in page


def test_a_wait_for_the_next_attempt(
    app: FastAPI, ben: TestClient, queue: QueueStore, database: Database, clock: Clock
) -> None:
    ready_worker(workers_of(app))
    queue.create_run("R", urls(1), OPTIONS)
    start = clock()
    clock.advance(minutes=-2)
    set_task(database, 1, not_before=start, error_code="timeout", attempts=1)

    page = ben.get("/jobs?run=1").text
    assert "tried again. It goes on in 2 minutes ." in run_row(page, 1)
    assert "Next attempt in 2 minutes" in rows(page)[0]
    assert "took too long" in rows(page)[0]


# Steering


def test_pause_resume_stop(wakes: list[bool], ben: TestClient, queue: QueueStore) -> None:
    wakes.clear()
    queue.create_run("R", urls(2), OPTIONS)
    data = {"next": "/jobs?run=1"}

    answer = ben.post("/jobs/reading/1/pause", data=data)
    assert (answer.status_code, answer.headers["location"]) == (303, "/jobs?run=1")
    assert queue.runs()[0].state == "paused"
    ben.post("/jobs/reading/1/resume", data=data)
    assert queue.runs()[0].state == "active"

    answer = ben.post("/jobs/reading/1/stop", data=data | {"sure": ""})
    assert answer.status_code == 200
    assert "Stop “Read pages” for R?" in text_of(answer.text)
    assert 'value="/jobs?run=1"' in answer.text
    assert queue.runs()[0].state == "active"
    ben.post("/jobs/reading/1/stop", data=data | {"sure": "yes"})
    assert queue.runs()[0].state == "cancelled"
    assert len(wakes) >= 3


def test_a_button_that_comes_too_late(ben: TestClient, queue: QueueStore) -> None:
    """Somebody else was quicker, or the source has gone: a sentence, and no page of an error."""
    queue.cancel(queue.create_run("R", urls(2), OPTIONS))
    for name in ("reading/1", "reading/9", "search/9", "update/9", "choosing/9", "describing/9"):
        for action in ("pause", "resume", "stop"):
            answer = ben.post(f"/jobs/{name}/{action}", data={"next": "/", "sure": "yes"})
            assert answer.headers["location"] == "/?note=job_over", (name, action)
            assert "already over" in text_of(ben.get("/?note=job_over").text)
            part = ben.post(f"/jobs/{name}/{action}", data={"next": "/"}, headers=HTMX)
            assert (part.status_code, part.headers["hx-redirect"]) == (204, "/?note=job_over")


def test_a_click_by_htmx_has_the_page_load_its_parts_again(
    ben: TestClient, queue: QueueStore
) -> None:
    queue.create_run("R", urls(2), OPTIONS)
    page = ben.get("/jobs").text
    assert 'hx-post="/jobs/reading/1/pause"' in page
    assert 'hx-post="/jobs/reading/1/stop" hx-trigger="confirmed"' in page  # it asks first
    answer = ben.post("/jobs/reading/1/pause", headers=HTMX)
    assert (answer.status_code, answer.headers["hx-trigger"]) == (204, "jobs-changed")
    assert "jobs-changed from:body" in page
    assert queue.runs()[0].state == "paused"


def test_stop_all(app: FastAPI, ben: TestClient, queue: QueueStore) -> None:
    source_id = add_list(app, urls(1))
    runs = [
        queue.create_run("One", urls(1), OPTIONS, source_id=source_id),
        queue.create_run("Two", urls(1), OPTIONS),
    ]

    def states() -> list[str]:
        return [queue.runs(run_id=one)[0].state for one in runs]

    page = ben.get("/jobs").text
    assert 'data-confirm-title="Stop all 2 jobs?"' in page
    asked = ben.post("/jobs/stop", data={"source": str(source_id)})
    assert "Stop 1 job?" in text_of(asked.text)
    assert f'name="source" value="{source_id}"' in asked.text
    assert states() == ["active", "active"]
    ben.post("/jobs/stop", data={"sure": "yes", "source": str(source_id)})
    assert states() == ["cancelled", "active"]
    assert 'id="stop-all"' not in ben.get("/jobs").text  # a single one has its own button
    queue.create_run("Three", urls(1), OPTIONS)
    assert ben.post("/jobs/stop", data={"sure": "yes", "next": "/"}).headers["location"] == "/"
    assert states() == ["cancelled", "cancelled"]
    assert ben.post("/jobs/stop", data={"sure": "yes", "source": "x"}).status_code == 404


# Out of the list


def until_of(page: str) -> str:
    found = re.search(r'name="until" value="([^"]+)"', page)
    assert found
    return found[1]


def test_a_job_that_is_over_is_deleted(full: None, ben: TestClient, queue: QueueStore) -> None:
    page = ben.get("/jobs").text
    assert 'hx-post="/jobs/reading/1/remove"' in page
    # What stays is said where somebody decides, not above the list.
    asked = "Only the entry goes, for others too. Pages that were read stay."
    assert f'data-confirm-text="{asked}"' in page
    answer = ben.post("/jobs/reading/1/remove", data={"sure": ""})
    assert answer.status_code == 200
    assert asked in text_of(answer.text)
    assert 'id="job-reading-1"' in ben.get("/jobs").text
    for open_id in (2, 3, 4):
        assert f'action="/jobs/reading/{open_id}/remove"' not in page
        ben.post(f"/jobs/reading/{open_id}/remove", data={})
        assert f'id="job-reading-{open_id}"' in ben.get("/jobs").text
    answer = ben.post("/jobs/reading/1/remove", data={"next": "/jobs?page=2"})
    assert (answer.status_code, answer.headers["location"]) == (303, "/jobs?page=2")
    page = ben.get("/jobs").text
    assert 'id="job-reading-1"' not in page
    assert asked not in page
    # The pages can still be looked at.
    assert len(rows(ben.get("/jobs?run=1").text)) == 10
    assert ben.post("/jobs/reading/1/remove", data={}).headers["location"] == "/jobs"
    answer = ben.post("/jobs/reading/1/remove", headers=HTMX)
    assert (answer.status_code, answer.headers["hx-trigger"]) == (204, "jobs-changed")
    assert ben.post("/jobs/other/1/remove", data={}).status_code == 404


def test_the_page_of_one_job_does_not_delete_it(full: None, ben: TestClient) -> None:
    assert "/remove" not in ben.get("/jobs?run=1").text


def test_all_that_are_over_are_deleted(
    app: FastAPI, ben: TestClient, anna: TestClient, queue: QueueStore, clock: Clock
) -> None:
    source_id = add_list(app, urls(1))

    def ended(source: int | None = None) -> int:
        clock.advance(minutes=1)
        run_id = queue.create_run("R", urls(1), OPTIONS, source_id=source)
        queue.cancel(run_id)
        return run_id

    ended(source_id)
    assert 'id="remove-ended"' not in ben.get("/jobs").text  # a single one has its own button
    ended()
    ended(source_id)
    going = queue.create_run("On", urls(1), OPTIONS)
    page = ben.get("/jobs").text
    assert 'data-confirm-title="Delete 3 jobs that are over?"' in page
    until = until_of(page)
    late = ended()

    asked = ben.post("/jobs/remove", data={"sure": "", "until": until, "source": str(source_id)})
    assert "Delete 2 jobs that are over?" in text_of(asked.text)
    assert "Pages that were read stay" in text_of(asked.text)
    assert until_of(asked.text) == until
    assert f'name="source" value="{source_id}"' in asked.text
    assert app.state.jobs.list().total == 5
    own = ben.get(f"/sources/{source_id}/runs").text
    assert 'data-confirm-title="Delete 2 jobs that are over?"' in own
    assert f'name="source" value="{source_id}"' in own

    path = f"/sources/{source_id}/runs"
    form = {"sure": "yes", "until": until, "source": str(source_id), "next": path}
    assert ben.post("/jobs/remove", data=form).headers["location"] == path
    assert "nothing to do" in text_of(ben.get(path).text)
    assert app.state.jobs.list().total == 3
    anna.post("/jobs/remove", data={"sure": "yes", "until": until})
    assert [one.id for one in app.state.jobs.list().items] == [going, late]
    for bad in ({"until": ""}, {"until": "2026-12-24"}, {"until": until, "source": "x"}):
        assert ben.post("/jobs/remove", data={"sure": "yes"} | bad).status_code == 404


def test_an_empty_list_still_leads_to_the_pages(ben: TestClient, queue: QueueStore) -> None:
    assert 'id="to-pages"' not in ben.get("/jobs").text
    queue.cancel(queue.create_run("R", urls(1), OPTIONS))
    ben.post("/jobs/reading/1/remove", data={})
    page = ben.get("/jobs").text
    assert "nothing to do" in text_of(page)
    assert 'id="to-pages"' in page


def test_the_last_page_of_the_list_gives_way(ben: TestClient, queue: QueueStore) -> None:
    for _ in range(26):
        queue.cancel(queue.create_run("R", urls(1), OPTIONS))
    page = ben.get("/jobs?page=2").text
    (last,) = re.findall(r'id="job-reading-(\d+)"', page)
    answer = ben.post(f"/jobs/reading/{last}/remove", data={"next": "/jobs?page=2"})
    page = ben.get(answer.headers["location"]).text
    assert len(set(re.findall(r'<tr[^>]*id="job-reading-(\d+)"', page))) == 25


def test_an_ai_that_cannot_go_on(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    source_id = add_list(app, urls(1))
    with database.write() as session:
        known = {"source_id": source_id, "kind": "recompute", "state": "paused", "records": 3}
        session.add(LlmJob(**known, reason="no_profile", created_at=clock()))
    row = job_row(ben.get("/jobs").text, "job-describing-1")
    assert "Paused" in row
    assert "No AI is connected" in row
    assert "Tell an admin." in row
    answer = ben.post("/jobs/describing/1/resume", data={"next": "/"})
    assert answer.status_code == 409
    assert "No AI is connected" in text_of(answer.text)
    # A script hears why in the row, and the page stays where it is.
    with database.write() as session:
        session.execute(update(LlmJob).values(reason="user"))
    answer = ben.post("/jobs/describing/1/resume", data={"next": "/jobs"}, headers=HTMX)
    assert (answer.status_code, answer.headers["hx-trigger"]) == (204, "jobs-changed")
    page = ben.get("/jobs").text
    assert "No AI is connected" in job_row(page, "job-describing-1")
    assert 'hx-post="/jobs/describing/1/resume"' in page
    # With the same limit it would only stop again.
    with database.write() as session:
        session.execute(update(LlmJob).values(reason="user", calls=2, cost=5, cap=5))
    answer = ben.post("/jobs/describing/1/resume", data={"next": "/jobs"}, headers=HTMX)
    assert (answer.status_code, answer.headers["hx-trigger"]) == (204, "jobs-changed")
    assert "limit" in job_row(ben.get("/jobs").text, "job-describing-1")
    with database.write() as session:
        session.execute(update(LlmJob).values(reason="cap", calls=2, cost=5, cap=5))
    page = ben.get("/jobs").text
    assert "describing/1/resume" not in page
    assert f'id="job-describing-1-help" href="/sources/{source_id}/runs#ai"' in page
    assert ben.post("/jobs/describing/1/resume").status_code == 422


# Which workers may do it


def test_the_workers_of_a_job(app: FastAPI, anna: TestClient, ben: TestClient) -> None:
    service = sources_of(app)
    source_id = add_list(app, urls(2))
    service.start_run(source_id, 1, only_unread=True)
    first = ready_worker(workers_of(app), "North").id
    assert "job-reading-1-workers" not in anna.get("/jobs").text  # there is nothing to choose
    second = ready_worker(workers_of(app), "South").id
    page = anna.get("/jobs").text
    assert "All workers" in run_row(page, 1)
    assert f'action="/sources/{source_id}/workers"' in page

    path = f"/sources/{source_id}/workers"
    answer = anna.post(path, data={"which": "some", "workers": str(second), "next": "/jobs"})
    assert answer.headers["location"] == "/jobs"
    assert service.workers_of(source_id) == frozenset({second})
    summary = anna.get("/jobs").text.partition("workers-summary")[2].partition("</summary>")[0]
    assert "South" in summary
    assert "North" not in summary

    settings = f"/sources/{source_id}/settings"
    page = anna.get(settings).text
    assert re.search(rf'id="worker-{second}"[^>]* checked', page)
    assert not re.search(rf'id="worker-{first}"[^>]* checked', page)
    refused = anna.post(path, data={"which": "some"})
    assert refused.status_code == 422
    assert CATALOGUES["en"]["source_input.workers_missing"] in text_of(refused.text)
    assert anna.post(path, data={"which": "all"}).headers["location"].startswith(settings)
    assert service.workers_of(source_id) is None

    # Only admins see the workers.
    for one in ("/jobs", "/", settings, f"/sources/{source_id}/runs"):
        assert "North" not in ben.get(one).text
    assert ben.post(path, data={"which": "some", "workers": str(first)}).status_code == 403
    assert anna.post("/sources/99/workers", data={"which": "all"}).status_code == 404


def test_no_chosen_worker(app: FastAPI, anna: TestClient, ben: TestClient) -> None:
    source_id = add_list(app, urls(2))
    first = ready_worker(workers_of(app), "North").id
    ready_worker(workers_of(app), "South")
    sources_of(app).set_workers(source_id, [first])
    sources_of(app).start_run(source_id, 1, only_unread=True)
    workers_of(app).remove(first)
    for client in (anna, ben):
        assert "None of the workers that were chosen" in run_row(client.get("/jobs").text, 1)
    assert "Tell an admin." in run_row(ben.get("/jobs").text, 1)
    assert "None chosen" in run_row(anna.get("/jobs").text, 1)


def test_retry(full: None, ben: TestClient, queue: QueueStore, wakes: list[bool]) -> None:
    def failed() -> int:
        return queue.runs(run_id=3)[0].counts["failed"]

    (task, *_) = queue.tasks(TaskFilter(run_id=3, error_code="bot_protection")).items
    assert failed() == 7
    ben.post("/jobs/reading/3/retry", data={"task": str(task.id)})
    assert failed() == 6
    ben.post("/jobs/reading/3/retry", data={"error": "timeout"})
    assert failed() == 4
    answer = ben.post("/jobs/reading/3/retry", data={"next": "/jobs?state=failed"})
    assert failed() == 0
    assert answer.headers["location"] == "/jobs?state=failed"
    assert len(wakes) == 4 - 1
    assert ben.post("/jobs/reading/3/retry", data={"task": "x"}).status_code == 422


def test_a_retry_while_the_source_is_in_use(
    full: None, ben: TestClient, queue: QueueStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*_args: object) -> int:
        raise SourceBusyError

    monkeypatch.setattr(queue, "retry_failed", busy)
    answer = ben.post("/jobs/reading/3/retry", data={})
    assert answer.status_code == 409
    assert CATALOGUES["en"]["problem.source_busy"] in answer.text


def test_a_cancelled_run_offers_no_retry(
    full: None, anna: TestClient, ben: TestClient, queue: QueueStore
) -> None:
    queue.cancel(3)
    row = job_row(ben.get("/jobs").text, "job-reading-3")
    assert re.search(r"Stopped 14 of 35 pages read", row), row
    page = ben.get("/jobs?run=3&state=failed").text
    assert len(rows(page)) == 7
    assert not re.search(r'id="task-\d+-retry"', page)
    assert re.search(r'id="task-\d+-retry"', ben.get("/jobs?run=2&state=failed").text)
    assert "2 pages could not be read" in text_of(anna.get("/").text)

    # An open page may still have the button.
    data = {"task": "19", "next": "/jobs?run=3&state=failed"}
    answer = ben.post("/jobs/reading/3/retry", data=data)
    assert answer.headers["location"] == "/jobs?run=3&state=failed&note=no_retry"
    page = ben.get(answer.headers["location"]).text
    assert "No page is tried again" in text_of(page)
    assert "note=" not in page
    assert ben.post("/jobs/reading/3/retry", data={}).headers["location"] == "/jobs?note=no_retry"
    assert "No page is tried again" not in text_of(ben.get("/jobs?note=x").text)


def test_a_job_that_cannot_exist(ben: TestClient) -> None:
    for path in ("reading/x/pause", f"reading/{'9' * 40}/stop", "nothing/1/stop"):
        assert ben.post(f"/jobs/{path}", data={"sure": "yes"}).status_code == 404
    for run_id in ("9", "x"):
        assert ben.post(f"/jobs/reading/{run_id}/retry", data={}).status_code == 404


def test_no_way_out(ben: TestClient, queue: QueueStore) -> None:
    queue.create_run("R", urls(2), OPTIONS)
    for target in ("//evil.example", "https://evil.example", "/users", ""):
        answer = ben.post("/jobs/reading/1/pause", data={"next": target})
        assert answer.headers["location"] == "/jobs"


# The pages


def test_filters_in_the_address(full: None, anna: TestClient) -> None:
    def found(query: str) -> list[str]:
        return rows(anna.get(f"/jobs?{query}").text)

    set_cookie(anna, "list_rows", "100")
    assert len(found("run=3")) == 35
    assert len(found("run=3&state=failed")) == 7
    assert len(found("error=timeout")) == 4
    assert len(found("text=GESCHICHTE")) == 8
    assert 0 < len(found("worker=2")) < 40
    assert (
        len(found("view=pages&run=x&state=nope&worker=&error=%3Cb%3E&page=-1")) == 60
    )  # all ignored
    page = anna.get("/jobs?run=3&state=failed&error=timeout&text=a%22b").text
    assert re.search(r'<option value="failed" selected', page)
    assert '<input type="hidden" name="run" value="3">' in page
    assert 'value="a&#34;b"' in page
    assert "No page fits" in text_of(page)


def test_the_pages_of_a_source(app: FastAPI, ben: TestClient, queue: QueueStore) -> None:
    first, second, unread = (
        add_list(app, urls(1), name=name) for name in ("Recipes", "<b>Maps</b>", "Three")
    )
    queue.create_run("Recipes 1", urls(3), OPTIONS, source_id=first)
    queue.create_run("Maps 1", urls(2, "maps.example"), OPTIONS, source_id=second)
    # A source alone narrows the jobs.
    for page in (
        ben.get(f"/jobs?source={first}").text,
        ben.get(f"/jobs/live?source={first}", headers=HTMX).text,
    ):
        assert 'id="job-reading-1"' in page
        assert 'id="job-reading-2"' not in page
        assert not rows(page)
        assert f'href="/jobs?view=pages&amp;source={first}"' in page
    page = ben.get(f"/jobs?view=pages&source={first}").text
    assert len(rows(page)) == 3
    assert f'<option value="{first}" selected>Recipes</option>' in page
    assert "&lt;b&gt;Maps&lt;/b&gt;" in page
    assert "Three" not in page  # nothing of it was ever here
    assert f'hx-get="/jobs/pages?view=pages&amp;source={first}"' in page
    assert len(rows(ben.get(f"/jobs?source={second}&state=queued").text)) == 2
    old = ben.get(f"/jobs?view=pages&source={unread}").text
    assert f'<option value="{unread}" selected>Three' in old


def test_many_jobs_have_pages(ben: TestClient, queue: QueueStore) -> None:
    for number in range(30):
        queue.create_run(f"Run {number}", urls(1), OPTIONS)
    page = ben.get("/jobs").text
    assert page.count('<tr role="row" id="job-') == 25
    assert sheet_of(page) == (1, 2)
    page = ben.get("/jobs?page=2").text
    assert page.count('<tr role="row" id="job-') == 5
    assert 'hx-get="/jobs/live?page=2"' in page
    page = ben.get("/").text
    assert page.count('<tr role="row" id="job-') == 5
    assert "and 25 more" in text_of(page)


def test_a_run_says_that_it_works(
    app: FastAPI, ben: TestClient, queue: QueueStore, database: Database, clock: Clock
) -> None:
    """A run that just began is no trouble, and one that goes on says for how long."""
    ready_worker(workers_of(app))
    run_id = queue.create_run("R", urls(130), OPTIONS)
    page = ben.get("/jobs").text
    card = run_row(page, run_id)
    assert "R Read pages Running 0 of 130" in card
    assert "Waiting" not in card
    begun = clock()
    clock.advance(minutes=1)
    for task_id in range(1, 11):
        set_task(database, task_id, state="done", sent_at=begun, finished_at=clock())
    text = run_row(ben.get("/jobs").text, run_id)
    assert "10 of 130 pages finished, about 12 more minutes" in text


def test_a_page_that_is_gone_offers_no_retry(
    ben: TestClient, queue: QueueStore, database: Database, clock: Clock
) -> None:
    run_id = queue.create_run("R", urls(1), OPTIONS)
    set_task(database, 1, state="failed", error_code="page_gone", finished_at=clock())
    page = ben.get(f"/jobs?run={run_id}").text
    assert CATALOGUES["en"]["error.page_gone.what"] in text_of(page).partition("Why were")[2]
    assert f"/jobs/reading/{run_id}/retry" not in page.partition('id="pages"')[0]


def test_the_filter_stays_in_every_link(full: None, ben: TestClient) -> None:
    page = ben.get("/jobs?state=failed&text=a%26b%2F%2Fc").text
    assert 'hx-get="/jobs/pages?state=failed&amp;text=a%26b%2F%2Fc"' in page
    assert 'name="next" value="/jobs?state=failed&amp;text=a%26b%2F%2Fc"' in page
    first = ben.get("/jobs?text=example").text
    assert 'href="/jobs?text=example&amp;page=2#pages"' in first
    assert sheet_of(first) == (1, 3)
    assert len(rows(ben.get("/jobs?text=example&page=3").text)) == 60 - 50
    assert sheet_of(ben.get("/jobs?text=example&page=99").text) == (3, 3)


def test_users_do_not_see_the_workers(full: None, anna: TestClient, ben: TestClient) -> None:
    for path in ("/jobs", "/jobs?worker=1", "/"):
        assert "Hetzner" not in ben.get(path).text
    assert "Hetzner" in anna.get("/jobs").text
    assert rows(ben.get("/jobs?worker=1").text) == rows(ben.get("/jobs").text)


def test_an_error_says_what_happened_and_what_to_do(full: None, ben: TestClient) -> None:
    (row, *_) = rows(ben.get("/jobs?error=bot_protection").text)
    assert "does not let programs in" in row
    assert "Ask" in row
    assert "403" in row
    assert "Try again" in row
    assert "3 attempts" in row


def test_a_long_address_is_shortened_but_whole_in_the_details(full: None, ben: TestClient) -> None:
    page = ben.get("/jobs?text=lernportal-beispiel").text
    (row,) = rows(page)
    assert "…" in row
    assert LONG_URL in row
    assert f'href="{LONG_URL}" target="_blank" rel="noopener noreferrer"' in page


def test_foreign_text_is_inert(
    app: FastAPI, ben: TestClient, queue: QueueStore, database: Database
) -> None:
    script = "<script>alert(1)</script>"
    bad = ["javascript:alert(1)", f"https://a.example/{script}", "data:text/html,x"]
    queue.create_run(f"{script}title", bad, OPTIONS)
    set_task(database, 2, state="failed", error_code="<b>new</b>", error_message=script)

    assert "<script>alert" not in ben.get("/jobs").text
    for page in (ben.get("/jobs?run=1").text, ben.get("/jobs/pages", headers=HTMX).text):
        assert "<script>alert" not in page
        assert "<b>new" not in page
        assert 'href="javascript' not in page
        assert 'href="data:' not in page
        assert "javascript:alert(1)" in text_of(page)
    page = ben.post("/jobs/reading/1/stop", data={"sure": ""}).text
    assert "<script>alert" not in page


# The live parts


def test_the_live_parts(full: None, ben: TestClient) -> None:
    page = ben.get("/jobs?run=3").text
    runs = ben.get("/jobs/live?run=3", headers=HTMX).text
    tasks = ben.get("/jobs/pages?run=3", headers=HTMX).text
    assert "<html" not in runs + tasks
    assert run_row(runs, 3) == run_row(page, 3)
    assert rows(tasks) == rows(page)
    assert "data-finished" in ben.get("/jobs/live", headers=HTMX).text
    answer = ben.get("/jobs/pages?run=3")
    assert answer.headers["location"] == "/jobs?run=3"


def test_the_old_addresses(full: None, ben: TestClient) -> None:
    for old, new in (
        ("/queue", "/jobs"),
        ("/queue?run=3&state=failed&text=a%26b", "/jobs?run=3&state=failed&text=a%26b"),
        ("/queue/tasks?run=3", "/jobs?run=3"),
    ):
        answer = ben.get(old)
        assert (answer.status_code, answer.headers["location"]) == (303, new)
    # A page that is still open from before does not get a whole page into its middle.
    answer = ben.get("/queue/runs?run=3", headers=HTMX)
    assert (answer.status_code, answer.headers["hx-redirect"]) == (204, "/jobs?run=3")


def test_every_control_in_a_live_part_has_an_id(full: None, anna: TestClient) -> None:
    """htmx gives the focus back to the element with the same id."""
    for path in ("/jobs/live", "/jobs/pages", "/workers/live"):
        part = anna.get(path, headers=HTMX).text
        controls = re.findall(r"<(?:a|button|details|summary)\b[^>]*>", part)
        ids = [re.search(r'\bid="([^"]+)"', one) for one in controls]
        assert controls
        assert all(ids), path
        names = re.findall(r'\sid="([^"]+)"', part)
        assert len(names) == len(set(names))


@pytest.mark.parametrize(
    ("path", "current", "expected"),
    [
        ("/jobs/live", "http://testserver/jobs?state=failed", "/jobs?state=failed"),
        ("/jobs/pages", "http://testserver/jobs", "/jobs"),
        ("/workers/live", "http://testserver/workers", "/workers"),
        ("/jobs/pages", "https://evil.example//x", "/"),
        ("/jobs/pages", "http://[", "/"),
    ],
)
def test_an_expired_session_leads_to_the_login(
    app: FastAPI, anna: TestClient, path: str, current: str, expected: str
) -> None:
    answer = browse(app).get(path, headers=HTMX | {"hx-current-url": current})
    assert answer.status_code == 204
    assert answer.headers["hx-redirect"] == f"/login?next={quote(expected, safe='')}"
    assert answer.text == ""


def test_a_lost_role_reloads_the_page(ben: TestClient) -> None:
    answer = ben.get("/workers/live", headers=HTMX)
    assert (answer.status_code, answer.headers["hx-refresh"]) == (403, "true")


# The start page


def test_the_start_page(full: None, anna: TestClient, ben: TestClient) -> None:
    page = anna.get("/").text
    assert "1 worker is not working right now." in text_of(page)
    assert "21 of 35 pages finished" in run_row(page, 3)
    assert "0 of 7 pages finished" in run_row(page, 4)
    assert 'action="/jobs/reading/3/stop"' in page
    assert 'name="next" value="/"' in page
    # What to open up, what runs, and then the rest.
    assert page.index('id="doors"') < page.index('id="running"') < page.index('id="needs"')
    page = ben.get("/").text
    assert "worker" not in text_of(page)
    assert "21 of 35 pages finished" in run_row(page, 3)
    part = ben.get("/jobs/now", headers=HTMX).text
    assert run_row(part, 3) == run_row(page, 3)
    assert ben.get("/jobs/now").headers["location"] == "/"


def test_the_start_page_without_a_job(app: FastAPI, ben: TestClient, queue: QueueStore) -> None:
    ready_worker(workers_of(app))
    page = ben.get("/").text
    assert 'id="running"' not in page
    assert 'hx-get="/jobs/now"' in page
    assert re.search(r'id="door-order" href="/orders/new"', page)
    assert re.search(r'id="door-source" href="/sources/new"', page)


def test_the_start_page_marks_what_is_broken(full: None, anna: TestClient, ben: TestClient) -> None:
    def needs(client: TestClient) -> str:
        page = client.get("/").text
        return text_of(page[page.index('id="needs"') :].partition("</section>")[0])

    assert "Problem 1 worker is not working right now." in needs(anna)
    assert "9 pages could not be read" in needs(anna)
    # The pages are all there is, but for somebody who sees no workers.
    assert "9 pages could not be read" in needs(ben)
    assert CATALOGUES["en"]["start.needs_nothing"] not in needs(ben)


def test_the_first_step(anna: TestClient, ben: TestClient, accounts: AccountService) -> None:
    assert "Connect your first worker" in text_of(anna.get("/").text)
    assert "Connect your first worker" not in text_of(ben.get("/").text)
    assert "admin" in text_of(ben.get("/").text)


def test_times_carry_the_exact_moment(full: None, ben: TestClient, clock: Clock) -> None:
    page = ben.get("/jobs?run=3").text
    assert re.search(
        r'<time datetime="2026-12-24T10:28:00\+00:00" title="2026-12-24, 11:28 \(Europe/Berlin\)">'
        "2 minutes ago</time>",
        page,
    )


def buttons(page: str, name: str) -> dict[str, str]:
    """The classes of the buttons that end a card, by their ids."""
    card = re.search(rf'<article[^>]*id="{name}".*?</article>', page, re.DOTALL)
    assert card
    end = card[0][card[0].index("card-action") :]
    found = {}
    for tag in re.findall(rf'<(?:button|a)\b[^>]*id="{name}-[^>]*>', end):
        id_, class_ = re.search(r'id="([^"]*)"', tag), re.search(r'class="([^"]*)"', tag)
        assert id_
        found[id_[1].removeprefix(f"{name}-")] = class_[1] if class_ else ""
    return found


def test_only_what_helps_stands_out(full: None, anna: TestClient) -> None:
    known = {"check": "secondary small", "edit": "button secondary small"}
    known |= {"enabled": "secondary small", "remove": "link"}
    assert buttons(anna.get("/workers").text, "worker-1") == known
