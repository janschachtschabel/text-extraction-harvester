"""The language model in the pages of a source: the choice with its cost, the jobs, asking again,
and what it says about a page."""

import asyncio
import csv
import io
import re
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any, get_args

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from starlette.testclient import TestClient

from conftest import Clock
from fakes import answers
from fakes.llm import FakeLlm
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.llm.answer import NOTES
from harvester.llm.errors import LlmErrorKind, PauseReason
from harvester.llm.jobs import JobService, JobView
from harvester.llm.models import LlmJob, LlmTask
from harvester.llm.profiles import ProfileData, ProfileService
from harvester.llm.runner import LlmRunner
from harvester.metadata.definition import SetDefinition, parse_definition
from harvester.metadata.service import MetadataService
from harvester.records.models import Record, RecordText
from harvester.sources.models import Page, Source
from harvester.sources.service import SourceDraft, SourceLlm, SourceMetadata
from harvester.ui.i18n import CATALOGUES, LANGUAGES
from harvester.ui.job_rows import FOR_LLM_ADMINS, pause_text
from harvester.ui.llm_words import duration_text, failure_text, note_text, read_cap
from harvester.ui.templating import about_text, limit_text, usd_text
from speed import WHOLE
from ui.conftest import error_at, text_of
from ui.source_data import HTMX, SITE, add_list, add_records, compute, sources_of, until

URLS = [f"{SITE}a/{n}" for n in range(1, 4)]
ONE = Decimal("0.000045")  # USD, for one answer of the fake
FIVE = SourceLlm(True, None, Decimal(5))


@pytest.fixture
def fake() -> Iterator[FakeLlm]:
    with FakeLlm() as llm:
        llm.reply = answers.everything
        yield llm


@pytest.fixture
def profiles(app: FastAPI, fake: FakeLlm) -> ProfileService:
    """One, for metadata."""
    service: ProfileService = app.state.llm_profiles
    service.create(ProfileData("One", base_url=fake.url), fake.key)
    return service


@pytest.fixture
def wlo(app: FastAPI) -> int:
    service: MetadataService = app.state.metadata
    return next(one.id for one in service.list_sets() if one.builtin_key == "wlo_base")


@pytest.fixture
def new(app: FastAPI, ben: TestClient, wlo: int) -> int:
    """Three pages that nobody has read."""
    source_id = add_list(app, URLS)
    sources_of(app).change_metadata(source_id, SourceMetadata(wlo), 1)
    return source_id


@pytest.fixture
def school(app: FastAPI, new: int, database: Database, clock: Clock, profiles: Any) -> int:
    """Its pages have been read, and then the model was switched on."""
    add_records(database, clock, new, URLS)
    with database.write() as session:
        session.execute(update(Record).values(page_data={}, language="de"))
        session.execute(update(RecordText).values(content=answers.TEXT))
    compute(app)
    switch(app, new)
    return new


def switch(app: FastAPI, source_id: int, llm: SourceLlm = FIVE) -> None:
    view = sources_of(app).get(source_id)
    chosen = SourceMetadata(view.metadata_set_id, view.extension)
    sources_of(app).change_metadata(source_id, chosen, 1, llm=llm)


def jobs_of(app: FastAPI) -> JobService:
    service: JobService = app.state.llm_jobs
    return service


def work(app: FastAPI, clock: Clock) -> None:
    """Until no job is active any more."""
    known: LlmRunner = app.state.llm_runner
    # A new one each time, as a runner that has stopped does not begin again.
    runner = LlmRunner(known._database, known._profiles, known._computing, now=known._now)

    def active() -> bool:
        clock.time += timedelta(seconds=0.1)  # it looks once in a second for jobs without a call
        return any(one.state == "active" for one in jobs_of(app).list())

    async def test() -> None:
        runner.start()
        try:
            await asyncio.to_thread(until, lambda: not active())
        finally:
            await runner.stop()

    asyncio.run(asyncio.wait_for(test(), WHOLE))
    compute(app)


def put(database: Database, **values: Any) -> None:
    """Change the only job."""
    with database.write() as session:
        session.execute(update(LlmJob).values(**values))


def form_of(page: str, **changes: str) -> dict[str, str]:
    """What the form of the metadata sends as it is, without the parts that are folded."""
    seen = re.search(r'name="seen" value="(\w+)"', page)
    chosen = re.search(r'name="set" value="(\d+)"[^>]*checked', page)
    assert seen
    assert chosen
    known = {"seen": seen[1], "set": chosen[1], "shown_set": chosen[1], "action": "save"}
    return known | {"llm_shown": "1"} | changes


