"""Updates, their schedule and the history in the pages."""

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, get_args
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from sqlalchemy import insert, select, update
from starlette.testclient import TestClient

from conftest import Clock
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.exports.models import Export
from harvester.llm.errors import PauseReason
from harvester.llm.profiles import ProfileData
from harvester.records.models import Record
from harvester.sources.models import Page, Source
from harvester.sources.search import SearchOrder
from harvester.sources.service import FoundPage, PageFilter, SourceDraft, SourceMetadata
from harvester.ui.i18n import CATALOGUES, LANGUAGES
from harvester.ui.templating import day_time
from harvester.ui.update_report import hits_text
from harvester.updates.models import Change, Update
from harvester.updates.schedule import Every, ScheduleProblem
from harvester.updates.service import UpdateService, UpdateState, UpdateWait
from ui import conftest
from ui.conftest import browse, error_at
from ui.source_data import (
    HTMX,
    PAGES,
    SITE,
    add_discovery,
    add_list,
    add_records,
    add_run,
    add_update,
    add_website,
    compute,
    page_ids,
    sources_of,
)
from ui.test_search import add_search

READ = [f"{SITE}articles/{n}" for n in range(1, 11)]
MORNING = datetime(2026, 12, 24, 5, tzinfo=UTC)  # 6:00 in Berlin


def text_of(page: str) -> str:
    """The visible words, without the space that a tag leaves before a sign."""
    return re.sub(r" ([.,:)])", r"\1", conftest.text_of(page))


def updates_of(app: FastAPI) -> UpdateService:
    service = app.state.updates
    assert isinstance(service, UpdateService)
    return service


@pytest.fixture
def school(app: FastAPI, database: Database, clock: Clock, ben: TestClient) -> int:
    """A website of which ten pages were chosen and read."""
    source_id = add_website(app, database)
    ids = page_ids(database, source_id)
    sources_of(app).decide_pages(source_id, [ids[url] for url in READ], True)
    sources_of(app).decide_filtered(source_id, _open(), False)
    add_records(database, clock, source_id, READ)
    add_run(database, clock, source_id)
    return source_id


def _open() -> Any:
    return PageFilter(decision="open")


def main_buttons(page: str) -> list[str]:
    """What the head of a source offers first: its buttons that are not secondary."""
    head = page[page.index("source-head") : page.index('class="tabs"')]
    found = re.findall(r"<(?:button|a)\b([^>]*)>(.*?)</(?:button|a)>", head, re.DOTALL)
    return [
        text_of(text)
        for tag, text in found
        if "secondary" not in tag and ("<button" in f"<button{tag}") and _is_button(tag, head)
    ]


def _is_button(tag: str, head: str) -> bool:
    return f"<button{tag}" in head or 'class="button"' in tag


# The head


