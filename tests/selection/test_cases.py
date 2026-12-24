"""The whole way with a scripted model that knows the labels: what it says must arrive in the
selection without a loss. How well a real model judges, only ``scripts/evaluate_selection.py``
tells."""

from pathlib import Path

import pytest

from fakes.llm import FakeLlm
from harvester.db import Database
from harvester.secrets import SecretBox
from selection.cases import CASES, CaseDispatcher, score
from selection.oracle import Oracle
from selection.setting import ANNA, Judges

ALL = [
    (name, number)
    for name, case in CASES.items()
    for number in range(len(case.wishes))
    if (name, number) != ("news", 1)
]


def test_the_cases_are_as_large_as_they_say() -> None:
    sizes = {name: len(case.pages) for name, case in CASES.items()}
    assert sizes == {
        **{"wordpress": 1200, "news": 5000, "shop": 900, "wiki": 800, "school": 300},
        "portal": 1108,
    }
    for case in CASES.values():
        assert len(case.labels) == len(case.pages)  # no address twice
        assert all(wish.takes <= set(case.labels.values()) for wish in case.wishes)


@pytest.mark.parametrize(("name", "number"), ALL)
def test_oracle(
    name: str, number: int, database: Database, secrets: SecretBox, llm: FakeLlm, tmp_path: Path
) -> None:
    case = CASES[name]
    wish = case.wishes[number]
    dispatcher = CaseDispatcher(case)
    judges = Judges(database, secrets, llm, tmp_path, dispatcher)
    llm.reply = Oracle(case, wish)
    source_id = judges.of_case(case)
    view = judges.judge(source_id, wish.text)
    assert (view.state, view.reason, view.can_go_on) == ("done", None, False)
    assert (view.pages, view.calls) == (len(case.pages), len(llm.bodies))
    selection = judges.selection(view.proposal_id)
    found = score(
        case, wish, selection, judges.pages(source_id), judges.caller.used(judgement_id=1)
    )
    print(name, wish.text, found)
    assert (found.precision, found.recall, found.unsure) == (1, 1, 0)
    assert found.calls <= 40
    assert len(selection.lines) <= 60
    assert len(dispatcher.read) == (3 if name == "shop" else 0)

    assert view.proposal_id is not None
    judges.proposals.confirm(view.proposal_id, ANNA)
    wanted = {page.url for page in case.pages if page.label in wish.takes}
    assert {one.url for one in judges.pages(source_id) if one.decision == "selected"} == wanted
    assert judges.sources.get(source_id).wish == wish.text


def test_oracle_reaches_the_limit_and_goes_on(judges: Judges, llm: FakeLlm) -> None:
    case = CASES["news"]
    wish = case.wishes[1]
    source_id = judges.of_case(case)
    llm.reply = Oracle(case, wish)
    first = judges.judge(source_id, wish.text)
    assert (first.state, first.calls, first.can_go_on) == ("done", 40, True)
    selection = judges.selection(first.proposal_id)
    found = score(case, wish, selection, judges.pages(source_id))
    print("news, first round", found, first.cost)
    assert (found.precision, found.recall) == (1, 1)  # none is wrong
    assert found.unsure == 400 / 5000
    (years,) = (one for one in selection.lines if one.verdict == "mixed")
    assert (years.note, years.choice, len(years.singles)) == ("limit", "ask", 3900)

    llm.reply = Oracle(case, wish)
    second = judges.judge(source_id, "something else", goes_on=first.id)
    assert (second.state, second.calls, second.can_go_on) == ("done", 4, False)
    assert second.wish == wish.text
    selection = judges.selection(second.proposal_id)
    found = score(case, wish, selection, judges.pages(source_id))
    assert (found.precision, found.recall, found.unsure) == (1, 1, 0)
    assert judges.kinds() == [("selection", "replaced"), ("selection", "open")]
