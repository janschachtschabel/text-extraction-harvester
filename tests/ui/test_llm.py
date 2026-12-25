"""Admins connect language models."""

import re
from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from starlette.testclient import TestClient

from conftest import Clock
from fakes.llm import FakeLlm, failure
from harvester.db import Database
from harvester.llm.models import LlmJob, LlmProfile
from harvester.llm.profiles import CheckResult, ProfileData, ProfileService
from ui.conftest import browse, error_at, text_of
from ui.source_data import add_website

KEY = "sk-raw-key-4711"


@pytest.fixture
def profiles(app: FastAPI) -> ProfileService:
    service = app.state.llm_profiles
    assert isinstance(service, ProfileService)
    return service


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm(key=KEY) as fake:
        yield fake


def value(page: str, name: str) -> str:
    found = re.search(rf'name="{name}"[^>]*? value="([^"]*)"', page)
    assert found, name
    return found[1]


def fields(page: str) -> dict[str, str]:
    """The form as the browser would send it."""
    names = (
        *("kept", "priced", "name", "base_url", "model"),
        *("price_input", "price_cached", "price_output"),
        *("calls_at_once", "requests_per_minute", "text_tokens"),
    )
    return {name: value(page, name) for name in names} | {"key": "", "reasoning_effort": "none"}


def entry(anna: TestClient, llm: FakeLlm, action: str, **changes: str) -> dict[str, str]:
    """What an admin sends who has filled in the empty form."""
    form = fields(anna.get("/llm/new").text) | {"base_url": llm.url, "key": KEY}
    return form | {"action": action} | changes


def card(page: str, profile_id: int = 1) -> str:
    found = re.search(rf'<article[^>]*id="llm-{profile_id}".*?</article>', page, re.DOTALL)
    assert found
    return text_of(found[0])


def test_only_admins(anna: TestClient, ben: TestClient, profiles: ProfileService) -> None:
    profiles.create(ProfileData("One"), KEY)
    for path in ("/llm", "/llm/new", "/llm/1/edit"):
        assert ben.get(path).status_code == 403
        assert anna.get(path).status_code == 200
    for path in (
        "/llm",
        "/llm/1",
        "/llm/1/check",
        "/llm/1/enabled",
        "/llm/1/metadata",
        "/llm/1/chat",
    ):
        assert ben.post(path).status_code == 403
    assert ben.post("/llm/1/remove", data={"sure": "yes"}).status_code == 403
    assert len(profiles.list()) == 1
    assert 'href="/llm"' not in ben.get("/").text
    assert 'href="/llm"' in anna.get("/").text


def test_a_profile_that_does_not_exist(anna: TestClient, llm: FakeLlm) -> None:
    data = entry(anna, llm, "save") | {"enabled": "true", "sure": "yes"}
    for one in ("7", "x"):
        assert anna.get(f"/llm/{one}/edit").status_code == 404
        for action in ("", "/check", "/enabled", "/metadata", "/chat", "/remove"):
            assert anna.post(f"/llm/{one}{action}", data=data).status_code == 404


def test_the_empty_form_has_the_defaults(anna: TestClient, ben: TestClient, app: FastAPI) -> None:
    form = fields(anna.get("/llm/new").text)
    assert form["base_url"] == "https://api.openai.com/v1"
    assert (form["model"], form["name"]) == ("gpt-6-luna", "OpenAI")
    assert [form[f"price_{one}"] for one in ("input", "cached", "output")] == [
        "0.10",
        "0.01",
        "0.50",
    ]
    assert (form["calls_at_once"], form["text_tokens"]) == ("8", "8000")
    assert "sends the texts of its pages to this address" in text_of(anna.get("/llm/new").text)
    anna.post("/account/language", data={"language": "de", "next": "/"})
    assert value(anna.get("/llm/new").text, "price_input") == "0,10"


def test_test_then_save(anna: TestClient, llm: FakeLlm, profiles: ProfileService) -> None:
    assert "No AI is connected yet" in text_of(anna.get("/llm").text)

    tested = anna.post("/llm", data=entry(anna, llm, "check"))

    assert tested.status_code == 200
    words = text_of(tested.text)
    assert re.search(r"Connected\. Answers in \d\.\d s\. You can save now\. Save Details", words)
    details = tested.text.partition('<details class="more" id="facts">')[2].partition("</details>")[
        0
    ]
    assert "It keeps strictly to the form" in details
    assert '<button form="llm" name="action" value="save">' in tested.text
    assert KEY not in tested.text
    assert profiles.list() == []

    saved = anna.post("/llm", data=fields(tested.text) | {"action": "save"})

    assert saved.headers["location"] == "/llm?done=added#llm-1"
    (view,) = profiles.list()
    assert (view.state, view.for_metadata) == ("ready", True)
    assert profiles.get(1).key == KEY
    assert len(llm.bodies) == 2  # the second one was about tools
    shown = card(anna.get("/llm?done=added").text)
    assert "Ready" in shown
    assert "Texts of pages are sent to 127.0.0.1" in shown
    assert "Used for Metadata" in shown
    assert "Cost this month nothing yet" in shown


