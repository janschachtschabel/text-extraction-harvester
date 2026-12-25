"""The database: SQLite in WAL mode behind SQLAlchemy, one writer at a time, in the order in which
they come.

The driver's own transaction handling is off (``isolation_level = None``); the engine's events
send ``BEGIN`` themselves, or ``BEGIN IMMEDIATE`` for a writing transaction. A writer thus holds
the write lock before it reads, so what it read is still true when it writes.
"""

import contextlib
import fcntl
import os
import re
import sqlite3
import tempfile
import threading
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import (
    ColumnElement,
    Connection,
    DateTime,
    Dialect,
    Engine,
    Float,
    MetaData,
    create_engine,
    event,
    func,
    or_,
)
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, InstrumentedAttribute, Session
from sqlalchemy.types import TypeDecorator

from harvester.settings import ConfigError

_LOCK_FILE = "harvester.lock"
# How long a writer waits for those before it. The longest of them takes some 6 s, and a slow
# server a few times that; beyond this something hangs.
WRITE_WAIT_SECONDS = 60.0
_LOCKED = frozenset({sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})
_PRAGMAS = (
    # First, since the switch to WAL may have to wait for a lock. It is only about other processes,
    # such as `harvester-admin`: within this one the writers wait for their turn (`_Turns`).
    "PRAGMA busy_timeout=15000",
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA foreign_keys=ON",
    # KiB per connection, and up to 15 are open. The system keeps the file in memory as well, so
    # more brings no speed here, but took 250 MB of a server with 1 GB.
    "PRAGMA cache_size=-8000",
)


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """The base of all models. Every constraint gets a name, so a migration can change it."""

    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class UtcDateTime(TypeDecorator[datetime]):
    """A moment, stored in UTC and returned with its time zone; a naive value is refused."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError("a datetime without a time zone cannot be stored")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class Usd(TypeDecorator[Decimal]):
    """An amount in US dollars. SQLite has no decimal numbers: it adds up floating-point ones,
    whose error is far below what a token costs."""

    impl = Float
    cache_ok = True

    def process_bind_param(self, value: Decimal | None, dialect: Dialect) -> float | None:
        return None if value is None else float(value)

    def process_result_value(self, value: float | None, dialect: Dialect) -> Decimal | None:
        return None if value is None else Decimal(repr(value))


def prepare_data_dir(folder: Path) -> None:
    """Create ``DATA_DIR`` when it is missing; a ``ConfigError`` names it when it is unusable."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder):
            pass
    except OSError as error:
        raise ConfigError(
            f"DATA_DIR {folder}: the folder cannot be created or written to ({error.strerror})"
        ) from None


class DataDirInUseError(Exception):
    """A running harvester uses the data folder; the text names it."""

    def __init__(self, folder: Path) -> None:
        super().__init__(f"a running harvester uses the data folder {folder}; stop it first")


@contextmanager
def hold_data_dir(folder: Path) -> Iterator[None]:
    """Be the only process that serves or replaces the data in ``folder``. The system ends the
    hold with the process, also after a crash; the empty lock file stays."""
    path = folder / _LOCK_FILE
    try:
        handle = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as error:  # for example a file that root has made
        raise ConfigError(f"{path}: the file cannot be opened ({error.strerror})") from None
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DataDirInUseError(folder) from None
        except OSError as error:
            raise ConfigError(f"{path}: the file cannot be locked ({error.strerror})") from None
        yield
    finally:
        os.close(handle)


def create_db_engine(path: Path) -> Engine:
    """An engine on the SQLite file ``path``; the file is created on the first connection."""
    # `hide_parameters`: the text of a database error reaches the log, password hashes must not.
    engine = create_engine(URL.create("sqlite", database=str(path)), hide_parameters=True)

    @event.listens_for(engine, "connect")
    def on_connect(connection: Any, _record: object) -> None:
        connection.isolation_level = None
        for pragma in _PRAGMAS:
            connection.execute(pragma)
        connection.create_function("casefold", 1, _casefold, deterministic=True)

    @event.listens_for(engine, "begin")
    def on_begin(connection: Connection) -> None:
        immediate = connection.get_execution_options().get("immediate", False)
        connection.exec_driver_sql("BEGIN IMMEDIATE" if immediate else "BEGIN")

    return engine


def _casefold(value: str | None) -> str | None:
    return None if value is None else value.casefold()


def contains(
    column: ColumnElement[Any] | InstrumentedAttribute[Any], text: str
) -> ColumnElement[bool]:
    """Whether ``text`` stands somewhere in the column, as it is and in whatever case. SQLite's
    own functions know only the case of the letters A to Z."""
    return func.instr(func.casefold(column), text.casefold()) > 0


