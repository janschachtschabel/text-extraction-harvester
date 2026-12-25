"""How much of a website a new source is about."""

import pytest

from harvester.sources.errors import SourceInputError
from harvester.sources.extent import area_of, draft_for, root_of, terms_in
from harvester.sources.search import SearchOrder


@pytest.mark.parametrize(
    ("address", "area"),
    [
        ("https://a.example/blog", "https://a.example/blog/"),
        ("https://a.example/blog/", "https://a.example/blog/"),
        ("https://a.example/blog/index.html?x=1", "https://a.example/blog/"),
        ("https://a.example/a/v1.2/", "https://a.example/a/v1.2/"),
        ("https://a.example/~meyer", "https://a.example/~meyer/"),
        ("https://a.example/", None),
        ("https://a.example", None),
        ("https://a.example/index.html", None),
        ("https://a.example/?p=1", None),
    ],
)
def test_the_area_of_an_address(address: str, area: str | None) -> None:
    assert area_of(address) == area
    assert root_of(address) == "https://a.example/"


def test_the_words_of_a_topic() -> None:
    found = terms_in(" Optik, Linsen und Licht \n Farben,, ")
    assert found == (
        "Optik",
        "Linsen und Licht",
        "Farben",
    )


def test_the_whole_website() -> None:
    draft = draft_for("whole", " a.example/blog ", "")
    assert (draft.kind, draft.start_url, draft.scope) == ("website", "a.example/blog", "host")


def test_an_area() -> None:
    draft = draft_for("area", "a.example/blog", "")
    assert draft.kind == "website"
    assert (draft.start_url, draft.scope) == ("https://a.example/blog/", "path")
    for address, problem in (
        ("a.example", "area_missing"),
        ("", "start_url_missing"),
        ("nonsense", "start_url_invalid"),
    ):
        with pytest.raises(SourceInputError) as caught:
            draft_for("area", address, "")
        assert caught.value.problem == problem


def test_pages_on_a_topic() -> None:
    draft = draft_for("topic", "https://www.a.example/blog", "Optik, Linsen")
    assert (draft.kind, draft.start_url) == ("search", None)
    assert draft.search == SearchOrder(("Optik", "Linsen"), allowed=("a.example",), take="all")
    for address, words, problem in (
        ("a.example", " , ", "terms_missing"),
        ("", "Optik", "start_url_missing"),
        ("http://intranet", "Optik", "start_url_invalid"),
    ):
        with pytest.raises(SourceInputError) as caught:
            draft_for("topic", address, words)
        assert caught.value.problem == problem
