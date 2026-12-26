"""A new set from the files of the schemata editor."""

import json
import re
import threading
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from metadata.schemata_files import CORE, EVENT, export, raw, schema, zipped
from ui.conftest import error_at, text_of
from ui.test_sets import form_in, keys, service_of
from ui.test_sources import german, go

UPLOAD = "/metadata/upload"
FIRST = 4  # the id of the first set beside the templates


def send(client: TestClient, *files: tuple[str, bytes]) -> Any:
    return client.post(UPLOAD, files=[("file", one) for one in files])


def test_schemas_become_a_set(app: FastAPI, ben: TestClient) -> None:
    ben = german(app, ben)
    page = text_of(go(ben, send(ben, ("core.json", CORE), ("event.json", EVENT))))
    assert "Das Set ist da, mit allen seinen Listen." in page
    assert "Listen ohne ihre Ebenen, alle Einträge stehen untereinander (Veranstaltungstyp)" in page
    assert "Grenzen für Zahlen oder Längen fehlen (Max. Teilnehmendenzahl, " in page
    assert page.index("Grenzen für") < page.index("Technisches für andere Programme fehlt.")
    assert keys(app, FIRST)[0] == "cclom:title"
    assert service_of(app).get_set(FIRST).name == "core 2.0.0"
    # It is news, and no part of the set.
    assert "Technisches" not in ben.get(f"/metadata/sets/{FIRST}").text


def test_a_version_of_an_export_is_chosen(app: FastAPI, ben: TestClient, anna: TestClient) -> None:
    answer = send(ben, ("export.zip", export()))
    assert answer.status_code == 200
    assert "WLO, version 1.9.0" in text_of(answer.text)
    form = form_in(answer.text, "/metadata/import")
    versions = re.findall(r'name="version" value="([^"]*)"( checked)?', answer.text)
    assert versions == [
        ("wlo/v1.9.0", " checked"),
        ("wlo/v2.0.0", ""),
        ("wlo/v1.10.0", ""),
        ("other/v1.0.0", ""),
    ]
    choice = {"token": form["token"], "version": "wlo/v2.0.0"}
    # The file belongs to whoever has sent it.
    assert anna.post("/metadata/import", data=choice).status_code == 409
    answer = ben.post("/metadata/import", data=choice | {"version": "gone"})
    assert (answer.status_code, "Choose a version" in answer.text) == (422, True)
    assert len(service_of(app).list_sets()) == 3
    go(ben, ben.post("/metadata/import", data=choice))
    assert service_of(app).get_set(FIRST).name == "WLO 2.0.0"
    answer = ben.post("/metadata/import", data={"token": "x", "version": "wlo/v2.0.0"})
    assert "Choose it again" in error_at(answer.text, "file")


def test_one_version_needs_no_choice(app: FastAPI, ben: TestClient) -> None:
    go(ben, send(ben, ("a.zip", zipped({"v1/core.json": CORE}))))
    assert keys(app, FIRST)[0] == "cclom:title"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ([], "Wähle zuerst eine Datei."),
        ([("a.json", CORE), ("b.json", CORE)], "zwei Hauptdateien"),
        ([("a.json", CORE), ("x/a.json", CORE)], "heißen gleich"),
        ([("a.json", CORE), ("a.zip", export())], "Mehrere Dateien gehen nur"),
        ([("a.zip", zipped({"a.txt": b"x"}))], "kein Schema mit Feldern"),
        ([("a.zip", zipped({"a.json": b" " * 5_000_001}))], "ist zu viel"),
    ],
)
def test_files_that_do_not_go(
    app: FastAPI, ben: TestClient, files: list[tuple[str, bytes]], expected: str
) -> None:
    answer = send(german(app, ben), *files) if files else german(app, ben).post(UPLOAD)
    assert answer.status_code == 422
    assert expected in error_at(answer.text, "file")
    assert len(service_of(app).list_sets()) == 3


def test_words_of_a_file_are_only_text(app: FastAPI, ben: TestClient) -> None:
    field = raw("a", default="x") | {"label": {"de": "<script>alert(1)</script>"}}
    page = go(ben, send(ben, ("a.json", json.dumps(schema(field)).encode())))
    assert "<script>alert" not in page
    assert "a preset value is missing (&lt;script&gt;" in page


def test_our_own_files_still_go(app: FastAPI, ben: TestClient) -> None:
    content = ben.get("/metadata/sets/2/file").content
    assert "with all of its lists" in text_of(go(ben, send(ben, ("a.json", content))))
    assert send(ben, ("a.json", content), ("core.json", CORE)).status_code == 422


def test_a_slow_writer_does_not_stop_the_uploads(
    app: FastAPI, ben: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the reading of a file is for one at a time, not the waiting for the database."""
    service = service_of(app)
    held = []

    def kept(name: str) -> None:
        real = getattr(service, name)

        def called(*values: Any) -> int:
            held.append(app.state.uploads.reading.locked())
            return int(real(*values))

        monkeypatch.setattr(service, name, called)

    kept("import_schemas")
    kept("import_set")
    page = send(ben, ("e.zip", export())).text
    token = form_in(page, "/metadata/import")["token"]
    go(ben, ben.post("/metadata/import", data={"token": token, "version": "wlo/v2.0.0"}))
    go(ben, send(ben, ("core.json", CORE)))
    go(ben, send(ben, ("a.json", ben.get("/metadata/sets/2/file").content)))
    assert held == [False] * 3


def test_a_file_that_waits_takes_one_timer(app: FastAPI, ben: TestClient) -> None:
    def timers() -> int:
        return sum(isinstance(one, threading.Timer) for one in threading.enumerate())

    before = timers()
    for _ in range(5):
        send(ben, ("e.zip", export()))
    for one in threading.enumerate():
        if isinstance(one, threading.Timer) and one.finished.is_set():
            one.join(5)
    assert timers() == before + 1


def test_a_schema_that_does_not_fit_is_no_file_of_ours(app: FastAPI, ben: TestClient) -> None:
    fields = [raw(f"f{number}") for number in range(201)]
    answer = send(ben, ("a.json", json.dumps(schema(*fields)).encode()))
    assert answer.status_code == 422
    assert "These are too many." in error_at(answer.text, "file")
    assert "Compare your file" not in answer.text
