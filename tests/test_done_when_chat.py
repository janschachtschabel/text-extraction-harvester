"""Done when (package 7): one sentence in a chat, a few clicks on its cards, and the harvester reads
exactly the right pages of a website. By forms alone in the real process, with three websites of
300 pages. One scripted model plays the chat and the judge; it knows of the pages only what it is
sent: titles, addresses, and the lists that name them."""

import json
import re
import signal
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Final

import pytest

from chat.test_service import _has
from fakes.chat import Script, Sent, say, use
from fakes.llm import FakeLlm, Reply
from fakes.site import FakePage, FakeSite
from fakes.worker import FakeWorker, done
from processes import environment, running, wait_for
from selection.cases import CASES, Case, LabelledPage
from selection.oracle import answer, asks_for, between, user_text
from test_done_when_llm import KEY, _connect
from test_done_when_v01 import Reader

READ = 'id="job-reading-1" class="job job-finished"'  # the row of the first reading

PAGES: Final = 300
TEXT: Final = "Kein Wort hiervon steht im Protokoll"  # of every page
SAID: Final = "Das hat das Modell gesagt"
BEGIN: Final = "Nimm WLO Basis und fang an"


# The websites


def _small(case: Case) -> list[LabelledPage]:
    """As many pages of each kind as in the whole website, by proportion."""
    members: dict[str, list[LabelledPage]] = {}
    for page in case.pages:
        if page.url != f"{case.start_url}/":
            members.setdefault(page.label, []).append(page)
    share = (PAGES - 1) / sum(map(len, members.values()))
    left = {label: max(3, int(len(found) * share)) for label, found in members.items()}
    for label in sorted(left, key=lambda label: left[label] - len(members[label])):
        left[label] += min(PAGES - 1 - sum(left.values()), len(members[label]) - left[label])
    return [
        found[number * len(found) // left[label]]
        for label, found in members.items()
        for number in range(left[label])
    ]


def _site(home: str, pages: list[LabelledPage]) -> FakeSite:
    """With each page in the list that the case names."""
    lists: dict[str, list[LabelledPage]] = {}
    for page in pages:
        lists.setdefault(page.origin, []).append(page)
    links = [(page.url, page.title or "") for page in lists.pop("link", [])]
    maps, posts = {}, {}
    for origin, members in lists.items():
        kind, _, name = origin.partition(":")
        if kind == "sitemap":
            maps[f"{home}/{name}"] = [{"loc": one.url, "title": one.title} for one in members]
        else:
            posts[name] = [{"loc": one.url, "title": one.title} for one in members]
    known = {url: FakePage(title) for url, title in links}
    return FakeSite(
        {f"{home}/": FakePage("Startseite", links), **known},
        listed=list(maps),
        sitemaps=maps,
        wordpress=posts,
    )


# The model


@dataclass
class Model:
    """Judges by what it reads. ``fits`` has the title, the address and the list of a page, if the
    message names it."""

    script: Script
    fits: Callable[[str, str, str], bool]
    asked: list[str] = field(default_factory=list)  # as a judge

    def __call__(self, body: dict[str, Any]) -> Reply:
        if "You are the assistant" in body["messages"][0]["content"]:
            return self.script(body)
        kind, text = asks_for(body), user_text(body)
        self.asked.append(kind)
        if kind == "groups":
            return answer({"groups": self._groups(between(text, "groups"))})
        found = {
            int(number): self.fits(title, address, "")
            for number, title, address in re.findall(
                r"^(\d+)\. ([^|\n]*) \| ([^|\n]+)", between(text, "pages"), re.M
            )
        }
        assert found
        others = [number for number, fit in found.items() if not fit]
        if kind == "misfits":
            wrong = [{"n": number, "reason": "Passt nicht dazu"} for number in others]
            return answer({"misfits": wrong, "unsure": []})
        taken = [number for number, fit in found.items() if fit]
        why = {"why_leave": "Etwas anderes", "why_unsure": ""}
        return answer({"take": taken, "leave": others, "unsure": [], **why})

    def _groups(self, text: str) -> list[dict[str, Any]]:
        rows = []
        for block in re.split(r"\n(?=\d+\. )", text):
            heading, *samples = block.splitlines()
            number = re.match(r"\d+", heading)
            origin = re.search(r'from the list "([^"]+)"', heading)
            assert number, heading
            parts = [one.strip(" -").split(" | ") for one in samples]
            fit = [self.fits(one[0], one[1], origin[1] if origin else "") for one in parts]
            verdict = "take" if all(fit) else "mixed" if any(fit) else "leave"
            rows.append({"n": int(number[0]), "verdict": verdict, "reason": "Den Titeln nach"})
        return rows


def _is_post(title: str, address: str, origin: str) -> bool:
    if origin.startswith("wordpress:"):
        return origin == "wordpress:post"
    named = r"IMG_|Tag:|Landing|About|Imprint|Privacy|Contact|Newsletter|Shop|Cart|Start"
    return not re.match(named, title) and not re.search(r"/(tag|author)/", address)


def _is_news(_title: str, address: str, _origin: str) -> bool:
    return re.search(r"/20\d\d/\d\d/", address) is not None


def _is_material(title: str, _address: str, _origin: str) -> bool:
    return title.startswith("Arbeitsblatt")


# A user


class _Forms(HTMLParser):
    """What a browser would send of the forms on a page if nobody changes anything."""

    def __init__(self, page: str) -> None:
        super().__init__()
        self.found: dict[str, dict[str, str]] = {}
        self._fields: dict[str, str] = {}
        self._select = ""
        self.feed(page)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self._fields = self.found.setdefault(given.get("action", ""), {})
        elif tag == "select":
            self._select = given["name"]
        elif tag == "option" and ("selected" in given or self._select not in self._fields):
            self._fields[self._select] = given.get("value", "")
        elif tag != "input" or "name" not in given:
            return
        elif given.get("type") not in ("checkbox", "radio") or "checked" in given:
            self._fields[given["name"]] = given.get("value", "on")


class Service:
    """The harvester with its user; it can end and start again."""

    def __init__(self, folder: Path) -> None:
        self.log = folder / "log"
        self._env = environment(DATA_DIR=str(folder / "data"))
        self._stack = ExitStack()
        self._process: subprocess.Popen[str] | None = None
        self.start()
        self.reader = Reader(self._env["PUBLIC_PORT"])

    def start(self) -> None:
        log = self._stack.enter_context(self.log.open("a"))
        self._process = self._stack.enter_context(running(self._env, log))
        wait_for(self._env["INTERNAL_PORT"], "/ready", 200, 30)

    def end(self) -> None:
        assert self._process
        self._process.send_signal(signal.SIGTERM)
        assert self._process.wait(30) == 0

    def close(self) -> None:
        self.reader.client.close()
        self._stack.close()

    # In the chat

    def say(self, text: str, path: str) -> str:
        """The page with the answer."""
        page = self.reader.get(path)
        forms = _Forms(page).found
        action = next(one for one in forms if re.fullmatch(r"/chats(/\d+/messages)?", one))
        self.reader.send(action, **forms[action], text=text)
        return self.answered()

    def answered(self) -> str:
        return self.reader.wait("/chats/1", lambda page: 'id="chat-look"' not in page)

    def confirm(self, page: str, which: int = -1) -> str:
        """Press the main button of an open card."""
        self.press(page, which)
        return self.answered()

    def press(self, page: str, which: int = -1) -> None:
        forms = _Forms(page).found
        cards = [one for one in forms if re.fullmatch(r"/proposals/\d+/confirm", one)]
        assert cards, page[page.index("<main") :]
        action = cards[which]
        self.reader.send(action, **forms[action])


@pytest.fixture
def service(tmp_path: Path) -> Iterator[Service]:
    service = Service(tmp_path)
    try:
        yield service
    finally:
        service.close()


@pytest.fixture
def worker() -> Iterator[FakeWorker]:
    with FakeWorker() as fake:
        yield fake


@pytest.fixture
def llm() -> Iterator[FakeLlm]:
    with FakeLlm(key=KEY) as fake:
        yield fake


def _set_up(service: Service, worker: FakeWorker, llm: FakeLlm) -> None:
    password = "correct horse"  # noqa: S105
    service.reader.send("/setup", name="jan", password=password, password_repeat=password)
    given = {"name": "One", "base_url": worker.url, "key": worker.key, "max_pages": "80"}
    service.reader.send("/workers", **given, action="save")
    service.reader.wait("/workers", lambda page: "Ready" in page)
    _connect(service.reader, llm)
    # This also finds out whether the model knows tools.
    assert "Ready" in service.reader.send("/llm/1/check")


@pytest.mark.parametrize(
    ("name", "wish", "labels", "fits", "way", "is_broken_off"),
    [
        ("wordpress", "alle Artikel", {"article", "recipe"}, _is_post, "native", False),
        ("news", "alle Artikel", {"article", "school"}, _is_news, "native", True),
        ("school", "alle Unterrichtsmaterialien", {"worksheet"}, _is_material, "steps", False),
    ],
)
def test_from_a_sentence_to_the_right_pages(
    service: Service,
    worker: FakeWorker,
    llm: FakeLlm,
    name: str,
    wish: str,
    labels: set[str],
    fits: Callable[[str, str, str], bool],
    way: str,
    is_broken_off: bool,
) -> None:
    pages = _small(CASES[name])
    home = CASES[name].start_url
    host = home.partition("://")[2]
    wanted = {page.url for page in pages if page.label in labels}
    assert len({page.url for page in pages} | {f"{home}/"}) == PAGES
    assert 50 < len(wanted) < PAGES - 30
    worker.sites[host] = _site(home, pages)
    for one in pages:
        worker.outcomes[one.url] = [done(title=one.title, content=f"{TEXT}. {one.title}")]
    if way == "steps":
        llm.ignored.add("tools")
    _set_up(service, worker, llm)

    def judging(sent: Sent) -> None:
        _has(sent, "is over", f"Pages found: {PAGES}")
        if is_broken_off:
            llm.latency = 60  # for all that comes after this

    script = Script(
        use("suggest_source", lambda sent: _source(sent.last, wish)),
        say(f"{SAID}: Soll ich {host} anlegen?"),
        use("suggest_selection", {"wish": wish, "among": "all"}, check=judging),
        say(f"{SAID}: Das ist die Auswahl.", lambda sent: _has(sent, f"takes {len(wanted)} pages")),
        say(f"{SAID}: Womit beschreiben?", lambda sent: _has(sent, f"selected {len(wanted)}")),
        # The second sentence
        use("list_sets", check=lambda sent: _has(sent, BEGIN)),
        use("suggest_metadata", lambda sent: _metadata(sent.number("WLO Basis"))),
        use("suggest_reading", {"what": "new", "file": None}),
        say(f"{SAID}: Zwei Karten."),
        # The card about reading has followed the change of the metadata.
        say(f"{SAID}: Jetzt kann es losgehen.", lambda sent: _has(sent, "metadata", "up to date")),
        say(f"{SAID}: Es läuft."),
    )
    llm.reply = model = Model(script, fits)

    page = service.say(f"Erschließe {wish} von {host}", "/chats")
    assert not worker.structures  # nothing before the click
    assert "/sources/1" not in page
    if is_broken_off:
        service.press(page)
        _wait(lambda: any("<groups>" in str(one["messages"]) for one in llm.bodies))
        service.end()
        assert not model.asked  # the judge has said nothing yet
        llm.latency = 0
        service.start()
        page = service.answered()
    else:
        page = service.confirm(page)

    card = page[page.rindex('class="proposal-heading"') :]
    assert f"</span> {len(wanted)} of {PAGES} pages in " in card
    page = service.confirm(page)
    assert not worker.visits  # no page was read to judge it, and none is read yet
    assert f'id="count-selected">{len(wanted)}</dd>' in service.reader.get("/sources/1")

    settings = _Forms(service.reader.get("/sources/1/settings")).found["/sources/1/settings"]
    settings |= {"pages_per_minute": "6000", "pages_at_once": "50"}  # no polite reader
    service.reader.send("/sources/1/settings", **settings)
    page = service.say(BEGIN, "/chats/1")
    assert script.problems == []
    assert len(re.findall(r'action="/proposals/\d+/confirm"', page)) == 2
    page = service.confirm(page, 0)
    page = service.confirm(page)
    service.reader.wait("/sources/1/runs", lambda page: READ in page)
    read = Counter(url for batch in worker.batches for url in batch["urls"])
    assert read == Counter(wanted)
    assert {visit.url for visit in worker.visits} <= wanted  # with those for the pictures
    script.done()
    assert {one.way for one in script.sent} == {way}

    log = service.log.read_text("utf-8")
    assert "proposal_" in log
    for secret in (TEXT, SAID, wish, BEGIN, "Den Titeln nach"):
        assert secret not in log
        assert json.dumps(secret)[1:-1] not in log


def _wait(condition: Callable[[], object]) -> None:
    deadline = time.monotonic() + 60
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def _source(sent: str, wish: str) -> dict[str, Any]:
    found = re.search(r"von (\S+\.example)", sent)
    assert found, sent
    about = {"kind": "website", "address": found[1], "extent": "whole"}
    return about | {"terms": None, "wish": wish, "purpose": "keep", "texts_only": False}


def _metadata(number: int) -> dict[str, Any]:
    return {"set": number, "extension": None, "with_ai": None, "cap": None}
