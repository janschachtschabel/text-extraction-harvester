"""Done when (v0.1): somebody enters an address, ticks a node, unticks one below it, reads, and
gets the right pages as CSV and JSON; and the same with a file of addresses. The real process with
its forms, a worker over HTTP and a website of which every page is known."""

import csv
import io
import json
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Final

import httpx
import pytest

from fakes.site import FakePage, FakeSite
from fakes.worker import FakeWorker, done, failed
from processes import environment, running, wait_for
from speed import WAIT

READ = 'id="job-reading-1" class="job job-finished"'  # the row of the first reading

SITE: Final = "https://school.example"
TITLES: Final = {f"{SITE}/maths/fractions/{n}": f"Brüche {n}" for n in range(1, 6)}
WANTED: Final = {f"{SITE}/maths/{n}": f"Mathe {n}" for n in range(1, 26)} | TITLES
UNWANTED: Final = {f"{SITE}/maths/old/{n}": f"Old {n}" for n in range(1, 4)}
OTHERS: Final = {f"{SITE}/about/{n}": f"About {n}" for n in range(1, 4)}
BROKEN: Final = f"{SITE}/maths/25"
EVERY: Final = WANTED | UNWANTED | OTHERS
MAP: Final = f"{SITE}/sitemap.xml"


@pytest.fixture
def fake() -> Iterator[FakeWorker]:
    with FakeWorker() as worker:
        worker.sites["school.example"] = FakeSite(
            {f"{SITE}/": FakePage("The school")},
            listed=[MAP],
            sitemaps={MAP: [{"loc": url, "title": title} for url, title in EVERY.items()]},
        )
        for url, title in EVERY.items():
            text = f"# {title}\n\nText; with „quotes“ of {url}"
            worker.outcomes[url] = [done(title=title, content=text, word_count=7)]
        worker.outcomes[BROKEN] = [failed("target_http_error", upstream_status=403)]
        yield worker


class Reader:
    """What a browser without a script does."""

    def __init__(self, port: str) -> None:
        origin = f"http://127.0.0.1:{port}"
        self.client = httpx.Client(
            base_url=origin,
            headers={"origin": origin, "accept-language": "en"},
            follow_redirects=True,
            trust_env=False,
            timeout=WAIT,
        )

    def get(self, path: str) -> str:
        answer = self.client.get(path)
        assert answer.status_code == 200, path
        return answer.text

    def send(self, path: str, **data: str) -> str:
        """Send a form; the page that it leads to."""
        answer = self.client.post(path, data=data)
        assert answer.status_code == 200, f"{path}: {answer.text}"
        return answer.text

    def wait(self, path: str, condition: Callable[[str], object]) -> str:
        deadline = time.monotonic() + WAIT
        while not condition(page := self.get(path)):
            assert time.monotonic() < deadline, page
            time.sleep(0.1)
        return page

    def file(self, source: str, format_: str) -> bytes:
        choice = {"content": "on", "only": "selected", "separator": ";", "origins": "on"}
        choice |= {"table_content": "on", "table_origins": "on"}  # the boxes of the table
        self.send(f"{source}/files", format=format_, vocabulary="labels", **choice)
        found = rf'<strong>[^<]+\.{format_}</strong>.*?href="(/exports/\d+/file)"'
        page = self.wait(f"{source}/results", lambda page: re.search(found, page, re.DOTALL))
        link = re.search(found, page, re.DOTALL)
        assert link
        return self.client.get(link[1]).content


@pytest.fixture
def reader(tmp_path: Path, fake: FakeWorker) -> Iterator[Reader]:
    env = environment(DATA_DIR=str(tmp_path / "data"))
    with (tmp_path / "log").open("w") as log, running(env, log):
        wait_for(env["INTERNAL_PORT"], "/ready", 200)
        reader = Reader(env["PUBLIC_PORT"])
        password = "correct horse"  # noqa: S105
        reader.send("/setup", name="jan", password=password, password_repeat=password)
        worker = {
            "name": "One",
            "base_url": fake.url,
            "key": fake.key,
            "max_pages": "80",
            "action": "save",
        }
        reader.send("/workers", **worker)
        reader.wait("/workers", lambda page: "Ready" in page)
        yield reader
        reader.client.close()


