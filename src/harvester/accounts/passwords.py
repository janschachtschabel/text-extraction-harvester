"""Passwords: Argon2id hashes, the rule for new ones and generated start passwords."""

import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from argon2.profiles import RFC_9106_LOW_MEMORY

from harvester.accounts.errors import BusyError, PasswordRuleError

MIN_LENGTH = 10
MAX_LENGTH = 256

_HASHER = PasswordHasher.from_parameters(RFC_9106_LOW_MEMORY)
# What an unknown name is verified against, so it takes as long as a wrong password. It is the
# hash of a random text nobody knows; a test keeps its parameters equal to those of `_HASHER`.
_DUMMY_HASH = (
    "$argon2id$v=19$m=65536,t=3,p=4$hkP88QV6mDIv5iqHJ5SRSA"
    "$CaoCHqLWi0sJu/i1AMu94jD0b/YBr3SOIt0D1tys0p0"
)
# One run takes 64 MiB. Without a bound, many logins at once would exhaust a small server.
_SLOTS = threading.BoundedSemaphore(2)
# Each waiting request holds a thread of the server. So only 8 wait beside the 2 that run, and
# none longer than this; most threads stay free for the pages, also in a flood of logins.
_PLACES = threading.BoundedSemaphore(2 + 8)
SLOT_WAIT_SECONDS = 15.0

_START_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # without i, l, o, 0 and 1


@contextmanager
def _slot() -> Iterator[None]:
    """One of the hash operations allowed at the same time; ``BusyError`` when none gets free, at
    once when too many wait already."""
    if not _PLACES.acquire(blocking=False):
        raise BusyError
    try:
        if not _SLOTS.acquire(timeout=SLOT_WAIT_SECONDS):
            raise BusyError
        try:
            yield
        finally:
            _SLOTS.release()
    finally:
        _PLACES.release()


def _encode(raw: str) -> bytes:
    # A strict encoder would raise an error that holds the whole password.
    return raw.encode("utf-8", "surrogatepass")


def hash_password(raw: str) -> str:
    """The Argon2id hash of ``raw`` with a new salt. At most two hash operations run at once,
    ``BusyError`` after a long wait or when too many wait. Never call this inside a write
    transaction."""
    with _slot():
        return _HASHER.hash(_encode(raw))


def verify_password(stored: str | None, raw: str) -> bool:
    """Whether ``raw`` is the password of the hash ``stored``. Without a hash (unknown user) it
    does the same work and answers False. Shares the bound of `hash_password`."""
    with _slot():
        try:
            _HASHER.verify(_DUMMY_HASH if stored is None else stored, _encode(raw))
        except VerifyMismatchError:
            return False
    return stored is not None


def needs_rehash(stored: str) -> bool:
    """Whether ``stored`` was made with other parameters than those in use today."""
    return _HASHER.check_needs_rehash(stored)


def check_password_rules(raw: str) -> None:
    """Raise ``PasswordRuleError`` unless ``raw`` has 10 to 256 characters."""
    if not MIN_LENGTH <= len(raw) <= MAX_LENGTH:
        raise PasswordRuleError(f"a password has {MIN_LENGTH} to {MAX_LENGTH} characters")


def new_start_password() -> str:
    """A random password that is easy to pass on, such as ``k7mw-p3xd-9hqa-tz4c``."""
    return "-".join("".join(secrets.choice(_START_ALPHABET) for _ in range(4)) for _ in range(4))