# Before the start


def test_the_choice_says_what_it_costs_and_where_the_texts_go(
    ben: TestClient, new: int, profiles: ProfileService
) -> None:
    page = ben.get(f"/sources/{new}/metadata").text
    words = text_of(page)
    assert "AI reads every page" in words
    assert "Costs less than 1 cent for 3 pages, estimated." in words
    assert "The texts of the pages are sent to 127.0.0.1" in words
    assert re.search(r'id="llm_cap"[^>]*value="5"', page)
    assert 'id="llm_profile"' not in page  # there is only one
    assert "sk-fake" not in page


def test_the_choice_is_kept(
    app: FastAPI, ben: TestClient, new: int, profiles: ProfileService
) -> None:
    path = f"/sources/{new}/metadata"
    form = form_of(ben.get(path).text, way="ai", llm_cap="0,50")
    assert ben.post(path, data=form).status_code == 303
    view = sources_of(app).get(new)
    assert (view.llm_enabled, view.llm_profile_id, view.llm_cap) == (True, None, Decimal("0.5"))

    page = ben.get(path).text
    assert re.search(r'id="way-ai"[^>]*checked', page)
    assert re.search(r'id="llm_cap"[^>]*value="0.50"', page)
    words = text_of(ben.get(f"/sources/{new}/start").text)
    assert "AI fills empty fields. Costs less than 1 cent for 3 pages, estimated." in words
    assert "It stops at 0.50 USD." in words
    assert "sent to 127.0.0.1" in words

    # Without a cap, then off.
    ben.post(path, data=form_of(page, way="ai", llm_cap=""))
    assert sources_of(app).get(new).llm_cap is None
    words = text_of(ben.get(f"/sources/{new}/start").text)
    assert "stops at" not in words
    assert "There is no limit." in words
    assert "Leave it empty for no limit." in text_of(ben.get(path).text)
    ben.post(path, data=form_of(ben.get(path).text, way="page", llm_cap="5"))
    assert not sources_of(app).get(new).llm_enabled
    assert "AI fills" not in text_of(ben.get(f"/sources/{new}/start").text)


@pytest.mark.parametrize("cap", ["0", "-1", "much", "1000000000"])
def test_a_cap_that_is_none(
    app: FastAPI, ben: TestClient, new: int, profiles: ProfileService, cap: str
) -> None:
    path = f"/sources/{new}/metadata"
    answer = ben.post(path, data=form_of(ben.get(path).text, way="ai", llm_cap=cap))
    assert answer.status_code == 422
    assert "above 0" in error_at(answer.text, "llm_cap")
    assert re.search(r'id="way-ai"[^>]*checked', answer.text)
    assert not sources_of(app).get(new).llm_enabled


def test_one_of_several_connections(
    app: FastAPI, ben: TestClient, new: int, profiles: ProfileService, fake: FakeLlm
) -> None:
    second = profiles.create(ProfileData("Dear", base_url=fake.url, price_output=Decimal(900)), "k")
    path = f"/sources/{new}/metadata"
    page = ben.get(path).text
    assert "Dear (gpt-6-luna)" in text_of(page)
    form = form_of(page, way="ai", llm_cap="5", llm_profile=str(second.id))
    # The cost of the choice, before it is saved.
    shown = ben.post(path, data=form | {"action": "show"}, headers=HTMX)
    assert re.search(r"Costs about \d\S* USD for 3 pages", text_of(shown.text))
    assert not sources_of(app).get(new).llm_enabled
    ben.post(path, data=form)
    assert sources_of(app).get(new).llm_profile_id == second.id
    form["llm_profile"] = "77"
    seen = re.search(r'name="seen" value="(\w+)"', ben.get(path).text)
    assert seen
    assert ben.post(path, data=form | {"seen": seen[1]}).status_code == 422


def test_without_a_connection(app: FastAPI, anna: TestClient, ben: TestClient, new: int) -> None:
    path = f"/sources/{new}/metadata"
    page = anna.get(path).text
    assert "none is connected yet" in text_of(page)
    assert 'href="/llm/new"' in page
    assert 'id="way-ai"' not in page
    page = ben.get(path).text
    assert "An admin does that." in text_of(page)
    assert "/llm" not in page
    switch(app, new)  # and then the connection was removed
    page = ben.get(f"/sources/{new}/start").text
    assert "No AI is connected" in text_of(page)
    assert "You can read all the same" in text_of(page)


