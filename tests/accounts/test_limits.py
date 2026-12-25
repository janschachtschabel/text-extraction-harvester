from datetime import timedelta

import pytest
from sqlalchemy import select

from conftest import Clock, MakeService, in_parallel
from harvester.accounts import passwords
from harvester.accounts.errors import (
    BusyError,
    LoginFailedError,
    PasswordUnchangedError,
    SetupCodeError,
    TooManyAttemptsError,
)
from harvester.accounts.limits import AttemptLimiter
from harvester.accounts.models import KnownClient
from harvester.accounts.service import AccountService
from harvester.db import Database

PASSWORD = "correct horse"  # noqa: S105
WRONG = "wrong horse"
NEW = "another horse"


def fail(service: AccountService, times: int, name: str = "Anna", client: str = "a") -> None:
    for _ in range(times):
        with pytest.raises(LoginFailedError):
            service.log_in(name, WRONG, client)


# The limiter


def test_the_window_slides(clock: Clock) -> None:
    limiter = AttemptLimiter(clock, limit=2, window=timedelta(minutes=15))
    limiter.check("key")
    clock.advance(minutes=10)
    limiter.check("key")

    with pytest.raises(TooManyAttemptsError) as caught:
        limiter.check("key")
    assert caught.value.retry_after == 300

    clock.advance(minutes=5)
    limiter.check("key")
    with pytest.raises(TooManyAttemptsError) as caught:
        limiter.check("key")
    assert caught.value.retry_after == 600


def test_retry_after_is_never_zero(clock: Clock) -> None:
    limiter = AttemptLimiter(clock, limit=1, window=timedelta(minutes=15))
    limiter.check("key")
    clock.advance(minutes=14, seconds=59.9)

    with pytest.raises(TooManyAttemptsError) as caught:
        limiter.check("key")
    assert caught.value.retry_after == 1


def test_parallel_checks_cannot_pass_the_limit(clock: Clock) -> None:
    limiter = AttemptLimiter(clock)

    results = in_parallel([lambda: limiter.check("key")] * 30)

    assert sum(isinstance(result, TooManyAttemptsError) for result in results) == 20


def test_a_released_attempt_does_not_count(clock: Clock) -> None:
    limiter = AttemptLimiter(clock, limit=1)

    limiter.release("key", limiter.check("key"))

    assert len(limiter) == 0
    limiter.check("key")
    limiter.reset("key")
    limiter.release("key", clock())  # after a reset there is nothing to take back
    limiter.check("key")


def test_reset_where_forgets_the_matching_keys(clock: Clock) -> None:
    limiter = AttemptLimiter(clock, limit=1)
    for key in (("anna", "a"), ("anna", "b"), ("ben", "a")):
        limiter.check(key)

    limiter.reset_where(lambda key: isinstance(key, tuple) and key[0] == "anna")

    assert len(limiter) == 1
    with pytest.raises(TooManyAttemptsError):
        limiter.check(("ben", "a"))


def test_old_keys_are_dropped(clock: Clock) -> None:
    limiter = AttemptLimiter(clock)
    for number in range(50):
        limiter.check(number)
    clock.advance(minutes=15)

    limiter.check("new")

    assert len(limiter) == 1


def test_a_clock_that_is_set_back_locks_nobody_out(clock: Clock) -> None:
    limiter = AttemptLimiter(clock, limit=1)
    limiter.check("key")
    clock.advance(hours=-24)

    limiter.check("key")

    assert len(limiter) == 1


def test_the_number_of_keys_is_capped_oldest_out_first(clock: Clock) -> None:
    limiter = AttemptLimiter(clock, limit=1, max_keys=2)
    limiter.check("first")
    limiter.check("second")
    limiter.check("third")

    assert len(limiter) == 2
    with pytest.raises(TooManyAttemptsError):
        limiter.check("third")
    with pytest.raises(TooManyAttemptsError):
        limiter.check("second")
    limiter.check("first")  # forgotten


def test_a_key_in_use_outlives_an_older_one(clock: Clock) -> None:
    limiter = AttemptLimiter(clock, limit=2, max_keys=2)
    for key in ("used", "idle", "used", "new"):
        limiter.check(key)

    with pytest.raises(TooManyAttemptsError):
        limiter.check("used")


# Its use at the login


def test_the_eleventh_try_is_refused_even_with_the_right_password(
    service: AccountService, clock: Clock
) -> None:
    service.complete_setup("Anna", PASSWORD, None)
    fail(service, 10)

    with pytest.raises(TooManyAttemptsError) as caught:
        service.log_in("ANNA", PASSWORD, "a")
    assert 0 < caught.value.retry_after <= 900

    service.log_in("Anna", PASSWORD, "b")  # another client gets in, but frees only itself
    with pytest.raises(TooManyAttemptsError):
        service.log_in("Anna", PASSWORD, "a")

    clock.advance(minutes=15)
    service.log_in("Anna", PASSWORD, "a")


