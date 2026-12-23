"""Alembic environment. `harvester.db.migrate` passes the connection; there is no alembic.ini."""

from alembic import context

from harvester.accounts import models  # noqa: F401 - puts the tables into the metadata
from harvester.db import Base

context.configure(
    connection=context.config.attributes["connection"],
    target_metadata=Base.metadata,
    render_as_batch=True,  # SQLite changes a table by copying it
)
with context.begin_transaction():
    context.run_migrations()