def test_the_main_button_follows_the_state(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    source_id = add_website(app, database)
    path = f"/sources/{source_id}"
    sources_of(app).decide_node(source_id, "school.example/articles/", "", True)
    assert main_buttons(ben.get(path).text) == ["Continue with 65 pages"]
    assert "updated by itself" not in ben.get(path).text  # one step after the other

    add_records(database, clock, source_id, [page.url for page in PAGES if "articles" in page.url])
    add_run(database, clock, source_id)
    page = ben.get(path).text
    # The results come first until somebody has made a file of them.
    assert main_buttons(page) == ["Show the results"]
    assert page.index('id="source-results"') < page.index('id="source-update"')
    assert page.count('id="source-results"') == 1
    with database.write() as session:
        file = Export(source_id=source_id, format="csv", state="ready", created_at=clock())
        file.options = {"content": False}
        session.add(file)
    page = ben.get(path).text
    assert main_buttons(page) == ["Update"]
    assert "Not updated by itself. Set up a schedule" in text_of(page)
    assert f'href="{path}/settings#schedule"' in page

    # What was chosen since then comes first; the update stays beside it.
    ids = page_ids(database, source_id)
    sources_of(app).decide_pages(source_id, [ids[SITE]], True)
    page = ben.get(path).text
    assert main_buttons(page) == ["Start reading: 1 page"]
    assert 'id="source-update"' in page


def test_a_click_begins_an_update(app: FastAPI, ben: TestClient, school: int) -> None:
    path = f"/sources/{school}"
    answer = ben.post(f"{path}/update")
    assert (answer.status_code, answer.headers["location"]) == (303, path)
    # The second one of two clicks.
    assert ben.post(f"{path}/update").headers["location"] == path
    (view,) = updates_of(app).list(school)
    assert (view.trigger, view.read_all, view.created_by) == ("user", False, 2)

    page = ben.get(path).text
    assert "every 5s" in page
    assert 'id="source-update"' not in page
    assert "The update begins as soon as others are done." in text_of(page)
    head = ben.get(f"{path}/head?tab=results", headers=HTMX).text
    assert "every 5s" in head
    assert f'action="{path}/update/{view.id}/cancel"' in head

    answer = ben.post(f"{path}/update/{view.id}/cancel", data={"next": f"{path}/runs"})
    assert answer.headers["location"] == f"{path}/runs"
    assert updates_of(app).get(view.id).state == "cancelled"
    assert 'id="source-update"' in ben.get(path).text


def test_everything_again(app: FastAPI, ben: TestClient, school: int) -> None:
    page = ben.get(f"/sources/{school}").text
    fold = page[page.index('id="source-more"') :]
    assert 'name="read_all"' in fold[: fold.index("</details>")]
    ben.post(f"/sources/{school}/update", data={"read_all": "on"})
    assert updates_of(app).list(school)[0].read_all


def test_an_update_of_another_source_is_not_found(
    app: FastAPI, ben: TestClient, school: int
) -> None:
    other = add_list(app, ["https://a.example/1"])
    update_id = updates_of(app).begin(other, 1)
    for path in (f"/sources/{school}/updates/{update_id}", f"/sources/{school}/updates/99"):
        assert ben.get(path).status_code == 404
    assert ben.post(f"/sources/{school}/update/{update_id}/cancel").status_code == 404
    assert updates_of(app).get(update_id).state == "waiting"
    for path in ("update", "schedule"):
        assert ben.post(f"/sources/99/{path}", data={"every": "never"}).status_code == 404


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_last_report_in_one_line(
    ben: TestClient, database: Database, clock: Clock, school: int, language: Language
) -> None:
    client = browse(ben.app, language=language, token=ben.cookies["harvester_session"])  # type: ignore[arg-type]
    path, texts = f"/sources/{school}", CATALOGUES[language]
    counts = {"new": 3, "changed": 2, "gone": 1, "unchanged": 5, "undecided": 0, "failed": 0}
    add_update(database, clock, school, counts=counts, finished_at=MORNING, started_at=MORNING)
    page = client.get(path).text
    line = {
        "de": "Heute 6:00: 3 neu, 2 geändert, 1 verschwunden",
        "en": "Today 6:00: 3 new, 2 changed, 1 gone",
    }[language]
    assert line in text_of(page)
    assert f'href="{path}?show=gone#pages"' in page
    assert f"{path}/results?update=1&amp;status=new#records" in page

    add_update(database, clock, school, counts={"unchanged": 10})
    assert texts["update.nothing_new"] in text_of(client.get(path).text)

    add_update(database, clock, school, state="failed", reason="timeout")
    page = text_of(client.get(path).text)
    assert texts["update_state.failed"] in page
    assert texts["error.timeout.what"] in page
    add_update(database, clock, school, state="failed", reason="brand_new_code")
    page = text_of(client.get(path).text)
    assert "brand_new" not in page
    assert texts["error.unknown.what"] in page
    add_update(database, clock, school, reason="ai:cap", counts={"changed": 1})
    assert texts["update.ai_paused"] in text_of(client.get(path).text)


def test_an_update_that_had_nothing_to_read(
    ben: TestClient, database: Database, clock: Clock, school: int
) -> None:
    path = f"/sources/{school}/runs"
    add_update(database, clock, school, state="failed", reason="timeout")
    page = ben.get(path).text
    assert "did not begin" in text_of(page)
    assert "-read-all" not in page
    done = add_update(database, clock, school)
    page = ben.get(path).text
    assert "according to the website no page is new or changed" in text_of(page)
    # Whoever knows better can have everything read, once, at the newest one.
    assert page.count(f'id="update-{done}-read-all" name="read_all" value="on"') == 1


def test_the_next_update_in_the_head(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, school: int
) -> None:
    updates_of(app).set_schedule(school, "daily", "06:00", None, 1)
    page = text_of(ben.get(f"/sources/{school}").text)
    assert "Next update tomorrow 6:00. Change" in page
    assert "Not updated by itself" not in page
    clock.advance(days=3)  # the server was off, and it will be made up
    assert "Next update in a moment" in text_of(ben.get(f"/sources/{school}").text)


# The schedule


def test_a_schedule(app: FastAPI, ben: TestClient, school: int) -> None:
    path = f"/sources/{school}/settings"
    page = ben.get(path).text
    assert re.search(r'id="every-never"[^>]*checked', page)
    form = {"every": "weekly", "at": "07:30", "weekday": "2", "monthday": "1"}
    answer = ben.post(f"/sources/{school}/schedule", data=form)
    assert answer.headers["location"] == f"{path}?saved=schedule#schedule"
    source = sources_of(app).get(school)
    assert (source.schedule, source.schedule_at, source.schedule_day) == ("weekly", "07:30", 2)
    page = ben.get(f"{path}?saved=schedule").text
    assert re.search(r'id="every-weekly"[^>]*checked', page)
    assert 'value="07:30"' in page
    assert re.search(r'<option value="2" selected>Wednesday', page)
    assert "Next update 2026-12-30, 7:30." in text_of(page)

    ben.post(f"/sources/{school}/schedule", data=form | {"every": "monthly", "monthday": "31"})
    assert sources_of(app).get(school).schedule_day == 31
    ben.post(f"/sources/{school}/schedule", data={"every": "never"})
    assert sources_of(app).get(school).next_update_at is None


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"at": ""}, "at"),
        ({"at": "25:00"}, "at"),
        ({"every": "weekly", "weekday": "9"}, "weekday"),
        ({"every": "monthly", "monthday": "x"}, "monthday"),
        ({"every": "hourly"}, None),
        ({"every": ""}, None),
    ],
)
def test_a_schedule_that_makes_no_sense(
    app: FastAPI, ben: TestClient, school: int, changes: dict[str, str], field: str | None
) -> None:
    form = {"every": "daily", "at": "06:00", "weekday": "0", "monthday": "1"} | changes
    answer = ben.post(f"/sources/{school}/schedule", data=form)
    assert answer.status_code == 422
    if field:
        assert error_at(answer.text, field)
    assert sources_of(app).get(school).schedule == "never"