def test_a_set_that_asks_nothing(
    app: FastAPI, ben: TestClient, new: int, profiles: ProfileService
) -> None:
    sources_of(app).change_metadata(new, SourceMetadata(), 1)
    page = ben.get(f"/sources/{new}/metadata").text
    assert 'id="way-ai"' not in page
    assert "choose “WLO Basic”" in text_of(page)

    # The name is that of the default, or of another set with fields for an AI.
    sets = app.state.metadata
    empty = sets.create(SetDefinition(), "Leer", "", 1)
    sets.make_default(empty)
    assert "choose “WLO Basic”" in text_of(ben.get(f"/sources/{new}/metadata").text)
    question = {"key": "a", "label": {"de": "A"}, "type": "text", "origins": ["llm"]}
    mine = sets.create(parse_definition({"fields": [question]}), "Rezepte", "", 1)
    assert "choose “Rezepte”" in text_of(ben.get(f"/sources/{new}/metadata").text)
    sets.make_default(mine)
    assert "choose “Rezepte”" in text_of(ben.get(f"/sources/{new}/metadata").text)

    # Without such a set there is nothing to name.
    sets.make_default(empty)
    sets.remove(mine, 1)
    for view in sets.list_sets():
        if view.builtin_key:
            sets.hide(view.id, True)
    words = text_of(ben.get(f"/sources/{new}/metadata").text)
    assert "This set only takes" not in words
    assert "If AI should fill" not in words


def test_unknown_prices(app: FastAPI, ben: TestClient, new: int, profiles: ProfileService) -> None:
    free = dict.fromkeys(("price_input", "price_cached", "price_output"))
    profiles.create(ProfileData("Own", base_url="http://own.example/v1", **free), "k")  # type: ignore[arg-type]
    profiles.use_for(2, "metadata")
    words = text_of(ben.get(f"/sources/{new}/metadata").text)
    assert "The cost is unknown" in words
    assert "own.example" in words


def test_a_source_with_a_contract(
    app: FastAPI, anna: TestClient, ben: TestClient, school: int, database: Database
) -> None:
    contract = SourceDraft("list", name="My list", contract=True, contract_note="Mail")
    sources_of(app).update(school, contract, 1)
    page = ben.get(f"/sources/{school}/metadata").text
    assert "AI fills empty fields." in text_of(page)
    assert 'id="way-ai"' not in page
    form = form_of(anna.get(f"/sources/{school}/metadata").text, llm_cap="9")
    assert ben.post(f"/sources/{school}/metadata", data=form).status_code == 403
    # Nor may a user spend more by way of a job.
    path = f"/sources/{school}/recompute"
    page = ben.get(path).text
    assert re.search(r'name="cap"[^>]*value="5"', page)
    assert "at most 5 USD" in text_of(page)
    assert "Leave it empty" not in text_of(page)
    assert "Leave it empty" in text_of(anna.get(path).text)
    for cap in ("900", "5.01", ""):
        answer = ben.post(path, data={"how": "missing", "cap": cap})
        assert answer.status_code == 422
        assert "at most 5 USD" in error_at(answer.text, "cap")
    assert not jobs_of(app).list(school)
    ben.post(path, data={"how": "missing", "cap": "5"})
    assert jobs_of(app).get(1).cap == 5
    put(database, state="paused", reason="cap", cost=Decimal("5.1"), calls=3)
    page = ben.get(f"/sources/{school}/runs").text
    assert 'name="cap"' not in page
    assert "Tell an admin." in text_of(page)
    assert ben.post(f"/sources/{school}/ai/1/resume", data={"cap": "900"}).status_code == 403


def test_a_contract_without_a_limit(
    app: FastAPI, anna: TestClient, ben: TestClient, school: int
) -> None:
    contract = SourceDraft("list", name="My list", contract=True, contract_note="Mail")
    sources_of(app).update(school, contract, 1)
    switch(app, school, SourceLlm(True, None, None))
    path = f"/sources/{school}/recompute"
    page = ben.get(path).text
    assert re.search(r'name="cap"[^>]*value="5"', page)
    assert "you need a limit" in text_of(page)
    answer = ben.post(path, data={"how": "missing", "cap": ""})
    assert answer.status_code == 422
    assert "you need a limit" in error_at(answer.text, "cap")
    ben.post(f"/sources/{school}/results/1/ask")  # a single page has one by itself
    assert jobs_of(app).get(1).cap == 5
    ben.post(path, data={"how": "missing", "cap": "2"})
    assert jobs_of(app).get(2).cap == 2
    jobs_of(app).stop(2)
    anna.post(path, data={"how": "missing", "cap": ""})
    assert jobs_of(app).get(3).cap is None
    assert "no limit" in text_of(ben.get(f"/sources/{school}/runs").text)


