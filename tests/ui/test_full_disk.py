"""What people see when the disk is nearly or quite full."""

import shutil
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from full_disk import DiskOfDatabase, set_free
from ui.conftest import browse, text_of


def test_admins_are_told_in_time(
    anna: TestClient, ben: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "backups").mkdir()
    (tmp_path / "backups" / "x.tar.gz").write_bytes(b"x" * 2_300_000)
    set_free(monkeypatch, 10**9, 10**10)
    assert 'id="disk"' not in anna.get("/").text
    set_free(monkeypatch, 900_000_000, 10**10)
    page = text_of(anna.get("/").text)
    assert "The storage is running out: 900.0 MB of 10.0 GB are left." in page
    assert "backups 2.3 MB" in page
    assert "Delete files and old backups" in page
    assert 'id="disk"' not in ben.get("/").text
    set_free(monkeypatch, 90_000_000, 10**10)
    assert "nothing is read at the moment: only 90.0 MB" in text_of(anna.get("/").text)


def test_the_start_page_needs_no_numbers(anna: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable(_: object) -> None:
        raise PermissionError

    monkeypatch.setattr(shutil, "disk_usage", unreadable)
    answer = anna.get("/")
    assert answer.status_code == 200
    assert 'id="disk"' not in answer.text


def test_a_change_without_any_room_has_a_page_of_its_own(app: FastAPI, anna: TestClient) -> None:
    disk = DiskOfDatabase(app.state.database)
    disk.full = True
    # Names are short, so it takes some until the last page of the file is used up.
    answers = [
        anna.post("/users", data={"name": f"{'x' * 50}{n}", "role": "user"}) for n in range(200)
    ]
    full = next(one for one in answers if one.status_code != 200)
    assert full.status_code == 507
    assert "The storage is full" in full.text
    assert "An admin can make room" in text_of(full.text)
    german = browse(app, language="de", token=anna.cookies["harvester_session"])
    page = german.post("/users", data={"name": "y" * 60, "role": "user"})
    assert (page.status_code, "Der Speicher ist voll" in page.text) == (507, True)
    assert anna.get("/users").status_code == 200  # looking goes on
    disk.full = False
    assert anna.post("/users", data={"name": "Zoe", "role": "user"}).status_code == 200


def test_the_reserve_lets_an_admin_make_room(
    app: FastAPI, anna: TestClient, tmp_path: Path
) -> None:
    disk = DiskOfDatabase(app.state.database)
    disk.full = True
    (tmp_path / "reserve").write_bytes(b"x")
    answers = (
        anna.post("/users", data={"name": f"{'x' * 50}{n}", "role": "user"}) for n in range(200)
    )
    full = next(one for one in answers if one.status_code != 200)
    assert full.status_code == 507
    assert "There is a small reserve, so try again now." in text_of(full.text)
    assert not (tmp_path / "reserve").exists()
    again = anna.post("/users", data={"name": "y" * 60, "role": "user"})
    assert (again.status_code, "reserve" in again.text) == (507, False)
