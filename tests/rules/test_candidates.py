"""Which places of real-looking pages could hold a value."""

import re
from collections.abc import Mapping
from typing import Any

import pytest

from fakes import websites
from harvester.rules.candidates import (
    MOST_CANDIDATES,
    MOST_PLACES,
    NAME_RULES,
    Candidate,
    Place,
    is_hashed,
    places_in,
    ranked,
)


def rules_for(places: Mapping[str, Place]) -> dict[str, dict[str, Any]]:
    return {
        name: {"css": one.css, "attr": one.attr or None, "all": True}
        for name, one in places.items()
    }


def candidates_of(pages: Mapping[str, str]) -> list[Candidate]:
    """As the service does it, without a worker."""
    names = rules_for(NAME_RULES)
    assert not websites.refuses(names)
    places = places_in([websites.select(html, names) for html in pages.values()])
    assert len(places) <= MOST_PLACES
    asked = {f"p{number}": one.place for number, one in enumerate(places)}
    assert not websites.refuses(rules_for(asked))
    found = []
    for html in pages.values():
        values = websites.select(html, rules_for(asked))
        found.append({asked[name]: one for name, one in values.items()})
    return ranked(places, found)


def by_css(found: list[Candidate]) -> dict[str, Candidate]:
    return {f"{one.place.css}@{one.place.attr}".rstrip("@"): one for one in found}


def test_a_blog_with_telling_classes() -> None:
    found = candidates_of(websites.BLOG)
    places = by_css(found)
    assert places['a[rel~="tag"]'].values[0] == ("Verkehr", "Stadt")
    assert places[".author"].values[1] == ("Ben Kurz",)
    assert places[".byline"].values[1] == ("Von Ben Kurz",)
    assert places["time@datetime"].values[0] == ("2026-03-01",)
    assert places[".lead"].values[0][0].startswith("Kurz gesagt")
    assert {"h1", ".entry-title"} & places.keys()  # the same in two ways is there once
    assert len({"h1", ".entry-title"} & places.keys()) == 1
    # Neither menus, nor what is the same everywhere, nor the article, nor what a script needs.
    text = " ".join(places)
    for word in ("menu", "footer-links", "copyright", "entry-content", "csrf", "viewport", "#post"):
        assert word not in text
    assert len(found) < MOST_CANDIDATES


def test_facts_in_a_list_of_terms() -> None:
    places = by_css(candidates_of(websites.RECIPES))
    found = {one.name: one for one in places.values() if one.kind == "label"}
    assert found["Zubereitungszeit"].values[0] == ("45 Minuten",)
    assert found["Schwierigkeitsgrad"].values[3] == ("schwer",)
    # One label is part of another one.
    assert found["Gang"].values[0] == ("Vorspeise",)
    assert found["Gang"].place.css == (
        'dt:-soup-contains("Gang"):not(:-soup-contains("Gang im Menü")) + dd'
    )
    assert found["Gang im Menü"].values[0] == ("9. Gang",)


def test_a_table_with_links_as_tags() -> None:
    found = candidates_of(websites.PORTAL)
    values = {one.name: one.values for one in found if one.place.css.endswith("td a")}
    assert values["Fach"][1] == ("Physik", "Technik")
    labels = {one.name for one in found if one.kind == "label"}
    assert {"Fach", "Klassenstufe", "Materialart", "Autor:in", "Lizenz"} <= labels
    # Several values on one page alone are enough to offer each on its own.
    seldom = websites.many_materials(4)
    places = by_css(candidates_of(seldom))
    subject = next(
        one for css, one in places.items() if css.endswith("td a") and one.name == "Fach"
    )
    assert subject.values[:2] == (("Mathe", "Projekt"), ("Deutsch",))
    # The licence is the same on all pages, and may be right all the same: it is only not first.
    license_ = next(one for one in found if one.name == "Lizenz")
    assert found.index(license_) > found.index(next(one for one in found if one.name == "Fach"))


def test_classes_that_a_tool_has_made() -> None:
    found = candidates_of(websites.MODERN)
    places = by_css(found)
    # The part that stays when the website is built again.
    assert places['[class*="Article_author__"]'].values[0] == ("Anna Weber",)
    assert places['[data-testid="topic"]'].values[1] == ("Wissen",)
    # The others are there, but last.
    kinds = [one.kind for one in found]
    assert kinds[-1] == "hashed"
    assert kinds.index("hashed") == len(kinds) - kinds.count("hashed")
    assert places[".css-8ab3kq"].values[0] == ("01.03.2026",)


@pytest.mark.parametrize(
    ("name", "hashed"),
    [
        *((one, True) for one in ("css-1x2y3z4", "sc-bdVaJa", "x7Fq2a", "kPqRz", "jss-10234")),
        *((one, False) for one in ("author", "entry-title", "h1", "col2", "postAuthor", "vcard")),
        *((one, False) for one in ("tags__item", "FAQ", "Autor", "level2")),
    ],
)
def test_which_classes_look_made_by_a_tool(name: str, hashed: bool) -> None:
    assert is_hashed(name) is hashed


def test_names_that_would_need_a_backslash_are_left_out() -> None:
    page = {"class": ["md:flex w-1/2 author 2col", 'a"b'], "dt": ['Fach "x"', "Stufe\\", "Art"]}
    css = [one.place.css for one in places_in([page])]
    assert ".author" in css
    assert 'dt:-soup-contains("Art") + dd' in css
    assert not re.search(r"\\|md:|2col|w-1|Stufe|x", " ".join(css))


def test_one_page_alone_and_none() -> None:
    page = dict(list(websites.BLOG.items())[:1])
    assert ".author" in by_css(candidates_of(page))
    assert ranked(places_in([]), []) == []


def test_a_page_with_very_many_names() -> None:
    page = {"class": [f"name{number}x" for number in range(5000)], "dt": ["Autor"]}
    places = places_in([page, page])
    assert len(places) <= MOST_PLACES
    assert any(one.name == "Autor" for one in places)