def test_what_a_schedule_means_before_it_is_saved(
    ben: TestClient, database: Database, school: int
) -> None:
    path = f"/sources/{school}/schedule"
    form = "every=daily&at=06:00&weekday=0&monthday=1"
    part = ben.get(f"{path}?{form}", headers=HTMX).text
    assert "<html" not in part
    assert "Next update tomorrow 6:00." in text_of(part)
    assert "USD" not in part
    assert text_of(ben.get(f"{path}?{form}&at=x", headers=HTMX).text) == ""
    assert ben.get(f"{path}?{form}").headers["location"] == f"/sources/{school}/settings#schedule"

    with database.write() as session:
        session.execute(update(Source).values(llm_enabled=True, llm_cap=Decimal(5)))
    for every, most in (("daily", 155), ("weekly", 25), ("monthly", 5)):
        query = form.replace("daily", every)
        part = ben.get(f"{path}?{query}", headers=HTMX).text
        assert f"at most {most} USD a month" in text_of(part), every
    with database.write() as session:
        session.execute(update(Source).values(llm_cap=None))
    assert "no limit" in text_of(ben.get(f"{path}?{form}", headers=HTMX).text)
    assert "USD" not in ben.get(f"{path}?every=never", headers=HTMX).text


@pytest.mark.parametrize("cap", [Decimal(5), None])
def test_without_prices_no_limit_is_promised(
    app: FastAPI,
    ben: TestClient,
    anna: TestClient,
    database: Database,
    school: int,
    cap: Decimal | None,
) -> None:
    free = ProfileData("Own", price_input=None, price_cached=None, price_output=None)
    app.state.llm_profiles.create(free, "k")
    with database.write() as session:
        session.execute(update(Source).values(llm_enabled=True, llm_cap=cap))
    path = f"/sources/{school}/schedule?every=daily&at=06:00"
    part = ben.get(path, headers=HTMX).text
    assert "No limit works" in text_of(part)
    assert "USD" not in part
    assert "at most" not in part
    assert 'href="/llm"' not in part
    assert 'href="/llm"' in anna.get(path, headers=HTMX).text