def test_the_page_in_german(anna: TestClient, llm: FakeLlm) -> None:
    anna.post("/account/language", data={"language": "de", "next": "/"})
    llm.refused = {"reasoning_effort", "json_schema"}
    tested = anna.post("/llm", data=entry(anna, llm, "check"))
    words = text_of(tested.text)
    assert re.search(r"Verbunden\. Antwortet in \d,\d s\. Deine Einstellung zum Nachdenken", words)
    assert "Die Form der Antworten wird nur" in words
    assert "Nachdenken nimmt der Server nicht an" in words
    anna.post("/llm", data=fields(tested.text) | {"action": "save"})
    shown = card(anna.get("/llm").text)
    assert "Bereit" in shown
    assert "Texte von Seiten gehen an 127.0.0.1" in shown


def test_a_failed_test_can_be_saved(
    anna: TestClient, llm: FakeLlm, profiles: ProfileService
) -> None:
    tested = anna.post("/llm", data=entry(anna, llm, "check", key="wrong"))
    words = text_of(tested.text)
    assert "does not accept this key" in words
    assert "Save anyway" in words
    anna.post("/llm", data=fields(tested.text) | {"action": "save"})
    assert profiles.list()[0].state == "faulty"
    assert "does not accept this key" in card(anna.get("/llm").text)

    llm.die()
    words = text_of(anna.post("/llm", data=entry(anna, llm, "check")).text)
    assert "Nobody answers at this address" in words
    assert "localhost" in words  # which means the harvester itself in a container


@pytest.mark.parametrize(
    ("changes", "field", "message"),
    [
        ({"name": ""}, "name", "Enter a name"),
        ({"base_url": "api.openai.com"}, "base_url", "https://"),
        ({"key": ""}, "key", "Enter the key"),
        ({"key": "ä b"}, "key", "key"),
        ({"model": " "}, "model", "name of the model"),
        ({"price_input": "cheap"}, "price_input", "such as 0.10"),
        ({"price_output": "1,000.50"}, "price_output", "such as 0.10"),
        ({"price_input": ""}, "price_input", "price is missing"),
        ({"calls_at_once": "65"}, "calls_at_once", "1 to 64"),
        ({"requests_per_minute": "x"}, "requests_per_minute", "1 to 100,000"),
        ({"text_tokens": ""}, "text_tokens", "500 to 200,000"),
    ],
)
def test_mistakes(
    anna: TestClient, llm: FakeLlm, changes: dict[str, str], field: str, message: str
) -> None:
    answer = anna.post("/llm", data=entry(anna, llm, "check", **changes))
    assert answer.status_code == 422
    assert message in error_at(answer.text, field)
    assert llm.bodies == []
    assert KEY not in answer.text


def test_a_mistake_does_not_lose_the_key(
    anna: TestClient, llm: FakeLlm, profiles: ProfileService
) -> None:
    answer = anna.post("/llm", data=entry(anna, llm, "save", name=""))
    data = fields(answer.text) | {"action": "save", "name": "One"}
    assert anna.post("/llm", data=data).status_code == 303
    assert profiles.get(1).key == KEY
    answer = anna.post("/llm", data=entry(anna, llm, "save", name="ONE"))
    assert answer.status_code == 409
    assert "already" in error_at(answer.text, "name")
    for wrong in ({"action": "x"}, {"reasoning_effort": "huge"}):
        assert anna.post("/llm", data=entry(anna, llm, "save") | wrong).status_code == 422


def test_without_a_key(anna: TestClient, llm: FakeLlm, profiles: ProfileService) -> None:
    assert anna.post("/llm", data=entry(anna, llm, "save", key="")).status_code == 303
    page = anna.get("/llm").text
    assert "The key is missing" in card(page)
    assert 'class="button" id="llm-1-edit"' in page  # what helps now
    answer = anna.post("/llm/1/check")
    page = text_of(anna.get(answer.headers["location"]).text)
    assert "OpenAI: The key is missing" in page
    assert llm.bodies == []


