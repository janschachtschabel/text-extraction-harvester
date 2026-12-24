"""Which records get a screenshot, and what becomes of the pictures."""

import errno
import re
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import update

from conftest import Clock
from fakes.worker import PICTURE
from harvester.db import Database
from harvester.previews import service as module
from harvester.previews.paths import path_of
from harvester.previews.service import DiskFullError, PreviewCounts, Shot
from harvester.sources.models import Page, Source
from previews.setting import IMAGE, SITE, Setting
from queue_tools import START


@pytest.fixture
def setting(database: Database, clock: Clock, tmp_path: Path) -> Setting:
    return Setting(database, clock, tmp_path)


def shots(setting: Setting) -> list[Shot]:
    return setting.previews.waiting({}, 1000)


def shoot(setting: Setting, content: bytes = PICTURE) -> None:
    for shot in shots(setting):
        setting.previews.keep(shot, content)


# Who gets one


@pytest.mark.parametrize(
    ("preview", "image", "wanted"),
    [
        ("page_or_screenshot", None, True),
        ("page_or_screenshot", IMAGE, False),
        ("page_or_screenshot", "data:image/png;base64,AAAA", True),
        ("screenshot", None, True),
        ("screenshot", IMAGE, True),
        ("page", None, False),
        ("none", None, False),
    ],
)
def test_who_gets_a_screenshot(
    setting: Setting, preview: str, image: str | None, wanted: bool
) -> None:
    source_id = setting.add(preview=preview)
    setting.read(source_id, image=image, text="Another")

    assert len(shots(setting)) == setting.previews.counts(source_id).waiting == int(wanted)


@pytest.mark.parametrize(
    "metadata",
    [{"images": "x"}, {"images": ["x", 1, None]}, {"images": [{"url": 3}]}, {"images": {"a": 1}}],
)
def test_page_data_that_nobody_has_checked(setting: Setting, metadata: dict[str, object]) -> None:
    setting.read(setting.add(preview="none"), metadata=metadata)
    source_id = setting.add()
    setting.read(source_id, metadata=metadata)

    assert setting.states() == ["waiting"]


def test_a_document_has_no_first_view(setting: Setting) -> None:
    source_id = setting.add(preview="none")
    setting.change(source_id, preview="screenshot")
    setting.read(source_id, content_type="application/pdf", text="A document")
    assert setting.states() == []

    for content_type in ("text/html; charset=utf-8", "application/xhtml+xml", None):
        setting.read(source_id, content_type=content_type, text=f"{content_type}")
        assert setting.states() == ["waiting"]


def test_a_new_one_only_when_the_page_has_changed(setting: Setting) -> None:
    source_id = setting.add()
    shoot(setting)
    (first,) = setting.rows()
    assert (first.state, first.bytes, first.attempts) == ("done", len(PICTURE), 0)

    setting.read(source_id)
    assert setting.states() == ["done"]

    setting.read(source_id, text="Another text")
    (row,) = setting.rows()
    # The old picture is there until the new one is.
    assert (row.state, row.bytes, row.token) == ("waiting", len(PICTURE), first.token)
    assert setting.previews.find(first.token) is not None

    shoot(setting)
    (row,) = setting.rows()
    assert (row.state, row.token) == ("done", first.token)
    assert len(setting.files()) == 1


def test_a_page_that_names_an_image_now(setting: Setting) -> None:
    source_id = setting.add()
    shoot(setting)
    setting.compute()

    token = setting.rows()[0].token
    setting.read(source_id, image=IMAGE)  # the text is the same

    assert setting.states() == ["removed"]
    assert setting.previews.counts(source_id) == PreviewCounts()
    assert setting.previews.missing(source_id) == 0
    assert setting.due() == set(setting.record_ids())
    setting.previews.sweep()
    assert setting.files() == []

    setting.read(source_id)  # and names none again
    shoot(setting)
    assert setting.previews.find(token) is not None


