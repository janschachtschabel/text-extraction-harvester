import json
from functools import partial
from pathlib import Path

import pytest
from pydantic import SecretStr

from conftest import Clock, MakeService, in_parallel
from harvester.accounts import passwords
from harvester.accounts.errors import (
    LoginFailedError,
    NameInvalidError,
    PasswordRuleError,
    SetupClosedError,
    SetupCodeError,
)
from harvester.accounts.models import User
from harvester.accounts.service import AccountService
from harvester.app import create_public_app
from harvester.db import Database
from harvester.logging import configure_logging
from harvester.secrets import SecretBox
from harvester.settings import Settings

PASSWORD = "correct horse"  # noqa: S105


def test_the_first_visitor_becomes_admin_and_is_logged_in(service: AccountService) -> None:
    assert service.setup_state() == "open"

    token = service.complete_setup("Anna", PASSWORD, None)

    admin = service.user_for(token)
    assert admin is not None
    assert (admin.name, admin.role, admin.active) == ("Anna", "admin", True)
    assert not admin.must_change_password
    assert service.log_in("anna", PASSWORD, "client")


def test_the_setup_expires(make_service: MakeService, clock: Clock) -> None:
    service = make_service()
    clock.advance(minutes=59)
    assert service.setup_state() == "open"
    clock.advance(minutes=2)

    assert service.setup_state() == "expired"
    with pytest.raises(SetupClosedError):
        service.complete_setup("Anna", PASSWORD, None)
    assert service.list_users() == []
    assert make_service().setup_state() == "open"  # after a restart


def test_the_setup_closes_for_good(
    service: AccountService, make_service: MakeService, database: Database
) -> None:
    service.complete_setup("Anna", PASSWORD, None)
    with database.write() as session:
        user = session.get(User, 1)
        assert user is not None
        user.active = False

    for one in (service, make_service()):
        assert one.setup_state() == "closed"
        with pytest.raises(SetupClosedError):
            one.complete_setup("Ben", PASSWORD, None)


def test_the_setup_code(make_service: MakeService) -> None:
    service = make_service(setup_code="öffne dich")
    for wrong in (None, "", "offne dich", "\ud800"):
        with pytest.raises(SetupCodeError):
            service.complete_setup("Anna", PASSWORD, wrong)
    assert service.setup_state() == "open"

    assert service.complete_setup("Anna", PASSWORD, " öffne dich\n")


def test_a_bad_name_or_password_leaves_the_setup_open(service: AccountService) -> None:
    with pytest.raises(NameInvalidError):
        service.complete_setup("An na", PASSWORD, None)
    with pytest.raises(PasswordRuleError):
        service.complete_setup("Anna", "short", None)

    assert service.setup_state() == "open"


def test_eight_visitors_at_the_same_moment_make_one_admin(service: AccountService) -> None:
    results = in_parallel(
        [partial(service.complete_setup, f"visitor{n}", PASSWORD, None) for n in range(8)]
    )

    assert sum(isinstance(result, SetupClosedError) for result in results) == 7
    (token,) = [result for result in results if isinstance(result, str)]
    (admin,) = service.list_users()
    assert service.user_for(token) == admin


def test_the_setup_is_checked_again_after_the_hashing(
    service: AccountService, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window ends, or another visitor is faster, while the password is hashed."""
    original = passwords.hash_password

    def slow(raw: str) -> str:
        clock.advance(minutes=61)
        return original(raw)

    monkeypatch.setattr(passwords, "hash_password", slow)

    with pytest.raises(SetupClosedError):
        service.complete_setup("Anna", PASSWORD, None)
    assert service.list_users() == []


def test_no_secret_is_logged(make_service: MakeService, capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("DEBUG", "json")
    service = make_service(setup_code="open sesame")
    with pytest.raises(SetupCodeError):
        service.complete_setup("Anna", PASSWORD, "wrong-guess")
    token = service.complete_setup("Anna", PASSWORD, "open sesame")
    _, start = service.create_user("Ben", "user")
    # People type their password into the field of the name.
    with pytest.raises(LoginFailedError) as caught:
        service.log_in("my-secret-as-name", PASSWORD, "client")
    changed = service.change_password(1, PASSWORD, "another horse")
    second_start = service.reset_password(2)

    out = capsys.readouterr().out
    events = [json.loads(line)["event"] for line in out.splitlines()]
    assert {"setup_completed", "login_failed", "password_reset"} <= set(events)
    seen = out + repr(service) + repr(caught.value) + repr(service.list_users())
    for secret in (
        *(PASSWORD, "open sesame", "wrong-guess", "my-secret-as-name", "another horse"),
        *(token, start, changed, second_start, "$argon2"),
    ):
        assert secret not in seen


def test_the_app_builds_the_service_from_the_settings(
    database: Database, secrets: SecretBox, tmp_path: Path, clock: Clock, fast_hashing: None
) -> None:
    settings = Settings(
        data_dir=tmp_path,
        setup_code=SecretStr("open sesame"),
        setup_window_minutes=5,
        session_days=1,
    )
    app = create_public_app(settings, database, secrets, now=clock)
    service = app.state.accounts
    assert isinstance(service, AccountService)

    with pytest.raises(SetupCodeError):
        service.complete_setup("Anna", PASSWORD, None)
    clock.advance(minutes=5)
    assert service.setup_state() == "expired"
    app = create_public_app(settings, database, secrets, now=clock)
    token = app.state.accounts.complete_setup("Anna", PASSWORD, "open sesame")
    clock.advance(hours=23)
    assert app.state.accounts.user_for(token)
    clock.advance(hours=1)
    assert app.state.accounts.user_for(token) is None