def _takes_fitting(app: FastAPI, database: Database) -> int:
    """A search order whose new hits a model with prices judges."""
    source_id = add_search(app, database, take="fitting")
    app.state.llm_profiles.create(ProfileData("Judge"), "k")
    return source_id


def test_the_schedule_of_a_search_that_takes_what_fits(
    app: FastAPI, ben: TestClient, database: Database
) -> None:
    source_id = _takes_fitting(app, database)
    path = f"/sources/{source_id}/schedule?at=06:00&weekday=0&monthday=1&every="

    def said(every: str) -> str:
        return text_of(ben.get(path + every, headers=HTMX).text)

    # Only the judging costs something.
    for every, most in (("daily", "7.75"), ("weekly", "1.25"), ("monthly", "0.25")):
        assert f"at most {most} USD a month" in said(every)
    assert "31 times 0.25 USD" in said("daily")
    assert "your limit" not in said("daily")
    assert "USD" not in said("never")
    # With the AI for the metadata it is one sum.
    with database.write() as session:
        session.execute(update(Source).values(llm_enabled=True, llm_cap=Decimal(5)))
    daily = said("daily")
    assert daily.count("a month") == 1
    assert "at most 162.75 USD a month" in daily
    assert "31 times your limit of 5 USD and 0.25 USD" in daily
    with database.write() as session:
        session.execute(update(Source).values(llm_cap=None))
    assert "no limit" in said("daily")
    # What nobody has judged costs nothing.
    with database.write() as session:
        order = SearchOrder(("climate",), take="review").stored()
        session.execute(update(Source).values(llm_enabled=False, search=order))
    assert "USD" not in said("daily")


def test_the_prices_of_the_model_that_judges_count(
    app: FastAPI, ben: TestClient, database: Database
) -> None:
    source_id = add_search(app, database, take="fitting")
    path = f"/sources/{source_id}/schedule?every=daily&at=06:00"
    assert "USD" not in ben.get(path, headers=HTMX).text  # there is no model
    profiles = app.state.llm_profiles
    judge = profiles.create(
        ProfileData("Judge", price_input=None, price_cached=None, price_output=None), "k"
    )
    part = text_of(ben.get(path, headers=HTMX).text)
    assert "Nobody can say" in part
    assert "at most 40 requests" in part
    assert "a month" not in part
    # The metadata have a model with prices, but the sum is still not known.
    other = profiles.create(ProfileData("Metadata"), "k")
    with database.write() as session:
        session.execute(
            update(Source).values(llm_enabled=True, llm_cap=Decimal(5), llm_profile_id=other.id)
        )
    part = text_of(ben.get(path, headers=HTMX).text)
    assert "Nobody can say" in part
    assert "a month" not in part
    assert judge.id != other.id


def test_the_cost_of_judging_stands_at_the_metadata_too(
    app: FastAPI, ben: TestClient, database: Database
) -> None:
    source_id = _takes_fitting(app, database)
    updates_of(app).set_schedule(source_id, "daily", "06:00", None, 1)
    cost = f"/sources/{source_id}/metadata/cost"
    for query, most in (("llm_cap=2", "7.75"), ("llm=on&llm_cap=2", "69.75")):
        part = text_of(ben.get(f"{cost}?{query}", headers=HTMX).text)
        assert f"at most {most} USD a month" in part
    assert text_of(ben.get(f"{cost}?llm=on&llm_cap=x", headers=HTMX).text) == ""


@pytest.mark.parametrize("note", ["cap", "no_answer", "cancelled", "server"])
def test_the_report_says_why_hits_are_open(note: str) -> None:
    for language in LANGUAGES:
        text = hits_text(language, note)
        assert text
        assert "hits_note." not in text


