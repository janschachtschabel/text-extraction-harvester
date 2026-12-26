"""A proposal is carried out once, by a user who may do it, and only while it still fits."""

import json
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import delete, func, select, update
from structlog.testing import capture_logs

from conftest import Clock, in_parallel
from harvester.accounts.models import User
from harvester.chat.models import Chat
from harvester.db import Database
from harvester.exports.writers import ExportOptions
from harvester.llm.errors import AskError
from harvester.metadata.definition import SetDefinition
from harvester.metadata.editing import PlaceGoneError
from harvester.metadata.errors import (
    ExtensionNotFoundError,
    MetadataInputError,
    SetNotFoundError,
)
from harvester.metadata.service import MetadataService
from harvester.proposals.errors import (
    ProposalNotFoundError,
    ProposalOverError,
    UserInactiveError,
)
from harvester.proposals.kinds import (
    MetadataChange,
    NewSource,
    Selection,
    SetChange,
    SettingsChange,
)
from harvester.proposals.models import Proposal
from harvester.proposals.refreshing import laid_over
from harvester.proposals.service import Outcome, ProposalService
from harvester.queue.models import Run
from harvester.sources.errors import (
    AdminNeededError,
    NothingToReadError,
    OneTimeError,
    SourceBusyError,
    SourceChangedError,
    SourceInputError,
    SourceNotFoundError,
)
from harvester.sources.models import Discovery, Source
from harvester.sources.service import (
    MAX_CHOICES,
    SourceDraft,
    SourceLlm,
    SourceMetadata,
    SourceService,
    settings_mark,
)
from harvester.updates.models import Update
from harvester.updates.service import UpdateOpenError
from proposals.conftest import ANNA, BEN, SITE, Add, decisions, find, line, page_id

LINES = [line(1, "/blog/", "take"), line(2, "/blog/old/", "ask"), line(3, "/shop/", "leave")]
SELECTION = {"wish": "all articles", "lines": LINES}
NEW: dict[str, Any] = {"what": "new", "pages": 3, "minutes": 1}


def count(database: Database, table: Any) -> int:
    with database.read() as session:
        return session.scalar(select(func.count()).select_from(table)) or 0


def test_a_selection(
    proposals: ProposalService, sources: SourceService, add: Add, site: int, database: Database
) -> None:
    told = proposals.on_decided = Mock()
    one = add("selection", SELECTION, site)
    assert proposals.get(one, ANNA).state == "open"
    assert "selected" not in decisions(database, site).values()

    done = proposals.confirm(one, ANNA)

    figures = {"selected": 2, "left": 2, "open": 1, "kept": 0}
    assert done == Outcome(site, f"/sources/{site}", "selection", figures)
    assert decisions(database, site) == {
        **{"/a": "open", "/shop/1": "rejected", "/shop/2": "rejected"},
        **{"/blog/1": "selected", "/blog/2020/1": "selected", "/blog/old/1": "open"},
    }
    assert sources.get(site).wish == "all articles"
    view = proposals.get(one, BEN)
    assert (view.state, view.decided_by, view.link) == ("accepted", ANNA, f"/sources/{site}")
    assert view.figures == figures
    told.assert_called_once_with(view)


def test_weeding_out_keeps_the_wish(
    proposals: ProposalService, sources: SourceService, add: Add, site: int, database: Database
) -> None:
    proposals.confirm(add("selection", SELECTION, site), BEN)
    page = page_id(database, "/blog/1")
    single = {"page_id": page, "verdict": "leave", "take": False}
    weeding = {"number": 1, "is_rule": False, "verdict": "mixed", "choice": "leave"}
    lines = [weeding | {"singles": [single]}]
    proposals.confirm(
        add("selection", {"wish": "no ads", "among": "selected", "lines": lines}, site), BEN
    )
    assert decisions(database, site)["/blog/1"] == "rejected"
    assert sources.get(site).wish == "all articles"


def test_confirm_twice_at_once(
    app: FastAPI,
    proposals: ProposalService,
    sources: SourceService,
    add: Add,
    site: int,
    database: Database,
) -> None:
    sources.decide_node(site, "e.example/blog/", "", take=True)
    one = add("reading", NEW, site)

    found = in_parallel([lambda: proposals.confirm(one, ANNA), lambda: proposals.confirm(one, BEN)])

    assert sorted(getattr(each, "words", repr(each)) for each in found) == ["already", "reading"]
    assert count(database, Run) == 1
    again = proposals.confirm(one, BEN)
    assert (again.words, again.link) == ("already", f"/sources/{site}/runs")
    assert count(database, Run) == 1


@pytest.mark.parametrize("kind", ["selection", "reading"])
def test_expires_when_the_tree_was_ticked(
    proposals: ProposalService, sources: SourceService, add: Add, site: int, kind: str
) -> None:
    told = proposals.on_decided = Mock()
    sources.decide_node(site, "e.example/shop/", "", take=True)
    one = add(kind, SELECTION if kind == "selection" else NEW, site)
    sources.decide_node(site, "e.example/blog/", "", take=True)

    for _ in range(2):
        with pytest.raises(ProposalOverError) as caught:
            proposals.confirm(one, BEN)
        assert (caught.value.state, caught.value.problem) == ("expired", "changed")

    view = proposals.get(one, BEN)
    assert (view.state, view.problem) == ("expired", "changed")
    told.assert_called_once_with(view)


