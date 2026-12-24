"""Done when (package 6): a website that changes is updated by its schedule, and its report names
exactly the pages that are new, changed and gone; a daily search order brings its new hits over two
days. The real process with its forms, a worker over HTTP, and a clock that is set forward."""

import html
import re
import sys
from collections.abc import Callable, Iterator
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

import pytest

from fakes.site import Entry, FakePage, FakeSite
from fakes.worker import FakeWorker, done, failed
from processes import environment, running, wait_for
from test_done_when_v01 import Reader

SITE: Final = "https://school.example"
MAP: Final = f"{SITE}/sitemap.xml"
MATHS: Final = {f"{SITE}/maths/{n}": f"Mathe {n}" for n in range(1, 13)}
CHANGED: Final = [f"{SITE}/maths/2", f"{SITE}/maths/5"]
GONE: Final = f"{SITE}/maths/9"
NEW: Final = {f"{SITE}/maths/{n}": f"Mathe {n}" for n in (20, 21, 22)}
NEWS: Final = {f"{SITE}/news/1": "Sommerfest"}
OVER: Final = 'data-finished="The update is finished."'
BERLIN: Final = ZoneInfo("Europe/Berlin")
MOVED_CLOCK: Final = Path(__file__).with_name("moved_clock.py")


class MovedClock:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._ahead = timedelta()
        path.write_text("0")

    def next_morning(self) -> None:
        """Set the clock to a minute past the next 6:00."""
        now = datetime.now(BERLIN) + self._ahead
        morning = datetime.combine(now.date(), time(6, 1), BERLIN)
        if morning <= now:
            morning = datetime.combine(now.date() + timedelta(days=1), time(6, 1), BERLIN)
        self._ahead += timedelta(seconds=morning.timestamp() - now.timestamp())
        new = self._path.with_suffix(".new")
        new.write_text(str(self._ahead.total_seconds()))
        new.replace(self._path)  # the service reads it all the time, and never half of it


@pytest.fixture
def clock(tmp_path: Path) -> MovedClock:
    return MovedClock(tmp_path / "clock")


@pytest.fixture
def fake() -> Iterator[FakeWorker]:
    with FakeWorker() as worker:
        yield worker


@pytest.fixture
def reader(tmp_path: Path, fake: FakeWorker, clock: MovedClock) -> Iterator[Reader]:
    env = environment(
        DATA_DIR=str(tmp_path / "data"),
        CLOCK_FILE=str(tmp_path / "clock"),
        TIME_ZONE="Europe/Berlin",
    )
    command: list[str | Path] = [sys.executable, MOVED_CLOCK]
    with (tmp_path / "log").open("w") as log, running(env, log, command):
        wait_for(env["INTERNAL_PORT"], "/ready", 200, 15)
        reader = Reader(env["PUBLIC_PORT"])
        password = "correct horse"  # noqa: S105
        reader.send("/setup", name="jan", password=password, password_repeat=password)
        worker = {"name": "One", "base_url": fake.url, "key": fake.key}
        reader.send("/workers", **worker, max_pages="80", action="save")
        reader.wait("/workers", lambda page: "Ready" in page)
        yield reader
        reader.client.close()


def put(fake: FakeWorker, pages: dict[str, str], *changed: str, dated: bool = True) -> None:
    """The website now has these pages, each with a text of its own."""
    for url, title in pages.items():
        text = f"# {title}\n\n{'Neue Fassung' if url in changed else 'Text'} von {url}"
        fake.outcomes[url] = [done(title=title, content=text, word_count=7)]
    entries: list[Entry] = [
        {"loc": url, "title": title}
        | ({"lastmod": "2027-01-02" if url in changed else "2020-01-01"} if dated else {})
        for url, title in pages.items()
    ]
    home = {f"{SITE}/": FakePage("The school")}
    fake.sites["school.example"] = FakeSite(home, listed=[MAP], sitemaps={MAP: entries})


def is_over(number: int) -> Callable[[str], bool]:
    return lambda page: f'id="update-{number}"' in page and OVER in page


def words(page: str) -> str:
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())
    return re.sub(r" ([.,:])", r"\1", text)


def link(page: str, id_: str) -> str:
    """The address of the one link whose id ends like this."""
    found = [
        html.unescape(address[1])
        for tag in re.findall(r"<a [^>]+>", page)
        if re.search(rf'id="[^"]*{id_}"', tag) and (address := re.search(r'href="([^"]+)"', tag))
    ]
    assert len(found) == 1, (id_, found)
    return found[0]


def addresses(reader: Reader, path: str) -> set[str]:
    """The addresses of the pages in the list there."""
    rows = reader.get(path.partition("#")[0]).partition('id="list-rows"')[2]
    # An address stands in two parts, so that a phone can cut its middle.
    return set(
        re.findall(r"https://\w+\.example/\w+(?:/\d+)?(?!\w)", re.sub(r"</?span[^>]*>", "", rows))
    )


