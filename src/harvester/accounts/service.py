"""Accounts: the first setup, logins, sessions and the management of users.

Passwords are hashed before or after a write transaction, never inside one, since hashing is slow
and there is only one writer. What a decision was based on before the hashing is therefore
checked again inside the transaction.
"""

import hashlib
import hmac
import re
import secrets
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, cast

import structlog
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from harvester.accounts import passwords
from harvester.accounts.errors import (
    LastAdminError,
    LoginFailedError,
    NameInvalidError,
    NameTakenError,
    OwnAccountError,
    PasswordUnchangedError,
    SetupClosedError,
    SetupCodeError,
    StillActiveError,
    TooManyAttemptsError,
    UserNotFoundError,
)
from harvester.accounts.limits import AttemptLimiter
from harvester.accounts.models import KnownClient, LoginSession, User
from harvester.chat.models import Chat
from harvester.db import Database
from harvester.selection.models import Judgement
from harvester.sources.models import Source

type Role = Literal["admin", "user"]
type Language = Literal["de", "en"]
# open: the first visitor creates the main admin; expired: nobody did in time after the start;
# closed: a user exists.
type SetupState = Literal["open", "expired", "closed"]

_NAME = re.compile(r"[A-Za-z0-9ÄÖÜäöüß][A-Za-z0-9ÄÖÜäöüß._@-]{0,63}")
_SETUP_KEY = "setup"
_KNOWN_FOR = timedelta(days=90)  # after the last login from there
_MOST_KNOWN = 20  # addresses of one user; the newest stay

_log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class UserView:
    """What the rest of the application sees of a user."""

    id: int
    name: str
    role: Role
    language: Language | None  # None: not chosen yet
    active: bool
    must_change_password: bool
    created_at: datetime
    last_login_at: datetime | None