# Jobs


def test_from_the_offer_to_the_figures(
    app: FastAPI, ben: TestClient, school: int, fake: FakeLlm, database: Database, clock: Clock
) -> None:
    base = f"/sources/{school}"
    page = ben.get(f"{base}/recompute").text
    words = text_of(page)
    assert re.search(r"Empty fields AI reads .*? About 3 requests\. Costs less than 1 cent", words)
    assert re.search(r"Everything AI reads .*? About 3 requests\. Costs less than 1 cent", words)
    assert "Without AI only" in words
    assert "Costs nothing." in words
    assert "sent to 127.0.0.1" in words
    answer = ben.post(f"{base}/recompute", data={"how": "missing", "cap": "2,50"})
    assert answer.headers["location"] == f"{base}/runs#ai"
    page = ben.get(f"{base}/runs").text
    assert "AI fills empty fields Running" in text_of(page)
    assert "0 of 3" in text_of(page)
    assert "every 5s" in page
    assert "AI is filling empty fields: 0 of 3" in text_of(ben.get(f"{base}/results").text)
    assert "My list AI fills metadata Running" in text_of(ben.get("/").text)
    assert "My list AI fills metadata Running" in text_of(ben.get("/jobs").text)
    again = ben.post(f"{base}/recompute", data={"how": "all", "cap": "5"})
    assert "already working" in text_of(ben.get(again.headers["location"]).text)

    work(app, clock)
    assert len(fake.bodies) == 3
    words = text_of(ben.get(f"{base}/runs").text)
    assert "AI fills empty fields Finished" in words
    assert "Time with pauses" in words
    assert "Cost less than 1 cent of at most 2.50 USD" in words
    assert re.search(r"Filled fields 1\d\.\d per page on average", words)
    assert "Read 3,600 tokens, 3,000 of them cheaper from the cache" in words
    assert "Written 90 tokens" in words
    assert "Requests 3" in words
    assert "Cost of 1,000 pages about 0.05 USD" in words
    assert "AI fills metadata" not in text_of(ben.get("/").text)
    words = text_of(ben.get(f"{base}/recompute").text)
    assert words.count("There is nothing to ask for this.") == 2
    with database.read() as session:
        assert session.scalar(select(LlmJob.cost)) == 3 * ONE


def test_only_without_the_model(
    app: FastAPI, ben: TestClient, school: int, fake: FakeLlm, wlo: int
) -> None:
    base = f"/sources/{school}"
    sources_of(app).change_metadata(
        school, SourceMetadata(wlo, fixed_values={"hv:short_title": "Short"}), 1
    )
    words = text_of(ben.get(f"{base}/recompute").text)
    assert "3 results were computed with older settings." in words
    page = ben.get(f"{base}/results").text
    assert "Compute the results again" in text_of(page)
    assert page.count(f'href="{base}/recompute"') == 1  # one way, not two
    ben.post(f"{base}/recompute", data={"how": "plain", "cap": "junk"})
    compute(app)
    assert "All results are computed" in text_of(ben.get(f"{base}/recompute").text)
    assert not jobs_of(app).list(school)
    assert not fake.bodies


def test_what_cannot_be_computed_again(
    app: FastAPI, ben: TestClient, school: int, profiles: ProfileService
) -> None:
    path = f"/sources/{school}/recompute"
    answer = ben.post(path, data={"how": "missing", "cap": "0"})
    assert answer.status_code == 422
    assert "above 0" in error_at(answer.text, "cap")
    assert ben.post(path, data={"how": "else"}).status_code == 422
    profiles.set_enabled(1, False)
    assert "No AI is connected" in text_of(ben.get(path).text)
    assert ben.post(path, data={"how": "all", "cap": "1"}).status_code == 409
    switch(app, school, SourceLlm(False, None, None))
    page = ben.get(path).text
    assert 'id="how-missing"' not in page
    answer = ben.post(path, data={"how": "all", "cap": "1"})
    assert answer.status_code == 409
    assert "switched off for this source" in text_of(answer.text)
    assert "No AI is connected" not in text_of(answer.text)
    assert not jobs_of(app).list(school)