def read(reader: Reader, source: str) -> None:
    """Step 3 with the values of its form, but faster than a polite reader."""
    page = reader.get(f"{source}/start")
    assert "takes at least 1 minute" in page
    form = {"which": "unread", "format": "markdown", "mode": "auto", "languages": ""}
    reader.send(f"{source}/start", **form, pages_per_minute="6000", pages_at_once="50")
    reader.wait(f"{source}/runs", lambda page: READ in page)


def check_files(reader: Reader, source: str, title_column: str = "", **columns: str) -> None:
    """Both files hold what the website has, and nothing else."""

    def cells(title: str) -> dict[str, str]:
        return columns | ({title_column: title} if title_column else {})

    expected = {url: title for url, title in WANTED.items() if url != BROKEN}

    document = json.loads(reader.file(source, "json"))
    records: dict[str, Any] = {one["url"]: one for one in document["records"]}
    assert document["count"] == len(document["records"]) == len(expected)
    assert {url: one["title"] for url, one in records.items()} == expected
    for url, one in records.items():
        assert one["content"] == f"# {expected[url]}\n\nText; with „quotes“ of {url}"
        assert (one["status"], one["state"], one["word_count"]) == ("new", "success", 7)
        assert one["import"] == cells(expected[url])

    content = reader.file(source, "csv")
    assert content.startswith(b"\xef\xbb\xbf")  # for Excel
    table = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""), delimiter=";")
    rows = {row["Address"]: row for row in table}
    assert {url: row["Title"] for url, row in rows.items()} == expected
    assert {url: row["Text"] for url, row in rows.items()} == {
        url: one["content"] for url, one in records.items()
    }
    for url, row in rows.items():
        wanted = cells(expected[url])
        assert {name: row[f"{name} (from your list)"] for name in wanted} == wanted


def test_from_an_address_to_the_files(reader: Reader, fake: FakeWorker) -> None:
    reader.send("/sources", start_url="school.example")
    source = "/sources/1"
    page = reader.wait(source, lambda page: "Looking for pages" not in page)
    found = r"<dt>Found</dt><dd>(\d+)</dd>"
    assert re.findall(found, page) == [str(len(EVERY) + 1)]  # with the start page

    reader.send(f"{source}/decide", take="school.example/maths/")
    page = reader.send(f"{source}/decide", leave="school.example/maths/old/")
    assert f"Continue with {len(WANTED)} pages" in page
    read(reader, source)

    assert sorted({visit.url for visit in fake.visits}) == sorted(WANTED)
    page = reader.get(source)
    assert "Try 1 page again" in page
    check_files(reader, source)


def test_from_a_file_to_the_files(reader: Reader, fake: FakeWorker) -> None:
    # As a German Excel saves it.
    lines = ["Titel;Adresse;Fach", *(f"{title};{url};Mathe" for url, title in WANTED.items())]
    file = ("Links.csv", "\r\n".join([*lines, "Kein Link;;Mathe"]).encode("cp1252"))
    answer = reader.client.post("/sources/upload", files={"file": file})
    assert f"{len(lines)} rows in your list" in answer.text
    choice = {"name": "Links", "url_column": "1", "title_column": "0", "others": "on"}
    page = reader.send(str(answer.url.raw_path, "ascii"), **choice)
    assert f"{len(WANTED)} new pages were added." in page
    assert "1 row has no valid address" in page

    source = "/sources/1"
    read(reader, source)
    assert sorted({visit.url for visit in fake.visits}) == sorted(WANTED)
    check_files(reader, source, "Titel", Fach="Mathe")
