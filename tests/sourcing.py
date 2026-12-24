"""What the tests of the sources share."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from harvester.accounts.models import User
from harvester.db import Database
from harvester.metadata.models import RecordMetadata
from harvester.records.models import Record, RecordText


def add_users(database: Database) -> None:
    """Anna (1) is an admin, Ben (2) is not."""
    with database.write() as session:
        for name, role in (("Anna", "admin"), ("Ben", "user")):
            session.add(
                User(
                    name=name,
                    name_key=name.casefold(),
                    password_hash="-",  # noqa: S106 - no real password
                    role=role,
                    created_at=datetime(2026, 12, 24, tzinfo=UTC),
                )
            )
            session.flush()


def insert_records(session: Session, rows: Sequence[dict[str, Any]]) -> None:
    """Records as they are stored; each row has the ``content``, too."""
    texts = {row["page_id"]: row["content"] for row in rows}
    session.execute(
        insert(Record),
        [{name: value for name, value in row.items() if name != "content"} for row in rows],
    )
    stored = session.execute(
        select(Record.id, Record.page_id).where(Record.page_id.in_(texts))
    ).all()
    session.execute(
        insert(RecordText),
        [{"record_id": one, "content": texts[page_id]} for one, page_id in stored],
    )
    session.execute(
        insert(RecordMetadata), [{"record_id": one, "state": "due"} for one, _ in stored]
    )
