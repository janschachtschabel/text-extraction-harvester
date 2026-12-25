"""The queue as all users see and steer it."""

import re
from datetime import timedelta
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from conftest import Clock
from harvester.accounts.service import AccountService
from harvester.db import Database
from harvester.queue.dispatcher import Dispatcher
from harvester.queue.models import SitePause
from harvester.queue.store import QueueStore, TaskFilter
from harvester.sources.errors import SourceBusyError
from harvester.ui.i18n import CATALOGUES
from harvester.workers.service import CheckResult
from queue_tools import OPTIONS, ready_worker, urls
from ui.conftest import browse, set_cookie, sheet_of, text_of
from ui.queue_data import LONG_URL, fill, queue_of, set_task, workers_of
from ui.source_data import add_list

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


def run_card(page: str, run_id: int) -> str:
    found = re.search(rf'<article[^>]*id="run-{run_id}".*?</article>', page, re.DOTALL)
    assert found, run_id
    return text_of(found[0])


def rows(page: str) -> list[str]:
    body = page.partition("<tbody")[2].partition("</tbody>")[0]
    return [text_of(row) for row in re.findall(r"<tr\b.*?</tr>", body, re.DOTALL)]


# The runs


def test_an_empty_queue(ben: TestClient) -> None:
    page = text_of(ben.get("/queue").text)
    assert "nothing to do" in page


def test_the_runs(full: None, ben: TestClient) -> None:
    page = ben.get("/queue").text

    active = run_card(page, 3)
    assert "Lernportal Mathematik Running" in active
    assert "21 of 35 pages finished" in active
    for text in ("14 read", "7 not read", "6 in work", "8 waiting"):
        assert text in active
    assert re.search(r'<progress[^>]*max="35"[^>]*value="21"', page)
    paused = run_card(page, 2)
    assert "Somebody has paused this run" in paused
    assert "Go on" in paused
    assert "Finished" in run_card(page, 1)
    assert "1 read in part" in run_card(page, 1)


def test_why_nothing_moves(
    app: FastAPI, anna: TestClient, ben: TestClient, queue: QueueStore, database: Database
) -> None:
    workers = workers_of(app)
    queue.create_run("R", urls(2), OPTIONS)

    def why(client: TestClient = ben) -> str:
        return run_card(client.get("/queue").text, 1)

    assert "no worker" in why()
    assert "Tell an admin" in why()
    assert "To the workers" in why(anna)
    worker = ready_worker(workers, unblock=False)
    assert "next pages are about to start" in why()
    queue.create_run("C", urls(1), OPTIONS, contract=True)
    assert "full extraction" in run_card(ben.get("/queue").text, 2)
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
    page = ben.get("/queue").text
    assert "example.org has asked for a break. It goes on in 5 minutes ." in run_card(page, 1)
    with database.write() as session:
        cause = "https://www.example.org/slow?a=<b>"
        session.get_one(SitePause, "example.org").causes = ["https://example.org/1", cause]
    named = f"www.example.org has asked for a break, at this page: {cause}. It goes on in"
    assert named in run_card(ben.get("/queue").text, 1)
    assert 'title="2026-12-24, 11:35 (Europe/Berlin)">in 5 minutes</time>' in page


def test_a_wait_for_the_next_attempt(
    app: FastAPI, ben: TestClient, queue: QueueStore, database: Database, clock: Clock
) -> None:
    ready_worker(workers_of(app))
    queue.create_run("R", urls(1), OPTIONS)
    start = clock()
    clock.advance(minutes=-2)
    set_task(database, 1, not_before=start, error_code="timeout", attempts=1)

    page = ben.get("/queue").text
    assert "tried again. It goes on in 2 minutes ." in run_card(page, 1)
    assert "Next attempt in 2 minutes" in rows(page)[0]
    assert "took too long" in rows(page)[0]


# Steering


