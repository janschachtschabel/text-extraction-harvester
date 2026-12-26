"""Done when (package 4): the WLO Basic set fills what a page declares, with origins, without an
LLM. By forms alone in the real process: a list with a column, a value for all pages, a place on the
page and a correction, down to the files."""

import csv
import io
import json
import re
from collections.abc import Iterator
from typing import Any, Final

import pytest

from fakes.worker import FakeWorker, done
from test_done_when_v01 import Reader, reader

READ = 'id="job-reading-1" class="job job-finished"'  # the row of the first reading

__all__ = ["reader"]  # the fixture

SITE: Final = "https://lernen.example"
WLO: Final = "http://w3id.org/openeduhub/vocabs"
FULL: Final = f"{SITE}/brueche"
BARE: Final = f"{SITE}/leer"
DOUBTFUL: Final = f"{SITE}/anders"
SAYS: Final[dict[str, Any]] = {
    "title": "Brüche kürzen",
    "description": "Übungen mit Lösungen.",
    "keywords": ["Brüche", "Kürzen"],
    "authors": ["Ada Weber"],
    "language": "de",
    "site_name": "Lernen für alle",
    "published": "2026-03-01T10:00:00+01:00",
    "images": [{"url": f"{SITE}/bild.png", "alt": ""}],
    "license": {
        **{"id": "CC-BY-SA-4.0", "label": "CC BY-SA 4.0", "source": "json-ld"},
        **{"url": "https://creativecommons.org/licenses/by-sa/4.0/", "confidence": "high"},
    },
    "lrmi": {"learningResourceType": "Arbeitsblatt", "educationalLevel": "Sekundarstufe I"},
}
WEAK: Final = {"id": "CC-BY-4.0", "source": "rel-license", "confidence": "medium"}


@pytest.fixture
def fake() -> Iterator[FakeWorker]:
    with FakeWorker() as worker:
        worker.pages = dict.fromkeys((BARE, DOUBTFUL), "<p>Nichts</p>")
        worker.pages[FULL] = '<p class="kurz">Kurz gesagt</p>'
        worker.outcomes[FULL] = [done(title="Brüche", metadata=SAYS)]
        bare = done(title=None, language=None, metadata=None)
        worker.outcomes[BARE] = [bare]
        weak = {"license": WEAK}
        worker.outcomes[DOUBTFUL] = [done(title="Bild", metadata=weak)]
        yield worker


def test_wlo_basic_with_origins(reader: Reader, fake: FakeWorker) -> None:
    lines = f"url;Fach\n{FULL};Mathe\n{BARE};Mathe LK\n{DOUBTFUL};"
    answer = reader.client.post("/sources/upload", files={"file": ("L.csv", lines.encode())})
    path = str(answer.url.raw_path, "ascii")
    page = reader.send(path, name="Links", url_column="0", title_column="", others="on")
    assert "Continue with 3 pages" in page

    source = "/sources/1"
    page = reader.get(f"{source}/metadata")
    wlo = re.search(r'<label for="set-(\d+)">WLO Basic</label>', page)
    seen = re.search(r'name="seen" value="(\w+)"', page)
    assert wlo
    assert seen
    form = {
        "seen": seen[1],
        **{"set": wlo[1], "shown_set": wlo[1], "column": "Fach", "column_field": "ccm:taxonid"},
        **{"fixed_field": "ccm:oeh_publisher_combined"},
        "fixed/ccm:oeh_publisher_combined": "Die Redaktion",
        "way": "rules",
    }
    page = reader.send(f"{source}/metadata", **form, action="save")
    assert "Where is what?" in page
    short_title = {"own/hv:short_title": ".kurz", "action": "save"}
    reader.send(f"{source}/rules/places", **short_title)
    page = reader.wait(f"{source}/rules", lambda page: "This is a suggestion." in page)
    assert "Kurz gesagt" in page
    seen = re.search(r'name="seen" value="(\w+)"', page)
    assert seen
    reader.send(f"{source}/rules/places", seen=seen[1], **short_title)
    page = reader.get(f"{source}/start")
    assert "takes at least" in page
    reading = {"which": "unread", "format": "markdown", "mode": "auto", "languages": ""}
    reading["preview"] = "page"  # no screenshots, which may be there in time or not
    reader.send(f"{source}/start", **reading, pages_per_minute="6000", pages_at_once="50")
    reader.wait(f"{source}/runs", lambda page: READ in page)
    reader.wait(f"{source}/results", lambda page: "being computed" not in page)

    record = next(
        link
        for link in re.findall(rf'href="({source}/results/\d+)"', reader.get(f"{source}/results"))
        if DOUBTFUL in reader.get(link)
    )
    page = reader.get(record)
    assert "CC-BY-4.0" in page  # said, but not taken
    reader.send(f"{record}/correct", key="ccm:commonlicense_key", value="CC_BY")

    document = json.loads(reader.file(source, "json"))
    values = {
        one["url"]: {
            key: (value, one["origins"][key]["origin"]) for key, value in one["metadata"].items()
        }
        for one in document["records"]
    }
    common = {"ccm:oeh_publisher_combined": ("Die Redaktion", "fixed")}
    preview = {
        "preview:url": (f"{SITE}/bild.png", "page"),
        "hv:preview_origin": ("page", "page"),
    }
    full = values[FULL]
    assert {key: full.pop(key) for key in preview} == preview
    level, kind = full.pop("ccm:educationalcontext"), full.pop("ccm:oeh_lrt")
    assert (level[1], kind[1]) == ("page", "page")
    assert level[0][0].startswith(WLO)
    assert kind[0][0].startswith(WLO)
    assert full == common | {
        "cclom:title": ("Brüche kürzen", "page"),
        "hv:short_title": ("Kurz gesagt", "selector"),
        "cclom:general_description": ("Übungen mit Lösungen.", "page"),
        "cclom:general_keyword": (["Brüche", "Kürzen"], "page"),
        "ccm:taxonid": ([f"{WLO}/discipline/380"], "import"),
        "cclom:general_language": ("de", "page"),
        "cm:author": (["Ada Weber"], "page"),
        "ccm:commonlicense_key": ("CC_BY_SA", "page"),
        "ccm:commonlicense_cc_version": ("4.0", "page"),
        "ccm:wwwurl": (FULL, "page"),
        "schema:datePublished": ("2026-03-01", "page"),
    }
    assert values[BARE] == common | {"ccm:wwwurl": (BARE, "page")}
    assert values[DOUBTFUL]["ccm:commonlicense_key"] == ("CC_BY", "manual")

    content = reader.file(source, "csv").decode("utf-8-sig")
    table = csv.DictReader(io.StringIO(content, newline=""), delimiter=";")
    row = next(row for row in table if row["Address"] == FULL)
    assert (row["Subject"], row["Subject (origin)"]) == ("Mathematics", "from your list")
    assert row["Short title (origin)"] == "place on the page"
