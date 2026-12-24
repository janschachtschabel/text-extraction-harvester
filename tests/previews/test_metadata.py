"""The screenshot as a candidate for the image of a record."""

from pathlib import Path
from typing import Any

import pytest

from conftest import Clock
from fakes.worker import PICTURE
from harvester.db import Database
from harvester.metadata.definition import FieldDef
from harvester.metadata.engine import Value
from harvester.metadata.errors import MetadataValueError
from harvester.metadata.page_values import Facts, read
from harvester.metadata.values import ScreenshotPath, normalize
from harvester.previews.paths import PreviewMode, path_of
from harvester.sources.service import SourceMetadata
from previews.setting import IMAGE, Setting

SHOT = path_of("0123456789abcdef" * 2)
PAGE: dict[str, Any] = {"images": [{"url": IMAGE}]}
BAD: dict[str, Any] = {"images": [{"url": "data:image/png;base64,AA"}]}


@pytest.fixture
def setting(database: Database, clock: Clock, tmp_path: Path) -> Setting:
    return Setting(database, clock, tmp_path)


@pytest.mark.parametrize(
    ("mode", "page", "screenshot", "image", "origin"),
    [
        ("page_or_screenshot", PAGE, SHOT, IMAGE, "page"),
        ("page_or_screenshot", {}, SHOT, SHOT, "screenshot"),
        ("page_or_screenshot", BAD, SHOT, SHOT, "screenshot"),
        ("page_or_screenshot", {}, None, None, None),
        ("screenshot", PAGE, SHOT, SHOT, "screenshot"),
        ("screenshot", PAGE, None, IMAGE, "page"),  # until there is one
        ("page", PAGE, SHOT, IMAGE, "page"),
        ("page", {}, SHOT, None, None),
        ("none", PAGE, SHOT, None, None),
    ],
)
def test_which_image_counts(
    mode: PreviewMode,
    page: dict[str, Any],
    screenshot: str | None,
    image: str | None,
    origin: str | None,
) -> None:
    facts = Facts("https://example.org/", page_data=page, preview=mode, screenshot=screenshot)
    detail = "screenshot" if origin == "screenshot" else "images"

    assert read("image", facts) == ((image, detail) if image else None)
    assert read("image_origin", facts) == ((origin, detail) if image else None)


def values(setting: Setting) -> dict[str, Value]:
    setting.compute()
    (record_id,) = setting.record_ids()
    return setting.records.values([record_id])[record_id]


def use_wlo(setting: Setting, source_id: int) -> None:
    wlo = next(one for one in setting.metadata.list_sets() if "preview:url" in str(one.definition))
    setting.sources.change_metadata(source_id, SourceMetadata(metadata_set_id=wlo.id), 1)


def test_the_values_of_a_record(setting: Setting) -> None:
    source_id = setting.add()
    use_wlo(setting, source_id)
    assert "preview:url" not in values(setting)

    (shot,) = setting.previews.waiting({}, 10)
    setting.previews.keep(shot, PICTURE)
    assert setting.due() == set(setting.record_ids())
    found = values(setting)
    path = path_of(setting.rows()[0].token)
    assert (found["preview:url"].value, found["preview:url"].origin) == (path, "page")
    assert found["preview:url"].detail == "screenshot"
    assert found["hv:preview_origin"].value == "screenshot"

    # The next picture has the same address, so nothing has to be computed again.
    setting.read(source_id, text="Another text")
    setting.compute()
    (shot,) = setting.previews.waiting({}, 10)
    setting.previews.keep(shot, PICTURE)
    assert setting.due() == set()

    setting.read(source_id, image=IMAGE)
    found = values(setting)
    assert found["preview:url"].value == IMAGE
    assert found["hv:preview_origin"].value == "page"


@pytest.mark.parametrize(
    "url",
    [
        "/logo.png",
        "https://example.org/my pic.png",
        "https:///x.png",
        "https://",
        f"https://example.org/{'a' * 3000}",
        SHOT,
        "data:image/png;base64,AA",
    ],
)
def test_an_address_that_no_field_takes(setting: Setting, url: str) -> None:
    """The page then has no image: there is a screenshot, or the next image counts."""
    source_id = setting.add()
    use_wlo(setting, source_id)
    setting.read(source_id, metadata={"images": [{"url": url}]}, text="Another text")
    (shot,) = setting.previews.waiting({}, 10)
    assert "preview:url" not in values(setting)
    setting.previews.keep(shot, PICTURE)
    assert values(setting)["preview:url"].detail == "screenshot"

    setting.read(source_id, metadata={"images": [{"url": url}, {"url": IMAGE}]})
    assert setting.previews.waiting({}, 10) == []
    assert values(setting)["preview:url"].value == IMAGE


def test_a_form_that_is_sent_as_it_was(setting: Setting) -> None:
    source_id = setting.add()
    use_wlo(setting, source_id)
    (shot,) = setting.previews.waiting({}, 10)
    setting.previews.keep(shot, PICTURE)
    path = values(setting)["preview:url"].value
    setting.records.set_manual(shot.record_id, "preview:url", path, 1)
    assert values(setting)["preview:url"].value == path
    with pytest.raises(MetadataValueError):
        setting.records.set_manual(shot.record_id, "preview:url", SHOT, 1)


def test_the_setting_makes_the_values_out_of_date(setting: Setting) -> None:
    source_id = setting.add(preview="page")
    setting.compute()
    assert setting.records.stale_count(source_id) == 0
    setting.change(source_id, preview="screenshot")
    assert setting.records.stale_count(source_id) == 1
    setting.change(source_id, preview="page", preview_public=False)
    assert setting.records.stale_count(source_id) == 0


def test_only_the_address_of_a_preview_is_one_without_a_host() -> None:
    field = FieldDef.model_validate({"key": "u", "label": {"de": "U"}, "type": "url"})
    assert normalize(field, ScreenshotPath(SHOT), {}).value == SHOT
    # A page or a file that names one would get an address at this server.
    for text in (SHOT, "/previews/x.webp", f"{SHOT}?a=1", f"/x{SHOT}", "/account"):
        assert normalize(field, text, {}).value is None