@pytest.mark.parametrize("kind", ["selection", "reading"])
def test_expires_after_new_pages(
    proposals: ProposalService,
    sources: SourceService,
    add: Add,
    site: int,
    database: Database,
    kind: str,
) -> None:
    sources.decide_node(site, "e.example/shop/", "", take=True)
    before = decisions(database, site)
    one = add(kind, SELECTION if kind == "selection" else NEW, site)
    find(sources, site, "/blog/3")
    with pytest.raises(ProposalOverError):
        proposals.confirm(one, BEN)
    assert decisions(database, site) == before | {"/blog/3": "open"}
    assert count(database, Run) == 0


def test_a_mark_from_before_counts(
    proposals: ProposalService, sources: SourceService, add: Add, site: int
) -> None:
    """The model may think for minutes, and what happens then counts, too."""
    seen = sources.selection_mark(site)
    find(sources, site, "/blog/3")
    with pytest.raises(ProposalOverError):
        proposals.confirm(add("selection", SELECTION, site, mark=seen), BEN)


def sets_of(app: FastAPI) -> MetadataService:
    service = app.state.metadata
    assert isinstance(service, MetadataService)
    return service


@pytest.mark.parametrize("kind", ["metadata", "reading"])
def test_expires_when_the_set_was_changed(
    app: FastAPI, proposals: ProposalService, sources: SourceService, add: Add, site: int, kind: str
) -> None:
    metadata = sets_of(app)
    definition = metadata.get_set(None).definition
    mine = metadata.create(definition, "Mine", "", BEN)
    sources.change_metadata(site, SourceMetadata(mine), BEN)
    sources.decide_node(site, "e.example/blog/", "", take=True)
    change = {"set_id": None, "extension": None, "llm": False}
    one = add(kind, change if kind == "metadata" else NEW, site)
    fewer = definition.model_copy(update={"fields": definition.fields[:3]})
    metadata.save(mine, fewer, "Mine", "", expected_edits=metadata.get_set(mine).edits)
    with pytest.raises(ProposalOverError):
        proposals.confirm(one, BEN)
    assert sources.get(site).metadata_set_id == mine


def test_rights_of_the_moment(
    proposals: ProposalService, sources: SourceService, add: Add, database: Database
) -> None:
    draft = SourceDraft("website", start_url=SITE, contract=True, contract_note="By mail")
    contract = sources.create(draft, ANNA)
    one = add("settings", {"name": "Other"}, contract, by=ANNA)
    with database.write() as session:
        session.execute(update(User).where(User.id == ANNA).values(role="user"))

    with pytest.raises(AdminNeededError):
        proposals.confirm(one, ANNA)

    view = proposals.get(one, ANNA)
    assert (view.state, view.problem) == ("open", "admin_needed")
    with database.write() as session:
        session.execute(update(User).where(User.id == ANNA).values(role="admin", active=False))
    with pytest.raises(UserInactiveError):
        proposals.confirm(one, ANNA)
    assert proposals.get(one, ANNA).state == "open"
    with database.write() as session:
        session.execute(update(User).where(User.id == ANNA).values(active=True))
    assert proposals.confirm(one, ANNA).words == "settings"
    assert proposals.get(one, ANNA).problem is None


def test_a_user_who_was_switched_off_decides_nothing(
    proposals: ProposalService, add: Add, site: int, database: Database
) -> None:
    known = page_id(database, "/blog/1")
    page = {"page_id": known, "verdict": "take", "take": True}
    one = add("selection", {"lines": [line(1, "/blog/", "ask", singles=[page])]}, site)
    with database.write() as session:
        session.execute(update(User).where(User.id == BEN).values(active=False))
    before = proposals.get(one, ANNA)
    calls: list[Callable[[], object]] = [
        lambda: proposals.confirm(one, BEN),
        lambda: proposals.decline(one, BEN),
        lambda: proposals.refresh(one, BEN),
        lambda: proposals.choose(one, 1, "leave", BEN),
        lambda: proposals.choose_page(one, known, False, BEN),
    ]
    for call in calls:
        with pytest.raises(UserInactiveError):
            call()
    assert proposals.get(one, ANNA) == before


def test_a_chat_belongs_to_its_user(
    proposals: ProposalService, add: Add, site: int, chat: int
) -> None:
    one = add("selection", SELECTION, site, chat_id=chat)
    for call in (
        lambda: proposals.get(one, ANNA),
        lambda: proposals.confirm(one, ANNA),
        lambda: proposals.decline(one, ANNA),
        lambda: proposals.refresh(one, ANNA),
        lambda: proposals.choose(one, 1, "leave", ANNA),
        lambda: proposals.get(99, ANNA),
    ):
        with pytest.raises(ProposalNotFoundError):
            call()
    assert proposals.open_for(site, ANNA) is None
    found = proposals.open_for(site, BEN)
    assert found is not None
    assert found.id == one
    team = add("selection", SELECTION, site)
    assert proposals.get(one, BEN).state == "open"  # the other one is not of this chat
    found = proposals.open_for(site, ANNA)
    assert found is not None
    assert found.id == team