def test_the_page_changes_while_its_picture_is_taken(setting: Setting) -> None:
    source_id = setting.add()
    (shot,) = shots(setting)
    setting.read(source_id, text="Another text")

    setting.previews.keep(shot, PICTURE)

    (row,) = setting.rows()
    assert (row.state, row.bytes) == ("waiting", len(PICTURE))  # better than none


def test_the_record_goes_while_its_picture_is_taken(setting: Setting) -> None:
    source_id = setting.add()
    (shot,) = shots(setting)
    setting.sources.remove(source_id, 1)

    setting.previews.keep(shot, PICTURE)

    assert setting.files() == []


# The files


def test_where_a_picture_is(setting: Setting) -> None:
    setting.add(2)
    shoot(setting)

    first, second = setting.rows()
    assert re.fullmatch(r"[0-9a-f]{32}", first.token)
    assert first.token != second.token
    path = setting.folder / first.token[:2] / f"{first.token}.webp"
    assert path in setting.files()
    assert path.read_bytes() == PICTURE
    assert setting.folder.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("problem", [errno.ENOSPC, errno.EDQUOT])
def test_a_full_disk_while_writing(
    setting: Setting, monkeypatch: pytest.MonkeyPatch, problem: int
) -> None:
    setting.add()
    (shot,) = shots(setting)

    def full(_: int) -> None:
        raise OSError(problem, "full")

    monkeypatch.setattr("os.fsync", full)
    with pytest.raises(DiskFullError):
        setting.previews.keep(shot, PICTURE)
    assert setting.files() == []
    (row,) = setting.rows()
    assert (row.state, row.attempts) == ("waiting", 0)