def test_what_the_schedule_costs_stands_at_the_metadata_too(
    app: FastAPI, ben: TestClient, database: Database, school: int
) -> None:
    app.state.llm_profiles.create(ProfileData("One"), "k")
    sets = app.state.metadata.list_sets()
    wlo = next(one.id for one in sets if one.builtin_key == "wlo_base")
    sources_of(app).change_metadata(school, SourceMetadata(wlo), 1)
    path = f"/sources/{school}/metadata"
    with database.write() as session:
        session.execute(update(Source).values(llm_enabled=True, llm_cap=Decimal(5)))
    assert "a month" not in text_of(ben.get(path).text)  # there is no schedule
    updates_of(app).set_schedule(school, "weekly", "06:00", 0, 1)
    page = text_of(ben.get(path).text)
    assert "at most 25 USD a month" in page
    assert "read, updated or computed again" in page
    # The same words as at the schedule.
    part = ben.get(f"/sources/{school}/schedule?every=weekly&at=06:00&weekday=0", headers=HTMX)
    assert text_of(part.text).partition(". ")[2] in page

    # What the form says counts, before it is saved.
    cost = f"{path}/cost"
    assert "at most 10 USD a month" in text_of(
        ben.get(f"{cost}?llm=on&llm_cap=2", headers=HTMX).text
    )
    assert "no limit" in text_of(ben.get(f"{cost}?llm=on&llm_cap=", headers=HTMX).text)
    for query in ("llm_cap=2", "llm=on&llm_cap=x"):
        assert text_of(ben.get(f"{cost}?{query}", headers=HTMX).text) == ""
    assert ben.get(f"{cost}?llm=on").headers["location"] == path

    with database.write() as session:
        session.execute(update(Source).values(llm_cap=None))
    assert "no limit for the AI" in text_of(ben.get(path).text)


def test_a_schedule_of_a_contract_source(
    app: FastAPI, anna: TestClient, ben: TestClient, school: int
) -> None:
    draft = SourceDraft("website", "School", start_url=SITE)
    sources_of(app).update(school, replace(draft, contract=True, contract_note="Ms Sample"), 1)
    form = {"every": "daily", "at": "06:00"}
    assert ben.post(f"/sources/{school}/schedule", data=form).status_code == 403
    assert "settings#schedule" not in ben.get(f"/sources/{school}").text
    assert 'id="schedule"' not in ben.get(f"/sources/{school}/settings").text
    assert anna.post(f"/sources/{school}/schedule", data=form).status_code == 303
    assert "Next update tomorrow 6:00." in text_of(ben.get(f"/sources/{school}").text)


# The tab with the runs


def test_the_updates_of_a_source(
    ben: TestClient, database: Database, clock: Clock, school: int
) -> None:
    path = f"/sources/{school}/runs"
    assert "Updates" not in text_of(ben.get(path).text)  # before the first one it is as it was

    add_discovery(database, clock, school, found=70, added=3)
    run_id = add_run(database, clock, school)
    counts = {"new": 2, "changed": 1, "unchanged": 7, "undecided": 1}
    values: dict[str, Any] = {"counts": counts, "discovery_id": 1, "run_id": run_id}
    for number in range(30):
        moment = MORNING - timedelta(days=30 - number)
        ended = {"created_at": moment, "started_at": moment, "finished_at": moment}
        add_update(database, clock, school, **(values | ended))
    page = ben.get(path).text
    newest = page[page.index('id="update-30"') : page.index('id="earlier"')]
    assert "70 pages found, 3 of them new" in text_of(newest)
    assert ">2</a>" in newest
    assert "Unchanged 7" in text_of(newest)
    rows = re.findall(r'href="/sources/\d+/updates/(\d+)"', page)
    assert rows == [str(n) for n in range(29, 4, -1)]
    page = ben.get(f"{path}?page=2").text
    assert re.findall(r'href="/sources/\d+/updates/(\d+)"', page) == ["4", "3", "2", "1"]
    # The single runs are still there, folded.
    assert f'id="run-{run_id}"' in page[page.index('id="single-runs"') :]

    page = ben.get(f"/sources/{school}/updates/4").text
    assert 'id="update-4"' in page
    assert "70 pages found, 3 of them new" in text_of(page)


