"""Rules for a website: whether they are on, what found words mean, the words that nobody has
decided about yet, the rules that find nothing any more, and the jobs that look for rules."""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rule_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("wanted", sa.JSON(), nullable=False),
        sa.Column("progress", sa.JSON(), nullable=False),
        sa.Column("found", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("kind IN ('places', 'words')", name=op.f("ck_rule_jobs_kind")),
        sa.CheckConstraint(
            "state IN ('waiting', 'working', 'done', 'failed', 'cancelled')",
            name=op.f("ck_rule_jobs_state"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_rule_jobs_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name=op.f("fk_rule_jobs_source_id_sources"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rule_jobs")),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f("ix_rule_jobs_source_id_kind"), "rule_jobs", ["source_id", "kind"])
    op.create_index(op.f("ix_rule_jobs_state"), "rule_jobs", ["state"])
    op.add_column(
        "sources", sa.Column("rules_on", sa.Boolean(), nullable=False, server_default="0")
    )
    op.add_column("sources", sa.Column("value_map", sa.JSON(), nullable=False, server_default="{}"))
    # Selectors that are there have worked so far.
    op.execute("UPDATE sources SET rules_on = 1 WHERE selectors <> '{}'")
    op.add_column("records", sa.Column("lost", sa.JSON(), nullable=True))
    op.create_index(
        "ix_records_lost", "records", ["source_id"], sqlite_where=sa.text("lost IS NOT NULL")
    )
    op.add_column("record_metadata", sa.Column("words", sa.JSON(), nullable=True))
    op.create_index(
        "ix_record_metadata_words",
        "record_metadata",
        ["record_id"],
        sqlite_where=sa.text("words <> '{}'"),
    )
    _usage("'chat', 'selection', 'rules'", "0019")


def downgrade() -> None:
    op.execute("DELETE FROM llm_usage WHERE purpose = 'rules'")
    _usage("'chat', 'selection'", "0017")
    op.drop_index("ix_record_metadata_words", table_name="record_metadata")
    op.drop_column("record_metadata", "words")
    op.drop_index("ix_records_lost", table_name="records")
    op.drop_column("records", "lost")
    op.drop_column("sources", "value_map")
    op.drop_column("sources", "rules_on")
    op.drop_table("rule_jobs")


def _usage(purposes: str, to: str) -> None:
    """As in 0016: SQLite copies the table and would forget the ids that were used once."""
    last = op.get_bind().scalar(sa.text("SELECT seq FROM sqlite_sequence WHERE name = 'llm_usage'"))
    name, index = op.f("fk_llm_usage_rule_job_id_rule_jobs"), op.f("ix_llm_usage_rule_job_id")
    with op.batch_alter_table("llm_usage", table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.drop_constraint(op.f("ck_llm_usage_purpose"), type_="check")
        batch.create_check_constraint(op.f("ck_llm_usage_purpose"), f"purpose IN ({purposes})")
        if to == "0019":
            batch.add_column(sa.Column("rule_job_id", sa.Integer(), nullable=True))
            batch.create_foreign_key(
                name, "rule_jobs", ["rule_job_id"], ["id"], ondelete="SET NULL"
            )
            batch.create_index(index, ["rule_job_id"])
        else:
            batch.drop_index(index)
            batch.drop_constraint(name, type_="foreignkey")
            batch.drop_column("rule_job_id")
    if last is not None:
        op.execute("DELETE FROM sqlite_sequence WHERE name = 'llm_usage'")
        op.execute(f"INSERT INTO sqlite_sequence VALUES ('llm_usage', {int(last)})")  # noqa: S608
