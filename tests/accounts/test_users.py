from datetime import timedelta
from decimal import Decimal
from functools import partial

import pytest
from sqlalchemy import func, select

from conftest import Clock, in_parallel
from harvester.accounts import passwords
from harvester.accounts.errors import (
    LastAdminError,
    LoginFailedError,
    NameInvalidError,
    NameTakenError,
    OwnAccountError,
    StillActiveError,
    UserNotFoundError,
)
from harvester.accounts.service import AccountService
from harvester.chat.models import Chat, ChatMessage
from harvester.db import Database
from harvester.llm.models import LlmUsage
from harvester.proposals.models import Proposal
from harvester.selection.models import Judgement
from harvester.sources.models import Source
from harvester.sources.service import SourceDraft, SourceService

PASSWORD = "correct horse"  # noqa: S105
SITE = "https://e.example"


@pytest.fixture
def admin(service: AccountService) -> int:
    """The id of the main admin "Main"."""
    service.complete_setup("Main", PASSWORD, None)
    return service.list_users()[0].id


def test_a_new_user_logs_in_with_the_start_password(service: AccountService, clock: Clock) -> None:
    created, start = service.create_user("Anna", "user")

    assert (created.name, created.role, created.language) == ("Anna", "user", None)
    assert (created.active, created.must_change_password) == (True, True)
    assert (created.created_at, created.last_login_at) == (clock(), None)
    clock.advance(hours=1)
    user = service.user_for(service.log_in("anna", start, "client"))
    assert user is not None
    assert user.must_change_password
    assert user.last_login_at == clock()


def test_names_are_unique_without_case(service: AccountService) -> None:
    service.create_user("Anna", "user")
    service.create_user("Strauß", "user")

    for taken in ("anna", "ANNA", "STRAUSS"):
        with pytest.raises(NameTakenError):
            service.create_user(taken, "user")
    results = in_parallel([lambda: service.create_user("Ben", "user")] * 4)
    assert sum(isinstance(result, NameTakenError) for result in results) == 3
    assert [user.name for user in service.list_users()] == ["Anna", "Ben", "Strauß"]


@pytest.mark.parametrize("name", ["a", "Ö.b_c@d-e", "9" * 64])
def test_valid_names(service: AccountService, name: str) -> None:
    assert service.create_user(name, "user")[0].name == name


@pytest.mark.parametrize("name", ["", "9" * 65, ".a", "a b", "a\n", "<b>", "é"])
def test_invalid_names(service: AccountService, name: str) -> None:
    with pytest.raises(NameInvalidError):
        service.create_user(name, "user")


def test_the_only_active_admin_stays(service: AccountService, admin: int) -> None:
    inactive, _ = service.create_user("Second", "admin")
    service.set_active(inactive.id, False)
    before = service.list_users()

    with pytest.raises(LastAdminError):
        service.set_role(admin, "user")
    with pytest.raises(LastAdminError):
        service.set_active(admin, False)
    service.set_role(admin, "admin")
    service.set_active(admin, True)
    assert service.list_users() == before

    service.set_active(inactive.id, True)
    service.set_role(admin, "user")
    with pytest.raises(LastAdminError):
        service.set_active(inactive.id, False)


def test_an_inactive_admin_can_be_demoted(service: AccountService, admin: int) -> None:
    other, _ = service.create_user("Second", "admin")
    service.set_active(other.id, False)

    service.set_role(other.id, "user")

    assert [user.role for user in service.list_users()] == ["admin", "user"]


@pytest.mark.parametrize("change", ["set_role", "set_active"])
def test_two_admins_leaving_at_the_same_moment(
    service: AccountService, admin: int, change: str
) -> None:
    other, _ = service.create_user("Second", "admin")
    value = "user" if change == "set_role" else False

    results = in_parallel(
        [partial(getattr(service, change), one, value) for one in (admin, other.id)]
    )

    assert sum(isinstance(result, LastAdminError) for result in results) == 1
    active = [user for user in service.list_users() if user.active and user.role == "admin"]
    assert len(active) == 1


def test_the_language(service: AccountService, admin: int) -> None:
    service.set_language(admin, "en")

    assert service.list_users()[0].language == "en"


def test_an_unknown_user(service: AccountService) -> None:
    with pytest.raises(UserNotFoundError):
        service.set_role(7, "user")
    with pytest.raises(UserNotFoundError):
        service.set_active(7, False)
    with pytest.raises(UserNotFoundError):
        service.set_language(7, "de")
    with pytest.raises(UserNotFoundError):
        service.reset_password(7)
    with pytest.raises(UserNotFoundError):
        service.change_password(7, PASSWORD, "another horse")


def test_reset_password_gives_a_new_start_password(service: AccountService, admin: int) -> None:
    start = service.reset_password(admin)

    with pytest.raises(LoginFailedError):
        service.log_in("Main", PASSWORD, "client")
    user = service.user_for(service.log_in("Main", start, "client"))
    assert user is not None
    assert user.must_change_password