def test_pause_go_on_and_stop(app: FastAPI, ben: TestClient, school: int, fake: FakeLlm) -> None:
    base = f"/sources/{school}"
    job_id = jobs_of(app).recompute(school, 2, cap=Decimal(5), only="missing")
    ben.post(f"/jobs/describing/{job_id}/pause")
    words = text_of(ben.get(f"{base}/runs").text)
    assert "AI fills metadata Paused" in words
    assert "Somebody has paused it." in words
    start = text_of(ben.get("/").text)
    assert "Needs you Problem My list : The AI is paused. Somebody has paused it." in start
    assert "The AI is paused." in text_of(ben.get(f"{base}/results").text)
    ben.post(f"{base}/ai/{job_id}/resume")
    assert jobs_of(app).get(job_id).state == "active"

    asked = ben.post(f"/jobs/describing/{job_id}/stop", data={"sure": ""})
    assert "Stop “AI fills metadata” for My list?" in text_of(asked.text)
    assert jobs_of(app).get(job_id).state == "active"
    ben.post(f"/jobs/describing/{job_id}/stop", data={"sure": "yes"})
    words = text_of(ben.get(f"{base}/runs").text)
    assert "AI fills metadata Stopped" in words
    assert not fake.bodies
    assert ben.post(f"/sources/{school + 1}/ai/{job_id}/pause").status_code == 404
    assert ben.post(f"{base}/ai/99/pause").status_code == 404


def test_the_head_follows_the_ai(
    app: FastAPI, ben: TestClient, school: int, database: Database
) -> None:
    """Else it would go on without a word when the model stops."""
    base = f"/sources/{school}"
    empty = CATALOGUES["en"]["queue.empty"]
    asks = f'data-poll hx-get="{base}/head?tab=runs"'
    assert asks not in ben.get(f"{base}/runs").text
    assert empty in text_of(ben.get(f"{base}/runs").text)
    jobs_of(app).recompute(school, 2, cap=Decimal(2), only="missing")
    page = ben.get(f"{base}/runs").text
    assert asks in page
    assert empty not in text_of(page)
    assert "data-poll" in ben.get(base).text  # the tab with the pages is one live part
    put(database, state="paused", reason="cap")
    part = ben.get(f"{base}/head?tab=runs", headers=HTMX).text
    assert "AI paused" in text_of(part)
    assert "data-poll" not in part
    assert empty not in text_of(ben.get(f"{base}/runs").text)
    assert empty not in text_of(ben.get(f"{base}/runs/live", headers=HTMX).text)
    put(database, state="stopped")
    assert asks not in ben.get(f"{base}/runs").text


def test_the_cap_is_reached(app: FastAPI, ben: TestClient, school: int, database: Database) -> None:
    base = f"/sources/{school}"
    jobs_of(app).recompute(school, 2, cap=Decimal(2), only="missing")
    put(database, state="paused", reason="cap", calls=2, cost=Decimal("2.01"))
    page = ben.get(f"{base}/runs").text
    assert "Your limit is reached." in text_of(page)
    assert re.search(r'name="cap"[^>]*value="7"', page)  # five more
    seen = {"seen": seen_in(page)}
    low = ben.post(f"{base}/ai/1/resume", data={"cap": "2"} | seen)
    assert low.status_code == 422
    assert "Enter a higher amount." in text_of(low.text)
    assert ben.post(f"{base}/ai/1/resume", data={"cap": "x"} | seen).status_code == 422
    assert ben.post(f"{base}/ai/1/resume", data={"cap": "3"} | seen).status_code == 303
    job = jobs_of(app).get(1)
    assert (job.state, job.cap) == ("active", Decimal(3))


def seen_in(page: str) -> str:
    """The mark in the form for another limit."""
    found = re.search(r'name="seen" value="([^"]*)"', page)
    assert found
    return found[1]


