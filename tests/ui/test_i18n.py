"""Both catalogues are complete, every key in use exists, and the language is chosen well."""

import json
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from harvester.accounts.service import AccountService, Language
from harvester.ui.i18n import (
    CATALOGUES,
    LANGUAGES,
    format_number,
    negotiate,
    read_catalogue,
    translate,
    translate_count,
)
from harvester.ui.templating import wait_text
from ui.conftest import MakeApp, browse, set_cookie

UI = Path(__file__).parents[2] / "src" / "harvester" / "ui"
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
_KEY = r"[a-z0-9_]+(?:\.[a-z0-9_]+)+"
_CALL = re.compile(r"""\b(tn?)\(\s*["']([a-z0-9_.]+)["']\s*(~)?""")


def test_both_catalogues_have_the_same_keys_and_placeholders() -> None:
    assert set(CATALOGUES) == {"de", "en"}
    assert CATALOGUES["en"].keys() == CATALOGUES["de"].keys()
    for key, english in CATALOGUES["en"].items():
        german = CATALOGUES["de"][key]
        assert re.fullmatch(_KEY, key), key
        assert set(_PLACEHOLDER.findall(english)) == set(_PLACEHOLDER.findall(german)), key
        for text in (english, german):
            assert text.strip() == text != "", key
            assert "<" not in text, key


def test_a_key_that_is_there_twice_is_refused() -> None:
    """JSON would take the last one, and nobody would notice that the first one is dead."""
    assert read_catalogue('{"a.b": "x", "a.c": "x"}') == {"a.b": "x", "a.c": "x"}
    with pytest.raises(ValueError, match=r"a\.b"):
        read_catalogue('{"a.b": "x", "a.c": "x", "a.b": "y"}')


def test_the_files_are_sorted_alike_so_a_translator_can_compare_them() -> None:
    english, german = (
        list(json.loads((UI / "locales" / f"{one}.json").read_text("utf-8"))) for one in LANGUAGES
    )
    assert english == german


def _used() -> tuple[set[str], set[str]]:
    """The keys named in templates and Python, and the prefixes of keys put together there."""
    keys: set[str] = set()
    prefixes: set[str] = set()
    for file in (UI / "templates").glob("*.html"):
        for function, key, joined in _CALL.findall(file.read_text("utf-8")):
            if joined:
                prefixes.add(key)
            elif function == "tn":
                keys |= {f"{key}.one", f"{key}.other"}
            else:
                keys.add(key)
    groups = "|".join({key.split(".")[0] for key in CATALOGUES["en"]})
    for file in UI.glob("*.py"):
        text = file.read_text("utf-8")
        for key in re.findall(rf'"((?:{groups})(?:\.[a-z0-9_]+)+)(?<!\.html)"', text):
            counted = f"{key}.one" in CATALOGUES["en"]
            keys |= {f"{key}.one", f"{key}.other"} if counted else {key}
        prefixes |= set(re.findall(rf'f"((?:{groups})\.)\{{', text))
    return keys, prefixes


def test_every_key_in_use_exists_and_every_key_is_in_use() -> None:
    keys, prefixes = _used()
    known = set(CATALOGUES["en"])

    assert len(keys) > 20
    assert keys - known == set()
    assert all(any(key.startswith(prefix) for key in known) for prefix in prefixes)
    assert {key for key in known - keys if not key.startswith(tuple(prefixes))} == set()


def test_the_last_admin_is_named_as_such() -> None:
    assert "last active admin" in translate("en", "problem.last_admin")
    assert "letzte aktive Admin" in translate("de", "problem.last_admin")


def test_translate() -> None:
    assert translate("de", "sets.copy_name", name="<Anna> {name}") == "<Anna> {name} (Kopie)"
    assert translate("en", "no.such_key") == "no.such_key"


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, "de"),
        ("", "de"),
        ("en-GB,en;q=0.9,de;q=0.8", "en"),
        ("fr, de;q=0.5, en;q=0.7", "en"),
        ("fr", "de"),
        ("en;q=0", "de"),
        ("en;q=x", "de"),
        ("en;q=nan", "de"),
        ("*", "de"),
    ],
)
def test_negotiate(header: str | None, expected: Language) -> None:
    assert negotiate(header, "de") == expected


def language_of(client: TestClient, path: str = "/login") -> str:
    match = re.search(r'<html lang="(\w+)"', client.get(path).text)
    assert match
    return match[1]


def test_without_a_known_language_the_setting_decides(make_app: MakeApp, anna: TestClient) -> None:
    for default in LANGUAGES:
        assert language_of(browse(make_app(ui_default_language=default), language="fr")) == default


def test_the_order_own_then_cookie_then_browser(
    app: FastAPI, accounts: AccountService, anna: TestClient
) -> None:
    visitor = browse(app, language="en")
    assert language_of(visitor) == "en"

    answer = visitor.post("/language", data={"language": "de", "next": "/login?next=%2Fusers"})

    assert (answer.status_code, answer.headers["location"]) == (303, "/login?next=%2Fusers")
    assert "Max-Age=31536000" in answer.headers["set-cookie"]
    assert language_of(visitor) == "de"
    set_cookie(visitor, "harvester_language", "xx")
    assert language_of(visitor) == "en"

    set_cookie(anna, "harvester_language", "de")
    assert language_of(anna, "/") == "de"
    answer = anna.post("/account/language", data={"language": "en", "next": "/users"})
    assert (answer.status_code, answer.headers["location"]) == (303, "/users")
    assert accounts.list_users()[0].language == "en"
    set_cookie(anna, "harvester_language", "de")
    assert language_of(anna, "/") == "en"


@pytest.mark.parametrize("path", ["/language", "/account/language"])
def test_a_language_that_does_not_exist(anna: TestClient, path: str) -> None:
    for data in ({"language": "fr"}, {}):
        answer = anna.post(path, data=data)
        assert answer.status_code == 422
        assert "text/html" in answer.headers["content-type"]


def test_the_language_switch_leads_nowhere_else(anna: TestClient) -> None:
    for path in ("/language", "/account/language"):
        answer = anna.post(path, data={"language": "en", "next": "//evil.example"})
        assert answer.headers["location"] == "/"


def test_numbers() -> None:
    assert format_number("de", 12345.67, 1) == "12.345,7"
    assert format_number("en", 12345.67, 1) == "12,345.7"
    assert translate_count("de", "queue.found", 20000) == "20.000 Seiten"


def test_whom_to_tell_what_an_admin_can_do() -> None:
    whom = CATALOGUES["en"]["queue.tell_admin"]
    assert wait_text("en", False, "no_worker").endswith(whom)
    assert whom not in wait_text("en", True, "no_worker")
    assert whom not in wait_text("en", False, "soon")  # nobody has to do anything