def test_pause_resume_cancel(ben: TestClient, queue: QueueStore, wakes: list[bool]) -> None:
    queue.create_run("R", urls(2), OPTIONS)
    data = {"next": "/queue?run=1"}

    answer = ben.post("/queue/runs/1/pause", data=data)
    assert (answer.status_code, answer.headers["location"]) == (303, "/queue?run=1")
    assert queue.runs()[0].state == "paused"
    ben.post("/queue/runs/1/resume", data=data)
    assert queue.runs()[0].state == "active"

    answer = ben.post("/queue/runs/1/cancel", data=data | {"sure": ""})
    assert answer.status_code == 200
    assert "Cancel R?" in text_of(answer.text)
    assert 'value="/queue?run=1"' in answer.text
    assert queue.runs()[0].state == "active"
    ben.post("/queue/runs/1/cancel", data=data | {"sure": "yes"})
    assert queue.runs()[0].state == "cancelled"
    assert len(wakes) == 3


def test_retry(full: None, ben: TestClient, queue: QueueStore, wakes: list[bool]) -> None:
    def failed() -> int:
        return queue.runs(run_id=3)[0].counts["failed"]

    (task, *_) = queue.tasks(TaskFilter(run_id=3, error_code="bot_protection")).items
    assert failed() == 7
    ben.post("/queue/runs/3/retry", data={"task": str(task.id)})
    assert failed() == 6
    ben.post("/queue/runs/3/retry", data={"error": "timeout"})
    assert failed() == 4
    answer = ben.post("/queue/runs/3/retry", data={"next": "/queue?state=failed"})
    assert failed() == 0
    assert answer.headers["location"] == "/queue?state=failed"
    assert len(wakes) == 4 - 1
    assert ben.post("/queue/runs/3/retry", data={"task": "x"}).status_code == 422


def test_a_retry_while_the_source_is_in_use(
    full: None, ben: TestClient, queue: QueueStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*_args: object) -> int:
        raise SourceBusyError

    monkeypatch.setattr(queue, "retry_failed", busy)
    answer = ben.post("/queue/runs/3/retry", data={})
    assert answer.status_code == 409
    assert CATALOGUES["en"]["problem.source_busy"] in answer.text


def test_a_cancelled_run_offers_no_retry(
    full: None, anna: TestClient, ben: TestClient, queue: QueueStore
) -> None:
    queue.cancel(3)
    page = ben.get("/queue?run=3&state=failed").text
    assert len(rows(page)) == 7
    assert not re.search(r'id="task-\d+-retry"', page)
    assert re.search(r'id="task-\d+-retry"', ben.get("/queue?run=2&state=failed").text)
    assert "2 pages could not be read" in text_of(anna.get("/").text)

    # An open page may still have the button.
    data = {"task": "19", "next": "/queue?run=3&state=failed"}
    answer = ben.post("/queue/runs/3/retry", data=data)
    assert answer.headers["location"] == "/queue?run=3&state=failed&note=no_retry"
    page = ben.get(answer.headers["location"]).text
    assert "No page is tried again" in text_of(page)
    assert "note=" not in page
    assert ben.post("/queue/runs/3/retry", data={}).headers["location"] == "/queue?note=no_retry"
    assert "No page is tried again" not in text_of(ben.get("/queue?note=x").text)


def test_a_run_that_does_not_exist(ben: TestClient) -> None:
    for run_id in ("9", "x", "9" * 40):
        for action in ("pause", "resume", "cancel", "retry"):
            answer = ben.post(f"/queue/runs/{run_id}/{action}", data={"sure": "yes"})
            assert answer.status_code == 404


def test_no_way_out(ben: TestClient, queue: QueueStore) -> None:
    queue.create_run("R", urls(2), OPTIONS)
    for target in ("//evil.example", "https://evil.example", "/users", ""):
        answer = ben.post("/queue/runs/1/pause", data={"next": target})
        assert answer.headers["location"] == "/queue"


# The pages


