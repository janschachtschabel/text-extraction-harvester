"""How a foreign address is shown: easy to read, but never as something else than it is."""

from urllib.parse import quote, unquote

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from conftest import Clock
from harvester.db import Database
from harvester.ui.templating import address_of
from queue_tools import OPTIONS
from ui.queue_data import queue_of
from ui.source_data import SITE, add_list, add_records, compute

BASE = "https://school.example/"


@pytest.mark.parametrize(
    "readable",
    [
        *("über-uns", "straße/größe", "школа", "学校/ノート", "ελλάδα", "हिन्दी", "Việt-Nam"),
        *("fest-🎉", "herz-❤", "wolke-☁️", "?q=müll&seite=2", "a#übersicht"),
    ],
)
def test_words_are_shown_as_words(readable: str) -> None:
    url = BASE + quote(readable, safe="/?=&#-")
    shown = address_of(url)
    assert shown.text == BASE + readable
    assert shown.link == url  # what is opened stays as it is
    assert address_of(url.replace("%C3", "%c3")).text == shown.text


@pytest.mark.parametrize(
    "tricky",
    [
        *("%2F", "%252F", "%25C3%25BC", "%20", "%3F", "%23", "%26", "%41", "%00", "%0A", "%3Cb%3E"),
        *("%C3", "%FF%FE", "%C3%28", "%E2%28%A1", "%C0%AF", "%ED%A0%80", "%"),  # no text
        *(quote(one) for one in "\u202e\u2066\u200e\u200b\u200d\u2060\ufeff\u00ad\u061c\u0085"),
        *(quote(one) for one in "\u00a0\u2003\u2028\u3000"),  # blanks
        *(quote(one) for one in "\u3164\u115f\uffa0\u2800\u034f\ufe0f\U000e0061"),  # invisible
        *(quote(one) for one in "\u2044\u2215\u29f8\uff0f\u2571\uff05\uff1f\u2024\u2026\ufe52"),
        *("u%CC%88", "%C3%BC%CC%88", "/%CC%88"),  # signs above another one
        *(quote(one) for one in "\u05d0\u0627\u0661"),  # written from right to left
        *(quote(one) for one in "\ue000\u0378"),  # nobody knows what these look like
    ],
)
def test_nothing_is_decoded_that_misleads(tricky: str) -> None:
    kept = tricky if not tricky.startswith("%C3%BC") else "%CC%88"
    text = address_of(f"{BASE}a{tricky}b/c").text
    assert kept in text
    assert text.isascii() or kept != tricky


def test_only_the_path_of_a_web_address_is_decoded() -> None:
    for other in ("mailto:%C3%BC@a.example", "javascript:%C3%BC", "100 %C3%BC", "https://[%C3%BC"):
        assert address_of(other).text == other
    host = "https://%C3%BC.example/"  # no browser shows this name, so neither do we
    assert address_of(host).text == host


def test_a_long_address_is_cut_after_it_was_decoded() -> None:
    word = quote("ü" * 40)
    assert not address_of(BASE + word).shortened
    shown = address_of(BASE + quote("ü" * 200))
    assert shown.shortened
    assert "%" not in shown.text
    assert len(shown.text) < 100


def test_what_is_shown_is_also_found(
    app: FastAPI, ben: TestClient, database: Database, clock: Clock
) -> None:
    url = f"{SITE}{quote('über-uns')}"
    source_id = add_list(app, [url, f"{SITE}other"])
    add_records(database, clock, source_id, [url, f"{SITE}other"])
    compute(app)
    queue_of(app).create_run("Run", [url, f"{SITE}other"], OPTIONS)
    paths = (f"/sources/{source_id}", f"/sources/{source_id}/results", "/queue")
    for path, text in [(path, text) for path in paths for text in ("über", "Über", "ÜBER-UNS")]:
        page = ben.get(path, params={"text": text}).text
        assert "1 page" in page, path
        assert unquote(url).partition(SITE)[2] in page.replace("</span><span>", ""), path
        assert f'href="{url}"' in page or path.endswith("results"), path