def test_an_update_step_by_step(
    ben: TestClient, database: Database, clock: Clock, school: int
) -> None:
    path = f"/sources/{school}/runs"
    add_discovery(database, clock, school, state="running", finished_at=None, found=12)
    update_id = add_update(
        database, clock, school, state="finding", discovery_id=1, finished_at=None
    )
    page = ben.get(path).text
    assert f'hx-get="{path}/updates"' in page
    assert "12 pages found." in text_of(page)
    part = ben.get(f"{path}/updates", headers=HTMX).text
    assert "<html" not in part
    assert ben.get(f"{path}/updates").headers["location"] == path
    assert ben.get(f"/sources/{school}/updates/{update_id}").headers["location"] == path
    # While others wait for it the source can still be read and chosen from.
    assert "The pages are being searched" not in ben.get(f"/sources/{school}").text

    run_id = add_run(database, clock, school, state="active", finished_at=None)
    with database.write() as session:
        session.execute(update(Update).values(state="reading", run_id=run_id))
    assert "pages are being read" in text_of(ben.get(path).text)


def test_the_paused_ai_of_an_update(
    ben: TestClient, database: Database, clock: Clock, school: int
) -> None:
    add_update(database, clock, school, reason="ai:cap", counts={"changed": 1})
    page = text_of(ben.get(f"/sources/{school}/runs").text)
    assert CATALOGUES["en"]["llm_pause.cap"] in page
    add_update(database, clock, school, reason="ai:from_the_future")
    page = text_of(ben.get(f"/sources/{school}/runs").text)
    assert "from_the_future" not in page
    assert CATALOGUES["en"]["llm_pause.other"] in page


# From a figure to its pages


def test_a_figure_leads_to_its_pages(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, school: int
) -> None:
    clock.advance(days=1)
    first_run = add_run(database, clock, school, finished_at=clock() + timedelta(minutes=5))
    first = add_update(database, clock, school, run_id=first_run)
    clock.advance(minutes=1)
    ids = page_ids(database, school)

    def read(url: str, run_id: int, **values: Any) -> int:
        with database.write() as session:
            known = {"run_id": run_id, "last_checked_at": clock()}
            session.execute(
                update(Record).where(Record.page_id == ids[url]).values(**(known | values))
            )
        with database.read() as session:
            found = session.scalars(select(Record.id).where(Record.page_id == ids[url])).one()
        return found

    def shown(update_id: int, status: str) -> set[str]:
        query = f"update={update_id}&status={status}"
        page = ben.get(f"/sources/{school}/results?{query}").text
        return set(re.findall(r"Title (\d+)", page))

    moments = {"first_read_at": clock(), "last_changed_at": clock()}
    new = read(READ[0], first_run, status="new", **moments)
    changed = read(READ[1], first_run, status="changed", last_changed_at=clock())
    with database.write() as session:
        session.add(Change(record_id=changed, run_id=first_run, key="title", old="a", at=clock()))
    read(READ[2], first_run, status="unchanged")
    name = {url: str(ids[url]) for url in READ}
    assert shown(first, "new") == {name[READ[0]]}
    assert shown(first, "changed") == {name[READ[1]]}

    # The next day all of them are changed again, but the figures of yesterday stay true.
    clock.advance(days=1)
    second_run = add_run(database, clock, school, finished_at=clock() + timedelta(minutes=5))
    second = add_update(database, clock, school, run_id=second_run)
    clock.advance(minutes=1)
    for url in READ[:3]:
        read(url, second_run, status="changed", last_changed_at=clock())
    assert shown(second, "new") == set()
    assert shown(second, "changed") == {name[url] for url in READ[:3]}
    assert shown(first, "new") == {name[READ[0]]}
    assert shown(first, "changed") == {name[READ[1]]}

    page = ben.get(f"/sources/{school}/results?update={first}&status=new").text
    assert "Only from the update of" in text_of(page)
    assert new
    # One of another source is ignored, as anything that makes no sense in an address.
    assert ben.get(f"/sources/{school}/results?update=99").status_code == 200


