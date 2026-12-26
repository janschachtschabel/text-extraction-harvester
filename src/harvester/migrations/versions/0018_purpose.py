"""Orders that are read once beside the sources that are kept up to date, sources without metadata,
an update once a year, and a file with all texts. All that is there stays a source with metadata."""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

_EVERY = "'never', 'daily', 'weekly', 'monthly'"
_FORMATS = "'json', 'jsonl', 'csv', 'zip'"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE sources ADD COLUMN purpose VARCHAR DEFAULT 'keep' NOT NULL "
        "CONSTRAINT ck_sources_purpose CHECK (purpose IN ('once', 'keep'))"
    )
    op.execute("ALTER TABLE sources ADD COLUMN with_metadata BOOLEAN DEFAULT '1' NOT NULL")
    op.add_column("sources", sa.Column("schedule_month", sa.Integer(), nullable=True))
    _allow("sources", "schedule", f"{_EVERY}, 'yearly'")
    _allow("exports", "format", f"{_FORMATS}, 'text'")


def downgrade() -> None:
    op.execute("DELETE FROM exports WHERE format = 'text'")
    # Nothing that is there would come as rarely as that.
    op.execute(
        """UPDATE sources SET schedule = 'never', schedule_at = NULL, schedule_day = NULL,
        next_update_at = NULL, schedule_by = NULL WHERE schedule = 'yearly'"""
    )
    _allow("exports", "format", _FORMATS)
    _allow("sources", "schedule", _EVERY)
    with op.batch_alter_table("sources", table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.drop_constraint(op.f("ck_sources_purpose"), type_="check")
        for name in ("purpose", "with_metadata", "schedule_month"):
            batch.drop_column(name)


def _allow(table: str, column: str, values: str) -> None:
    """What the column can say. SQLite copies the table for this, which would forget the ids that
    were used once, so the last one is put back."""
    query = f"SELECT seq FROM sqlite_sequence WHERE name = '{table}'"  # noqa: S608
    last = op.get_bind().scalar(sa.text(query))
    name = op.f(f"ck_{table}_{column}")
    with op.batch_alter_table(table, table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.drop_constraint(name, type_="check")
        batch.create_check_constraint(name, f"{column} IN ({values})")
    if last is not None:
        op.execute(f"DELETE FROM sqlite_sequence WHERE name = '{table}'")  # noqa: S608
        op.execute(f"INSERT INTO sqlite_sequence VALUES ('{table}', {int(last)})")  # noqa: S608
