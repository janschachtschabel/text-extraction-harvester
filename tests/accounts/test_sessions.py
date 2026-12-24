from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from sqlalchemy import func, select, update

from conftest import Clock
from harvester.accounts import passwords
from harvester.accounts.errors import LoginFailedError, PasswordRuleError, PasswordUnchangedError
from harvester.accounts.models import LoginSession, User
from harvester.accounts.service import AccountService
from harvester.db import Database

PASSWORD = "correct horse"  # noqa: S105
NEW = "another horse"


@pytest.fixture
def anna(service: AccountService) -> int:
    """The id of the admin "Anna"; "Ben" is a second active admin."""
    service.complete_setup("Anna", PASSWORD, None)
    service.create_user("Ben", "admin")
    return service.list_users()[0].id


def count_sessions(database: Database) -> int:
    with database.read() as session:
        return session.scalar(select(func.count()).select_from(LoginSession)) or 0


def test_log_out_ends_only_this_session(service: AccountService, anna: int) -> None:
    here = service.log_in("Anna", PASSWORD, "client")
    there = service.log_in("Anna", PASSWORD, "client")

    service.log_out(here)
    service.log_out("unknown")

    assert service.user_for(here) is None
    assert service.user_for(there)
    for unknown in ("", "unknown", "\ud800"):
        assert service.user_for(unknown) is None


def test_a_session_expires_and_is_deleted_at_the_next_login(
    service: AccountService, anna: int, clock: Clock, database: Database
) -> None:
    token = service.log_in("Anna", PASSWORD, "client")
    clock.advance(days=13, hours=23)
    assert service.user_for(token)
    clock.advance(hours=1)

    assert service.user_for(token) is None
    service.log_in("Anna", PASSWORD, "client")
    assert count_sessions(database) == 1


@pytest.mark.parametrize(
    "end",
    [
        lambda service, user_id: service.set_active(user_id, False),
        lambda service, user_id: service.reset_password(user_id),
    ],
    ids=["deactivated", "reset"],
)
def test_sessions_end_at_once(
    service: AccountService, anna: int, end: Callable[[AccountService, int], object]
) -> None:
    token = service.log_in("Anna", PASSWORD, "client")

    end(service, anna)

    assert service.user_for(token) is None
    service.set_active(anna, True)
    assert service.user_for(token) is None  # for good


def test_a_session_of_an_inactive_user_is_worth_nothing(
    service: AccountService, anna: int, database: Database
) -> None:
    token = service.log_in("Anna", PASSWORD, "client")
    with database.write() as session:
        session.execute(update(User).values(active=False))

    assert service.user_for(token) is None


def test_a_deactivated_user_looks_like_a_wrong_password(service: AccountService, anna: int) -> None:
    service.set_active(anna, False)

    messages = set()
    for name, password in (("Anna", PASSWORD), ("Ben", "wrong"), ("nobody", "x"), ("<b>", "x")):
        with pytest.raises(LoginFailedError) as caught:
            service.log_in(name, password, "client")
        messages.add(str(caught.value))
    assert len(messages) == 1


@pytest.mark.parametrize("name", ["nobody", "not a name", "x" * 100_000])
def test_an_unknown_name_costs_one_verification(
    service: AccountService, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    original = passwords.verify_password
    seen: list[str | None] = []

    def spy(stored: str | None, raw: str) -> bool:
        seen.append(stored)
        return original(stored, raw)

    monkeypatch.setattr(passwords, "verify_password", spy)

    with pytest.raises(LoginFailedError):
        service.log_in(name, PASSWORD, "client")
    assert seen == [None]


def test_change_password_ends_all_sessions_and_starts_one(
    service: AccountService, anna: int
) -> None:
    start = service.reset_password(anna)
    old = [service.log_in("Anna", start, "client") for _ in range(2)]
    ben = service.log_in("Ben", service.reset_password(anna + 1), "client")

    token = service.change_password(anna, start, NEW)

    assert [service.user_for(one) for one in old] == [None, None]
    user = service.user_for(token)
    assert user is not None
    assert not user.must_change_password
    assert service.user_for(ben)
    assert service.log_in("Anna", NEW, "client")
    with pytest.raises(LoginFailedError):
        service.log_in("Anna", start, "client")


def test_a_refused_change_keeps_everything(service: AccountService, anna: int) -> None:
    token = service.log_in("Anna", PASSWORD, "client")

    with pytest.raises(LoginFailedError):
        service.change_password(anna, "wrong horse", NEW)
    with pytest.raises(PasswordRuleError):
        service.change_password(anna, PASSWORD, "short")
    with pytest.raises(PasswordUnchangedError):
        service.change_password(anna, PASSWORD, PASSWORD)

    assert service.user_for(token)
    assert service.log_in("Anna", PASSWORD, "client")


def test_the_token_is_not_in_the_database_file(
    service: AccountService, anna: int, tmp_path: Path
) -> None:
    token = service.log_in("Anna", PASSWORD, "client")

    assert len(token) >= 43
    files = list(tmp_path.glob("harvester.db*"))
    content = b"".join(file.read_bytes() for file in files)
    assert b"Anna" in content  # the write-ahead log is among the files
    assert token.encode() not in content


# What happens between the verification and the write


def after_verification(monkeypatch: pytest.MonkeyPatch, action: Callable[[], object]) -> None:
    """Run ``action`` once, right after the next password has been verified."""
    original = passwords.verify_password

    def verify(stored: str | None, raw: str) -> bool:
        result = original(stored, raw)
        monkeypatch.setattr(passwords, "verify_password", original)
        action()
        return result

    monkeypatch.setattr(passwords, "verify_password", verify)


@pytest.mark.parametrize("meanwhile", ["reset", "deactivated"])
@pytest.mark.parametrize("what", ["log_in", "change_password"])
def test_a_password_that_was_right_a_moment_ago(
    service: AccountService,
    anna: int,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: str,
    what: str,
) -> None:
    attempt = {
        "log_in": partial(service.log_in, "Anna", PASSWORD, "client"),
        "change_password": partial(service.change_password, anna, PASSWORD, NEW),
    }[what]
    after_verification(
        monkeypatch,
        lambda: (
            service.reset_password(anna)
            if meanwhile == "reset"
            else service.set_active(anna, False)
        ),
    )

    with pytest.raises(LoginFailedError):
        attempt()

    assert count_sessions(database) == 0


def test_a_login_renews_an_outdated_hash(
    service: AccountService, anna: int, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stored() -> str:
        with database.read() as session:
            return session.scalars(select(User.password_hash).where(User.id == anna)).one()

    outdated = stored()
    monkeypatch.setattr(
        passwords, "_HASHER", PasswordHasher(time_cost=2, memory_cost=8, parallelism=1)
    )
    # A second login of the same moment renews the hash first; both are right.
    after_verification(monkeypatch, lambda: service.log_in("Anna", PASSWORD, "b"))

    assert service.log_in("Anna", PASSWORD, "a")

    assert stored() != outdated
    assert not passwords.needs_rehash(stored())
    renewed = stored()
    assert service.log_in("Anna", PASSWORD, "a")
    assert stored() == renewed