def in_address(
    column: ColumnElement[Any] | InstrumentedAttribute[Any], text: str
) -> ColumnElement[bool]:
    """`contains` for an address: the pages show "über" where it says ``%C3%BCber``."""
    if text.isascii():
        return contains(column, text)
    # The case of an encoded letter is out of the database's sight, so the usual ones are tried.
    spellings = {text, text.lower(), text.upper(), text[:1].upper() + text[1:].lower()}
    encoded = {re.sub(r"[^\x00-\x7f]+", lambda found: quote(found[0]), one) for one in spellings}
    return or_(contains(column, text), *(contains(column, one) for one in sorted(encoded)))


def _migrations() -> Config:
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")
    return config


def pending_migration(path: Path) -> tuple[str, str] | None:
    """The version of the database at ``path`` and the newest one, if ``migrate`` would change it.
    None also for a file that is missing, new, broken or from a newer harvester: ``migrate``
    creates or refuses these."""
    found = _version_of(path)
    known = _known_versions()  # the newest first
    return (found, known[0]) if found in known[1:] else None


def is_newer(path: Path) -> bool:
    """Whether the database at ``path`` has a version that this harvester does not know."""
    found = _version_of(path)
    return found is not None and found not in _known_versions()


def _known_versions() -> list[str]:
    scripts = ScriptDirectory.from_config(_migrations())
    return [one.revision for one in scripts.walk_revisions()]


def _version_of(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        # "rw", not the default "rwc": a missing database is no new file.
        address = f"{path.resolve().as_uri()}?mode=rw"
        with contextlib.closing(sqlite3.connect(address, uri=True)) as db:
            found = db.execute("SELECT version_num FROM alembic_version").fetchone()
    except sqlite3.Error:
        return None
    return None if found is None else str(found[0])


def migrate(engine: Engine) -> None:
    """Bring the database to the newest schema, in one transaction.

    SQLite changes a table by copying and dropping it. With enforced foreign keys the drop would
    delete the rows that refer to the table, so they are off here and checked before the commit.
    """
    config = _migrations()
    with engine.execution_options(immediate=True).connect() as connection:
        # On the driver's connection, since the pragma does nothing inside a transaction.
        driver: Any = connection.connection.driver_connection
        driver.execute("PRAGMA foreign_keys=OFF")
        try:
            with connection.begin():
                config.attributes["connection"] = connection
                command.upgrade(config, "head")
                broken = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
                if broken:
                    tables = ", ".join(sorted({row[0] for row in broken}))
                    raise RuntimeError(
                        f"the migration leaves {len(broken)} rows that refer to a missing one, "
                        f"in: {tables}"
                    )
        finally:
            driver.execute("PRAGMA foreign_keys=ON")


def is_locked(error: BaseException | None) -> bool:
    """Whether others have held the database for too long: later it may go well."""
    code = getattr(getattr(error, "orig", None), "sqlite_errorcode", None) or 0
    return code & 0xFF in _LOCKED  # the low byte is the primary code


class _Turns:
    """One after the other, first come, first served. SQLite lets waiting writers try again now and
    then, and whoever writes in portions without a pause is always faster."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._taken = False
        self._waiting: deque[threading.Event] = deque()

    @contextmanager
    def take(self) -> Iterator[None]:
        """Raises the error of a locked database after `WRITE_WAIT_SECONDS`."""
        with self._lock:
            mine = None
            if self._taken:
                mine = threading.Event()
                self._waiting.append(mine)
            self._taken = True
        if mine is not None and not mine.wait(WRITE_WAIT_SECONDS):
            with self._lock:
                in_vain = mine in self._waiting  # else the turn has come just now
                if in_vain:
                    self._waiting.remove(mine)
            if in_vain:
                error = sqlite3.OperationalError("database is locked")
                error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                raise OperationalError("BEGIN IMMEDIATE", None, error)
        try:
            yield
        finally:
            with self._lock:
                if self._waiting:
                    self._waiting.popleft().set()  # it is taken all the same
                else:
                    self._taken = False


class Database:
    """Sessions on an engine. Objects stay usable after their session has ended."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._write_engine = engine.execution_options(immediate=True)
        self._turns = _Turns()

    @contextmanager
    def read(self) -> Iterator[Session]:
        """A session that sees one state of the database. Changes made in it are discarded."""
        with Session(self.engine, expire_on_commit=False) as session:
            yield session

    @contextmanager
    def write(self) -> Iterator[Session]:
        """A session that is the only writer from its start: committed at the end, rolled back
        on an error. Keep it short, since every other writer waits; they do so before they take a
        connection, so that the readers have theirs."""
        with (
            self._turns.take(),
            Session(self._write_engine, expire_on_commit=False) as session,
            session.begin(),
        ):
            session.connection()  # take the write lock now, not at the first statement
            yield session
