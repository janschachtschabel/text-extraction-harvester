"""The numbers of a source and of all sources."""

from datetime import date
from decimal import Decimal
from typing import Any, Final

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from starlette.testclient import TestClient

from conftest import Clock
from harvester.accounts.service import Language
from harvester.db import Database
from harvester.metadata.definition import Label
from harvester.sources.models import Page
from harvester.statistics import FieldFigure, Figures, MonthFigure, Spread, WorkerFigure
from harvester.ui.i18n import CATALOGUES
from ui.conftest import browse, text_of
from ui.source_data import HTMX, SITE, add_records, add_website, compute


@pytest.fixture
def school(app: FastAPI, database: Database, clock: Clock) -> int:
    source_id = add_website(app, database, name="School")
    add_records(database, clock, source_id, [f"{SITE}articles/{n}" for n in (1, 2, 3)])
    with database.write() as session:
        session.execute(update(Page).values(decision="selected"))
    compute(app)
    return source_id


FIGURES: Final[dict[str, Any]] = {
    **{"pages": {"success": 1200, "partial": 0, "failed": 3}, "records": 1200},
    "days": [(date(2026, 12, day), day) for day in range(20, 0, -1)],
    "errors": [("timeout", 2), ("new_code", 1)],
    "fields": [
        FieldFigure("t", Label(de="Titel", en="Title"), 1199, 1200, {"page": 1190, "llm": 9}),
        FieldFigure("p", Label(de="Ort"), 1, 300, {"manual": 1}),
        FieldFigure("n", Label(de="Nichts"), 0, 1200, {}),
    ],
    "spread": [
        Spread(
            "taste",
            Label(de="Geschmack", en="Taste"),
            values=[(Label(de="Süß", en="Sweet"), 700), ("own word", 90), (Label(de="Salz"), 1)],
            others=9,
            empty=500,
            of=1200,
        ),
        *(
            Spread(f"f{n}", Label(de=f"Feld {n}", en=f"Field {n}"), [("x", 1200)], 0, 0, 1200)
            for n in range(6)
        ),
        Spread("never", Label(de="Nie", en="Never"), [], 0, 1200, 1200),
    ],
    "months": [MonthFigure(date(2026, 12, 1), 40, Decimal("1.5"), True)],
    "workers": [WorkerFigure("Alpha", 1200, 3), WorkerFigure(None, 1, 0)],
}


class Stub:
    """Has the numbers ready, or not yet."""

    def __init__(self, clock: Clock, **changes: Any) -> None:
        self.found: Figures | None = Figures(made_at=clock(), **(FIGURES | changes))

    def figures(self, source_id: int | None = None) -> Figures | None:
        return self.found


@pytest.mark.parametrize("path", ["/statistics", "/sources/{}/statistics"])
def test_the_real_numbers(ben: TestClient, school: int, path: str) -> None:
    page = ben.get(path.format(school)).text
    assert 'id="chart-pages"' in page
    assert 'id="chart-fields"' in page
    assert "data-poll" not in page
    assert ben.get("/sources/99/statistics").status_code == 404
    assert ben.get("/sources/99/statistics/live", headers=HTMX).status_code == 204


@pytest.mark.parametrize("language", ["en", "de"])
def test_every_chart(
    app: FastAPI, anna: TestClient, clock: Clock, school: int, language: Language
) -> None:
    app.state.statistics = Stub(clock)
    client = browse(app, language=language, token=anna.cookies["harvester_session"])
    page = client.get(f"/sources/{school}/statistics").text
    text = " ".join(text_of(page).split())
    texts = CATALOGUES[language]
    for key in ("pages", "days", "errors", "fields", "months", "workers"):
        assert texts[f"statistics.{key}"] in text
    assert texts["error.timeout.what"] in text
    assert texts["error.unknown.what"] in text  # a code of a newer worker
    assert texts["page_state.partial"] not in text  # there are none
    percent = texts["statistics.percent"]
    assert percent.format(number=99) in text  # 1,199 of 1,200 are not all
    assert percent.format(number=0) in text
    assert texts["statistics.of.other"].format(count=300) in text
    assert texts["statistics.unpriced"] in text
    assert texts["statistics.removed_worker"] in text
    assert text.count(texts["statistics.more.other"].format(count=13)) == 1  # days in a fold
    assert "style=" not in page


def test_the_table_says_how_many(app: FastAPI, ben: TestClient, clock: Clock, school: int) -> None:
    app.state.statistics = Stub(clock)
    text = text_of(ben.get(f"/sources/{school}/statistics").text)
    assert "Sweet 700 (58%)" in text


def test_the_spread_of_the_values(app: FastAPI, ben: TestClient, clock: Clock, school: int) -> None:
    """Some fields have a line about their values, which opens, and the rest is in one fold."""
    app.state.statistics = Stub(clock)
    page = ben.get(f"/sources/{school}/statistics").text
    card = page.partition('id="chart-spread"')[2].partition("</section>")[0]
    text = text_of(card)
    assert "Taste Sweet 58%, own word 8%, Salz 1%" in text
    assert "Sweet 700" in text
    assert "Other values 9" in text
    assert "No value 500" in text
    assert card.count("<details") == 4 + 3 + 1
    assert " open" not in card
    assert "3 more fields" in text
    assert "Never" not in text  # how often fields are filled has a card of its own

    app.state.statistics = Stub(clock, spread=FIGURES["spread"][-1:])
    assert 'id="chart-spread"' not in ben.get("/statistics").text


def test_since_when_they_count(app: FastAPI, anna: TestClient, clock: Clock, school: int) -> None:
    app.state.statistics = Stub(clock, since=date(2026, 12, 18))
    page = text_of(anna.get("/statistics").text)
    assert "Read per day since 2026-12-18" in page
    assert "Read per worker since" in page
    assert "last 30 days" not in page


def test_the_workers_are_for_admins(
    app: FastAPI, ben: TestClient, clock: Clock, school: int
) -> None:
    app.state.statistics = Stub(clock)
    page = ben.get("/statistics").text
    assert 'id="chart-months"' in page
    assert "Alpha" not in page
    assert 'id="chart-workers"' not in page


def test_waiting_for_the_numbers(app: FastAPI, ben: TestClient, clock: Clock, school: int) -> None:
    app.state.statistics = stub = Stub(clock)
    found, stub.found = stub.found, None
    for base in ("/statistics", f"/sources/{school}/statistics"):
        page = ben.get(base).text
        assert f'hx-get="{base}/live"' in page
        assert "data-without-script" in page
        assert "data-poll" in ben.get(f"{base}/live", headers=HTMX).text
        assert ben.get(f"{base}/live").headers["location"] == base
    stub.found = found
    part = ben.get("/statistics/live", headers=HTMX).text
    assert "data-poll" not in part
    assert "<html" not in part


def test_nothing_to_count(ben: TestClient, app: FastAPI, database: Database) -> None:
    assert "/statistics" not in ben.get("/sources").text
    assert CATALOGUES["en"]["statistics.none"] in text_of(ben.get("/statistics").text)
    add_website(app, database, [])
    assert 'href="/statistics"' in ben.get("/sources").text