def _view(user: User) -> UserView:
    return UserView(
        id=user.id,
        name=user.name,
        role=cast(Role, user.role),
        language=cast(Language | None, user.language),
        active=user.active,
        must_change_password=user.must_change_password,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


def _name_key(name: str) -> str:
    """The form in which names are compared; ``NameInvalidError`` for a name nobody can have."""
    if not _NAME.fullmatch(name):
        raise NameInvalidError
    return name.casefold()


def _token_hash(token: str) -> str:
    # A cookie can hold anything; "surrogatepass" keeps the encoder from raising an error with it.
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def _user(session: Session, user_id: int) -> User:
    user = session.get(User, user_id)
    if user is None:
        raise UserNotFoundError
    return user


def _end_sessions(session: Session, user: User) -> None:
    session.execute(delete(LoginSession).where(LoginSession.user_id == user.id))


def _set_start_password(session: Session, user: User, password_hash: str) -> None:
    user.password_hash = password_hash
    user.must_change_password = True
    _end_sessions(session, user)


def _require_other_admin(session: Session, user: User) -> None:
    """Raise ``LastAdminError`` when ``user`` is the only active admin."""
    if not user.active or user.role != "admin":
        return
    others = select(User.id).where(User.active, User.role == "admin", User.id != user.id)
    if session.scalar(others.limit(1)) is None:
        raise LastAdminError


def recover_access(database: Database, name: str) -> str:
    """Give the user ``name`` a new start password, activate the account and end its sessions.
    For the command line, where a lost admin account is recovered."""
    try:
        name_key = _name_key(name)
    except NameInvalidError:
        raise UserNotFoundError from None
    start = passwords.new_start_password()
    password_hash = passwords.hash_password(start)
    with database.write() as session:
        user = session.scalar(select(User).where(User.name_key == name_key))
        if user is None:
            raise UserNotFoundError
        _set_start_password(session, user, password_hash)
        user.active = True
    return start


class AccountService:
    """All rules about accounts. Safe to use from several threads."""

    def __init__(
        self,
        database: Database,
        *,
        setup_code: str | None,
        setup_window: timedelta,
        session_lifetime: timedelta,
        started_at: datetime,
        now: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._setup_code = setup_code
        self._setup_ends_at = started_at + setup_window
        self._session_lifetime = session_lifetime
        self._now = now
        self._setup_attempts = AttemptLimiter(now, limit=10, window=timedelta(minutes=15))
        # Failed logins, by name and client, by client over all names, by name over all clients.
        self._pair_attempts = AttemptLimiter(now, limit=10, window=timedelta(minutes=15))
        self._client_attempts = AttemptLimiter(now, limit=50, window=timedelta(minutes=15))
        self._name_attempts = AttemptLimiter(now, limit=100, window=timedelta(minutes=60))
        # Wrong current passwords at a change of the own one, by user id.
        self._change_attempts = AttemptLimiter(now, limit=10, window=timedelta(minutes=15))

    # The first setup

    def setup_state(self) -> SetupState:
        with self._database.read() as session:
            return self._setup_state(session)

    def _setup_state(self, session: Session) -> SetupState:
        if session.scalar(select(User.id).limit(1)) is not None:
            return "closed"
        return "open" if self._now() < self._setup_ends_at else "expired"

    def complete_setup(
        self, name: str, password: str, code: str | None, client: str | None = None
    ) -> str:
        """Create the main admin, log in and return the session token. Any refusal but
        ``SetupClosedError`` leaves the setup open. ``client``: as in `log_in`."""
        if self.setup_state() != "open":
            raise SetupClosedError
        self._check_setup_code(code)
        name_key = _name_key(name)
        passwords.check_password_rules(password)
        password_hash = passwords.hash_password(password)
        with self._database.write() as session:
            if self._setup_state(session) != "open":  # another visitor was faster
                raise SetupClosedError
            user = User(
                name=name,
                name_key=name_key,
                password_hash=password_hash,
                role="admin",
                created_at=self._now(),
            )
            session.add(user)
            session.flush()
            token = self._start_session(session, user)
            user.last_login_at = self._now()
            if client is not None:
                self._remember_client(session, user, client)
        _log.info("setup_completed", user_id=user.id)
        return token

    def _check_setup_code(self, code: str | None) -> None:
        if self._setup_code is None:
            return
        try:
            attempt = self._setup_attempts.check(_SETUP_KEY)
        except TooManyAttemptsError:
            _log.warning("setup_attempts_limited")
            raise
        given = (code or "").strip().encode("utf-8", "surrogatepass")
        if not hmac.compare_digest(given, self._setup_code.encode("utf-8", "surrogatepass")):
            _log.warning("setup_code_wrong")
            raise SetupCodeError
        self._setup_attempts.release(_SETUP_KEY, attempt)

    # Logins and sessions

    def log_in(self, name: str, password: str, client: str) -> str:
        """Start a session and return its token. ``client`` is the address of the visitor, for
        the limit on failed logins. Those from elsewhere do not count for an address from which
        this user has logged in lately: else anybody could lock out everybody by name."""
        try:
            key = _name_key(name)
        except NameInvalidError:
            key = ""  # nobody's name; it takes the same way as an unknown one
        with self._counted_attempt(key, client):
            while True:
                token = self._try_log_in(key, password, client)
                if token is not None:
                    return token

    def _try_log_in(self, key: str, password: str, client: str) -> str | None:
        """The token, or None when the stored hash was replaced during the verification: then
        the password has to be verified against the new one."""
        with self._database.read() as session:
            user = session.scalar(select(User).where(User.name_key == key))
        verified = user.password_hash if user is not None else None
        matches = passwords.verify_password(verified, password)
        if user is None or verified is None or not matches or not user.active:
            _log.warning("login_failed", user_id=None if user is None else user.id)
            raise LoginFailedError
        renewed = passwords.hash_password(password) if passwords.needs_rehash(verified) else None
        with self._database.write() as session:
            current = session.get(User, user.id)
            if current is None or not current.active:
                _log.warning("login_failed", user_id=user.id)
                raise LoginFailedError
            if current.password_hash != verified:
                return None
            if renewed is not None:
                current.password_hash = renewed
            current.last_login_at = self._now()
            self._remember_client(session, current, client)
            return self._start_session(session, current)

    def _remember_client(self, session: Session, user: User, client: str) -> None:
        now = self._now()
        known = session.get(KnownClient, (user.id, client))
        if known is None:
            session.add(KnownClient(user_id=user.id, client=client, last_login_at=now))
        else:
            known.last_login_at = now
        session.flush()
        session.execute(delete(KnownClient).where(KnownClient.last_login_at <= now - _KNOWN_FOR))
        mine = select(KnownClient).where(KnownClient.user_id == user.id)
        newest = mine.order_by(KnownClient.last_login_at.desc(), KnownClient.client)
        for old in session.scalars(newest.offset(_MOST_KNOWN)).all():
            session.delete(old)

    def _knows(self, key: str, client: str) -> bool:
        query = (
            select(KnownClient.client)
            .join(User, User.id == KnownClient.user_id)
            .where(
                User.name_key == key,
                KnownClient.client == client,
                KnownClient.last_login_at > self._now() - _KNOWN_FOR,
            )
        )
        with self._database.read() as session:
            return session.scalar(query) is not None

    @contextmanager
    def _counted_attempt(self, key: str, client: str) -> Iterator[None]:
        """Count a login attempt before it runs. Only ``LoginFailedError`` stays counted."""
        pair = (key, client)
        counted: list[tuple[AttemptLimiter, Hashable, datetime]] = []

        def take_back() -> None:
            for limiter, limited, moment in counted:
                limiter.release(limited, moment)

        limits: list[tuple[AttemptLimiter, Hashable]] = [
            (self._pair_attempts, pair),
            (self._client_attempts, client),
        ]
        if not self._knows(key, client):
            limits.append((self._name_attempts, key))
        try:
            for limiter, limited in limits:
                counted.append((limiter, limited, limiter.check(limited)))
        except TooManyAttemptsError:
            take_back()
            _log.warning("login_attempts_limited")
            raise
        try:
            yield
        except LoginFailedError:
            raise
        except BaseException:  # our own fault, not a wrong password
            take_back()
            raise
        take_back()
        # Only here: the others also count failures with other names or from other clients.
        self._pair_attempts.reset(pair)

    def _start_session(self, session: Session, user: User) -> str:
        """Add a session of ``user`` and return its token; expired sessions of all go."""
        now = self._now()
        session.execute(delete(LoginSession).where(LoginSession.expires_at <= now))
        token = secrets.token_urlsafe(32)
        session.add(
            LoginSession(
                token_hash=_token_hash(token),
                user_id=user.id,
                created_at=now,
                expires_at=now + self._session_lifetime,
            )
        )
        return token

    def log_out(self, token: str) -> None:
        """End the session of ``token``; an unknown token is ignored."""
        with self._database.write() as session:
            session.execute(
                delete(LoginSession).where(LoginSession.token_hash == _token_hash(token))
            )

    def user_for(self, token: str) -> UserView | None:
        """The user logged in with ``token``, or None."""
        with self._database.read() as session:
            user = session.scalar(
                select(User)
                .join(LoginSession, LoginSession.user_id == User.id)
                .where(
                    LoginSession.token_hash == _token_hash(token),
                    LoginSession.expires_at > self._now(),
                    User.active,
                )
            )
        return None if user is None else _view(user)

    # The own account

    def change_password(self, user_id: int, current: str, new: str) -> str:
        """Set a new password, end all sessions of the user and return the token of a new one.
        A wrong ``current`` raises ``LoginFailedError`` and changes nothing; too many of them
        raise ``TooManyAttemptsError``, since a stolen session must not allow to guess."""
        passwords.check_password_rules(new)
        if new == current:
            raise PasswordUnchangedError
        try:
            attempt = self._change_attempts.check(user_id)
        except TooManyAttemptsError:
            _log.warning("password_change_limited", user_id=user_id)
            raise
        try:
            while True:
                token = self._try_change_password(user_id, current, new)
                if token is not None:
                    break
        except LoginFailedError:
            _log.warning("password_change_failed", user_id=user_id)
            raise
        except BaseException:  # our own fault, not a wrong password
            self._change_attempts.release(user_id, attempt)
            raise
        self._change_attempts.reset(user_id)
        return token

    def _try_change_password(self, user_id: int, current: str, new: str) -> str | None:
        """The token, or None as in `_try_log_in`."""
        with self._database.read() as session:
            verified = _user(session, user_id).password_hash
        if not passwords.verify_password(verified, current):
            raise LoginFailedError
        password_hash = passwords.hash_password(new)
        with self._database.write() as session:
            user = _user(session, user_id)
            if not user.active:
                raise LoginFailedError
            if user.password_hash != verified:
                return None
            user.password_hash = password_hash
            user.must_change_password = False
            _end_sessions(session, user)
            token = self._start_session(session, user)
        _log.info("password_changed", user_id=user_id)
        return token

    def set_language(self, user_id: int, language: Language) -> None:
        with self._database.write() as session:
            _user(session, user_id).language = language

    # The management of users. That the caller is an admin is checked by the caller.

    def list_users(self) -> list[UserView]:
        """All users, by name."""
        with self._database.read() as session:
            return [_view(user) for user in session.scalars(select(User).order_by(User.name_key))]

    def create_user(self, name: str, role: Role) -> tuple[UserView, str]:
        """Create an active user; returns it with its start password, which is shown only now."""
        name_key = _name_key(name)
        start = passwords.new_start_password()
        password_hash = passwords.hash_password(start)
        with self._database.write() as session:
            if session.scalar(select(User.id).where(User.name_key == name_key)) is not None:
                raise NameTakenError
            user = User(
                name=name,
                name_key=name_key,
                password_hash=password_hash,
                role=role,
                must_change_password=True,
                created_at=self._now(),
            )
            session.add(user)
        _log.info("user_created", user_id=user.id, role=role)
        return _view(user), start

    def reset_password(self, user_id: int) -> str:
        """Set and return a new start password; all sessions of the user end, and the limits on
        failed attempts of this user are lifted, so the new password works at once (except from a
        client that is limited over all names)."""
        start = passwords.new_start_password()
        password_hash = passwords.hash_password(start)
        with self._database.write() as session:
            user = _user(session, user_id)
            _set_start_password(session, user, password_hash)
        name_key = user.name_key
        self._pair_attempts.reset_where(lambda key: isinstance(key, tuple) and key[0] == name_key)
        self._name_attempts.reset(name_key)
        self._change_attempts.reset(user_id)
        _log.info("password_reset", user_id=user_id)
        return start

    def set_role(self, user_id: int, role: Role) -> None:
        """Change the role; the last active admin keeps it (``LastAdminError``)."""
        with self._database.write() as session:
            user = _user(session, user_id)
            if role != "admin":
                _require_other_admin(session, user)
            user.role = role
        _log.info("user_role_set", user_id=user_id, role=role)

    def set_active(self, user_id: int, active: bool) -> None:
        """Activate or deactivate a user. A deactivation ends all sessions; the last active admin
        stays active (``LastAdminError``)."""
        with self._database.write() as session:
            user = _user(session, user_id)
            if not active:
                _require_other_admin(session, user)
                _end_sessions(session, user)
            user.active = active
        _log.info("user_active_set", user_id=user_id, active=active)

    def remove_user(self, user_id: int, by: int) -> None:
        """Remove a deactivated user with the chats and the open cards in them. What the user has
        made for all stays, without a name, and so do the schedules. Raises ``LastAdminError``,
        ``OwnAccountError`` or ``StillActiveError``."""
        with self._database.write() as session:
            user = _user(session, user_id)
            _require_other_admin(session, user)
            if user.id == by:
                raise OwnAccountError
            if user.active:
                raise StillActiveError
            chats = select(Chat.id).where(Chat.user_id == user_id).scalar_subquery()
            for change in (
                # The only column that no rule of the database empties.
                update(Source).where(Source.schedule_by == user_id).values(schedule_by=None),
                # Without its chat a judgement would end in a card for the whole team.
                update(Judgement)
                .where(Judgement.chat_id.in_(chats), Judgement.finished_at.is_(None))
                .values(state="cancelled", finished_at=self._now()),
                delete(User).where(User.id == user_id),
            ):
                session.execute(change, execution_options={"synchronize_session": False})
        self._change_attempts.reset(user_id)  # a new user may get the same id
        _log.info("user_removed", user_id=user_id, by=by)