def test_changed_since(ben: TestClient, database: Database, clock: Clock, school: int) -> None:
    """A day begins where the readers are: in Berlin at 23:00 UTC of the day before."""
    path = f"/sources/{school}/results"
    ids = page_ids(database, school)
    moment = datetime(2026, 12, 27, 23, 30, tzinfo=UTC)
    with database.write() as session:
        session.execute(
            update(Record).where(Record.page_id == ids[READ[4]]).values(last_changed_at=moment)
        )
    assert "1 page" in text_of(ben.get(f"{path}?since=2026-12-28").text)
    assert f"Title {ids[READ[4]]}" in ben.get(f"{path}?since=2026-12-28").text
    assert "No page fits this filter" in text_of(ben.get(f"{path}?since=2026-12-29").text)
    page = ben.get(f"{path}?since=2026-12-28").text
    assert re.search(r'name="since"[^>]*value="2026-12-28"', page)
    for nonsense in ("x", "2026-02-31", "0001-01-01", "9999-12-31"):
        assert ben.get(f"{path}?since={nonsense}").status_code == 200


# What waits for a decision


def test_new_pages_that_wait_for_a_decision(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, school: int
) -> None:
    clock.advance(hours=1)
    news = [FoundPage(f"https://shop.example/{n}", "link") for n in range(3)]
    with database.write() as session:
        sources_of(app).add_found(session, school, news)
    link = f"/sources/{school}?show=news#pages"
    page = ben.get(f"/sources/{school}").text
    assert "New, please decide: 3 pages" in text_of(page)
    assert link in page
    for path in ("/", "/sources?state=needs"):
        page = ben.get(path).text
        assert link in page, path
        assert "3 new pages, please decide" in text_of(page), path
    page = ben.get(f"/sources/{school}?show=news").text
    assert page.count('class="tick"') >= 3
    assert "Continue" not in text_of(page).partition("Pages")[0]
    # All of them in one click, and nobody is asked again.
    ben.post(
        f"/sources/{school}/decide?show=news",
        data={"all": "leave", "next": f"/sources/{school}?show=news"},
    )
    assert "please decide:" not in text_of(ben.get(f"/sources/{school}").text)
    # Nothing is new as long as nothing has been read.
    fresh = add_website(app, database, name="Fresh")
    assert "please decide:" not in ben.get(f"/sources/{fresh}").text


# The history of a page


def record_id_of(database: Database, url: str) -> int:
    with database.read() as session:
        query = select(Record.id).join(Page, Page.id == Record.page_id).where(Page.url == url)
        return session.scalars(query).one()


def add_change(database: Database, record_id: int, at: datetime, **values: Any) -> None:
    with database.write() as session:
        session.add(Change(record_id=record_id, at=at, **values))


def test_the_history_of_a_page(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, school: int
) -> None:
    compute(app)
    record_id = record_id_of(database, READ[0])
    path = f"/sources/{school}/results/{record_id}"
    assert "Nothing has changed since the first reading." in text_of(ben.get(path).text)

    sides = {"old": {"words": 120, "text": "an old text"}, "new": {"words": 90, "text": "<b>new"}}
    add_change(database, record_id, MORNING, key="content", **sides)
    add_change(database, record_id, MORNING + timedelta(hours=1), key="title", old="Old", new="New")
    unknown = {"value": ["a", "b"], "label": None, "origin": "page"}
    later = MORNING + timedelta(hours=2)
    add_change(database, record_id, later, key="gone:field", old=None, new=unknown)
    page = ben.get(path).text
    assert 'id="history-older"' not in page  # there are only three
    history = page[page.index('id="history"') :]
    text = text_of(history)
    assert text.index("gone:field") < text.index("Title") < text.index("an old text")
    assert "120 words" in text
    assert "… an old text …" in text
    assert "<b>new" in text
    assert "<b>" not in history
    assert "a, b" in text
    assert "today 8:00" in text.lower()

    for number in range(30):
        moment = MORNING - timedelta(days=number + 1)
        add_change(database, record_id, moment, key="title", old=f"T{number + 1}", new=f"T{number}")
    page = ben.get(path).text
    assert len(re.findall(r'class="change"', page)) == 25
    # On a phone the rest is folded away, without a script.
    latest, _, older = page.partition('id="history-older"')
    assert len(re.findall(r'class="change"', latest)) == 5
    assert "Show older ones" in text_of(older)
    page = ben.get(f"{path}?page=2").text
    assert len(re.findall(r'class="change"', page)) == 8
    assert re.search(r'<details[^>]*id="history-fold"[^>]* open', page)


# The start page