def test_two_raise_the_limit(
    app: FastAPI, anna: TestClient, ben: TestClient, school: int, database: Database
) -> None:
    base = f"/sources/{school}"
    jobs_of(app).recompute(school, 2, cap=Decimal(2), only="missing")
    put(database, state="paused", reason="cap", calls=2, cost=Decimal("2.01"))
    mark = seen_in(ben.get(f"{base}/runs").text)
    path = f"{base}/ai/1/resume"
    assert anna.post(path, data={"cap": "20", "seen": mark}).status_code == 303
    assert anna.post(path, data={"cap": "20", "seen": mark}).status_code == 303  # two clicks

    late = ben.post(path, data={"cap": "10", "seen": mark})
    assert late.status_code == 409
    assert "Somebody has changed the limit" in text_of(late.text)
    assert "of at most 20 USD" in text_of(late.text)
    assert ben.post(path, data={"cap": "10"}).status_code == 409
    assert (jobs_of(app).get(1).state, jobs_of(app).get(1).cap) == ("active", Decimal(20))

    # It has stopped again: the page shows the form for the new limit.
    put(database, state="paused", reason="cap", cost=Decimal("20.01"))
    late = ben.post(path, data={"cap": "30", "seen": mark})
    assert late.status_code == 409
    assert jobs_of(app).get(1).cap == 20
    ben.post(path, data={"cap": "30", "seen": seen_in(late.text)})
    assert (jobs_of(app).get(1).state, jobs_of(app).get(1).cap) == ("active", Decimal(30))


def test_a_source_with_a_paused_ai_needs_somebody(
    app: FastAPI, ben: TestClient, school: int, database: Database
) -> None:
    def shown(state: str) -> bool:
        return "AI paused" in text_of(ben.get(f"/sources?state={state}").text)

    jobs_of(app).recompute(school, 2, cap=None, only="missing")
    add_list(app, [f"{SITE}b"], "Later")  # something happened there last
    with database.write() as session:
        session.execute(update(Page).where(Page.source_id != school).values(read_state="success"))
    for reason in ("quota", "cap", "user"):
        put(database, state="paused", reason=reason)
        assert shown("needs")
        assert not shown("done")
        page = ben.get("/sources").text
        assert page.index('id="source-1"') < page.index('id="source-2"')
        assert "AI paused" in text_of(ben.get(f"/sources/{school}/results").text)
    for values in ({"reason": "filling"}, {"state": "active", "reason": None}, {"state": "done"}):
        put(database, **values)
        assert not shown("needs")
        assert 'id="source-1"' in ben.get("/sources?state=done").text


def test_who_can_solve_a_pause(
    app: FastAPI, anna: TestClient, ben: TestClient, school: int, database: Database
) -> None:
    jobs_of(app).recompute(school, 2, cap=None, only="missing")
    put(database, state="paused", reason="quota")
    path = f"/sources/{school}/runs"
    assert "The credit at the provider is used up." in text_of(ben.get(path).text)
    assert "Tell an admin." in text_of(ben.get(path).text)
    assert 'id="ai-1-help" href="/llm"' in anna.get(path).text
    put(database, state="paused", reason="rate_limit")
    page = ben.get(path).text
    assert "Wait a few minutes" in text_of(page)
    assert "Tell an admin." not in text_of(page)


def test_many_jobs_stay_short(
    app: FastAPI, ben: TestClient, school: int, database: Database, clock: Clock
) -> None:
    known: dict[str, Any] = {
        **{"source_id": school, "kind": "run", "state": "done", "finished_at": clock()},
        **{"created_at": clock(), "records": 40, "done": 40, "cost": Decimal(1)},
    }
    with database.write() as session:
        session.add_all(LlmJob(**known) for _ in range(12))
    page = ben.get(f"/sources/{school}/runs").text
    assert page.count("with pauses") == 12
    assert page.count('<article class="card run" id="ai-') == 1
    assert "11 earlier passes of the AI" in text_of(page)


@pytest.mark.parametrize("path", ["ai", "ai/line"])
def test_the_live_parts(app: FastAPI, ben: TestClient, school: int, path: str) -> None:
    jobs_of(app).recompute(school, 2, cap=None, only="missing")
    assert ben.get(f"/sources/{school}/{path}").status_code == 303
    page = ben.get(f"/sources/{school}/{path}", headers=HTMX).text
    assert "<html" not in page
    assert "0 of 3" in text_of(page)
    assert "every 5s" in page


# One page


