"""The groups that the model lists are those that a judgement judges."""

from collections.abc import Sequence

from chat.conftest import SITE, Stage
from fakes.chat import say, use
from harvester.chat.groups import ShownGroup, judged_groups
from harvester.selection.groups import MOST
from harvester.sources.service import FoundPage


def keys(groups: Sequence[ShownGroup]) -> dict[tuple[str, str], int]:
    return {(one.node.removeprefix("e.example"), one.origin): one.pages for one in groups}


def test_the_whole_source_and_a_folder_of_it(stage: Stage) -> None:
    stage.find(stage.source_id, *(f"/blog/{year}/{n}" for year in range(2015, 2025) for n in "ab"))
    stage.find(stage.source_id, "/blog/tipps/1", "/blog/tipps/2", "/shop/neu/1")
    groups = judged_groups(stage.database)
    found = groups(stage.source_id, None)
    # Ten years are one group, as next year is.
    blog = {("/blog/", ""): 20, ("/blog/", "link"): 3, ("/blog/tipps/", ""): 2}
    shop = {("/shop/", ""): 2, ("/shop/neu/", ""): 1}
    assert keys(found) == blog | shop | {("/", ""): 1}
    assert {one.node for one in found if one.is_rest} == {
        f"e.example{path}" for path in ("/", "/blog/", "/shop/")
    }
    (tips,) = [one for one in found if "tipps" in one.node]
    assert (tips.now, len(tips.samples)) == ("none", 2)

    # Below a folder it is as deep again, and its rules do not lead out of it.
    stage.app.state.sources.decide_node(stage.source_id, "e.example/", "", take=False)
    assert keys(groups(stage.source_id, "e.example/blog/")) == blog
    assert keys(groups(stage.source_id, "e.example/shop/")) == shop
    assert groups(stage.source_id, "e.example/blog/tipps/") == []
    assert groups(stage.source_id, "e.example/nowhere/") == []


def test_more_folders_than_groups(stage: Stage) -> None:
    paths = [f"/{chr(97 + n // 10)}{chr(97 + n % 10)}/{page}" for n in range(80) for page in "xyz"]
    stage.find(stage.source_id, *paths)
    found = judged_groups(stage.database)(stage.source_id, None)
    (rest,) = [one for one in found if one.is_rest]
    assert rest.folders == len({path.split("/")[1] for path in paths}) + 2 - (len(found) - 1)
    assert len(rest.names) == 8
    stage.talk(use("list_groups", {"folder": None}), say("Gut."))
    assert f"with {rest.folders} folders in it: {rest.names[0]}, " in stage.results()[0]


def test_many_websites(stage: Stage) -> None:
    sources = stage.app.state.sources
    pages = [FoundPage(f"https://{n}.example/x", "link") for n in range(MOST + 5)]
    with stage.database.write() as session:
        sources.add_found(session, stage.source_id, [*pages, FoundPage(SITE, "link")])
    found = judged_groups(stage.database)(stage.source_id, None)
    assert len(found) == MOST
    (others,) = [one for one in found if not one.node]
    assert others.is_rest
    assert sum(one.pages for one in found) == MOST + 5 + 1 + 6
