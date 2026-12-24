"""Encryption of the keys that the harvester keeps for other services.

The key file ``secret.key`` lies beside the database. It is made on the first start and belongs
to the encrypted values from then on: without it nobody can read them, so a backup holds both.
"""

import os
import tempfile
from pathlib import Path
from typing import Final, Self

from cryptography.fernet import Fernet, InvalidToken

KEY_FILE: Final = "secret.key"
_RESTORE: Final = "Restore a backup with: harvester-admin restore FILE"


class SecretKeyError(Exception):
    """The key file is missing, damaged or not readable; the text names it."""


class SecretUnreadableError(Exception):
    """The value was changed, or encrypted with another key file."""

    def __init__(self) -> None:
        super().__init__("a stored key cannot be decrypted with the secret key of this harvester")


def is_key(content: bytes) -> bool:
    """Whether ``content`` is that of a key file."""
    try:
        Fernet(content)
    except ValueError:
        return False
    return True


def _create(path: Path) -> None:
    """Write a new key to ``path`` unless a file is there. It appears whole or not at all, and of
    several processes at the same time one wins."""
    # mkstemp: readable only for the owner.
    handle, name = tempfile.mkstemp(prefix=f".{KEY_FILE}-", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(Fernet.generate_key())
            file.flush()
            os.fsync(file.fileno())
        try:
            os.link(name, path)
        except FileExistsError:
            return  # the other one's key counts
    finally:
        os.unlink(name)


class SecretBox:
    """Encrypts and decrypts with the key file of one data folder. Safe to use from threads."""

    def __init__(self, key: bytes) -> None:
        self._fernet = Fernet(key)

    @classmethod
    def open(cls, data_dir: Path, *, may_create: bool = True) -> Self:
        """The box of ``data_dir``. A missing key file is created; pass ``may_create=False``
        when encrypted values exist, since a new key could not read them."""
        path = data_dir / KEY_FILE
        try:
            if may_create and not path.exists():
                _create(path)
            content = path.read_bytes()
        except FileNotFoundError:
            raise SecretKeyError(
                f"the file {path} is missing, and the stored keys cannot be read without it. "
                f"{_RESTORE}"
            ) from None
        except OSError as error:
            raise SecretKeyError(f"{path}: {error.strerror}") from None
        if not is_key(content):
            raise SecretKeyError(f"the file {path} is damaged. {_RESTORE}")
        return cls(content)

    def seal(self, raw: str) -> str:
        return self._fernet.encrypt(raw.encode()).decode()

    def reveal(self, sealed: str) -> str:
        """The value that was sealed, or ``SecretUnreadableError``."""
        try:
            return self._fernet.decrypt(sealed.encode()).decode()
        except InvalidToken:
            raise SecretUnreadableError from None