def test_filters_in_the_address(full: None, anna: TestClient) -> None:
    def found(query: str) -> list[str]:
        return rows(anna.get(f"/queue?{query}").text)

    set_cookie(anna, "list_rows", "100")
    assert len(found("run=3")) == 35
    assert len(found("run=3&state=failed")) == 7
    assert len(found("error=timeout")) == 4
    assert len(found("text=GESCHICHTE")) == 8
    assert 0 < len(found("worker=2")) < 40
    assert len(found("run=x&state=nope&worker=&error=%3Cb%3E&page=-1")) == 60  # all ignored
    page = anna.get("/queue?run=3&state=failed&error=timeout&text=a%22b").text
    assert re.search(r'<option value="failed" selected', page)
    assert re.search(r'<option value="3" selected', page)
    assert 'value="a&#34;b"' in page
    assert "No page fits" in text_of(page)


def test_the_pages_of_a_source(app: FastAPI, ben: TestClient, queue: QueueStore) -> None:
    first, second = (add_list(app, urls(1), name=name) for name in ("Recipes", "<b>Maps</b>"))
    queue.create_run("Recipes 1", urls(3), OPTIONS, source_id=first)
    queue.create_run("Maps 1", urls(2, "maps.example"), OPTIONS, source_id=second)
    for number in range(21):  # so many that the first run is none of the last ones
        queue.cancel(queue.create_run(f"Other {number}", urls(1), OPTIONS))
    queue.cancel(1)
    page = ben.get(f"/queue?source={first}").text
    assert len(rows(page)) == 3
    assert f'<option value="{first}" selected>Recipes</option>' in page
    assert "&lt;b&gt;Maps&lt;/b&gt;" in page
    choice = page.partition('id="filter-run"')[2].partition("</select>")[0]
    assert "Recipes 1" in choice  # only the runs of this source
    assert "Maps 1" not in choice
    assert f'hx-get="/queue/tasks?source={first}"' in page
    assert page.index('id="filter-source"') < page.index('id="filter-run"')
    assert len(rows(ben.get(f"/queue?source={second}&state=queued").text)) == 2
    assert rows(ben.get("/queue?source=x").text) == rows(ben.get("/queue").text)


def test_only_what_belongs_to_the_chosen_source(
    app: FastAPI, ben: TestClient, queue: QueueStore
) -> None:
    first, second, unread = (add_list(app, urls(1), name=name) for name in ("One", "Two", "Three"))
    queue.create_run("Of the first", urls(1), OPTIONS, source_id=first)
    queue.create_run("Of the second", urls(1), OPTIONS, source_id=second)
    path = f"/queue?source={first}"
    for text in (ben.get(path).text, ben.get(f"/queue/runs?source={first}", headers=HTMX).text):
        assert 'id="run-1"' in text
        assert 'id="run-2"' not in text
    page = ben.get("/queue").text
    choice = page.partition('id="filter-source"')[2].partition("</select>")[0]
    assert "Two" in choice
    assert "Three" not in choice  # nothing of it was ever here
    # Unless it was asked for, by a link of an old bookmark.
    assert f'<option value="{unread}" selected>Three' in ben.get(f"/queue?source={unread}").text

    # Another source changes the runs to choose from at once.
    assert 'hx-get="/queue/choices"' in page
    part = ben.get(f"/queue/choices?source={second}&run=1", headers=HTMX).text
    assert "Of the second" in part
    assert "Of the first" not in part
    assert "selected" not in part
    assert ben.get(f"/queue/choices?source={first}").headers["location"] == path


@pytest.mark.parametrize(("count", "folded"), [(6, 0), (7, 2), (40, 35)])
def test_many_runs_do_not_fill_the_page(
    ben: TestClient, queue: QueueStore, count: int, folded: int
) -> None:
    for number in range(4):
        queue.cancel(queue.create_run(f"Over {number}", urls(1), OPTIONS))
    ids = [queue.create_run(f"Run {n}", urls(1), OPTIONS) for n in range(count)]
    queue.pause(ids[-1])
    page = ben.get("/queue").text
    runs = page[page.index('class="card run"') : page.index('id="pages"')]
    shown, _, rest = runs.partition('<details class="older" id="more-runs"')
    if folded:
        assert shown.count('class="card run"') == count - folded
        assert f"{folded} more runs that are not over" in text_of(rest)
        assert rest.partition('id="older-runs"')[0].count('class="card run"') == folded
    else:
        assert rest == ""
    # What waits for somebody is never the one that is folded away.
    assert shown.index(f'id="run-{ids[-1]}"') < shown.index('id="run-', 5 + runs.index("run-"))


