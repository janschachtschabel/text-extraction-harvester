"""Updates, their schedules and the history of the records. No source gets a schedule by itself."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

# Not in a batch, which would copy the tables and forget the ids that were used once.
_COLUMNS = {
    "pages": (
        ("missed", "INTEGER DEFAULT '0' NOT NULL"),
        ("read_lastmod", "VARCHAR"),
        (
            "gone_by",
            "VARCHAR CONSTRAINT ck_pages_gone_by CHECK (gone_by IN ('answer', 'missing', 'list'))",
        ),
    ),
    "sources": (
        (
            "schedule",
            "VARCHAR DEFAULT 'never' NOT NULL CONSTRAINT ck_sources_schedule "
            "CHECK (schedule IN ('never', 'daily', 'weekly', 'monthly'))",
        ),
        ("schedule_at", "VARCHAR"),
        ("schedule_day", "INTEGER"),
        ("next_update_at", "DATETIME"),
        (
            "schedule_by",
            "INTEGER CONSTRAINT fk_sources_schedule_by_users REFERENCES users (id)",
        ),
    ),
    "runs": (("counts", "JSON"),),
    "record_metadata": (("cause_run_id", "INTEGER"),),
}
_CHECKS = {"pages": "ck_pages_gone_by", "sources": "ck_sources_schedule"}


def upgrade() -> None:
    for table, columns in _COLUMNS.items():
        for name, definition in columns:
            op.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    # Until now only a new list has made pages go.
    op.execute("UPDATE pages SET gone_by = 'list' WHERE gone_at IS NOT NULL")
    op.create_index(op.f("ix_sources_next_update_at"), "sources", ["next_update_at"])
    op.create_table(
        "updates",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("trigger", sa.String(), nullable=False),
        sa.Column("read_all", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("discovery_id", sa.Integer(), nullable=True),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("llm_job_id", sa.Integer(), nullable=True),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "state IN ('waiting', 'finding', 'reading', 'describing', 'done', 'failed', "
            "'cancelled')",
            name=op.f("ck_updates_state"),
        ),
        sa.CheckConstraint("trigger IN ('user', 'schedule')", name=op.f("ck_updates_trigger")),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_updates_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["discovery_id"],
            ["discoveries.id"],
            name=op.f("fk_updates_discovery_id_discoveries"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["llm_job_id"],
            ["llm_jobs.id"],
            name=op.f("fk_updates_llm_job_id_llm_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["runs.id"], name=op.f("fk_updates_run_id_runs"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name=op.f("fk_updates_source_id_sources"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_updates")),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f("ix_updates_source_id_state"), "updates", ["source_id", "state"])
    for column in ("state", "discovery_id", "run_id", "llm_job_id"):
        op.create_index(op.f(f"ix_updates_{column}"), "updates", [column])
    op.create_table(
        "changes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("record_id", sa.Integer(), nullable=False),
        sa.Column("update_id", sa.Integer(), nullable=True),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("old", sa.JSON(), nullable=True),
        sa.Column("new", sa.JSON(), nullable=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["record_id"],
            ["records.id"],
            name=op.f("fk_changes_record_id_records"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["runs.id"], name=op.f("fk_changes_run_id_runs"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["update_id"],
            ["updates.id"],
            name=op.f("fk_changes_update_id_updates"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_changes")),
    )
    op.create_index(op.f("ix_changes_record_id_at"), "changes", ["record_id", "at"])
    for column in ("update_id", "run_id", "at"):
        op.create_index(op.f(f"ix_changes_{column}"), "changes", [column])


def downgrade() -> None:
    op.drop_table("changes")
    op.drop_table("updates")
    op.drop_index(op.f("ix_sources_next_update_at"), "sources")
    for table, columns in _COLUMNS.items():
        kept = {"sqlite_autoincrement": True} if table in ("pages", "sources") else {}
        with op.batch_alter_table(table, table_kwargs=kept) as batch:
            if table in _CHECKS:
                batch.drop_constraint(op.f(_CHECKS[table]), type_="check")
            for name, _ in columns:
                batch.drop_column(name)
