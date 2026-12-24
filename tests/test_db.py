import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Column, Engine, String, inspect, select, text
from sqlalchemy.exc import IntegrityError, StatementError

from harvester.accounts.models import LoginSession, User
from harvester.db import (
    Base,
    Database,
    create_db_engine,
    migrate,
    prepare_data_dir,
)
from harvester.settings import ConfigError

NOW = datetime(2026, 12, 24, 10, 30, tzinfo=UTC)


def make_user(name: str = "Anna", *, created_at: datetime = NOW, role: str = "user") -> User:
    return User(
        name=name,
        name_key=name.casefold(),
        password_hash="hash-that-stays-private",  # noqa: S106 - no real password
        role=role,
        created_at=created_at,
    )


def test_every_connection_gets_the_pragmas(engine: Engine) -> None:
    with engine.connect() as first, engine.connect() as second:
        for connection in (first, second):
            assert connection.scalar(text("PRAGMA journal_mode")) == "wal"
            assert connection.scalar(text("PRAGMA foreign_keys")) == 1
            assert connection.scalar(text("PRAGMA busy_timeout")) == 15_000
            assert connection.scalar(text("PRAGMA cache_size")) == -32_000  # KiB
            assert connection.scalar(text("PRAGMA synchronous")) == 1  # NORMAL


def test_migrate_twice_is_harmless(engine: Engine) -> None:
    migrate(engine)
    with Database(engine).write() as session:
        session.add(make_user())

    migrate(engine)

    with Database(engine).read() as session:
        assert session.scalars(select(User.name)).all() == ["Anna"]


def test_the_migrations_match_the_models(engine: Engine, tmp_path: Path) -> None:
    migrate(engine)

    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []

    # Alembic does not compare check constraints.
    from_models = create_db_engine(tmp_path / "models.db")
    Base.metadata.create_all(from_models)
    migrated, modelled = inspect(engine), inspect(from_models)
    for table in Base.metadata.tables:
        checks = modelled.get_check_constraints(table)
        assert migrated.get_check_constraints(table) == checks
    from_models.dispose()