def test_the_prices_go_with_the_model(
    anna: TestClient, llm: FakeLlm, profiles: ProfileService
) -> None:
    """Those of another model would show a wrong cost."""
    llm.model = "other"
    tested = anna.post("/llm", data=entry(anna, llm, "check", model="other"))
    form = fields(tested.text)
    assert [form[f"price_{one}"] for one in ("input", "cached", "output")] == ["", "", ""]
    assert re.search(r'<details[^>]*id="prices" open', tested.text)
    # The same prices again, but now on purpose.
    form |= {"action": "save", "price_input": "0,10", "price_output": "0.50"}
    anna.post("/llm", data=form)
    assert profiles.view(1).price_input == Decimal("0.1")

    form = fields(anna.get("/llm/1/edit").text) | {"action": "save", "model": "third"}
    anna.post("/llm/1", data=form)
    assert profiles.view(1).price_input is None
    assert "Prices Not entered" in card(anna.get("/llm").text)


@pytest.mark.parametrize("action", ["check", "save"])
def test_the_stored_key_goes_to_no_other_address(
    anna: TestClient, llm: FakeLlm, profiles: ProfileService, action: str
) -> None:
    anna.post("/llm", data=entry(anna, llm, "save"))
    page = anna.get("/llm/1/edit").text
    assert KEY not in page
    tested = anna.post("/llm/1", data=fields(page) | {"action": "check"})
    assert "Connected" in text_of(tested.text)

    with FakeLlm(key=KEY) as other:
        for source in (page, tested.text):
            data = fields(source) | {"action": action, "base_url": other.url}
            answer = anna.post("/llm/1", data=data)
            assert answer.status_code == 422
            assert "Enter the key" in error_at(answer.text, "key")
        assert other.bodies == []
        assert profiles.view(1).base_url == llm.url
        assert anna.post("/llm/1", data=data | {"key": KEY}).status_code != 422


def test_a_test_counts_only_for_what_it_was_made_with(
    anna: TestClient, llm: FakeLlm, profiles: ProfileService
) -> None:
    tested = anna.post("/llm", data=entry(anna, llm, "check"))
    anna.post("/llm", data=fields(tested.text) | {"action": "save", "model": "changed"})
    assert profiles.view(1).state == "unchecked"
    assert "Not checked yet" in card(anna.get("/llm").text)


def test_a_kept_key_belongs_to_one_admin_for_a_while(
    app: FastAPI, anna: TestClient, llm: FakeLlm, clock: Clock
) -> None:
    _, start = app.state.accounts.create_user("Eva", "admin")
    eva = browse(app, token=app.state.accounts.change_password(2, start, "yet another horse"))
    tested = anna.post("/llm", data=entry(anna, llm, "check")).text
    data = fields(tested) | {"action": "check"}
    assert "Enter the key" in error_at(eva.post("/llm", data=data).text, "key")
    # A token of this form is none for the workers.
    assert app.state.kept_keys.find(1, data["kept"]) is None
    clock.advance(minutes=16)
    assert "Enter the key" in error_at(anna.post("/llm", data=data).text, "key")

    kept = fields(anna.post("/llm", data=entry(anna, llm, "check")).text)["kept"]
    assert app.state.kept_llm_keys.find(1, kept) is not None
    anna.post("/logout")
    assert app.state.kept_llm_keys.find(1, kept) is None


def test_the_test_of_a_card(
    anna: TestClient, llm: FakeLlm, profiles: ProfileService, database: Database
) -> None:
    anna.post("/llm", data=entry(anna, llm, "save"))
    answer = anna.post("/llm/1/check")
    page = text_of(anna.get(answer.headers["location"]).text)
    assert "OpenAI: Connected." in page

    llm.failures = [failure(429, "insufficient_quota")]
    page = anna.get(anna.post("/llm/1/check").headers["location"]).text
    assert "OpenAI: The credit at the provider is used up." in text_of(page)
    assert "Does not work" in card(page)

    with database.write() as session:
        session.execute(update(LlmProfile).values(api_key="broken"))
    anna.post("/llm/1/check")
    assert "can no longer be read" in card(anna.get("/llm").text)
    tested = anna.post("/llm/1", data=fields(anna.get("/llm/1/edit").text) | {"action": "check"})
    assert "can no longer be read" in text_of(tested.text)
    assert anna.get("/llm?checked=x").status_code == anna.get("/llm?checked=9").status_code == 200