def test_what_the_start_page_says_first(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, school: int
) -> None:
    texts = CATALOGUES["en"]
    broken, reading, never = (
        add_list(app, [f"https://a.example/{n}"], name)
        for n, name in enumerate(("Broken", "Reading", "Never"))
    )
    add_run(database, clock, broken)
    add_update(database, clock, broken, state="failed", reason="timeout")
    counts = {"new": 3, "changed": 2}
    add_update(database, clock, school, counts=counts, finished_at=MORNING)
    updates_of(app).begin(reading, 1)
    updates_of(app).set_schedule(school, "daily", "06:00", None, 1)

    page = ben.get("/").text
    parts = [page.index(f'id="{one}"') for one in ("needs", "running", "changed", "next")]
    assert parts == sorted(parts)
    needs, running, changed, following = (
        text_of(page[start:end]) for start, end in zip(parts, [*parts[1:], len(page)], strict=True)
    )
    assert "Broken" in needs
    assert texts["error.timeout.what"] in needs
    assert "Never" in needs  # it was never read
    assert "Problem Broken" in needs
    assert needs.count("Problem") == 1  # a decision that is open is none
    assert "Reading" in running
    assert "Today 6:00 School: 3 new" in changed
    assert "Tomorrow 6:00 School" in following
    assert never

    # A good one after it is the end of the trouble.
    clock.advance(minutes=1)
    add_update(database, clock, broken)
    needs = ben.get("/").text
    assert texts["error.timeout.what"] not in text_of(needs)


def test_a_failed_update_is_not_forgotten_for_those_of_others(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock, school: int
) -> None:
    other = add_list(app, ["https://a.example/1"], "Other")
    add_update(database, clock, school, state="failed", reason="timeout")
    now = clock()
    row = {"source_id": other, "trigger": "schedule", "read_all": False, "state": "done"}
    row |= {"counts": {}, "created_at": now, "started_at": now, "finished_at": now}
    with database.write() as session:
        session.execute(insert(Update), [row] * 1100)
    for path in ("/", "/sources?state=needs"):
        assert CATALOGUES["en"]["start_needs.update_failed"] in text_of(ben.get(path).text), path


def test_the_start_page_with_a_thousand_sources(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    first = add_list(app, ["https://a.example/1"])
    with database.write() as session:
        known = {
            column.name: getattr(session.get_one(Source, first), column.name)
            for column in Source.__table__.columns
            if column.name != "id"
        }
        known |= {"schedule": "daily", "schedule_at": "06:00"}
        rows = [
            known | {"name": f"S{n}", "next_update_at": clock() + timedelta(minutes=n)}
            for n in range(999)
        ]
        session.execute(insert(Source), rows)
        now = clock()
        updates = [
            {"source_id": n, "trigger": "schedule", "read_all": False, "state": "done"}
            | {"counts": {"new": 1}, "created_at": now, "started_at": now, "finished_at": now}
            for n in range(2, 1001)
        ]
        session.execute(insert(Update), updates)
    page = ben.get("/").text
    assert page.count("<li") <= 25
    assert "994 more" in text_of(page)


# Words


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_word_has_a_text(language: Language) -> None:
    texts = CATALOGUES[language]
    keys = {f"update_state.{one}" for one in get_args(UpdateState.__value__)}
    keys |= {f"update_waits.{one}" for one in get_args(UpdateWait.__value__)}
    keys |= {f"schedule.{one}" for one in get_args(Every.__value__)}
    keys |= {f"schedule_problem.{one}" for one in get_args(ScheduleProblem.__value__)}
    keys |= {f"llm_pause.{one}" for one in get_args(PauseReason.__value__)}
    keys |= {f"weekday.{one}" for one in range(7)}
    keys |= {f"error.same_text.{one}" for one in ("what", "do")}
    assert keys - texts.keys() == set()


def test_days_in_words(clock: Clock) -> None:
    berlin, now = ZoneInfo("Europe/Berlin"), clock()

    def words(moment: datetime, language: Language = "de") -> str:
        return day_time(language, berlin, now, moment)

    assert words(MORNING) == "heute 6:00"
    assert words(MORNING - timedelta(hours=7)) == "gestern 23:00"
    assert words(MORNING + timedelta(days=1)) == "morgen 6:00"
    assert words(MORNING + timedelta(days=2, minutes=5)) == "26.12.2026, 6:05"
    assert words(MORNING, "en") == "today 6:00"
