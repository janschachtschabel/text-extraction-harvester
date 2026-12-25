"""``harvester-admin``: maintenance on the command line of the container.

It works on the files in ``DATA_DIR``, also while the service runs, except for
``restore`` and ``forget-worker-keys``.
Results go to stdout, so a script can use them; everything else goes to stderr. Exit codes: 0
done, 1 failed, 2 wrong arguments or settings.
"""

import argparse
import os
import sqlite3
import sys
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from harvester.accounts.errors import AccountError
from harvester.accounts.service import recover_access
from harvester.backup import (
    BACKUPS,
    NewerBackupError,
    NotABackupError,
    UnfinishedRestoreError,
    file_stamp,
    replaced_files,
    require_whole_data,
    restore_backup,
    write_backup,
)
from harvester.db import (
    Database,
    DataDirInUseError,
    create_db_engine,
    hold_data_dir,
    prepare_data_dir,
    utcnow,
)
from harvester.llm import profiles as llm_profiles
from harvester.secrets import replace_key
from harvester.settings import ConfigError, load_settings
from harvester.workers import service as workers


def _reset_password(database_path: Path, name: str) -> str:
    engine = create_db_engine(database_path)
    try:
        return recover_access(Database(engine), name)
    finally:
        engine.dispose()


def _backup(data_dir: Path, output: Path | None) -> Path:
    """Write a backup to ``output`` or, without it, to a new file in ``DATA_DIR/backups``."""
    if output is None:
        folder = data_dir / BACKUPS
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
        print("The replaced files are kept; delete them when all is well, with")
        print("harvester-admin delete-replaced --yes")
        for path in kept:
            print(f"  {path}")


def _delete_replaced(data_dir: Path) -> None:
    files = replaced_files(data_dir)
    for path in files:
        path.unlink()
        print(f"deleted: {path}")
    if not files:
        print("There is nothing to delete.")


def _forget_worker_keys(data_dir: Path, database_path: Path) -> None:
    # A running service would go on with the old secret key and store new keys with it.
    with hold_data_dir(data_dir):
        engine = create_db_engine(database_path)
        try:
            database = Database(engine)
            of_workers = workers.forget_keys(database, utcnow())
            of_models = llm_profiles.forget_keys(database)
        finally:
            engine.dispose()
        replace_key(data_dir)
    print(
        f"The keys of {of_workers} workers and {of_models} language models are deleted, and there "
        "is a new secret key. Start the harvester again and enter each key."
    )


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
            "of the workers and language models can be read."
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
    delete = commands.add_parser(
        "delete-replaced",
        help="delete the files that restore has set aside",
        description=(
            "Delete the files that every restore so far has set aside (*.before-restore-*). "
            "Look first whether all is well: they are the data from before."
        ),
    )
    delete.add_argument("--yes", action="store_true", help="confirm that the files are deleted")
    forget = commands.add_parser(
        "forget-worker-keys",
        help="delete the stored keys of all workers and language models and create a new secret "
        "key; stop the service first",
        description=(
            "Delete the stored keys of all workers and language models and create a new secret "
            "key. This is the way out when secret.key is lost or damaged and there is no backup. "
            "Stop the service first. The workers and models stay and need their keys again."
        ),
    )
    forget.add_argument("--yes", action="store_true", help="confirm that the keys are deleted")
    return parser


def _fail(message: str, code: int = 1) -> int:
    print(f"harvester-admin: {message}", file=sys.stderr)
    return code


def main(argv: list[str] | None = None) -> int:
    """Run one command and return the exit code."""
    arguments = _parser().parse_args(argv)
    os.umask(0o077)  # what it writes is for nobody else on the server
    try:
        settings = load_settings()
    except ConfigError as error:
        return _fail(str(error), 2)
    path = settings.database_path
    if arguments.command != "restore":
        try:
            require_whole_data(settings.data_dir)
        except UnfinishedRestoreError as error:
            return _fail(str(error))
        if not path.is_file():
            return _fail(f"there is no database {path}; check DATA_DIR")
    if arguments.command == "forget-worker-keys" and not arguments.yes:
        return _fail("this deletes the keys of all workers and models; confirm it with --yes", 2)
    if arguments.command == "delete-replaced" and not arguments.yes:
        names = ", ".join(path.name for path in replaced_files(settings.data_dir)) or "nothing"
        return _fail(f"this deletes {names}; confirm it with --yes", 2)
    try:
        match arguments.command:
            case "reset-password":
                print(_reset_password(path, arguments.name))
            case "backup":
                print(_backup(settings.data_dir, arguments.output))
            case "delete-replaced":
                _delete_replaced(settings.data_dir)
            case "forget-worker-keys":
                _forget_worker_keys(settings.data_dir, path)
            case "restore":
                _restore(settings.data_dir, arguments.file)
    except (AccountError, DataDirInUseError) as error:
        return _fail(str(error))
    except ConfigError as error:  # a data folder that cannot be used
        return _fail(str(error), 2)
    except NotABackupError:
        return _fail(f"{arguments.file} is not a backup of the harvester, or it is damaged")
    except NewerBackupError:
        return _fail(
            f"{arguments.file} is from a newer version of the harvester. Install that version "
            "first; nothing was changed"
        )
    except OSError as error:
        where = "" if error.filename is None else f"{error.filename}: "
        return _fail(f"{where}{error.strerror}")
    except (SQLAlchemyError, sqlite3.Error) as error:
        return _fail(f"{path}: {str(error).splitlines()[0]}")  # further lines: SQL and a link
    return 0