def test_a_newer_one_takes_the_place(
    proposals: ProposalService, add: Add, site: int, chat: int
) -> None:
    first, other = add("selection", SELECTION, site), add("reading", NEW, site)
    second = add("selection", SELECTION, site)
    assert [proposals.get(one, BEN).state for one in (first, other, second)] == [
        *("replaced", "open", "open")
    ]
    with pytest.raises(ProposalOverError) as caught:
        proposals.confirm(first, BEN)
    assert caught.value.state == "replaced"
    loose = [add("source", {"kind": "website", "start_url": SITE}, None) for _ in range(2)]
    assert {proposals.get(one, BEN).state for one in loose} == {"open"}
    # In a chat, too: one answer can propose two sources.
    mine = [
        add("source", {"kind": "website", "start_url": SITE}, None, chat_id=chat) for _ in range(2)
    ]
    assert [proposals.get(one, BEN).state for one in mine] == ["open", "open"]
    mine = [add("selection", SELECTION, site, chat_id=chat) for _ in range(2)]
    assert [proposals.get(one, BEN).state for one in mine] == ["replaced", "open"]


def test_seven_days(proposals: ProposalService, add: Add, site: int, clock: Clock) -> None:
    one = add("reading", NEW, site)
    clock.advance(days=6, hours=23)
    assert proposals.open_for(site, BEN) is not None
    clock.advance(hours=1)
    view = proposals.get(one, BEN)
    assert (view.state, view.problem) == ("expired", "old")
    assert proposals.open_for(site, BEN) is None
    with pytest.raises(ProposalOverError):
        proposals.confirm(one, BEN)
    assert proposals.open_for(site, BEN) is None


def test_an_expired_selection_is_offered_until_another_one_is_done(
    proposals: ProposalService, sources: SourceService, add: Add, site: int, clock: Clock
) -> None:
    one = add("selection", SELECTION, site)
    clock.advance(days=8)
    found = proposals.open_for(site, BEN)
    assert found is not None
    assert (found.id, found.state) == (one, "expired")
    assert proposals.open_for(site, BEN, "reading") is None
    proposals.decline(one, BEN)
    assert proposals.open_for(site, BEN) is None
    proposals.confirm(add("selection", SELECTION, site), BEN)
    assert proposals.open_for(site, BEN) is None


def test_the_source_is_gone(
    proposals: ProposalService, sources: SourceService, add: Add, site: int
) -> None:
    one = add("selection", SELECTION, site)
    sources.remove(site, BEN)
    view = proposals.get(one, BEN)
    assert (view.state, view.problem) == ("expired", "source_gone")
    with pytest.raises(ProposalOverError):
        proposals.confirm(one, BEN)
    with pytest.raises(SourceNotFoundError):
        add("selection", SELECTION, site)
    with pytest.raises(ValueError, match="about a source"):
        add("selection", SELECTION, None)


def test_working_at_start_is_unclear(
    app: FastAPI, proposals: ProposalService, add: Add, site: int, database: Database
) -> None:
    one, other = add("selection", SELECTION, site), add("reading", NEW, site)
    with database.write() as session:
        session.execute(update(Proposal).where(Proposal.id == one).values(state="working"))
    assert proposals.confirm(one, BEN).words == "already"

    proposals.settle_interrupted()

    assert proposals.get(one, BEN).state == "unclear"
    assert proposals.get(other, BEN).state == "open"
    with pytest.raises(ProposalOverError):
        proposals.confirm(one, BEN)
    # Who has looked puts it away.
    proposals.decline(one, BEN)
    assert proposals.get(one, BEN).state == "declined"


def test_a_refusal_leaves_it_open(
    proposals: ProposalService, sources: SourceService, add: Add, site: int, database: Database
) -> None:
    one = add("reading", NEW, site)
    with pytest.raises(NothingToReadError):
        proposals.confirm(one, BEN)
    assert proposals.get(one, BEN).problem == "nothing_to_read"
    with database.write() as session:
        session.execute(update(Source).values(removing_at=func.current_timestamp()))
    other = add("selection", SELECTION, site)
    with pytest.raises(SourceBusyError):
        proposals.confirm(other, BEN)
    view = proposals.get(other, BEN)
    assert (view.state, view.problem) == ("open", "busy")