def test_the_other_buttons(anna: TestClient, profiles: ProfileService) -> None:
    profiles.create(ProfileData("One"), KEY)
    profiles.create(ProfileData("Two"), KEY)

    assert anna.post("/llm/1/enabled", data={"enabled": "false"}).status_code == 303
    assert "Switched off" in card(anna.get("/llm").text)
    assert anna.post("/llm/1/enabled", data={"enabled": "maybe"}).status_code == 422
    answer = anna.post("/llm/2/metadata")
    page = anna.get(answer.headers["location"]).text
    assert "Used for Metadata" in card(page, 2)

    assert "Used for Chat and selection" in card(anna.get("/llm").text, 1)
    answer = anna.post("/llm/2/chat")
    page = anna.get(answer.headers["location"]).text
    assert "now used for chat and selection" in text_of(page)
    assert "only sources that choose it" in card(page, 1)
    assert "Used for Metadata, chat and selection" in card(page, 2)
    assert 'action="/llm/1/chat"' in page
    assert "Do not use for chat and selection" in card(page, 2)

    # Who can use it, and what it may cost, before and after the choice.
    who = "Everybody who can log in"
    most = "at most 0.50 USD", "at most 0.25 USD"
    assert all(one in card(page, 2) for one in (who, *most))
    assert who not in card(page, 1)
    anna.post("/llm/2/chat", data={"on": "no"})
    page = anna.get("/llm").text
    assert who not in card(page, 2)
    assert "No connection is chosen for chat and selection" in text_of(page)
    assert all(one in text_of(page) for one in (who, *most))
    anna.post("/llm/2/chat")

    asked = anna.post("/llm/2/remove", data={"sure": ""})
    assert "Remove Two?" in text_of(asked.text)
    anna.post("/llm/2/remove", data={"sure": "yes"})
    assert [one.name for one in profiles.list()] == ["One"]
    assert "No connection is chosen for metadata" in text_of(anna.get("/llm").text)
    assert "No connection is chosen for chat and selection" in text_of(anna.get("/llm").text)


def test_what_the_check_says_about_tools(
    anna: TestClient, llm: FakeLlm, profiles: ProfileService
) -> None:
    anna.post("/llm", data=entry(anna, llm, "save"))
    anna.post("/llm/1/check")
    assert "It can call tools directly" in card(anna.get("/llm").text)
    llm.ignored.add("tools")
    anna.post("/llm/1/check")
    assert "The chat works here in simple steps" in card(anna.get("/llm").text)


def test_a_profile_in_use_stays(
    app: FastAPI, anna: TestClient, profiles: ProfileService, database: Database, clock: Clock
) -> None:
    profiles.create(ProfileData("One"), KEY)
    source_id = add_website(app, database)
    with database.write() as session:
        session.add(
            LlmJob(
                source_id=source_id, kind="run", profile_id=1, created_at=clock(), state="paused"
            )
        )
    answer = anna.post("/llm/1/remove", data={"sure": "yes"})
    assert answer.status_code == 409
    assert "still working with this connection" in text_of(answer.text)
    assert len(profiles.list()) == 1


@pytest.mark.parametrize(
    ("costs", "words"),
    [
        (["1.2", "0.03"], "Cost this month 1.23 USD 6 pages, 2,000 tokens read, 200 written"),
        (["0.001"], "less than 1 cent 3 pages"),
        ([None], "unknown, since the prices are missing 3 pages"),
        ([None, "2"], "at least 2.00 USD"),
    ],
)
def test_what_it_cost(
    app: FastAPI,
    anna: TestClient,
    profiles: ProfileService,
    database: Database,
    clock: Clock,
    costs: list[str | None],
    words: str,
) -> None:
    profiles.create(ProfileData("One"), KEY)
    source_id = add_website(app, database)
    used: dict[str, Any] = {"done": 3, "tokens_input": 1000, "tokens_output": 100}
    with database.write() as session:
        for one in costs:
            amount = None if one is None else Decimal(one)
            session.add(
                LlmJob(
                    **{"source_id": source_id, "kind": "run", "profile_id": 1, "cost": amount},
                    **used,
                    created_at=clock(),
                )
            )
    assert words in card(anna.get("/llm").text)


def test_no_key_and_no_markup_in_an_answer(
    anna: TestClient, profiles: ProfileService, database: Database
) -> None:
    data = replace(ProfileData("<script>alert(1)</script>"), model="<b>m</b>")
    profiles.create(data, KEY)
    result = CheckResult(mode="schema", seconds=0.8)
    profiles.record_check(1, result, profiles.get(1))
    with database.read() as session:
        sealed = session.get_one(LlmProfile, 1).api_key
    assert sealed
    for path in ("/llm", "/llm?checked=1", "/llm/1/edit"):
        page = anna.get(path).text
        for secret in (KEY, sealed, "<script>alert", "<b>m"):
            assert secret not in page
