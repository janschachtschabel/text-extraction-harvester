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


@pytest.mark.parametrize("path", [path for pair in PAIRS for path in pair], ids=str)
def test_links_to_files_lead_somewhere(path: Path) -> None:
    for target in _LINK.findall(_prose(path)):
        if "://" not in target:
            assert (path.parent / target).exists(), target
