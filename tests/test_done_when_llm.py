"""Done when (package 5): a source of 100 pages has every field of WLO Basic that its pages say
something about, each with its origin, and its cost is the sum of what the calls have used. By forms
alone in the real process, with an endpoint that speaks as OpenAI does."""

import json
import re
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

import pytest

from fakes import answers
from fakes.llm import FakeLlm, Reply
from fakes.worker import FakeWorker, done
from harvester.llm.profiles import ProfileData
from harvester.metadata.definition import parse_definition
from harvester.metadata.service import _package
from test_done_when_v01 import Reader, reader

__all__ = ["reader"]  # the fixture

URLS: Final = [f"https://lernen.example/{n}" for n in range(100)]
KEY: Final = "sk-done-when-4711"
# The page has a Creative Commons licence, and no other one beside it.
EMPTY: Final = {"ccm:custom_license", "preview:url", "hv:preview_origin"}
# What each answer has used: as different as real ones.
USED: Final = [(2000 + 13 * n, (1500 if n else 0), 150 + n) for n in range(100)]


@pytest.fixture
def fake() -> Iterator[FakeWorker]:
    with FakeWorker() as worker:
        for number, url in enumerate(URLS):
            text = f"{answers.TEXT}\nSeite {number}\n"
            worker.outcomes[url] = [
                done(title="Brüche kürzen", content=text, language="de", metadata=None)
            ]
        yield worker


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm(key=KEY) as fake:
        used = iter(USED)

        def reply(body: dict[str, Any]) -> Reply:
            read, cached, written = next(used)
            content = answers.everything(body).content
            return Reply(content, input=read, cached=cached, output=written)

        fake.reply = reply
        yield fake


def _connect(reader: Reader, llm: FakeLlm) -> None:
    page = reader.get("/llm/new")
    names: tuple[str, ...] = (
        "name",
        "model",
        "price_input",
        "price_cached",
        "price_output",
        "calls_at_once",
    )
    names = (*names, "requests_per_minute", "text_tokens", "kept", "priced")
    form = {name: re.search(rf'name="{name}"[^>]*? value="([^"]*)"', page) for name in names}
    known = {name: found[1] for name, found in form.items() if found}
    entered = {"base_url": llm.url, "key": KEY, "reasoning_effort": "none", "action": "save"}
    reader.send("/llm", **known, **entered)


def test_a_hundred_pages(reader: Reader, fake: FakeWorker, llm: FakeLlm, tmp_path: Path) -> None:
    _connect(reader, llm)
    file = ("L.csv", "\n".join(["url", *URLS]).encode())
    answer = reader.client.post("/sources/upload", files={"file": file})
    path = str(answer.url.raw_path, "ascii")
    reader.send(path, name="Links", url_column="0", title_column="", others="on")

    source = "/sources/1"
    page = reader.get(f"{source}/metadata")
    wlo = re.search(r'<label for="set-(\d+)">WLO Basic</label>', page)
    seen = re.search(r'name="seen" value="(\w+)"', page)
    assert wlo
    assert seen
    form = {"seen": seen[1], "set": wlo[1], "shown_set": wlo[1], "llm_shown": "1", "llm": "on"}
    page = reader.send(f"{source}/metadata", **form, llm_cap="5", action="save")
    offer = re.search(r"Costs about (0\.\d\d) USD for 100 pages, estimated", page)
    assert offer
    assert "The texts of the pages are sent to 127.0.0.1" in page
    assert not llm.bodies  # nothing before the start

    reading = {"which": "unread", "format": "markdown", "mode": "auto", "languages": ""}
    reading["preview"] = "page"
    reader.send(f"{source}/start", **reading, pages_per_minute="6000", pages_at_once="50")
    done_text = "The AI has finished."
    page = reader.wait(f"{source}/runs", lambda page: done_text in page)
    assert "100 of 100" in page
    assert len(llm.bodies) == 100

    prices = ProfileData("x")
    assert prices.price_input
    assert prices.price_cached
    assert prices.price_output
    cost = sum(
        (read - cached) * prices.price_input
        + cached * prices.price_cached
        + written * prices.price_output
        for read, cached, written in USED
    ) / Decimal(1_000_000)
    assert f"{cost:.2f} USD" in page
    assert f"{sum(read for read, _, _ in USED):,} tokens" in page
    assert f"{sum(written for _, _, written in USED):,} tokens" in page

    reader.wait(f"{source}/results", lambda page: "being computed" not in page)
    choice = {"content": "on", "only": "selected", "separator": ";", "origins": "on"}
    reader.send(f"{source}/files", format="json", vocabulary="labels", evidence="on", **choice)
    found = r'<strong>[^<]+\.json</strong>.*?href="(/exports/\d+/file)"'
    page = reader.wait(f"{source}/results", lambda page: re.search(found, page, re.DOTALL))
    link = re.search(found, page, re.DOTALL)
    assert link
    content = reader.client.get(link[1]).text
    records = json.loads(content)["records"]
    assert len(records) == 100
    fields = {one.key for one in parse_definition(_package()[0]["wlo_base"][1]).fields}
    for one in records:
        assert one["metadata"].keys() == fields - EMPTY
        assert one["origins"].keys() == one["metadata"].keys()
        by_llm = {key for key, value in one["origins"].items() if value["origin"] == "llm"}
        others = one["origins"].keys() - by_llm
        assert others == {"cclom:title", "cclom:general_language", "ccm:wwwurl"}
        assert {one["origins"][key]["detail"] for key in by_llm} == {"gpt-6-luna-2026-11-01"}
        assert one["evidence"]["ccm:commonlicense_cc_version"].endswith("CC BY-SA 4.0.")
        assert one["metadata"]["schema:datePublished"] == "2024-03-15"

    # The key is on no page, in no file and in no line of the log.
    pages = ("/llm", "/llm/1/edit", f"{source}/runs", f"{source}/metadata", f"{source}/results")
    for shown in (content, *map(reader.get, pages)):
        assert KEY not in shown
    log = (tmp_path / "log").read_text("utf-8")
    assert "llm_profile_added" in log
    assert KEY not in log
    assert "Ada Weber" not in log  # nor a text
