"""What the tests of the sources share."""

from datetime import UTC, datetime

from harvester.accounts.models import User
from harvester.db import Database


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
