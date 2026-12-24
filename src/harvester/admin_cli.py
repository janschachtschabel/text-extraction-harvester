"""``harvester-admin``: maintenance on the command line of the container.

It works on the files in ``DATA_DIR``, also while the service runs, except for ``restore``.
Results go to stdout, so a script can use them; everything else goes to stderr. Exit codes: 0
done, 1 failed, 2 wrong arguments or settings.
"""

import argparse
import sqlite3
import sys
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from harvester.accounts.errors import AccountError
from harvester.accounts.service import recover_access
from harvester.backup import NotABackupError, file_stamp, restore_backup, write_backup
from harvester.db import (
    Database,
    DataDirInUseError,
    create_db_engine,
    prepare_data_dir,
    utcnow,
)
from harvester.settings import ConfigError, load_settings


def _reset_password(database_path: Path, name: str) -> str:
    engine = create_db_engine(database_path)
    try:
        return recover_access(Database(engine), name)
    finally:
        engine.dispose()


def _backup(data_dir: Path, output: Path | None) -> Path:
    """Write a backup to ``output`` or, without it, to a new file in ``DATA_DIR/backups``."""
    if output is None:
        folder = data_dir / "backups"
        folder.mkdir(mode=0o700, exist_ok=True)
        output = folder / f"harvester-{file_stamp(utcnow())}.tar.gz"
    write_backup(data_dir, output)
    return output


def _restore(data_dir: Path, file: Path) -> None:
    prepare_data_dir(data_dir)
    if str(file) == "-":
        kept = restore_backup(data_dir, sys.stdin.buffer, utcnow())
    else:
        with file.open("rb") as source:
            kept = restore_backup(data_dir, source, utcnow())
    print("The backup is restored. Start the harvester again.")
    if kept:
        print("The replaced files are kept; delete them when all is well:")
        for path in kept:
            print(f"  {path}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="harvester-admin", description="Maintain the harvester.")
    commands = parser.add_subparsers(dest="command", required=True)
    reset = commands.add_parser(
        "reset-password",
        help="give a user a new start password, activate the account and end its sessions",
        description=(
            "Give a user a new start password, activate the account and end its sessions. "
            "The limit on failed logins stays, since only the running service knows it: after too "
            "many failed logins, wait up to an hour or restart the service."
        ),
    )
    reset.add_argument("name")
    backup = commands.add_parser(
        "backup",
        help="write the database and the secret key to one file",
        description=(
            "Write the database and the secret key to one file. Keep it safe: with it, the keys "
            "of the workers can be read."
        ),
    )
    backup.add_argument(
        "--output",
        type=Path,
        metavar="PATH",
        help=(
            "a file that does not exist yet (default: DATA_DIR/backups/harvester-<UTC time>.tar.gz)"
        ),
    )
    restore = commands.add_parser(
        "restore",
        help="replace all data with a backup; stop the service first",
        description=(
            "Replace all data with a backup. Stop the service first. The replaced files are kept "
            "beside the new ones as *.before-restore-<UTC time>."
        ),
    )
    restore.add_argument(
        "file", type=Path, metavar="FILE", help="a file written by backup; - reads standard input"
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
    if arguments.command != "restore" and not path.is_file():
        return _fail(f"there is no database {path}; check DATA_DIR")
    try:
        match arguments.command:
            case "reset-password":
                print(_reset_password(path, arguments.name))
            case "backup":
                print(_backup(settings.data_dir, arguments.output))
            case "restore":
                _restore(settings.data_dir, arguments.file)
    except (AccountError, DataDirInUseError) as error:
        return _fail(str(error))
    except ConfigError as error:  # a data folder that cannot be used
        return _fail(str(error), 2)
    except NotABackupError:
        return _fail(f"{arguments.file} is not a backup of the harvester, or it is damaged")
    except OSError as error:
        where = "" if error.filename is None else f"{error.filename}: "
        return _fail(f"{where}{error.strerror}")
    except (SQLAlchemyError, sqlite3.Error) as error:
        return _fail(f"{path}: {str(error).splitlines()[0]}")  # further lines: SQL and a link
    return 0