def test_a_success_resets_the_name_and_client(service: AccountService) -> None:
    service.complete_setup("Anna", PASSWORD, None)
    fail(service, 9)
    service.log_in("Anna", PASSWORD, "a")

    fail(service, 10)
    with pytest.raises(TooManyAttemptsError):
        service.log_in("Anna", PASSWORD, "a")


def test_one_name_over_all_clients(service: AccountService, clock: Clock) -> None:
    service.complete_setup("Anna", PASSWORD, None)
    service.create_user("Ben", "user")
    for number in range(99):
        fail(service, 1, client=str(number))
    service.log_in("Anna", PASSWORD, "right")  # a success is no failure and resets no other
    fail(service, 1, client="last")

    with pytest.raises(TooManyAttemptsError) as caught:
        service.log_in("Anna", PASSWORD, "new")
    assert caught.value.retry_after == 3600
    fail(service, 1, name="Ben")

    clock.advance(minutes=60)
    service.log_in("Anna", PASSWORD, "new")


def fail_with_invented_names(service: AccountService, times: int, client: str = "a") -> None:
    for number in range(times):
        fail(service, 1, name=f"nobody-{number}", client=client)


def test_failures_elsewhere_do_not_lock_out_where_the_user_logs_in(
    service: AccountService, clock: Clock, database: Database
) -> None:
    """Else anybody without an account could lock out the only admin, hour after hour."""
    service.complete_setup("Anna", PASSWORD, None, "home")
    service.create_user("Ben", "user")
    service.log_in("Anna", PASSWORD, "office")
    for number in range(100):
        fail(service, 1, client=str(number))

    for client in ("home", "office"):
        service.log_in("Anna", PASSWORD, client)
    for name, client in (("Anna", "new"), ("Anna", "1")):
        with pytest.raises(TooManyAttemptsError):
            service.log_in(name, PASSWORD, client)

    # There, too, nobody can go on guessing.
    fail(service, 10, client="home")
    with pytest.raises(TooManyAttemptsError):
        service.log_in("Anna", PASSWORD, "home")

    # It holds after a restart, for 90 days after the last login, and for the last 20 addresses.
    clock.advance(days=80)
    service.log_in("Anna", PASSWORD, "home")
    clock.advance(days=20)
    service.log_in("Anna", PASSWORD, "home")
    with database.read() as session:
        assert session.scalars(select(KnownClient.client)).all() == ["home"]
    for number in range(20):
        clock.advance(minutes=1)
        service.log_in("Anna", PASSWORD, f"train-{number}")
    with database.read() as session:
        known = set(session.scalars(select(KnownClient.client)))
    assert known == {f"train-{number}" for number in range(20)}


def test_one_client_over_all_names(service: AccountService, clock: Clock) -> None:
    service.complete_setup("Anna", PASSWORD, None)
    fail_with_invented_names(service, 49)
    service.log_in("Anna", PASSWORD, "a")  # a success is no failure and resets no other
    fail(service, 1, name="last")

    with pytest.raises(TooManyAttemptsError) as caught:
        service.log_in("Anna", PASSWORD, "a")
    assert caught.value.retry_after == 900
    service.log_in("Anna", PASSWORD, "b")

    clock.advance(minutes=15)
    service.log_in("Anna", PASSWORD, "a")


def test_tries_refused_by_the_client_limit_do_not_count_for_the_name(
    service: AccountService,
) -> None:
    service.complete_setup("Anna", PASSWORD, None)
    fail_with_invented_names(service, 50)
    for _ in range(100):
        with pytest.raises(TooManyAttemptsError):
            service.log_in("Anna", WRONG, "a")

    service.log_in("Anna", PASSWORD, "b")


def test_tries_refused_by_the_name_limit_do_not_count_for_the_client(
    service: AccountService, clock: Clock
) -> None:
    service.complete_setup("Anna", PASSWORD, None)
    for number in range(100):
        fail(service, 1, client=str(number))
    clock.advance(minutes=50)
    for _ in range(10):
        with pytest.raises(TooManyAttemptsError):
            service.log_in("Anna", PASSWORD, "right")
    clock.advance(minutes=10)

    service.log_in("Anna", PASSWORD, "right")


def test_refused_tries_of_one_client_do_not_lock_the_name(service: AccountService) -> None:
    service.complete_setup("Anna", PASSWORD, None)
    fail(service, 10)
    for _ in range(100):
        with pytest.raises(TooManyAttemptsError):
            service.log_in("Anna", WRONG, "a")

    service.log_in("Anna", PASSWORD, "b")