def read(reader: Reader, source: str) -> None:
    form = {"which": "unread", "format": "markdown", "mode": "auto", "languages": ""}
    reader.send(f"{source}/start", **form, pages_per_minute="6000", pages_at_once="50")
    reader.wait(source, lambda page: 'id="source-update"' in page)


@pytest.mark.parametrize("dated", [True, False], ids=["dates", "no-dates"])
def test_a_website_that_changes(
    reader: Reader, fake: FakeWorker, clock: MovedClock, dated: bool
) -> None:
    put(fake, MATHS, dated=dated)
    reader.send("/sources", start_url="school.example")
    source = "/sources/1"
    reader.wait(source, lambda page: "Looking for pages" not in page)
    reader.send(f"{source}/decide", take="school.example/maths/")
    read(reader, source)
    assert "Not updated by itself. Set up a schedule" in words(reader.get(source))
    page = reader.send(f"{source}/schedule", every="daily", at="06:00", weekday="0", monthday="1")
    assert "Next update" in words(page)
    batches = len(fake.batches)

    # In the night the website changes.
    put(fake, MATHS | NEW | NEWS, *CHANGED, dated=dated)
    if dated:  # it says itself what has changed, and names the page no more
        fake.outcomes[GONE] = [failed("target_http_error", upstream_status=404)]
        entries = fake.sites["school.example"].sitemaps[MAP]
        for entry in entries:
            if isinstance(entry, dict) and entry["loc"] == GONE:
                entry["lastmod"] = "2027-01-02"
    else:
        fake.outcomes[GONE] = [failed("target_http_error", upstream_status=404)]
    clock.next_morning()
    page = reader.wait(f"{source}/runs", is_over(1))
    figures = {name: link(page, f"update-1-{name}") for name in ("new", "changed", "gone")}
    assert addresses(reader, figures["new"]) == set(NEW)
    assert addresses(reader, figures["changed"]) == set(CHANGED)
    assert addresses(reader, figures["gone"]) == {GONE}
    assert addresses(reader, link(page, "update-1-undecided")) == set(NEWS)
    read_now = {url for batch in fake.batches[batches:] for url in batch["urls"]}
    expected = {*NEW, *CHANGED, GONE}
    assert read_now == (expected if dated else expected | set(MATHS))

    report = "Today 6:0\\d: 3 new, 2 changed, 1 gone, 1 to decide"
    assert re.search(report, words(reader.get(source)))
    start = words(reader.get("/"))
    assert "Needs you school.example: 1 new page, please decide" in start
    assert re.search(r"Today 6:0\d school.example: 3 new, 2 changed, 1 gone", start)
    assert re.search(r"Tomorrow 6:00 school.example \(daily\)", start)

    # What was there before stays in the history of the page.
    results = reader.get(figures["changed"].partition("#")[0])
    record = re.search(r'href="(/sources/1/results/\d+)', results)
    assert record
    history = words(reader.get(record[1])).partition("History")[2]
    assert re.search(r"1 change.*Before.*Text von .*After.*Neue Fassung von", history)

    # The next night brings nothing, and the report of the day before stays as it was.
    clock.next_morning()
    page = reader.wait(f"{source}/runs", is_over(2))
    assert "nothing new" in words(reader.get(source))
    assert addresses(reader, figures["changed"]) == set(CHANGED)
    assert addresses(reader, figures["new"]) == set(NEW)


def test_a_daily_search_over_two_days(reader: Reader, fake: FakeWorker, clock: MovedClock) -> None:
    hits = [f"https://news.example/{n}" for n in range(1, 6)]
    for url in hits:
        fake.outcomes[url] = [done(title=url[-6:], content=f"Bericht {url}", word_count=2)]
    fake.hits["climate"] = [{"url": url, "title": url[-6:]} for url in hits[:2]]
    form = {"terms": "climate", "take": "all", "period": "any", "most_new": "50"}
    reader.send("/sources/search", **form)
    source = "/sources/1"
    reader.wait(source, lambda page: "The search is running" not in page)
    read(reader, source)
    reader.send(f"{source}/schedule", every="daily", at="06:00", weekday="0", monthday="1")

    for day, known in enumerate((3, 5), start=1):
        before = len(fake.batches)
        fake.hits["climate"] = [{"url": url, "title": url[-6:]} for url in reversed(hits[:known])]
        clock.next_morning()
        page = reader.wait(f"{source}/runs", is_over(day))
        fresh = hits[2:3] if day == 1 else hits[3:5]
        assert set(fresh) <= {url for batch in fake.batches[before:] for url in batch["urls"]}
        assert addresses(reader, link(page, f"update-{day}-new")) == set(fresh)
        assert re.search(rf"Today 6:0\d: {len(fresh)} new", words(reader.get(source)))
    assert sum(search["page"] == 1 for search in fake.searches) == 3
