"""Verdicts of before over the tree of now."""

from datetime import UTC, datetime, timedelta
from typing import Any

from harvester.proposals.kinds import Selection, SinglePage
from harvester.proposals.refreshing import MOST_NEW, KnownPage, Place, laid_over
from harvester.sources.service import MAX_CHOICES
from proposals.conftest import line

THEN = datetime(2026, 12, 1, tzinfo=UTC)
NOW = THEN + timedelta(days=1)
LATER = THEN + timedelta(hours=1)


def place(path: str, pages: int = 1, at: datetime = THEN, origin: str = "link") -> Place:
    return Place(f"e.example{path}", origin, pages, at)


def lay(
    lines: list[dict[str, Any]],
    places: list[Place],
    rules: dict[str, bool | None] | None = None,
    pages: dict[int, KnownPage] | None = None,
    among: str = "all",
) -> Selection:
    selection = Selection.model_validate({"lines": lines, "among": among})
    known = {(f"e.example{path}", ""): take for path, take in (rules or {}).items()}
    return laid_over(selection, places, known, pages or {}, THEN, NOW)


def shown(selection: Selection) -> dict[str, tuple[str, int, str | None]]:
    return {
        one.node.removeprefix("e.example"): (one.choice, one.pages, one.note)
        for one in selection.lines
    }


def test_new_folders_in_one_that_was_judged_as_a_whole_follow_it() -> None:
    found = lay([line(1, "/blog/", "take")], [place("/blog/"), place("/blog/2027/", 4, LATER)])
    assert shown(found) == {"/blog/": ("take", 5, None)}
    assert found.judged_at == NOW


def test_new_folders_beside_the_others_ask() -> None:
    lines = [line(1, "/", "take"), line(2, "/blog/", "leave")]
    places = [place("/"), place("/blog/"), place("/x/", 2, LATER), place("/x/y/", 3, LATER)]
    places.append(place("/blog/new/", 1, LATER))
    assert shown(lay(lines, places)) == {
        **{"/x/": ("ask", 5, "new"), "/": ("take", 1, None)},
        **{"/blog/": ("leave", 2, None)},
    }
    assert "/x/" not in shown(lay(lines, places, among="open"))


def test_a_new_host() -> None:
    found = lay([line(1, "/", "take")], [place("/"), Place("b.example/c/", "link", 2, LATER)])
    assert (found.lines[0].node, found.lines[0].choice) == ("b.example/", "ask")


def test_a_folder_that_a_user_has_decided_since_is_not_asked_again() -> None:
    places = [place("/blog/"), place("/x/", 2, LATER)]
    found = lay([line(1, "/blog/", "take")], places, {"/x/": True})
    assert shown(found) == {"/blog/": ("take", 1, None)}


def test_too_many_new_folders() -> None:
    lines = [line(1, "/", "take"), line(2, "/blog/", "take")]
    places = [place("/"), place("/blog/")]
    places += [place(f"/{number}/", 1, LATER) for number in range(MOST_NEW + 3)]
    found = shown(lay(lines, places))
    assert len(found) == MOST_NEW + 2
    assert found["/"] == ("ask", 4, None)  # its verdict cannot stand for the three others


def test_new_folders_only_as_far_as_there_is_room() -> None:
    lines = [line(1, "/", "take")]
    lines += [line(n, f"/a{n}/", "take") for n in range(2, MAX_CHOICES - 2)]
    places = [place("/"), *(place(f"/a{n}/") for n in range(2, MAX_CHOICES - 2))]
    places += [place(f"/{number}/", 1, LATER) for number in range(10)]
    found = lay(lines, places)
    assert len(found.lines) == MAX_CHOICES
    assert shown(found)["/"] == ("ask", 8, None)


def test_lines_without_pages() -> None:
    lines = [line(1, "/", "leave"), line(2, "/gone/", "take"), line(3, "/blog/", "take")]
    found = lay(lines, [place("/blog/")])
    assert shown(found) == {"/": ("leave", 0, None), "/blog/": ("take", 1, None)}


def test_a_rule_that_would_be_replaced_is_shown() -> None:
    lines = [line(1, "/blog/", "take")]
    places = [place("/blog/"), place("/blog/a/", 2)]
    rules: dict[str, bool | None] = {"/blog/a/": False, "/blog/none/": True, "/shop/": True}
    assert shown(lay(lines, places, rules)) == {
        "/blog/a/": ("leave", 2, "yours"),
        "/blog/none/": ("take", 0, "yours"),  # for pages to come
        "/blog/": ("take", 1, None),
    }


def test_single_pages() -> None:
    def single(page_id: int, take: bool) -> dict[str, Any]:
        return {"page_id": page_id, "take": take, "verdict": "take" if take else "leave"}

    singles = [single(1, True), single(2, True), single(3, True), single(4, False)]
    singles += [single(5, False), single(6, False)]
    pages = {
        1: KnownPage("open", False, None),
        2: KnownPage("rejected", True, THEN),  # a user does not want it
        # 3 is gone
        4: KnownPage("selected", True, THEN),  # it was so when the model has looked at it
        5: KnownPage("selected", True, LATER),  # since then
        6: KnownPage("selected", False, LATER),
    }
    alone = {"number": 1, "is_rule": False, "verdict": "mixed", "choice": "ask"}
    found = lay([alone | {"singles": singles}], [place("/")], pages=pages)
    assert [one.page_id for one in found.lines[-1].singles] == [1, 4, 6]
    assert found.lines[-1].pages == 3
    assert found.lines[-1].singles[0] == SinglePage(page_id=1, verdict="take", take=True)
    gone = lay([alone | {"singles": [single(9, True)]}], [place("/")])
    assert not [one for one in gone.lines if not one.is_rule]


def test_misfits_in_a_folder_with_new_pages() -> None:
    """Those wait for a decision, so the line is only about the pages that were judged."""
    singles = [{"page_id": n, "take": False, "verdict": "leave"} for n in (1, 2)]
    lines = [line(1, "/termine/", "leave", singles=singles)]
    pages = {n: KnownPage("selected", False, None) for n in (1, 2)}
    old = place("/termine/", 2)
    (same,) = lay(lines, [old], pages=pages, among="selected").lines
    assert (same.is_rule, same.pages) == (True, 2)
    new = Place("e.example/termine/tief/", "link", 7, LATER, waiting=7)
    (changed,) = lay(lines, [old, new], pages=pages, among="selected").lines
    assert (changed.is_rule, changed.pages, changed.choice) == (False, 2, "leave")