def test_a_value_of_the_model_has_its_evidence(
    app: FastAPI, ben: TestClient, school: int, clock: Clock
) -> None:
    jobs_of(app).recompute(school, 2, cap=None, only="missing")
    work(app, clock)
    page = ben.get(f"/sources/{school}/results/1").text
    found = re.search(r'<div id="field-ccm:commonlicense_key">.*?</dd>', page, re.DOTALL)
    assert found
    words = text_of(found[0])
    assert "AI Correct" in words
    assert "Set: WLO Basic, version 1 · AI: gpt-6-luna" in text_of(page)
    assert "Evidence: Dieser Text steht unter der Lizenz CC BY-SA 4.0." in words
    link = re.search(r'href="[^"]*#(evidence-\d)"', found[0])
    assert link
    marked = re.search(rf'<mark id="{link[1]}">(.*?)</mark>', page, re.DOTALL)
    assert marked
    assert "CC BY-SA 4.0" in marked[1]
    text = re.search(r'<div class="record-text"[^>]*>(.*?)</div>', page, re.DOTALL)
    assert text
    assert re.sub("</?mark[^>]*>", "", text[1]) == answers.TEXT

    # In a file, if somebody wants it.
    results = f"/sources/{school}/results"
    choice = {"format": "csv", "only": "all", "separator": ";", "evidence": "on"}
    app.state.exports.start()
    try:
        ben.post(
            f"/sources/{school}/files",
            data=choice | {"vocabulary": "labels", "table_origins": "on"},
        )
        until(lambda: app.state.exports.list_exports()[0].state == "ready")
        file = ben.get("/exports/1/file").content.decode("utf-8-sig")
    finally:
        app.state.exports.stop()
    row = next(csv.DictReader(io.StringIO(file, newline=""), delimiter=";"))
    assert row["Licence version (origin)"] == "AI"
    assert "CC BY-SA 4.0" in row["Licence version (evidence)"]
    assert "Title (evidence)" not in row

    # The filters, and a correction wins.
    assert "3 pages" in text_of(ben.get(f"{results}?origin=llm").text)
    form = {"key": "hv:short_title", "value": "Mine"}
    ben.post(f"{results}/1/correct", data=form)
    compute(app)
    jobs_of(app).recompute(school, 2, cap=None, only="all")
    work(app, clock)
    assert "Mine" in text_of(ben.get(f"{results}/1").text)


def test_asking_again_about_one_page(
    app: FastAPI,
    ben: TestClient,
    school: int,
    fake: FakeLlm,
    profiles: ProfileService,
    clock: Clock,
) -> None:
    path = f"/sources/{school}/results/2"
    page = ben.get(path).text
    assert "Read again with AI" in text_of(page)
    assert "The text is sent to 127.0.0.1" in text_of(page)
    answer = ben.post(f"{path}/ask")
    assert answer.headers["location"] == f"{path}#ask"
    assert "AI is reading this page." in text_of(ben.get(path).text)
    ben.post(f"{path}/ask")  # a double click
    assert len(jobs_of(app).list(school)) == 1
    work(app, clock)
    assert len(fake.bodies) == 1

    answer = ben.post(f"{path}/ask")
    assert answer.headers["location"] == f"{path}?note=answered#ask"
    assert "already read exactly this text" in text_of(ben.get(f"{path}?note=answered").text)
    assert len(jobs_of(app).list(school)) == 1
    assert "already read" not in text_of(ben.get(f"{path}?note=junk").text)
    profiles.set_enabled(1, False)
    answer = ben.post(f"{path}/ask")
    assert "no usable AI" in text_of(ben.get(answer.headers["location"]).text)
    assert ben.post(f"/sources/{school}/results/99/ask").status_code == 404
    assert ben.post(f"/sources/{school + 1}/results/2/ask").status_code == 404


def test_what_did_not_work(
    app: FastAPI, ben: TestClient, school: int, database: Database, clock: Clock
) -> None:
    jobs_of(app).recompute(school, 2, cap=None, only="missing")
    with database.write() as session:
        last = update(LlmTask).where(LlmTask.record_id == 3)
        session.execute(last.values(state="failed", error="cut_off"))
        some = update(LlmTask).where(LlmTask.record_id < 3)
        session.execute(some.values(state="done"))
        done = {"state": "done", "finished_at": clock(), "done": 2, "failed": 1, "calls": 3}
        session.execute(update(LlmJob).values(**done))
    page = ben.get(f"/sources/{school}/runs").text
    assert "1 page did not work. The answer was too long." in text_of(page)
    link = re.search(r'id="ai-1-failed" href="([^"#]*)', page)
    assert link
    assert "1 page" in text_of(ben.get(link[1]).text)
    words = text_of(ben.get(f"/sources/{school}/results/3").text)
    assert "AI could not evaluate this page. The answer was too long." in words
    assert "Read again with AI" in words


