"""A page cut to the budget of a profile."""

import time

import pytest

from harvester.llm.text import fit
from llm.tools import PAGES, text_of


@pytest.mark.parametrize("name", PAGES)
def test_a_page_that_fits_stays_whole(name: str) -> None:
    assert fit(text_of(name), 8000) == text_of(name)
    assert fit("", 100) == ""


def long_page() -> str:
    parts = [f"## Kapitel {n}\n\nAnfang {n}. {'Text ' * 60}Ende {n}." for n in range(100)]
    return "\n\n".join(parts)


def test_start_headings_and_end_of_a_long_page() -> None:
    text = long_page()
    cut = fit(text, 3000)
    limit = 3000 * 3.5
    assert limit * 0.8 < len(cut) <= limit
    assert cut.startswith(text[: int(limit * 0.5)])
    assert cut.endswith(text[-int(limit * 0.1) :])
    # Every heading is there once, whether its text is or not.
    assert [line for line in cut.splitlines() if line.startswith("##")] == [
        f"## Kapitel {n}" for n in range(100)
    ]
    assert cut.count("\n\n[...]\n\n") == 2
    # Each cut is between two paragraphs.
    paragraphs = set(text.split("\n\n"))
    assert set(cut.split("\n\n")) - {"[...]"} <= paragraphs | {
        part for one in cut.split("\n\n") if one.startswith("## ") for part in [one]
    }


def test_a_long_page_without_headings_has_one_gap() -> None:
    text = "\n\n".join(f"Absatz {n}. {'Wort ' * 30}" for n in range(500))
    assert fit(text, 1000).count("[...]") == 1


@pytest.mark.parametrize("piece", ["x", "wort ", "Zeile\n", "# Überschrift\n", "\n\n", "](", "#"])
def test_two_million_characters_of_anything(piece: str) -> None:
    text = piece * (2_000_000 // len(piece))
    start = time.monotonic()
    cut = fit(text, 8000)
    assert time.monotonic() - start < 5
    assert 28_000 * 0.6 < len(cut) <= 28_000


def test_a_tiny_budget_is_kept() -> None:
    assert len(fit(long_page(), 1)) <= 4
    assert len(fit(long_page(), 20)) <= 70