def test_reset_password_does_not_reactivate(service: AccountService, admin: int) -> None:
    created, _ = service.create_user("Anna", "user")
    service.set_active(created.id, False)

    start = service.reset_password(created.id)

    with pytest.raises(LoginFailedError):
        service.log_in("Anna", start, "client")


def test_no_hashing_inside_a_write_transaction(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hashing takes long; it must not keep the only writer busy."""
    calls: list[str] = []
    for name in ("hash_password", "verify_password"):
        original = getattr(passwords, name)

        def probe(*args: object, original: object = original, name: str = name) -> object:
            calls.append(name)
            with database.write():  # fails after 5 s when the caller holds the lock
                pass
            assert callable(original)
            return original(*args)

        monkeypatch.setattr(passwords, name, probe)

    service.complete_setup("Main", PASSWORD, None)
    service.log_in("Main", PASSWORD, "client")
    service.change_password(1, PASSWORD, "another horse")
    service.create_user("Anna", "user")
    service.reset_password(1)

    assert calls.count("hash_password") == 4
    assert calls.count("verify_password") == 2


# Removing


def remove(service: AccountService, user_id: int, by: int) -> None:
    service.set_active(user_id, False)
    service.remove_user(user_id, by)


def test_a_removed_user_leaves_the_work_behind(
    service: AccountService, database: Database, admin: int, clock: Clock
) -> None:
    anna = service.create_user("Anna", "user")[0].id
    sources = SourceService(database, clock)
    source_id = sources.create(SourceDraft("website", name="S", start_url=SITE), anna)
    now = {"created_at": clock()}
    judged = {"source_id": source_id, "among": "all", "wish": "w", "automatic": False, **now}
    judged |= {"created_by": anna}
    card = {"kind": "selection", "payload": {}, "source_id": source_id, "created_by": anna, **now}
    with database.write() as session:
        source = session.get_one(Source, source_id)
        source.schedule, source.schedule_at, source.schedule_by = "daily", "03:00", anna
        source.next_update_at = clock()
        for user_id in (anna, admin):
            session.add(Chat(user_id=user_id, title="C", active_at=clock(), **now))
        session.flush()
        session.add(ChatMessage(chat_id=1, role="user", content="Hallo", at=clock()))
        for chat_id in (1, 1, 2, None):
            session.add(Judgement(chat_id=chat_id, **judged))
            session.add(Proposal(chat_id=chat_id, **card))
        session.flush()
        session.get_one(Judgement, 1).state = "done"
        session.get_one(Judgement, 1).finished_at = clock() - timedelta(days=1)
        session.add(
            LlmUsage(
                **{"purpose": "chat", "chat_id": 1, "tokens_input": 5, "tokens_cached": 0},
                **{"tokens_output": 2, "cost": Decimal(1), "at": clock()},
            )
        )

    remove(service, anna, admin)

    assert [one.name for one in service.list_users()] == ["Main"]
    with database.read() as session:
        source = session.get_one(Source, source_id)
        assert (source.created_by, source.schedule_by, source.schedule) == (None, None, "daily")
        assert source.next_update_at == clock()
        assert session.scalars(select(Chat.id)).all() == [2]
        assert session.scalars(select(ChatMessage.id)).all() == []
        cards = session.execute(select(Proposal.chat_id, Proposal.created_by)).all()
        assert [tuple(one) for one in cards] == [(2, None), (None, None)]
        # Those of the chat end with it, since nobody could see what comes of them.
        ends = session.execute(select(Judgement.state, Judgement.finished_at)).all()
        assert [tuple(one) for one in ends] == [
            ("done", clock() - timedelta(days=1)),
            ("cancelled", clock()),
            ("waiting", None),
            ("waiting", None),
        ]
        assert session.scalar(select(func.sum(LlmUsage.cost))) == 1
        assert session.connection().exec_driver_sql("PRAGMA foreign_key_check").all() == []


def test_the_name_is_free_again(service: AccountService, admin: int) -> None:
    anna = service.create_user("Anna", "user")[0].id
    remove(service, anna, admin)
    created, start = service.create_user("Anna", "user")
    assert service.user_for(service.log_in("Anna", start, "client")) is not None
    assert created.must_change_password


def test_who_cannot_be_removed(service: AccountService, admin: int) -> None:
    other = service.create_user("Anna", "admin")[0].id
    with pytest.raises(StillActiveError):
        service.remove_user(other, admin)
    with pytest.raises(OwnAccountError):
        service.remove_user(admin, admin)
    service.set_active(other, False)
    for by in (admin, other):
        with pytest.raises(LastAdminError):
            service.remove_user(admin, by)
    with pytest.raises(UserNotFoundError):
        service.remove_user(99, admin)
    assert len(service.list_users()) == 2
