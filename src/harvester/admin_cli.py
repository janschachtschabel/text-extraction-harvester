"""``harvester-admin``: maintenance on the command line of the container.

It works on the database file itself, also while the service runs. Results go to stdout, so a
script can use them; everything else goes to stderr. Exit codes: 0 done, 1 failed, 2 wrong
arguments or settings.
"""

import argparse
import contextlib
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from harvester.accounts.errors import AccountError
from harvester.accounts.service import recover_access
from harvester.db import Database, create_db_engine, utcnow
from harvester.settings import ConfigError, load_settings


def _reset_password(database_path: Path, name: str) -> str:
    engine = create_db_engine(database_path)
    try:
        return recover_access(Database(engine), name)
    finally:
        engine.dispose()


def _default_output(data_dir: Path, now: datetime) -> Path:
    folder = data_dir / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    return folder / f"harvester-{now:%Y%m%dT%H%M%SZ}.db"


def _backup(database_path: Path, output: Path) -> None:
    """Copy the state of the last commit into the new file ``output``, readable only for its
    owner. SQLite's online backup sees one consistent state while others write."""
    # O_EXCL: never an existing file, nor the target of a link.
    os.close(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        with (
            # "rw", not the default "rwc": a missing database is an error, not a new file.
            contextlib.closing(
                sqlite3.connect(f"{database_path.resolve().as_uri()}?mode=rw", uri=True)
            ) as source,
            contextlib.closing(sqlite3.connect(output)) as target,
        ):
            source.backup(target)
            # The copy inherits WAL mode, which keeps data in a second file while it is open.
            target.execute("PRAGMA journal_mode=DELETE")
    except BaseException:
        output.unlink()
        raise


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="harvester-admin", description="Maintain the harvester.")
    commands = parser.add_subparsers(dest="command", required=True)
    reset = commands.add_parser(
        "reset-password",
        help="give a user a new start password, activate the account and end its sessions",
        description=(
            "Give a user a new start password, activate the account and end its sessions. "
            "The limit on failed logins stays, since only the running service knows it: after too "
            "many failed logins, wait 15 minutes (at most an hour) or restart the service."
        ),
    )
    reset.add_argument("name")
    backup = commands.add_parser("backup", help="write the database to one consistent file")
    backup.add_argument(
        "--output",
        type=Path,
        metavar="PATH",
        help="a file that does not exist yet (default: DATA_DIR/backups/harvester-<UTC time>.db)",
    )
    return parser


def _fail(message: str, code: int = 1) -> int:
    print(f"harvester-admin: {message}", file=sys.stderr)
    return code


def main(argv: list[str] | None = None) -> int:
    """Run one command and return the exit code."""
    arguments = _parser().parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as error:
        return _fail(str(error), 2)
    path = settings.database_path
    if not path.is_file():
        return _fail(f"there is no database {path}; check DATA_DIR")
    try:
        if arguments.command == "reset-password":
            print(_reset_password(path, arguments.name))
        else:
            output = arguments.output or _default_output(settings.data_dir, utcnow())
            _backup(path, output)
            print(output)
    except AccountError as error:
        return _fail(str(error))
    except OSError as error:
        return _fail(f"{error.filename}: {error.strerror}")
    except (SQLAlchemyError, sqlite3.Error) as error:
        return _fail(f"{path}: {str(error).splitlines()[0]}")  # further lines: SQL and a link
    return 0