def test_the_room_that_the_database_needs(
    setting: Setting, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not setting.previews.is_disk_full()
    monkeypatch.setattr(module, "KEEP_FREE", 10**18)
    assert setting.previews.is_disk_full()


def test_the_sweep(setting: Setting) -> None:
    source_id = setting.add(3)
    shoot(setting)
    setting.compute()
    first, second, _ = setting.rows()
    orphan = setting.folder / "ab" / f"{'ab' * 16}.webp"
    orphan.parent.mkdir(exist_ok=True)
    broken_off = setting.folder / first.token[:2] / f"{first.token}.part"
    for path in (orphan, broken_off):
        path.write_bytes(b"x")
    (setting.folder / second.token[:2] / f"{second.token}.webp").unlink()  # a restored backup

    setting.previews.sweep()

    assert len(setting.files()) == 2
    assert setting.states() == ["done", "failed", "done"]
    row = setting.rows()[1]
    assert (row.bytes, row.error) == (None, "file_missing")
    assert setting.due() == {row.record_id}  # it names a picture that is not there

    setting.sources.remove(source_id, 1)
    setting.previews.sweep()
    assert setting.files() == []


def test_a_sweep_without_a_folder(setting: Setting) -> None:
    setting.previews.sweep()
    assert setting.files() == []


# Trouble


def test_a_failure_and_the_next_attempts(setting: Setting, clock: Clock) -> None:
    setting.add()
    for wait in (30, 120):
        (shot,) = shots(setting)
        setting.previews.fail(shot, "timeout", again=True)
        (row,) = setting.rows()
        assert (row.state, row.error) == ("waiting", "timeout")
        assert row.next_attempt == clock() + timedelta(seconds=wait)
        assert shots(setting) == []
        clock.advance(seconds=wait)
    (shot,) = shots(setting)
    setting.previews.fail(shot, "timeout", again=True)
    (row,) = setting.rows()
    assert (row.state, row.attempts, row.next_attempt) == ("failed", 3, None)


def test_a_failure_that_stays_one(setting: Setting) -> None:
    source_id = setting.add()
    (shot,) = shots(setting)
    setting.previews.fail(shot, "bot_protection", again=False)
    assert setting.states() == ["failed"]

    setting.read(source_id)  # the same page: it would only fail again
    assert setting.states() == ["failed"]
    setting.read(source_id, text="Another text")
    (row,) = setting.rows()
    assert (row.state, row.attempts, row.error) == ("waiting", 0, None)


def test_a_failure_after_the_page_has_changed(setting: Setting) -> None:
    source_id = setting.add()
    (shot,) = shots(setting)
    setting.read(source_id, text="Another text")
    setting.previews.fail(shot, "timeout", again=False)
    (row,) = setting.rows()
    assert (row.state, row.attempts) == ("waiting", 0)


# Whose turn it is


def test_sources_take_turns(setting: Setting) -> None:
    first = setting.add(5, site="https://a.example/", contract=True, contract_note="Yes")
    second = setting.add(2, site="https://b.example/", pages_per_minute=7, pages_at_once=3)

    found = setting.previews.waiting({}, 3)

    assert [one.source_id for one in found] == [first, second, first, second, first]
    assert (found[0].host, found[0].contract) == ("a.example", True)
    assert (found[1].limit.pages_per_minute, found[1].limit.pages_at_once) == (7, 3)
    after = {first: found[4].record_id, second: found[3].record_id}
    rest = setting.previews.waiting(after, 3)
    assert [one.url for one in rest] == ["https://a.example/3", "https://a.example/4"]


def test_a_source_that_is_being_removed_gets_none(setting: Setting, database: Database) -> None:
    setting.add()
    with database.write() as session:
        session.execute(update(Source).values(removing_at=setting.clock()))
    assert shots(setting) == []


# For the pages


def test_the_numbers_of_a_source(setting: Setting) -> None:
    source_id = setting.add(4)
    setting.add(1)
    first, other, second, *_ = shots(setting)
    setting.previews.keep(first, PICTURE)
    setting.previews.keep(other, PICTURE)
    setting.previews.fail(second, "timeout", again=False)

    assert setting.previews.counts(source_id) == PreviewCounts(
        pictures=1, bytes=len(PICTURE), waiting=2, failed=1, error="timeout"
    )
    assert setting.previews.counts(99) == PreviewCounts()


def test_missing_ones_are_made_anew(setting: Setting, clock: Clock) -> None:
    source_id = setting.add(4)
    done, failed, lost, later = shots(setting)
    setting.previews.keep(done, PICTURE)
    setting.previews.keep(lost, PICTURE)
    setting.previews.fail(failed, "timeout", again=False)
    setting.previews.fail(later, "timeout", again=True)
    row = setting.rows()[2]
    (setting.folder / row.token[:2] / f"{row.token}.webp").unlink()

    assert setting.previews.missing(source_id) == 0  # that are not even in the list
    assert setting.previews.renew(source_id) == 3

    assert setting.states() == ["done", "waiting", "waiting", "waiting"]
    assert len(shots(setting)) == 3
    assert {one.attempts for one in setting.rows()} == {0}
    assert setting.rows()[2].token == row.token


def test_after_the_setting_has_changed(setting: Setting) -> None:
    source_id = setting.add(3, preview="page")
    assert setting.previews.missing(source_id) == 0
    assert setting.previews.renew(source_id) == 0

    setting.change(source_id)
    assert setting.states() == []  # nothing by itself
    assert setting.previews.missing(source_id) == 3
    assert setting.previews.renew(source_id) == 3
    assert setting.states() == ["waiting"] * 3
    assert setting.previews.missing(source_id) == 0
    assert setting.previews.renew(source_id) == 0


def test_a_source_that_does_not_want_them_any_more(setting: Setting) -> None:
    source_id = setting.add(2)
    first, _ = shots(setting)
    setting.previews.keep(first, PICTURE)
    for mode in ("page", "none"):
        setting.change(source_id, preview=mode)
        assert shots(setting) == []  # what waits does not go on
        assert setting.previews.counts(source_id).pictures == 1  # what is there stays
    setting.change(source_id, preview="screenshot")
    assert len(shots(setting)) == 1


def test_the_addresses_for_a_list(setting: Setting) -> None:
    setting.add(2)
    first, _ = shots(setting)
    setting.previews.keep(first, PICTURE)
    path = path_of(setting.rows()[0].token)
    assert setting.previews.pictures([one.record_id for one in setting.rows()]) == {1: path}


def test_removing_all_of_a_source(setting: Setting) -> None:
    source_id, other = setting.add(3), setting.add(1)
    shoot(setting)
    setting.compute()
    setting.change(source_id, preview="page")

    assert setting.previews.remove(source_id) == 3

    assert setting.previews.counts(source_id) == PreviewCounts()
    assert setting.previews.counts(other).pictures == 1
    assert len(setting.due()) == 3
    setting.previews.sweep()
    assert len(setting.files()) == 1


def test_the_addresses_outlive_a_removal(setting: Setting) -> None:
    """They may be in files that others have."""
    source_id = setting.add(3)
    (late, *_) = shots(setting)
    shoot(setting)
    tokens = [one.token for one in setting.rows()]
    setting.change(source_id, preview="none")
    assert setting.previews.remove(source_id) == 3
    assert setting.previews.remove(source_id) == 0
    setting.previews.keep(late, PICTURE)  # it was on its way
    setting.previews.sweep()
    assert setting.files() == []
    assert [setting.previews.find(token) for token in tokens] == [None] * 3

    setting.change(source_id)
    assert setting.states() == ["removed"] * 3  # nothing by itself
    assert setting.previews.missing(source_id) == 3
    assert setting.previews.renew(source_id) == 3
    assert setting.previews.renew(source_id) == 0
    shoot(setting)
    assert all(setting.previews.find(token) for token in tokens)
    assert [one.token for one in setting.rows()] == tokens


@pytest.mark.parametrize("failed", [False, True])
def test_pages_with_an_image_after_a_change_of_the_setting(setting: Setting, failed: bool) -> None:
    """The owner of the website has chosen fewer visits."""
    source_id = setting.add(3, preview="screenshot")
    setting.read(source_id, image=IMAGE)
    if failed:
        for shot in shots(setting):
            setting.previews.fail(shot, "timeout", again=False)
    setting.change(source_id, preview="page_or_screenshot")

    assert shots(setting) == []
    assert setting.previews.counts(source_id) == PreviewCounts()
    assert setting.previews.renew(source_id) == 0
    assert shots(setting) == []


@pytest.mark.parametrize("change", [{"gone_at": START}, {"decision": "rejected"}, {"doubt": ""}])
def test_pages_that_the_source_no_longer_has(
    setting: Setting, database: Database, change: dict[str, object]
) -> None:
    source_id = setting.add(2)
    with database.write() as session:
        session.execute(update(Page).where(Page.url == f"{SITE}0").values(change))
    assert [one.url for one in shots(setting)] == [f"{SITE}1"]
    assert setting.previews.counts(source_id).waiting == 1


def test_finding_a_picture(setting: Setting) -> None:
    source_id = setting.add(2)
    first, _ = shots(setting)
    setting.previews.keep(first, PICTURE)
    row, without = setting.rows()

    found = setting.previews.find(row.token)
    assert found is not None
    assert (found.path.read_bytes(), found.public) == (PICTURE, True)
    assert path_of(row.token) == f"/previews/{row.token}.webp"
    for token in (without.token, "0" * 32, "", "..", f"{row.token}\n", row.token.upper() + "x"):
        assert setting.previews.find(token) is None

    setting.change(source_id, preview_public=False)
    found = setting.previews.find(row.token)
    assert found is not None
    assert not found.public
    found.path.unlink()
    assert setting.previews.find(row.token) is None
