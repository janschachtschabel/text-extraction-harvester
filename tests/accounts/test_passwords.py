import re
import threading
import time

import pytest
from argon2 import PasswordHasher

from conftest import in_parallel
from harvester.accounts import passwords
from harvester.accounts.errors import AccountError, BusyError, PasswordRuleError
from speed import WAIT


def test_a_password_matches_only_its_own_hash() -> None:
    stored = passwords.hash_password("correct horse")

    assert stored.startswith("$argon2id$v=19$m=65536,")
    assert passwords.verify_password(stored, "correct horse")
    assert not passwords.verify_password(stored, "correct house")
    assert passwords.hash_password("correct horse") != stored  # salted


def test_text_that_utf_8_cannot_encode_is_a_password_like_any_other() -> None:
    """An encoding error would carry the whole password into a log."""
    stored = passwords.hash_password("lone \ud800 surrogate")

    assert passwords.verify_password(stored, "lone \ud800 surrogate")
    assert not passwords.verify_password(stored, "lone \ud801 surrogate")


def test_without_a_hash_a_fixed_one_is_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unknown name must take as long as a wrong password."""
    seen: list[str] = []

    class Recorder(PasswordHasher):
        def verify(self, hash: str | bytes, password: str | bytes) -> bool:  # type: ignore[override]
            seen.append(str(hash))
            return True  # even a match is no login

    monkeypatch.setattr(passwords, "_HASHER", Recorder())

    assert not passwords.verify_password(None, "anything")
    (fixed,) = seen
    assert not passwords.needs_rehash(fixed)  # same cost as a real one


def test_needs_rehash_after_a_change_of_the_parameters() -> None:
    assert not passwords.needs_rehash(passwords.hash_password("correct horse"))
    assert passwords.needs_rehash(PasswordHasher(memory_cost=1024).hash("correct horse"))


@pytest.mark.parametrize("raw", ["ä" * 10, "x" * 256])
def test_allowed_lengths(raw: str) -> None:
    passwords.check_password_rules(raw)


@pytest.mark.parametrize("raw", ["", "ä" * 9, "x" * 257])
def test_refused_lengths(raw: str) -> None:
    with pytest.raises(PasswordRuleError) as caught:
        passwords.check_password_rules(raw)
    assert isinstance(caught.value, AccountError)
    assert not raw or raw not in repr(caught.value)


def test_start_passwords() -> None:
    group = "[abcdefghjkmnpqrstuvwxyz23456789]{4}"
    made = {passwords.new_start_password() for _ in range(100)}

    assert len(made) == 100
    assert all(re.fullmatch(rf"{group}-{group}-{group}-{group}", one) for one in made)


def test_at_most_two_run_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    lock = threading.Lock()
    running = 0
    most = 0

    class Counting:
        def _work(self) -> None:
            nonlocal running, most
            with lock:
                running += 1
                most = max(most, running)
            time.sleep(0.05)
            with lock:
                running -= 1

        def hash(self, _password: bytes) -> str:
            self._work()
            return "hash"

        def verify(self, _hash: str, _password: bytes) -> bool:
            self._work()
            return True

    monkeypatch.setattr(passwords, "_HASHER", Counting())

    results = in_parallel(
        [lambda: passwords.hash_password("x")] * 3
        + [lambda: passwords.verify_password("hash", "x")] * 3
    )

    assert results == ["hash"] * 3 + [True] * 3
    assert most == 2


def test_the_wait_for_a_slot_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    assert passwords.SLOT_WAIT_SECONDS == 15
    monkeypatch.setattr(passwords, "SLOT_WAIT_SECONDS", 0.05)
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(passwords, "_SLOTS", slots)

    with slots:
        for call in (
            lambda: passwords.hash_password("x"),
            lambda: passwords.verify_password(None, "x"),
        ):
            with pytest.raises(BusyError) as caught:
                call()
            assert isinstance(caught.value, AccountError)

    assert not passwords.verify_password(None, "x")
    assert slots.acquire(blocking=False)  # each slot was given back, none twice


def test_only_eight_wait_for_a_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each waiting request holds a thread of the server, so a flood must not queue up."""
    finish = threading.Event()

    class Slow:
        def verify(self, _hash: str, _password: bytes) -> bool:
            assert finish.wait(WAIT)
            return True

    monkeypatch.setattr(passwords, "_HASHER", Slow())
    refused = threading.Semaphore(0)

    def call() -> bool:
        try:
            return passwords.verify_password("hash", "x")
        except BusyError:
            refused.release()
            raise

    def finish_after_the_refusals() -> None:
        for _ in range(5):
            assert refused.acquire(timeout=WAIT), "a call waits that should be refused at once"
        finish.set()

    try:
        results = in_parallel([call] * 15 + [finish_after_the_refusals])
    finally:
        finish.set()

    assert results[-1] is None
    assert sum(isinstance(one, BusyError) for one in results) == 5
    assert results.count(True) == 10
    assert passwords.verify_password("hash", "x")  # every place was given back
