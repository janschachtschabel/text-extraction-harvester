"""The documents for users exist in English and German with the same structure."""

import re
from pathlib import Path
from typing import Final

import pytest

ROOT: Final = Path(__file__).parents[1]
GUIDE: Final = ROOT / "docs" / "user-guide"
PAIRS: Final = [
    (ROOT / "README.md", ROOT / "README.de.md"),
    *((page, GUIDE / "de" / page.name) for page in sorted((GUIDE / "en").glob("*.md"))),
]
_FENCED: Final = re.compile(r"^```.*?^```$", re.MULTILINE | re.DOTALL)
_LINK: Final = re.compile(r"\]\(([^)#\s]+)[^)]*\)")
_PLACE: Final = re.compile(r"\]\(([^)#\s]*)#([^)\s]+)\)")
_PICTURE: Final = re.compile(r"!\[([^\]]*)\]\((?:\.\.|docs/user-guide)/images/(en|de)/([^)\s]+)\)")
_MOST_BYTES: Final = 100 * 1024  # of a picture


def _prose(path: Path) -> str:
    return _FENCED.sub("", path.read_text("utf-8"))


def _headings(path: Path) -> list[int]:
    return [len(marks) for marks in re.findall(r"^(#+) \S", _prose(path), re.MULTILINE)]


def _code(path: Path) -> list[str]:
    return _FENCED.findall(path.read_text("utf-8"))


@pytest.mark.parametrize(("english", "german"), PAIRS, ids=lambda path: path.name)
def test_both_languages_have_the_same_structure(english: Path, german: Path) -> None:
    assert _headings(english)[0] == 1
    assert _headings(english) == _headings(german)
    assert _code(english) == _code(german)
    for pattern in (r"^\d+\. ", r"^\|", r"^- "):
        counts = [
            len(re.findall(pattern, _prose(path), re.MULTILINE)) for path in (english, german)
        ]
        assert counts[0] == counts[1], pattern


def test_both_languages_have_the_same_pages() -> None:
    names = [{page.name for page in (GUIDE / one).iterdir()} for one in ("en", "de")]
    assert names[0] == names[1] != set()


@pytest.mark.parametrize("language", ["en", "de"])
def test_the_overview_links_to_every_guide(language: str) -> None:
    folder = GUIDE / language
    linked = set(_LINK.findall(_prose(folder / "index.md")))
    assert linked >= {page.name for page in folder.glob("*.md")} - {"index.md"}
    readme = ROOT / ("README.md" if language == "en" else "README.de.md")
    assert f"docs/user-guide/{language}/index.md" in _LINK.findall(_prose(readme))


def _pictures(language: str) -> list[tuple[str, str, str]]:
    """The page, the file and the text of every picture, in the README and in the guides."""
    found = []
    readme = ROOT / ("README.md" if language == "en" else "README.de.md")
    for page in (readme, *sorted((GUIDE / language).glob("*.md"))):
        for text, folder, name in _PICTURE.findall(_prose(page)):
            assert folder == language, page
            found.append((page.name if page != readme else "README", name, text))
    return found


def test_both_languages_have_the_same_pictures() -> None:
    english, german = _pictures("en"), _pictures("de")
    assert [one[:2] for one in english] == [one[:2] for one in german]
    assert len(english) == 16
    for ours, theirs in zip(english, german, strict=True):
        assert min(len(ours[2]), len(theirs[2])) > 40, "a picture needs a text that says it all"
        assert ours[2] != theirs[2]


@pytest.mark.parametrize("language", ["en", "de"])
def test_every_picture_is_small_and_used(language: str) -> None:
    """They are made by ``tests/ui/guide_pictures.py``."""
    files = {path.name: path.read_bytes() for path in (GUIDE / "images" / language).iterdir()}
    assert files.keys() == {name for _, name, _ in _pictures(language)}
    for name, data in files.items():
        assert len(data) <= _MOST_BYTES, name
        # A WebP file is lossy when its picture is in a chunk "VP8 ": the frame tag, then the start
        # code, then the width. Chromium may put a header "VP8X" before it.
        assert (data[:4], data[8:12]) == (b"RIFF", b"WEBP"), name
        frame = data.index(b"VP8 ")
        assert data[frame + 11 : frame + 14] == b"\x9d\x01\x2a", name
        assert int.from_bytes(data[frame + 14 : frame + 16], "little") & 0x3FFF == 1920, name


def _places(path: Path) -> set[str]:
    """What GitHub makes of the headings, for links to them."""
    titles = re.findall(r"^#+ (.+)$", _prose(path), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", one.strip().lower()).replace(" ", "-") for one in titles}


@pytest.mark.parametrize("path", [path for pair in PAIRS for path in pair], ids=str)
def test_links_to_headings_lead_somewhere(path: Path) -> None:
    for target, place in _PLACE.findall(_prose(path)):
        if "://" not in target:
            assert place in _places(path.parent / target if target else path), f"{target}#{place}"


@pytest.mark.parametrize("path", [path for pair in PAIRS for path in pair], ids=str)
def test_links_to_files_lead_somewhere(path: Path) -> None:
    for target in _LINK.findall(_prose(path)):
        if "://" not in target:
            assert (path.parent / target).exists(), target