def test_a_run_says_that_it_works(
    app: FastAPI, ben: TestClient, queue: QueueStore, database: Database, clock: Clock
) -> None:
    """A run that just began is no trouble, and one that goes on says for how long."""
    ready_worker(workers_of(app))
    run_id = queue.create_run("R", urls(130), OPTIONS)
    page = ben.get("/queue").text
    card = run_card(page, run_id)
    assert "R Running" in card
    assert "Waiting" not in card
    assert "notice-warn" not in page[page.index('id="run-1"') : page.index('id="pages"')]
    begun = clock()
    clock.advance(minutes=1)
    for task_id in range(1, 11):
        set_task(database, task_id, state="done", sent_at=begun, finished_at=clock())
    text = run_card(ben.get("/queue").text, run_id)
    assert "10 of 130 pages finished , about 12 more minutes" in text  # the space is a tag


def test_a_page_that_is_gone_offers_no_retry(
    ben: TestClient, queue: QueueStore, database: Database, clock: Clock
) -> None:
    run_id = queue.create_run("R", urls(1), OPTIONS)
    set_task(database, 1, state="failed", error_code="page_gone", finished_at=clock())
    page = ben.get("/queue").text
    assert CATALOGUES["en"]["error.page_gone.what"] in run_card(page, run_id)
    assert f"/queue/runs/{run_id}/retry" not in page.partition('id="pages"')[0]


def test_an_old_run_can_be_chosen(ben: TestClient, queue: QueueStore) -> None:
    for number in range(1, 24):
        queue.cancel(queue.create_run(f"Number {number}", urls(1), OPTIONS))
    page = ben.get("/queue?run=2").text
    assert '<option value="2" selected>Number 2</option>' in page
    assert "Number 1<" not in page
    assert "selected" not in ben.get("/queue?run=99").text


def test_the_filter_stays_in_every_link(full: None, ben: TestClient) -> None:
    page = ben.get("/queue?state=failed&text=a%26b%2F%2Fc").text
    assert 'hx-get="/queue/tasks?state=failed&amp;text=a%26b%2F%2Fc"' in page
    assert 'name="next" value="/queue?state=failed&amp;text=a%26b%2F%2Fc"' in page
    first = ben.get("/queue?text=example").text
    assert 'href="/queue?text=example&amp;page=2#pages"' in first
    assert sheet_of(first) == (1, 3)
    assert len(rows(ben.get("/queue?text=example&page=3").text)) == 60 - 50
    assert sheet_of(ben.get("/queue?text=example&page=99").text) == (3, 3)


def test_users_do_not_see_the_workers(full: None, anna: TestClient, ben: TestClient) -> None:
    for path in ("/queue", "/queue?worker=1", "/"):
        assert "Hetzner" not in ben.get(path).text
    assert "Hetzner" in anna.get("/queue").text
    assert rows(ben.get("/queue?worker=1").text) == rows(ben.get("/queue").text)


def test_an_error_says_what_happened_and_what_to_do(full: None, ben: TestClient) -> None:
    (row, *_) = rows(ben.get("/queue?error=bot_protection").text)
    assert "does not let programs in" in row
    assert "Ask" in row
    assert "403" in row
    assert "Try again" in row
    assert "3 attempts" in row


def test_a_long_address_is_shortened_but_whole_in_the_details(full: None, ben: TestClient) -> None:
    page = ben.get("/queue?text=lernportal-beispiel").text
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

    for page in (ben.get("/queue").text, ben.get("/queue/tasks", headers=HTMX).text):
        assert "<script>alert" not in page
        assert "<b>new" not in page
        assert 'href="javascript' not in page
        assert 'href="data:' not in page
        assert "javascript:alert(1)" in text_of(page)
    page = ben.post("/queue/runs/1/cancel", data={}).text
    assert "<script>alert" not in page