def test_a_refused_one_does_not_come_back_beside_a_newer_one(
    proposals: ProposalService,
    sources: SourceService,
    add: Add,
    site: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    one = add("selection", SELECTION, site)
    newer: list[int] = []

    def refuse(*_: object, **__: object) -> None:
        newer.append(add("selection", SELECTION, site))
        raise SourceBusyError

    monkeypatch.setattr(sources, "apply_selection", refuse)
    with pytest.raises(SourceBusyError):
        proposals.confirm(one, BEN)
    assert proposals.get(one, BEN).state == "replaced"
    assert proposals.get(newer[0], BEN).state == "open"


@pytest.mark.parametrize("goes", ["chat", "source"])
def test_what_it_was_for_goes_during_the_change(
    proposals: ProposalService,
    sources: SourceService,
    add: Add,
    site: int,
    chat: int,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    goes: str,
) -> None:
    """The change is made, so nobody hears that it has failed."""
    told = proposals.on_decided = Mock()
    apply_selection = sources.apply_selection

    def apply_and_lose(*given: Any, **named: Any) -> Any:
        done = apply_selection(*given, **named)
        with database.write() as session:
            session.execute(delete(Chat if goes == "chat" else Source))
        return done

    monkeypatch.setattr(sources, "apply_selection", apply_and_lose)
    one = add("selection", SELECTION, site, chat_id=chat)

    assert proposals.confirm(one, BEN).figures["selected"] == 2

    if goes == "chat":
        told.assert_not_called()
        assert decisions(database, site)["/blog/1"] == "selected"
        return
    view = proposals.get(one, BEN)
    assert (view.state, view.source_id) == ("accepted", None)
    told.assert_called_once_with(view)


def test_the_chat_goes_before_a_refusal(
    proposals: ProposalService,
    sources: SourceService,
    add: Add,
    site: int,
    chat: int,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def lose(*_: object, **__: object) -> None:
        with database.write() as session:
            session.execute(delete(Chat))
        raise SourceChangedError

    monkeypatch.setattr(sources, "apply_selection", lose)
    with pytest.raises(ProposalOverError):
        proposals.confirm(add("selection", SELECTION, site, chat_id=chat), BEN)


def test_an_error_nobody_expects(
    proposals: ProposalService,
    sources: SourceService,
    add: Add,
    site: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    one = add("selection", SELECTION, site)
    with monkeypatch.context() as patch:
        patch.setattr(sources, "apply_selection", Mock(side_effect=RuntimeError))
        with pytest.raises(RuntimeError):
            proposals.confirm(one, BEN)
    assert proposals.get(one, BEN).problem == "internal_error"

    proposals.on_decided = Mock(side_effect=RuntimeError)
    assert proposals.confirm(one, BEN).words == "selection"
    assert proposals.get(one, BEN).state == "accepted"


def test_decline(proposals: ProposalService, add: Add, site: int, database: Database) -> None:
    told = proposals.on_decided = Mock()
    before = decisions(database, site)
    one = add("selection", SELECTION, site)
    proposals.decline(one, ANNA)
    proposals.decline(one, ANNA)
    view = proposals.get(one, BEN)
    assert (view.state, view.decided_by) == ("declined", ANNA)
    told.assert_called_once_with(view)
    with pytest.raises(ProposalOverError):
        proposals.confirm(one, ANNA)
    assert decisions(database, site) == before


# The other kinds


def test_a_source(
    proposals: ProposalService, sources: SourceService, add: Add, database: Database
) -> None:
    payload = {"kind": "website", "start_url": SITE, "depth": 3, "wish": "all articles"}
    done = proposals.confirm(add("source", payload, None), BEN)
    assert (done.link, done.words) == (f"/sources/{done.source_id}", "source")
    assert done.source_id is not None
    view = sources.get(done.source_id)
    assert (view.start_url, view.depth, view.wish) == (f"{SITE}/", 3, "all articles")
    assert (view.contract, view.created_by) == (False, BEN)
    assert count(database, Discovery) == 1
    with pytest.raises(SourceInputError):
        add("source", payload | {"start_url": "ftp://e.example"}, None)


def test_a_search_order_whose_search_does_not_begin(
    app: FastAPI,
    proposals: ProposalService,
    sources: SourceService,
    add: Add,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app.state.discoveries, "begin", Mock(side_effect=RuntimeError))
    payload = {"kind": "search", "name": "Terms", "search": {"terms": ["a", "b"]}}
    one = add("source", payload, None)
    done = proposals.confirm(one, BEN)
    assert proposals.get(one, BEN).state == "accepted"
    assert done.source_id is not None
    order = sources.get(done.source_id).search
    assert order is not None
    assert (list(order.terms), order.take) == (["a", "b"], "review")


def test_metadata(
    app: FastAPI, proposals: ProposalService, sources: SourceService, add: Add, site: int
) -> None:
    metadata = sets_of(app)
    mine = metadata.create(SetDefinition(), "Mine", "", BEN)
    fixed = SourceMetadata(fixed_values={"language": "de"}, import_map={"col": "title"})
    sources.change_metadata(site, fixed, BEN, llm=SourceLlm(cap=Decimal(3)))
    one = add("metadata", {"set_id": mine, "extension": None, "llm": True}, site)
    payload = proposals.get(one, BEN).payload
    assert isinstance(payload, MetadataChange)
    assert payload.before is not None
    assert (payload.before.set_id, payload.before.llm, payload.cap) == (None, False, Decimal(3))

    assert proposals.confirm(one, BEN).link == f"/sources/{site}/metadata"

    view = sources.get(site)
    assert (view.metadata_set_id, view.llm_enabled, view.llm_cap) == (mine, True, Decimal(3))
    assert (view.fixed_values, view.import_map) == ({"language": "de"}, {"col": "title"})
    for changes, error in (
        ({"set_id": 99}, SetNotFoundError),
        ({"extension": "none"}, ExtensionNotFoundError),
    ):
        with pytest.raises(error):
            add("metadata", {"set_id": mine, "extension": None, "llm": True} | changes, site)


def test_how_much_of_a_website(
    proposals: ProposalService, sources: SourceService, add: Add, clock: Clock
) -> None:
    """The user may still change it on the card."""
    website = NewSource.about("whole", "https://a.example/blog", wish="alles")
    card = add("source", website.model_dump(exclude_defaults=True), None)

    def now() -> tuple[Any, ...]:
        payload = proposals.get(card, ANNA).payload
        assert isinstance(payload, NewSource)
        assert payload.wish == "alles"
        return payload.extent, payload.start_url, payload.search and payload.search.terms

    assert now() == ("whole", "https://a.example/blog", None)
    proposals.set_extent(card, "area", ANNA)
    assert now() == ("area", "https://a.example/blog/", None)
    with pytest.raises(SourceInputError):
        proposals.set_extent(card, "topic", ANNA)  # nobody has said which one
    proposals.set_extent(card, "topic", ANNA, words="Optik, Linsen")
    assert now() == ("topic", None, ("Optik", "Linsen"))
    proposals.set_extent(card, "whole", ANNA)
    assert now() == ("whole", "https://a.example/", None)
    proposals.set_extent(card, "topic", ANNA)
    assert now() == ("topic", None, ("Optik", "Linsen"))
    proposals.set_extent(card, "area", ANNA, address="a.example/shop")
    assert now() == ("area", "https://a.example/shop/", None)
    with pytest.raises(SourceInputError):  # the card is about this website
        proposals.set_extent(card, "area", ANNA, address="b.example/shop")

    done = proposals.confirm(card, ANNA)
    assert done.source_id is not None
    assert sources.get(done.source_id).scope == "path"
    with pytest.raises(ProposalOverError):
        proposals.set_extent(card, "whole", ANNA)
    other = add("set", {"name": "Mine", "definition": SetDefinition()}, None)
    with pytest.raises(ProposalNotFoundError):
        proposals.set_extent(other, "whole", ANNA)
    search = add("source", {"kind": "search", "search": {"terms": ["x"]}}, None)
    with pytest.raises(ProposalNotFoundError):  # it is about no website
        proposals.set_extent(search, "whole", ANNA)


def test_the_whole_website_twice(proposals: ProposalService, add: Add) -> None:
    """The second press finds its button pressed already."""
    area = NewSource.about("area", "https://a.example/blog/")
    card = add("source", area.model_dump(exclude_defaults=True), None)
    for _ in range(2):
        proposals.set_extent(card, "whole", ANNA)
        payload = proposals.get(card, ANNA).payload
        assert isinstance(payload, NewSource)
        assert (payload.scope, payload.start_url) == ("host", "https://a.example/")


def test_a_set(app: FastAPI, proposals: ProposalService, add: Add) -> None:
    metadata = sets_of(app)
    payload = {"name": "Mine", "description": "For us", "definition": SetDefinition()}
    one, other = add("set", payload, None), add("set", payload, None)
    done = proposals.confirm(one, BEN)
    created = next(each for each in metadata.list_sets() if each.name == "Mine")
    assert (done.source_id, done.link) == (None, f"/metadata/sets/{created.id}")
    assert created.created_by == BEN
    with pytest.raises(MetadataInputError):
        proposals.confirm(other, BEN)
    assert proposals.get(other, BEN).problem == "name_taken"
    with pytest.raises(MetadataInputError):
        add("set", payload, None)


def test_settings(proposals: ProposalService, sources: SourceService, add: Add, site: int) -> None:
    wanted = {"name": "Other", "languages": ["de"], "schedule": {"every": "daily", "at": "03:00"}}
    one = add("settings", wanted, site)
    payload = proposals.get(one, BEN).payload
    assert isinstance(payload, SettingsChange)
    assert payload.before is not None
    assert (payload.before.name, payload.before.mode) == ("Site", None)

    assert proposals.confirm(one, BEN).link == f"/sources/{site}/settings"

    view = sources.get(site)
    assert (view.name, list(view.languages), view.mode) == ("Other", ["de"], "auto")
    assert (view.schedule, view.schedule_at) == ("daily", "03:00")
    assert view.next_update_at is not None
    late = add("settings", {"pages_per_minute": 5}, site)
    sources.change_settings(site, {"name": "Third"}, BEN, seen=_settings_mark(sources, site))
    with pytest.raises(ProposalOverError):
        proposals.confirm(late, BEN)
    with pytest.raises(SourceInputError):
        add("settings", {"pages_per_minute": 0}, site)


def test_an_order(proposals: ProposalService, sources: SourceService, add: Add) -> None:
    payload = NewSource.about("whole", "https://a.example/blog").model_copy(
        update={"purpose": "once", "with_metadata": False}
    )
    card = add("source", payload.model_dump(exclude_defaults=True), None)
    proposals.set_extent(card, "area", BEN)  # it is an order still
    order = proposals.confirm(card, BEN).source_id
    assert order is not None
    view = sources.get(order)
    assert (view.is_order, view.with_metadata) == (True, False)

    metadata = add("metadata", {"set_id": None, "extension": None, "llm": False}, order)
    change = proposals.get(metadata, BEN).payload
    assert isinstance(change, MetadataChange)
    assert change.before is None  # there is no metadata yet, so all of it is new
    proposals.confirm(metadata, BEN)
    assert sources.get(order).with_metadata


def test_only_the_texts_are_read_without_pictures(
    proposals: ProposalService, sources: SourceService, add: Add, site: int
) -> None:
    assert sources.get(site).preview != "none"
    sources.decide_node(site, "e.example/blog/", "", take=True)
    sources.want_only_texts(site, BEN)
    proposals.confirm(add("reading", NEW, site), BEN)
    assert sources.get(site).preview == "none"


def test_an_order_is_not_updated(
    database: Database, proposals: ProposalService, sources: SourceService, add: Add, site: int
) -> None:
    proposals.confirm(add("settings", {"purpose": "once"}, site), BEN)
    assert sources.get(site).is_order
    with database.write() as session:
        session.execute(update(Discovery).values(state="finished"))
    reading = add("reading", {"what": "update", "pages": 1, "minutes": 1}, site)
    with pytest.raises(OneTimeError):
        proposals.confirm(reading, BEN)
    assert proposals.get(reading, BEN).problem == "one_time"


def test_an_order_becomes_a_source_and_goes_back(
    proposals: ProposalService, sources: SourceService, add: Add, site: int
) -> None:
    proposals.confirm(add("settings", {"purpose": "once"}, site), BEN)
    yearly = {"every": "yearly", "at": "03:00", "day": 29, "month": 2}
    proposals.confirm(add("settings", {"purpose": "keep", "schedule": yearly}, site), BEN)
    view = sources.get(site)
    assert (view.is_order, view.schedule, view.schedule_month) == (False, "yearly", 2)
    proposals.confirm(add("settings", {"purpose": "keep"}, site), BEN)
    assert sources.get(site).schedule == "yearly"  # it stays, since nobody has named another

    back = add("settings", {"purpose": "once"}, site)
    change = proposals.get(back, BEN).payload
    assert isinstance(change, SettingsChange)
    assert change.before is not None
    assert change.before.purpose == "keep"
    proposals.confirm(back, BEN)
    view = sources.get(site)
    assert (view.is_order, view.schedule, view.next_update_at) == (True, "never", None)


def _settings_mark(sources: SourceService, source_id: int) -> str:
    with sources._database.read() as session:
        return settings_mark(session, source_id)


@pytest.mark.parametrize("what", ["update", "update_all"])
def test_an_update(
    proposals: ProposalService, add: Add, site: int, database: Database, what: str
) -> None:
    one = add("reading", NEW | {"what": what}, site)
    assert proposals.confirm(one, BEN).link == f"/sources/{site}/runs"
    with database.read() as session:
        (row,) = session.scalars(select(Update))
    assert (row.read_all, row.created_by) == (what == "update_all", BEN)
    other = add("reading", NEW | {"what": what}, site)
    with pytest.raises(UpdateOpenError):
        proposals.confirm(other, BEN)
    assert proposals.get(other, BEN).problem == "update_open"


# Corrections


def singles(proposals: ProposalService, one: int) -> list[bool | None]:
    payload = proposals.get(one, BEN).payload
    assert isinstance(payload, Selection)
    return [single.take for each in payload.lines for single in each.singles]


def test_choose(proposals: ProposalService, add: Add, site: int, database: Database) -> None:
    first, second = page_id(database, "/blog/1"), page_id(database, "/blog/2020/1")
    said = [
        {"page_id": first, "verdict": "take", "take": True},
        {"page_id": second, "verdict": "unsure"},
    ]
    mixed = line(1, "/blog/", "ask", verdict="mixed", singles=said)
    one = add("selection", {"lines": [mixed, line(2, "/shop/", "leave")]}, site)

    proposals.choose(one, 1, "leave", BEN)
    assert singles(proposals, one) == [None, None]  # as the folder
    proposals.choose_page(one, second, True, BEN)
    assert singles(proposals, one) == [None, True]
    proposals.choose(one, 1, "ask", BEN)
    assert singles(proposals, one) == [True, None]  # as it was proposed
    proposals.choose_page(one, first, False, BEN)
    proposals.choose(one, 2, "take", ANNA)
    reading = add("reading", NEW, site)
    calls: list[Callable[[], None]] = [
        lambda: proposals.choose(one, 7, "take", BEN),
        lambda: proposals.choose_page(one, 999, True, BEN),
        lambda: proposals.choose(reading, 1, "take", BEN),
    ]
    for call in calls:
        with pytest.raises(ProposalNotFoundError):
            call()

    done = proposals.confirm(one, BEN)

    assert done.figures == {"selected": 2, "left": 1, "open": 2, "kept": 0}
    assert decisions(database, site)["/blog/1"] == "rejected"
    with pytest.raises(ProposalOverError):
        proposals.choose(one, 1, "take", BEN)


def test_choose_for_single_pages_without_a_folder(
    proposals: ProposalService, add: Add, site: int, database: Database
) -> None:
    said = [{"page_id": page_id(database, "/a"), "verdict": "take", "take": True}]
    alone = {"number": 1, "is_rule": False, "verdict": "mixed", "choice": "ask", "singles": said}
    one = add("selection", {"lines": [alone]}, site)
    for choice, take in (("leave", False), ("take", True), ("leave", False), ("ask", True)):
        proposals.choose(one, 1, choice, BEN)  # type: ignore[arg-type]
        assert singles(proposals, one) == [take]


# On the present state


def test_refresh_costs_no_call(
    app: FastAPI,
    proposals: ProposalService,
    sources: SourceService,
    add: Add,
    site: int,
    clock: Clock,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app.state.llm_caller, "ask", Mock(side_effect=AskError("cap")))
    whole = line(1, "/", "leave")
    one = add("selection", {"lines": [whole, line(2, "/blog/", "take")]}, site)
    clock.advance(minutes=5)
    find(sources, site, "/blog/3", "/news/1", "/news/2/3")
    with pytest.raises(ProposalOverError):
        proposals.confirm(one, BEN)

    proposals.refresh(one, BEN)

    view = proposals.get(one, BEN)
    assert (view.state, view.problem, view.created_at) == ("open", None, clock())
    assert isinstance(view.payload, Selection)
    shown = {each.node: (each.choice, each.pages, each.note) for each in view.payload.lines}
    assert shown == {
        "e.example/": ("leave", 3, None),
        "e.example/blog/": ("take", 4, None),
        "e.example/news/": ("ask", 2, "new"),
    }
    app.state.llm_caller.ask.assert_not_called()
    assert count(database, Proposal) == 1
    proposals.confirm(one, BEN)
    assert decisions(database, site)["/news/1"] == "open"
    with pytest.raises(ProposalOverError):
        proposals.refresh(one, BEN)


def test_a_refresh_that_has_no_room_changes_nothing(
    proposals: ProposalService, sources: SourceService, add: Add, site: int, clock: Clock
) -> None:
    lines = [line(n, f"/{n}/", "take") for n in range(1, MAX_CHOICES)]
    one = add("selection", {"lines": [*lines, line(MAX_CHOICES, "/", "leave")]}, site)
    find(sources, site, *(f"/{n}/x" for n in range(1, MAX_CHOICES)))
    clock.advance(minutes=1)
    sources.decide_node(site, "e.example/shop/", "", take=True)  # would need a line of its own
    with pytest.raises(ProposalOverError) as caught:
        proposals.refresh(one, BEN)
    assert caught.value.problem == "changed"
    payload = proposals.get(one, BEN).payload
    assert isinstance(payload, Selection)
    assert len(payload.lines) == MAX_CHOICES


def test_refresh_replaces_the_open_one(
    proposals: ProposalService, add: Add, site: int, clock: Clock
) -> None:
    first = add("selection", SELECTION, site)
    clock.advance(days=8)
    proposals.get(first, BEN)
    with pytest.raises(ProposalOverError):
        proposals.confirm(first, BEN)
    second = add("selection", SELECTION, site)
    proposals.refresh(first, BEN)
    assert [proposals.get(one, BEN).state for one in (first, second)] == ["open", "replaced"]


def test_a_correction_during_the_refresh_is_kept(
    proposals: ProposalService, add: Add, site: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    one = add("selection", SELECTION, site)
    times: list[int] = []

    def slow(*args: Any) -> Selection:
        if not times:
            proposals.choose(one, 1, "leave", BEN)
        times.append(1)
        return laid_over(*args)

    monkeypatch.setattr("harvester.proposals.service.laid_over", slow)
    proposals.refresh(one, BEN)
    payload = proposals.get(one, BEN).payload
    assert isinstance(payload, Selection)
    assert (len(times), payload.lines[0].choice) == (2, "leave")


def test_the_log_has_no_words(
    proposals: ProposalService, add: Add, site: int, database: Database
) -> None:
    with capture_logs() as logs:
        one = add("selection", SELECTION | {"wish": "SECRET"}, site)
        proposals.refresh(one, BEN)
        proposals.confirm(one, BEN)
    assert len(logs) >= 3
    text = json.dumps(logs, default=str)
    assert "SECRET" not in text
    assert "e.example" not in text


def test_a_chat_takes_its_proposals_along(
    proposals: ProposalService, add: Add, site: int, chat: int, database: Database
) -> None:
    add("reading", NEW, site, chat_id=chat)
    with database.write() as session:
        session.execute(delete(Chat))
    assert count(database, Proposal) == 0


# From the chat: what runs, a set, a file


def _new_field(key: str, label: str, **more: Any) -> dict[str, Any]:
    return {"key": key, "label": {"de": label}, "type": "text"} | more


def test_stopping_and_pausing(
    app: FastAPI, proposals: ProposalService, sources: SourceService, add: Add, site: int, chat: int
) -> None:
    sources.decide_node(site, "e.example/", "", True)
    run = sources.start_run(site, BEN, only_unread=True)
    job = {"kind": "reading", "id": run, "name": "Site"}
    pause = add("stop", {"jobs": [job], "pauses": True}, None, chat_id=chat)
    # Somebody may press the button of the job itself, and then the card has nothing to do.
    app.state.jobs.pause("reading", run)
    view = proposals.get(pause, BEN)
    assert (view.state, view.problem) == ("expired", "job_paused")
    app.state.jobs.resume("reading", run)
    assert proposals.get(pause, BEN).state == "open"
    done = proposals.confirm(pause, BEN)
    assert (done.link, done.figures) == ("/jobs", {"jobs": 1})
    assert app.state.jobs.get("reading", run).state == "paused"

    old, new = (add("stop", {"jobs": [job]}, None, chat_id=chat) for _ in range(2))
    assert proposals.get(old, BEN).state == "replaced"
    assert proposals.confirm(new, BEN).figures == {"jobs": 1}
    assert app.state.jobs.get("reading", run).state == "cancelled"
    late = add("stop", {"jobs": [job]}, None, chat_id=chat)
    view = proposals.get(late, BEN)
    assert (view.state, view.problem) == ("expired", "job_over")
    assert proposals.confirm(late, BEN).figures == {"jobs": 0}  # it was over already
    with pytest.raises(ValidationError):
        add("stop", {"jobs": []}, None)


def test_a_changed_set(app: FastAPI, proposals: ProposalService, add: Add, chat: int) -> None:
    metadata = sets_of(app)
    first = {"fields": [_new_field("a", "Alt"), _new_field("b", "Weg", max_length=9)]}
    mine = metadata.create(SetDefinition.model_validate(first), "Mine", "For us", BEN)
    changes = [
        {"key": "c", "field": _new_field("c", "Neu")},
        {"key": "a", "field": _new_field("a", "Anders", required=True)},
        {"key": "b"},
    ]
    old = add("set_change", {"set_id": mine, "changes": changes}, None, chat_id=chat)
    card = add("set_change", {"set_id": mine, "changes": changes}, None, chat_id=chat)
    assert proposals.get(old, BEN).state == "replaced"
    payload = proposals.get(card, BEN).payload
    assert isinstance(payload, SetChange)
    assert [one.before and one.before.label.de for one in payload.changes] == [None, "Alt", "Weg"]
    assert (payload.name, payload.is_copy) == ("Mine", False)

    done = proposals.confirm(card, BEN)
    assert (done.link, done.words) == (f"/metadata/sets/{mine}", "set_change")
    fields = metadata.get_set(mine).definition.fields
    assert [(one.label.de, one.required) for one in fields] == [("Anders", True), ("Neu", False)]
    with pytest.raises(PlaceGoneError):  # the field has gone
        add("set_change", {"set_id": mine, "changes": [{"key": "b"}]}, None)

    late = add("set_change", {"set_id": mine, "changes": [{"key": "a"}]}, None)
    metadata.save(mine, SetDefinition(), "Mine", "", expected_edits=metadata.get_set(mine).edits)
    with pytest.raises(ProposalOverError):
        proposals.confirm(late, BEN)
    assert proposals.get(late, BEN).problem == "changed"


def test_a_template_is_copied_with_the_changes(
    app: FastAPI, proposals: ProposalService, add: Add
) -> None:
    metadata = sets_of(app)
    template = next(
        one for one in metadata.list_sets() if one.builtin_key and one.definition.fields
    )
    changes = [{"key": "neu", "field": _new_field("neu", "Neu")}]
    with pytest.raises(MetadataInputError):  # a copy needs a name of its own
        add("set_change", {"set_id": template.id, "changes": changes}, None)
    values = {"set_id": template.id, "name": "Eigenes", "changes": changes}
    done = proposals.confirm(add("set_change", values, None), BEN)
    copy = next(one for one in metadata.list_sets() if one.name == "Eigenes")
    assert (done.link, done.words) == (f"/metadata/sets/{copy.id}", "set_copy")
    assert copy.definition.fields == (*template.definition.fields, copy.definition.fields[-1])
    assert copy.definition.fields[-1].key == "neu"
    assert metadata.get_set(template.id).definition == template.definition


def test_a_file(app: FastAPI, proposals: ProposalService, add: Add, site: int) -> None:
    card = add("file", {"format": "csv"}, site)
    with pytest.raises(ValueError, match="options"):
        proposals.confirm(card, BEN)
    done = proposals.confirm(card, BEN, lambda format: ExportOptions(headings="keys"))
    (made,) = app.state.exports.list_exports(site)
    assert (made.format, made.options.headings, made.created_by) == ("csv", "keys", BEN)
    assert (done.link, done.figures) == (f"/exports/{made.id}/file", {"export": made.id})