def test_parallel_writers_lose_no_update(engine: Engine) -> None:
    database = Database(engine)
    with database.write() as session:
        session.execute(text("CREATE TABLE counter (value INTEGER NOT NULL)"))
        session.execute(text("INSERT INTO counter VALUES (0)"))
    errors: list[Exception] = []

    def count() -> None:
        try:
            for _ in range(50):
                with database.write() as session:
                    value = session.scalar(text("SELECT value FROM counter"))
                    session.execute(text("UPDATE counter SET value = :new"), {"new": value + 1})
        except Exception as error:  # reported by the main thread
            errors.append(error)

    threads = [threading.Thread(target=count) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    with database.read() as session:
        assert session.scalar(text("SELECT value FROM counter")) == 100


def test_an_error_in_write_leaves_no_row(database: Database) -> None:
    def failing_write() -> None:
        with database.write() as session:
            session.add(make_user())
            session.flush()
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        failing_write()

    with database.read() as session:
        assert session.scalars(select(User)).all() == []


def test_a_reader_works_while_a_writer_is_open(database: Database) -> None:
    with database.write() as writer:
        writer.add(make_user())
        writer.flush()
        with database.read() as reader:
            assert reader.scalars(select(User)).all() == []


def test_objects_stay_usable_after_the_session(database: Database) -> None:
    with database.write() as session:
        user = make_user()
        session.add(user)
    assert user.name == "Anna"

    with database.read() as session:
        found = session.scalars(select(User)).one()
    assert (found.active, found.must_change_password, found.language) == (True, False, None)


def test_utc_date_time_returns_the_same_moment_in_utc(database: Database) -> None:
    local = NOW.astimezone(timezone(timedelta(hours=5)))
    with database.write() as session:
        session.add(make_user(created_at=local))

    with database.read() as session:
        user = session.scalars(select(User)).one()
        stored = session.scalar(text("SELECT created_at FROM users"))
    assert user.created_at == NOW
    assert user.created_at.tzinfo is UTC
    assert user.last_login_at is None
    assert stored.startswith("2026-12-24 10:30:00")


def test_utc_date_time_refuses_a_naive_value(database: Database) -> None:
    def write_naive() -> None:
        with database.write() as session:
            session.add(make_user(created_at=NOW.replace(tzinfo=None)))

    with pytest.raises(StatementError, match="time zone"):
        write_naive()


def test_the_sessions_of_a_deleted_user_go_with_it(database: Database) -> None:
    with database.write() as session:
        user = make_user()
        session.add(user)
        session.flush()
        session.add(
            LoginSession(token_hash="t", user_id=user.id, created_at=NOW, expires_at=NOW)  # noqa: S106
        )
    with database.write() as session:
        session.execute(text("DELETE FROM users"))

    with database.read() as session:
        assert session.scalars(select(LoginSession)).all() == []


def test_a_database_error_holds_no_values(database: Database) -> None:
    """Such an error ends up in the log with its text; hashes do not belong there."""

    def write_unknown_role() -> None:
        with database.write() as session:
            session.add(make_user(role="owner"))

    with pytest.raises(IntegrityError) as caught:
        write_unknown_role()
    assert "hash-that-stays-private" not in str(caught.value)


def test_the_data_folder_is_created(tmp_path: Path) -> None:
    prepare_data_dir(tmp_path / "a" / "b")

    assert list((tmp_path / "a" / "b").iterdir()) == []


def test_an_unusable_data_folder_is_named(tmp_path: Path) -> None:
    (tmp_path / "file").touch()
    folder = tmp_path / "file" / "data"

    with pytest.raises(ConfigError, match=str(folder)):
        prepare_data_dir(folder)


def user_with_a_session(database: Database) -> None:
    with database.write() as session:
        user = make_user()
        session.add(user)
        session.flush()
        session.add(
            LoginSession(token_hash="t", user_id=user.id, created_at=NOW, expires_at=NOW)  # noqa: S106
        )


def next_migration(monkeypatch: pytest.MonkeyPatch, change: Callable[[Operations], None]) -> None:
    """Let `migrate` run ``change`` as if it were the migration after the newest one."""
    upgrade = command.upgrade

    def with_change(config: Config, revision: str) -> None:
        upgrade(config, revision)
        connection = config.attributes["connection"]
        change(Operations(MigrationContext.configure(connection)))

    monkeypatch.setattr(command, "upgrade", with_change)


def test_a_rebuild_of_a_table_keeps_the_rows_that_refer_to_it(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite changes a table by copying and dropping it, and a drop would cascade."""
    user_with_a_session(database)

    def rebuild(op: Operations) -> None:
        with op.batch_alter_table("users", recreate="always") as batch:
            batch.add_column(Column("email", String(), nullable=True))

    next_migration(monkeypatch, rebuild)
    migrate(database.engine)

    with database.read() as session:
        assert session.scalar(text("SELECT count(*) FROM users WHERE email IS NULL")) == 1
        assert session.scalar(text("SELECT count(*) FROM sessions")) == 1
        assert session.scalar(text("PRAGMA foreign_keys")) == 1
    with pytest.raises(IntegrityError), database.write() as session:
        session.execute(text("UPDATE sessions SET user_id = 99"))  # refers to the new table


def test_a_migration_that_breaks_a_reference_is_undone(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_with_a_session(database)
    next_migration(monkeypatch, lambda op: op.execute("DELETE FROM users"))

    with pytest.raises(RuntimeError, match="sessions"):
        migrate(database.engine)

    with database.read() as session:
        assert session.scalar(text("SELECT count(*) FROM users")) == 1
        assert session.scalar(text("PRAGMA foreign_keys")) == 1


def test_the_migration_to_sources_keeps_runs_and_tasks(engine: Engine) -> None:
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")

    def go(step: Callable[[Config, str], None], revision: str) -> None:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            step(config, revision)

    go(command.upgrade, "0003")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO runs "
                "VALUES (7, 'R', 'harvest', 'active', '{}', 0, 60, 8, NULL, :t, NULL)"
            ),
            {"t": NOW.isoformat(" ")},
        )
        connection.execute(
            text(
                "INSERT INTO tasks (id, run_id, position, url, host, state, attempts) "
                "VALUES (9, 7, 0, 'https://a.example/', 'a.example', 'queued', 0)"
            )
        )
    migrate(engine)

    with engine.begin() as connection:
        assert connection.execute(text("SELECT id, title, source_id FROM runs")).all() == [
            (7, "R", None)
        ]
        assert connection.execute(text("SELECT id, url, page_id FROM tasks")).all() == [
            (9, "https://a.example/", None)
        ]