# The live parts


def test_the_live_parts(full: None, ben: TestClient) -> None:
    page = ben.get("/queue?run=3").text
    runs = ben.get("/queue/runs?run=3", headers=HTMX).text
    tasks = ben.get("/queue/tasks?run=3", headers=HTMX).text
    assert "<html" not in runs + tasks
    assert run_card(runs, 3) == run_card(page, 3)
    assert rows(tasks) == rows(page)
    assert "data-finished" in runs
    answer = ben.get("/queue/tasks?run=3")
    assert answer.headers["location"] == "/queue?run=3"


def test_an_empty_queue_fills_itself(ben: TestClient, queue: QueueStore) -> None:
    page = ben.get("/queue?state=failed").text
    assert 'hx-get="/queue/first?state=failed"' in page
    part = ben.get("/queue/first", headers=HTMX)
    assert (part.status_code, 'id="filter-run"' in part.text) == (200, False)
    assert "nothing to do" in text_of(part.text)

    queue.create_run("R", urls(2), OPTIONS)
    part = ben.get("/queue/first", headers=HTMX)
    assert part.status_code == 286  # htmx: take it and stop asking
    assert "<html" not in part.text
    assert 'id="filter-run"' in part.text
    assert len(rows(part.text)) == 2
    assert 'hx-get="/queue/first' not in part.text
    assert ben.get("/queue/first?run=1").headers["location"] == "/queue?run=1"


def test_every_control_in_a_live_part_has_an_id(full: None, anna: TestClient) -> None:
    """htmx gives the focus back to the element with the same id."""
    for path in ("/queue/runs", "/queue/tasks", "/workers/live"):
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
        ("/queue/runs", "http://testserver/queue?state=failed", "/queue?state=failed"),
        ("/queue/tasks", "http://testserver/queue", "/queue"),
        ("/workers/live", "http://testserver/workers", "/workers"),
        ("/queue/tasks", "https://evil.example//x", "/"),
        ("/queue/tasks", "http://[", "/"),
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
    page = text_of(anna.get("/").text)
    assert "1 worker is not working right now." in page
    assert "Lernportal Mathematik : 21 of 35 pages finished" in page
    assert "Partnerverlag : 0 of 7 pages finished" in page
    page = text_of(ben.get("/").text)
    assert "worker" not in page
    assert "Lernportal Mathematik : 21 of 35 pages finished" in page


def test_the_start_page_marks_what_is_broken(full: None, anna: TestClient, ben: TestClient) -> None:
    """Where one looks for it, and not below what is running."""
    page = anna.get("/").text
    needs = page[page.index('id="needs"') : page.index('id="running"')]
    assert "Problem 1 worker is not working right now." in text_of(needs)
    assert "9 pages could not be read" in text_of(needs)
    # The pages are all there is, but for somebody who sees no workers.
    page = ben.get("/").text
    needs = page[page.index('id="needs"') : page.index('id="running"')]
    assert "9 pages could not be read" in text_of(needs)
    assert CATALOGUES["en"]["start.needs_nothing"] not in text_of(needs)


def test_the_first_step(anna: TestClient, ben: TestClient, accounts: AccountService) -> None:
    assert "Connect your first worker" in text_of(anna.get("/").text)
    assert "Connect your first worker" not in text_of(ben.get("/").text)
    assert "admin" in text_of(ben.get("/").text)


def test_times_carry_the_exact_moment(full: None, ben: TestClient, clock: Clock) -> None:
    page = ben.get("/queue?run=3").text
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
    page = anna.get("/queue").text
    assert buttons(page, "run-3") == {
        "pause": "secondary small",
        "retry": "secondary small",
        "cancel": "link",
    }
    assert buttons(page, "run-2") == {"pause": "", "retry": "secondary small", "cancel": "link"}
    known = {"check": "secondary small", "edit": "button secondary small"}
    known |= {"enabled": "secondary small", "remove": "link"}
    assert buttons(anna.get("/workers").text, "worker-1") == known
