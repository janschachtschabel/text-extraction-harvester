import json
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import (
    Column,
    Connection,
    Engine,
    String,
    TableClause,
    insert,
    inspect,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError, OperationalError, StatementError

from conftest import in_parallel
from harvester import db as db_module
from harvester import disk
from harvester.accounts.models import LoginSession, User
from harvester.db import (
    Base,
    Database,
    create_db_engine,
    is_locked,
    migrate,
    prepare_data_dir,
)
from harvester.settings import ConfigError
from speed import WAIT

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
            assert connection.scalar(text("PRAGMA cache_size")) == -8_000  # KiB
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


def test_writers_take_turns_and_leave_the_connections_to_the_readers(database: Database) -> None:
    """A list in portions without a pause kept a login waiting until it gave up after 15 s, and 35
    writers that waited had all 15 connections, so that no page came any more."""
    order: list[str] = []
    began, held = threading.Event(), threading.Event()

    def in_portions() -> None:
        for number in range(3):
            with database.write():
                order.append("portion")
                if not number:
                    began.set()
                    held.wait(WAIT)

    def one(name: str) -> None:
        with database.write():
            order.append(name)

    def waiting(count: int) -> None:
        end = time.monotonic() + WAIT
        while len(database._turns._waiting) < count:
            assert time.monotonic() < end
            time.sleep(0.001)

    threads = [threading.Thread(target=in_portions)]
    threads[0].start()
    assert began.wait(WAIT)
    for number in range(35):
        threads.append(threading.Thread(target=one, args=(f"{number}",)))
        threads[-1].start()
        waiting(number + 1)

    def read() -> object:
        with database.read() as session:
            return session.scalar(text("SELECT 1"))

    assert in_parallel([read] * 5) == [1] * 5
    held.set()
    for thread in threads:
        thread.join()
    assert order == ["portion", *map(str, range(35)), "portion", "portion"]


def test_a_writer_that_waits_in_vain(database: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    assert db_module.WRITE_WAIT_SECONDS >= 60  # longer than any writer on a slow server
    monkeypatch.setattr(db_module, "WRITE_WAIT_SECONDS", 0.01)

    def write() -> None:
        with database.write():
            pass

    with database.write():
        (error,) = in_parallel([write])
        assert isinstance(error, OperationalError)
        assert is_locked(error)
        assert not disk.is_full_error(error)
    write()  # its place in the row is free again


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


T = NOW.isoformat(" ")
ROWS_OF_0004: dict[str, dict[str, object]] = {
    "sources": {
        **{"id": 3, "name": "Quelle", "kind": "website", "start_url": "https://a.example/"},
        **{"overview_urls": "[]", "max_pages": 10, "depth": 2, "scope": "host", "mode": "auto"},
        **{"format": "markdown", "languages": "[]", "contract": 0, "contract_note": None},
        **{"pages_per_minute": 60, "pages_at_once": 2, "created_by": None},
        **{"created_at": T, "updated_at": T, "removing_at": None},
    },
    "pages": {
        **{"id": 4, "source_id": 3, "url": "https://a.example/", "url_key": "a.example/"},
        **{"node": "a.example", "origin": "start", "title": None, "type_guess": None},
        **{"lastmod": None, "decision": "open", "decided_by": None, "first_seen_at": T},
        **{"last_seen_at": T, "gone_at": None, "read_at": None, "read_state": None},
        **{"error_code": None, "extra": None},
    },
    "records": {
        **{"id": 5, "page_id": 4, "source_id": 3, "run_id": None, "status": "new"},
        **{"state": "success", "final_url": None, "title": "T", "language": "de"},
        **{"word_count": 1, "format": "markdown", "content_type": None, "mode_used": None},
        **{"content_hash": "h", "warnings": "[]", "page_data": '{"title": "T"}'},
        **{"first_read_at": T, "last_changed_at": T, "last_checked_at": T},
    },
    "record_texts": {"record_id": 5, "content": "Text"},
}


def _table(name: str) -> TableClause:
    return sa.table(name, *(sa.column(one) for one in ROWS_OF_0004[name]))


def test_the_migration_to_metadata_keeps_sources_and_records(engine: Engine) -> None:
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")

    def rows(query: str) -> list[tuple[object, ...]]:
        with engine.begin() as connection:
            return [tuple(row) for row in connection.execute(text(query))]

    def everything() -> dict[str, list[dict[str, object]]]:
        """The rows of before with their columns of before."""
        with engine.begin() as connection:
            return {
                name: [dict(row) for row in connection.execute(select(_table(name))).mappings()]
                for name in ROWS_OF_0004
            }

    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0004")
        for name, values in ROWS_OF_0004.items():
            connection.execute(insert(_table(name)).values(values))
        # There were other sources, too.
        connection.execute(text("UPDATE sqlite_sequence SET seq = 8 WHERE name = 'sources'"))
    before = everything()
    assert before == {name: [values] for name, values in ROWS_OF_0004.items()}
    migrate(engine)

    assert rows(
        "SELECT metadata_set_id, extension, fixed_values, selectors, import_map FROM sources"
    ) == [(None, None, "{}", "{}", "{}")]
    assert rows("SELECT selected_values FROM records") == [("{}",)]
    # An update takes no screenshots by itself.
    assert rows("SELECT preview, preview_public FROM sources") == [("page", 1)]
    assert rows("SELECT count(*) FROM previews") == [(0,)]
    assert rows("SELECT own_image FROM records") == [(0,)]
    assert rows('SELECT record_id, state, "values", notes FROM record_metadata') == [
        (5, "due", "{}", "{}")
    ]
    assert everything() == before
    # The id of a removed source is still never used again.
    assert rows("SELECT seq FROM sqlite_sequence WHERE name = 'sources'") == [(8,)]


def test_the_migration_to_language_models_keeps_the_sources(engine: Engine) -> None:
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0005")
        for name, values in ROWS_OF_0004.items():
            connection.execute(insert(_table(name)).values(values))
        connection.execute(text("UPDATE sources SET extension = 'event'"))
        connection.execute(text("UPDATE sqlite_sequence SET seq = 8 WHERE name = 'sources'"))
    migrate(engine)

    with engine.begin() as connection:
        for name, values in ROWS_OF_0004.items():
            found = connection.execute(select(_table(name))).mappings()
            assert [dict(row) for row in found] == [values]
        # No source begins to cost money by itself.
        query = "SELECT extension, llm_enabled, llm_profile_id, llm_cap FROM sources"
        assert connection.execute(text(query)).all() == [("event", 0, None, None)]
        query = "SELECT seq FROM sqlite_sequence WHERE name = 'sources'"
        assert connection.execute(text(query)).all() == [(8,)]

    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0005")
        assert "llm_profiles" not in inspect(connection).get_table_names()
        assert connection.scalar(text("SELECT extension FROM sources")) == "event"


@pytest.mark.parametrize(
    ("page_data", "own"),
    [
        ({"images": [{"url": "https://example.org/a.png"}]}, 1),
        ({"images": [{"url": "/a.png"}, {"url": "https://example.org/a.png"}]}, 1),
        ({"images": [{"url": "https://example.org/my pic.png"}]}, 0),
        ({"images": [{"url": "https:///a.png"}]}, 0),
        ({"images": ["x", 1, None, {"url": 3}]}, 0),
        ({"images": "x"}, 0),
        ({}, 0),
    ],
)
def test_the_migration_to_previews_finds_the_images(
    engine: Engine, page_data: dict[str, object], own: int
) -> None:
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0006")
        for name, values in ROWS_OF_0004.items():
            connection.execute(insert(_table(name)).values(values))
        connection.execute(text("UPDATE records SET page_data = :p"), {"p": json.dumps(page_data)})
    migrate(engine)
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT own_image FROM records")) == own
        config.attributes["connection"] = connection
        command.downgrade(config, "0006")
        columns = inspect(connection).get_columns("records")
        assert "own_image" not in {one["name"] for one in columns}


def test_the_migration_to_updates_gives_no_source_a_schedule(engine: Engine) -> None:
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")
    gone = {"id": 9, "url": "https://a.example/x", "url_key": "a.example/x", "gone_at": T}
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0007")
        for name, values in ROWS_OF_0004.items():
            connection.execute(insert(_table(name)).values(values))
        connection.execute(insert(_table("pages")).values(ROWS_OF_0004["pages"] | gone))
    migrate(engine)
    with engine.begin() as connection:
        query = "SELECT schedule, schedule_at, next_update_at, schedule_by FROM sources"
        assert [*connection.execute(text(query))] == [("never", None, None, None)]
        # Until now only a new list has made a page go.
        query = "SELECT id, missed, read_lastmod, gone_by FROM pages ORDER BY id"
        assert [*connection.execute(text(query))] == [(4, 0, None, None), (9, 0, None, "list")]
        assert connection.scalar(text("SELECT count(*) FROM updates")) == 0
    with engine.connect() as connection:
        # As `migrate` does it: a table that is built again would take the others along.
        driver: Any = connection.connection.driver_connection
        driver.execute("PRAGMA foreign_keys=OFF")
        config.attributes["connection"] = connection
        with connection.begin():
            command.downgrade(config, "0007")
        assert "gone_by" not in {one["name"] for one in inspect(connection).get_columns("pages")}
        assert connection.scalar(text("SELECT count(*) FROM pages")) == 2
        assert connection.scalar(text("SELECT count(*) FROM records")) == 1


def test_the_migration_to_the_chat_keeps_the_rules(engine: Engine) -> None:
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")
    rule = "INSERT INTO selection_rules (id, source_id, node, origin, take) VALUES "
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0004")
        for name, values in ROWS_OF_0004.items():
            connection.execute(insert(_table(name)).values(values))
        command.upgrade(config, "0011")
        connection.execute(
            text(f"{rule}(1, 3, 'a.example/', '', 1), (2, 3, 'a.example/x/', '', 0)")
        )
        connection.execute(
            text(
                'INSERT INTO updates (id, source_id, "trigger", read_all, state, counts, '
                "created_at) VALUES (6, 3, 'user', 0, 'done', '{}', :t)"
            ),
            {"t": T},
        )
        # Chosen for a chat when there was none yet, since it was the first one.
        connection.execute(
            text(
                "INSERT INTO llm_profiles (id, name, name_key, base_url, model, calls_at_once, "
                "text_tokens, enabled, for_metadata, for_chat, created_at, updated_at) VALUES "
                "(1, 'One', 'one', 'https://a.example', 'm', 8, 8000, 1, 1, 1, :t, :t)"
            ),
            {"t": T},
        )
        # There were other updates, too.
        connection.execute(text("UPDATE sqlite_sequence SET seq = 8 WHERE name = 'updates'"))
    migrate(engine)

    def rows(query: str) -> list[tuple[object, ...]]:
        with engine.begin() as connection:
            return [tuple(row) for row in connection.execute(text(query))]

    rules = "SELECT id, node, take FROM selection_rules ORDER BY id"
    known = [(1, "a.example/", 1), (2, "a.example/x/", 0)]
    assert rows(rules) == known
    assert rows("SELECT wish, check_fit FROM sources") == [(None, None)]
    assert rows("SELECT doubt, title, decision FROM pages") == [(None, None, "open")]
    assert rows("SELECT id, state, judgement_id FROM updates") == [(6, "done", None)]
    # After an update nobody can spend anything until an admin has chosen it.
    assert rows("SELECT for_metadata, for_chat FROM llm_profiles") == [(1, 0)]
    assert rows("SELECT seq FROM sqlite_sequence WHERE name = 'updates'") == [(8,)]
    with engine.begin() as connection:
        connection.execute(text(f"{rule}(3, 3, 'a.example/y/', '', NULL)"))
        with pytest.raises(IntegrityError):  # there is still only one for a folder
            connection.execute(text(f"{rule}(4, 3, 'a.example/y/', '', NULL)"))

    with engine.connect() as connection:
        driver: Any = connection.connection.driver_connection
        driver.execute("PRAGMA foreign_keys=OFF")
        config.attributes["connection"] = connection
        with connection.begin():
            command.downgrade(config, "0011")
        assert not {"proposals", "chats", "llm_usage"} & set(inspect(connection).get_table_names())
    assert rows(rules) == known  # one that asks cannot be told any more
    assert rows("SELECT id FROM updates") == [(6,)]


def test_the_migration_to_the_default_set_marks_none(engine: Engine) -> None:
    """The next start does that, and the sources keep what they have."""
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0012")
        connection.execute(
            text(
                "INSERT INTO metadata_sets (id, name, description, version, edits, definition, "
                "created_at, updated_at) VALUES (1, 'S', '', 1, 1, '{}', :t, :t)"
            ),
            {"t": T},
        )
    migrate(engine)
    with engine.begin() as connection:
        rows = connection.execute(text("SELECT id, is_default, hidden FROM metadata_sets")).all()
        assert [tuple(row) for row in rows] == [(1, 0, 0)]
        config.attributes["connection"] = connection
        command.downgrade(config, "0012")
        names = {one["name"] for one in inspect(connection).get_columns("metadata_sets")}
        assert not {"is_default", "hidden"} & names


def test_the_migration_to_one_website(engine: Engine) -> None:
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0014")
        # An agreement of the first source has ended, that of the second one holds.
        for number, contract in ((1, 0), (2, 1)):
            add_row(connection, "sources", id=number, contract=contract, contract_note="n")
            for state in ("active", "finished"):
                options = '{"mode": "auto", "contract": true}'
                values = {"contract": 1, "options": options, "source_id": number, "state": state}
                add_row(connection, "runs", id=number * 10 + (state == "finished"), **values)
            add_row(connection, "discoveries", id=number, source_id=number, job_id="j")
        add_row(connection, "workers", id=1)
        add_row(connection, "worker_jobs", id=1, worker_id=1, run_id=10)
        hosts = ["www.a.example", "a.example", "www.de", "www2.a.example"]
        for number, host in enumerate(hosts, 1):
            add_row(connection, "tasks", id=number, run_id=10, host=host, state="queued")
        for number, run_id in ((5, 10), (6, 20)):
            sent = {"state": "sent", "worker_id": 1, "job_row_id": 1, "item_index": 0}
            add_row(connection, "tasks", id=number, run_id=run_id, host="b.example", **sent)
        for host, hour, step in (
            ("www.a.example", 9, 1),
            ("a.example", 8, 3),
            ("www.b.example", 7, 2),
            ("www.de", 6, 1),
        ):
            pause = {"until": f"2026-12-24 0{hour}:00:00.000000", "step": step}
            add_row(connection, "site_pauses", host=host, **pause)
    migrate(engine)

    def rows(query: str) -> list[tuple[Any, ...]]:
        with engine.connect() as connection:
            return [tuple(row) for row in connection.execute(text(query))]

    assert rows("SELECT host, state, job_row_id FROM tasks ORDER BY id") == [
        ("a.example", "queued", None),
        ("a.example", "queued", None),
        ("www.de", "queued", None),
        ("www2.a.example", "queued", None),
        ("b.example", "queued", None),  # asked for again without the agreement
        ("b.example", "sent", 1),
    ]
    assert rows("SELECT host, substr(until, 12, 2), step, causes FROM site_pauses ORDER BY 1") == [
        ("a.example", "09", 3, "[]"),
        ("b.example", "07", 2, "[]"),
        ("www.de", "06", 1, "[]"),
    ]
    figures = "id, contract, json_extract(options, '$.contract')"
    assert rows(f"SELECT {figures} FROM runs ORDER BY id") == [  # noqa: S608
        (10, 0, 0),
        (11, 1, 1),  # what is over stays; another attempt looks at the source
        (20, 1, 1),
        (21, 1, 1),
    ]
    stage = "SELECT id, json_extract(stage, '$.contract') FROM discoveries ORDER BY id"
    assert rows(stage) == [(1, None), (2, 1)]
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0014")
        names = {one["name"] for one in inspect(connection).get_columns("site_pauses")}
        assert names == {"host", "until", "step"}


def test_the_migration_to_the_jobs_keeps_the_proposals(engine: Engine) -> None:
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")

    def rows(query: str) -> list[tuple[Any, ...]]:
        with engine.connect() as connection:
            return [tuple(row) for row in connection.execute(text(query))]

    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0015")
        add_row(connection, "sources", id=1)
        add_row(connection, "users", id=1, role="user")
        add_row(connection, "chats", id=1, user_id=1, state="idle")
        known = {"payload": '{"a": 1}', "state": "open", "source_id": 1, "chat_id": 1}
        add_row(connection, "proposals", id=4, kind="reading", **known)
        connection.execute(text("UPDATE sqlite_sequence SET seq = 9 WHERE name = 'proposals'"))
    migrate(engine)

    assert rows("SELECT id, worker_ids FROM sources") == [(1, None)]  # all of them
    assert rows("SELECT id, kind, payload, chat_id FROM proposals") == [
        (4, "reading", '{"a": 1}', 1)
    ]
    last = "SELECT seq FROM sqlite_sequence WHERE name = 'proposals'"
    assert rows(last) == [(9,)]
    with engine.begin() as connection:
        for number, kind in enumerate(("stop", "set_change", "file"), 10):
            add_row(connection, "proposals", id=number, kind=kind, **known)
        connection.execute(text("UPDATE sources SET worker_ids = '[1]'"))
    with pytest.raises(IntegrityError), engine.begin() as connection:
        add_row(connection, "proposals", id=20, kind="other", **known)

    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0015")
    assert rows("SELECT id, kind FROM proposals") == [(4, "reading")]
    assert rows(last) == [(12,)]
    with engine.connect() as connection:
        names = {one["name"] for one in inspect(connection).get_columns("sources")}
    assert "worker_ids" not in names
    with pytest.raises(IntegrityError), engine.begin() as connection:
        add_row(connection, "proposals", id=20, kind="stop", **known)


def test_the_migration_to_hidden_jobs_keeps_them_all_in_the_list(engine: Engine) -> None:
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")
    tables = {
        "runs": {"state": "finished", "kind": "harvest"},
        "discoveries": {"state": "finished"},
        "judgements": {"state": "done", "among": "all"},
        "llm_jobs": {"state": "done", "kind": "run", "only": "all"},
        "updates": {"state": "done", "trigger": "user"},
    }
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0016")
        add_row(connection, "sources", id=1)
        for table, values in tables.items():
            add_row(connection, table, id=1, source_id=1, finished_at=T, **values)
    migrate(engine)
    for table in tables:
        with engine.begin() as connection:
            query = text(f"SELECT id, hidden_at, finished_at FROM {table}")  # noqa: S608
            assert [tuple(row) for row in connection.execute(query)] == [(1, None, T)], table
            connection.execute(text(f"UPDATE {table} SET hidden_at = finished_at"))  # noqa: S608
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0016")
        for table in tables:
            assert "hidden_at" not in {c["name"] for c in inspect(connection).get_columns(table)}


def test_the_migration_to_orders_keeps_the_sources(engine: Engine) -> None:
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")

    def rows(query: str) -> list[tuple[Any, ...]]:
        with engine.connect() as connection:
            return [tuple(row) for row in connection.execute(text(query))]

    weekly = {"schedule": "weekly", "schedule_at": "06:00", "schedule_day": 0}
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0017")
        add_row(connection, "sources", id=1, **weekly)
        add_row(connection, "pages", id=1, source_id=1, decision="selected", decided_by="user")
        add_row(connection, "exports", id=1, source_id=1, format="zip")
        connection.execute(text("UPDATE sqlite_sequence SET seq = 9 WHERE name = 'sources'"))
        connection.execute(text("UPDATE sqlite_sequence SET seq = 7 WHERE name = 'exports'"))
    migrate(engine)

    columns = "purpose, with_metadata, schedule, schedule_at, schedule_day, schedule_month"
    kept = [("keep", 1, "weekly", "06:00", 0, None)]
    assert rows(f"SELECT {columns} FROM sources") == kept  # noqa: S608
    assert rows("SELECT id, source_id FROM pages") == [(1, 1)]
    last = "SELECT name, seq FROM sqlite_sequence WHERE name IN ('sources', 'exports') ORDER BY 1"
    assert rows(last) == [("exports", 7), ("sources", 9)]
    with engine.begin() as connection:
        yearly = {"schedule": "yearly", "schedule_at": "06:00", "schedule_day": 1}
        add_row(connection, "sources", id=10, purpose="once", schedule_month=2, **yearly)
        add_row(connection, "exports", id=8, source_id=1, format="text")
    for wrong in ({"purpose": "other"}, {"schedule": "hourly"}):
        with pytest.raises(IntegrityError), engine.begin() as connection:
            add_row(connection, "sources", id=20, **wrong)

    with engine.connect() as connection:
        driver: Any = connection.connection.driver_connection
        driver.execute("PRAGMA foreign_keys=OFF")  # as `migrate`
        with connection.begin():
            config.attributes["connection"] = connection
            command.downgrade(config, "0017")
        driver.execute("PRAGMA foreign_keys=ON")
    assert rows("SELECT id, schedule, schedule_at FROM sources ORDER BY id") == [
        (1, "weekly", "06:00"),
        (10, "never", None),
    ]
    assert rows("SELECT id FROM exports") == [(1,)]
    assert rows(last) == [("exports", 8), ("sources", 10)]
    with engine.connect() as connection:
        names = {one["name"] for one in inspect(connection).get_columns("sources")}
    assert not names & {"purpose", "with_metadata", "schedule_month"}


def test_from_before_the_jobs_to_orders_and_rules_in_one_go(engine: Engine) -> None:
    """0017 to 0019 in a row, from a database with some of everything that they touch."""
    config = Config()
    config.set_main_option("script_location", "harvester:migrations")
    places = '{"title": {"css": "h1", "attr": null, "all": false}}'

    def rows(query: str) -> list[tuple[Any, ...]]:
        with engine.connect() as connection:
            return [tuple(row) for row in connection.execute(text(query))]

    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0016")
        add_row(connection, "sources", id=1, selectors=places, schedule="weekly")
        add_row(connection, "sources", id=2, selectors="{}")
        add_row(connection, "pages", id=1, source_id=1, decision="selected", decided_by="user")
        add_row(connection, "records", id=1, page_id=1, source_id=1, status="new", state="success")
        add_row(connection, "record_metadata", record_id=1, state="done")
        add_row(connection, "llm_usage", id=3, purpose="chat", cost=5)
        add_row(connection, "exports", id=1, source_id=1, format="zip")
        connection.execute(text("UPDATE sqlite_sequence SET seq = 9 WHERE name = 'llm_usage'"))
    migrate(engine)

    # A place that has worked goes on, and nobody loses the metadata.
    columns = "id, purpose, with_metadata, rules_on, selectors, value_map, schedule"
    assert rows(f"SELECT {columns} FROM sources ORDER BY id") == [  # noqa: S608
        (1, "keep", 1, 1, places, "{}", "weekly"),
        (2, "keep", 1, 0, "{}", "{}", "never"),
    ]
    assert rows("SELECT id, lost FROM records") == [(1, None)]
    assert rows("SELECT record_id, words FROM record_metadata") == [(1, None)]
    assert rows("SELECT id, purpose, rule_job_id FROM llm_usage") == [(3, "chat", None)]
    assert rows("SELECT seq FROM sqlite_sequence WHERE name = 'llm_usage'") == [(9,)]
    assert rows("PRAGMA foreign_key_check") == []
    with engine.begin() as connection:
        add_row(connection, "rule_jobs", id=1, source_id=1, kind="places", state="done")
        add_row(connection, "llm_usage", id=10, purpose="rules", rule_job_id=1)


def add_row(connection: Connection, table: str, **values: Any) -> None:
    """A row in which the other columns that have to be filled are filled somehow."""
    usual = {"state": "running" if table == "discoveries" else "ready", "stage": "{}"}
    usual |= {"kind": "list", "options": "{}", "scope": "host", "mode": "auto", "format": "text"}
    for column in inspect(connection).get_columns(table):
        name = column["name"]
        if name not in values and not column["nullable"] and column["default"] is None:
            kind = str(column["type"])
            filler: Any = {"JSON": "[]", "DATETIME": T}.get(kind, 1 if "INT" in kind else "x")
            values[name] = usual.get(name, 0 if kind == "BOOLEAN" else filler)
    names = ", ".join(f'"{name}"' for name in values)
    marks = ", ".join(f":{name}" for name in values)
    connection.execute(text(f"INSERT INTO {table} ({names}) VALUES ({marks})"), values)  # noqa: S608
