from functools import partial

import pytest

from conftest import Clock, in_parallel
from harvester.accounts import passwords
from harvester.accounts.errors import (
    LastAdminError,
    LoginFailedError,
    NameInvalidError,
    NameTakenError,
    UserNotFoundError,
)
from harvester.accounts.service import AccountService
from harvester.db import Database

PASSWORD = "correct horse"  # noqa: S105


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