def test_the_model_is_off(app: FastAPI, ben: TestClient, school: int) -> None:
    switch(app, school, SourceLlm(False, None, None))
    assert "with AI" not in text_of(ben.get(f"/sources/{school}/results/1").text)
    assert 'id="filter-ai"' not in ben.get(f"/sources/{school}/results").text
    answer = ben.post(f"/sources/{school}/results/1/ask")
    page = ben.get(answer.headers["location"]).text
    assert "switched off for this source" in text_of(page)
    assert "no usable AI" not in text_of(page)


# Words


def job_with(reason: str, calls: int = 1) -> JobView:
    fields = dict.fromkeys(JobView.__dataclass_fields__)
    return JobView(**(fields | {"reason": reason, "calls": calls}))  # type: ignore[arg-type]


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_reason_has_a_text(language: Language) -> None:
    texts = CATALOGUES[language]
    reasons = {*get_args(PauseReason.__value__), "useless"}
    for part in get_args(PauseReason.__value__):
        reasons |= set(get_args(getattr(part, "__value__", None)))
    reasons = {one for one in reasons if isinstance(one, str)}
    assert {"cap", "quota", "bad_request"} <= reasons
    known = [pause_text(language, job_with(one)) for one in sorted(reasons)]
    assert len(set(known)) == len(known)
    assert texts["llm_pause.other"] not in known
    assert pause_text(language, job_with("brand_new")) == texts["llm_pause.other"]
    assert pause_text(language, job_with("cap", 0)) == texts["llm_pause.cap_small"]
    assert reasons >= FOR_LLM_ADMINS
    errors = {*get_args(LlmErrorKind.__value__), "no_json", "internal_error"}
    for error in errors:
        assert failure_text(language, error) != texts["llm_record.other"], error
    assert failure_text(language, "brand_new") == texts["llm_record.other"]
    assert failure_text(language, None) == texts["llm_record.other"]


@pytest.mark.parametrize(
    ("cost", "about", "exact"),
    [
        ("0", "0.00 USD", "0.00 USD"),
        ("0.000045", "less than 1 cent", "less than 1 cent"),
        ("0.043", "about 0.04 USD", "0.04 USD"),
        ("0.6123", "about 0.60 USD", "0.61 USD"),
        ("12.34", "about 12 USD", "12.34 USD"),
        ("1234.5", "about 1,200 USD", "1,234.50 USD"),
    ],
)
def test_money(cost: str, about: str, exact: str) -> None:
    assert about_text("en", Decimal(cost)) == about
    assert usd_text("en", Decimal(cost)) == exact


def test_notes_of_answers_in_the_language_of_the_page() -> None:
    """They are stored in German."""
    known = {key.removeprefix("answer_note."): text for key, text in CATALOGUES["de"].items()}
    assert {key: known.get(key) for key in NOTES} == NOTES
    assert {key for key in CATALOGUES["de"] if key.startswith("answer_note.")} == {
        f"answer_note.{key}" for key in NOTES
    }
    note = "Dieses Zitat steht nicht auf der Seite: CC BY | Steht nicht im Zitat: Eva: Berg | Mathe"
    english = "This quote is not on the page: CC BY | Not in the quote: Eva: Berg | Mathe"
    assert note_text("en", note) == english
    assert note_text("de", note) == note
    assert note_text("en", "Steht nicht im Zitat") == "Steht nicht im Zitat"


def test_other_words() -> None:
    assert about_text("de", Decimal("0.6")) == "etwa 0,60 USD"
    caps = [limit_text("de", Decimal(one)) for one in ("5", "0.5", "0.004", "100")]
    assert caps == ["5 USD", "0,50 USD", "0,004 USD", "100 USD"]
    assert duration_text("en", 0.2) == "1 second"
    assert duration_text("de", 100) == "2 Minuten"
    assert duration_text("de", 9000) == "2,5 Stunden"
    assert read_cap(" 0,50 USD ") == Decimal("0.50")
    assert read_cap(" ") is None
    assert read_cap("1e5") == 0


def test_the_settings_are_kept_with_the_source(app: FastAPI, school: int) -> None:
    """A change of the set alone leaves the model as it is."""
    sources_of(app).change_metadata(school, SourceMetadata(), 1)
    assert sources_of(app).get(school).llm_enabled
    assert Source.llm_cap is not None