def test_parallel_logins_cannot_pass_the_limit(service: AccountService) -> None:
    service.complete_setup("Anna", PASSWORD, None)

    results = in_parallel([lambda: service.log_in("Anna", WRONG, "a")] * 25)

    assert sum(isinstance(result, LoginFailedError) for result in results) == 10
    assert sum(isinstance(result, TooManyAttemptsError) for result in results) == 15


def test_a_failure_of_the_service_is_no_failed_login(
    service: AccountService, monkeypatch: pytest.MonkeyPatch
) -> None:
    service.complete_setup("Anna", PASSWORD, None)

    def broken(_stored: str | None, _raw: str) -> bool:
        raise MemoryError

    with monkeypatch.context() as patch:
        patch.setattr(passwords, "verify_password", broken)
        for _ in range(11):
            with pytest.raises(MemoryError):
                service.log_in("Anna", PASSWORD, "a")

    service.log_in("Anna", PASSWORD, "a")


def test_wrong_setup_codes_are_limited_over_all_visitors(
    make_service: MakeService, clock: Clock
) -> None:
    service = make_service(setup_code="open sesame")
    for _ in range(10):
        with pytest.raises(SetupCodeError):
            service.complete_setup("Anna", PASSWORD, "guess")

    with pytest.raises(TooManyAttemptsError):
        service.complete_setup("Anna", PASSWORD, "open sesame")

    clock.advance(minutes=15)
    service.complete_setup("Anna", PASSWORD, "open sesame")


# A new start password


def test_a_password_reset_lifts_the_login_limits_of_this_name(service: AccountService) -> None:
    service.complete_setup("Anna", PASSWORD, None)
    ben, _ = service.create_user("Ben", "user")
    for client in "abcdefghij":  # 10 x 10: each client and the name are at their limit
        fail(service, 10, client=client)
    fail(service, 10, name="Ben")

    start = service.reset_password(1)

    for client in "ab":
        service.log_in("Anna", start, client)
    with pytest.raises(TooManyAttemptsError):
        service.log_in(ben.name, PASSWORD, "a")


# The change of the own password


def fail_change(service: AccountService, times: int, user_id: int = 1) -> None:
    for _ in range(times):
        with pytest.raises(LoginFailedError):
            service.change_password(user_id, WRONG, NEW)


def test_wrong_current_passwords_are_limited(service: AccountService, clock: Clock) -> None:
    service.complete_setup("Anna", PASSWORD, None)
    ben, start = service.create_user("Ben", "user")
    fail_change(service, 10)

    with pytest.raises(TooManyAttemptsError) as caught:
        service.change_password(1, PASSWORD, NEW)
    assert caught.value.retry_after == 900
    assert service.log_in("Anna", PASSWORD, "a")
    assert service.change_password(ben.id, start, NEW)  # another user is not affected

    clock.advance(minutes=15)
    assert service.change_password(1, PASSWORD, NEW)


def test_a_successful_change_resets_the_count(service: AccountService) -> None:
    service.complete_setup("Anna", PASSWORD, None)
    fail_change(service, 9)
    service.change_password(1, PASSWORD, NEW)

    fail_change(service, 10)
    with pytest.raises(TooManyAttemptsError):
        service.change_password(1, NEW, PASSWORD)


def test_a_password_reset_lifts_the_limit_on_changes(service: AccountService) -> None:
    """The user has to replace the start password at once."""
    service.complete_setup("Anna", PASSWORD, None)
    fail_change(service, 10)

    assert service.change_password(1, service.reset_password(1), NEW)


def test_a_refused_new_password_is_no_attempt(service: AccountService) -> None:
    service.complete_setup("Anna", PASSWORD, None)
    for _ in range(11):
        with pytest.raises(PasswordUnchangedError):
            service.change_password(1, PASSWORD, PASSWORD)

    assert service.change_password(1, PASSWORD, NEW)


def test_waiting_in_vain_for_a_hashing_slot_is_no_attempt(
    make_service: MakeService, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = make_service(setup_code="open sesame")

    def busy(*_: object) -> bool:
        raise BusyError

    with monkeypatch.context() as patch:
        patch.setattr(passwords, "hash_password", busy)
        patch.setattr(passwords, "verify_password", busy)
        for _ in range(11):
            with pytest.raises(BusyError):
                service.complete_setup("Anna", PASSWORD, "open sesame")
    service.complete_setup("Anna", PASSWORD, "open sesame")
    with monkeypatch.context() as patch:
        patch.setattr(passwords, "verify_password", busy)
        for _ in range(11):
            with pytest.raises(BusyError):
                service.log_in("Anna", PASSWORD, "a")
            with pytest.raises(BusyError):
                service.change_password(1, PASSWORD, NEW)

    assert service.log_in("Anna", PASSWORD, "a")
    assert service.change_password(1, PASSWORD, NEW)
