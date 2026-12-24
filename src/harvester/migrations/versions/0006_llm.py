"""Language models: profiles, answers, jobs, and what a source wants from them."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def _counter(name: str) -> sa.Column[int]:
    return sa.Column(name, sa.Integer(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "llm_profiles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("name_key", sa.String(), nullable=False),
        sa.Column("base_url", sa.String(), nullable=False),
        sa.Column("api_key", sa.String(), nullable=True),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("reasoning_effort", sa.String(), nullable=True),
        sa.Column("calls_at_once", sa.Integer(), nullable=False),
        sa.Column("requests_per_minute", sa.Integer(), nullable=True),
        sa.Column("price_input", sa.Float(), nullable=True),
        sa.Column("price_cached", sa.Float(), nullable=True),
        sa.Column("price_output", sa.Float(), nullable=True),
        sa.Column("text_tokens", sa.Integer(), nullable=False),
        sa.Column("mode", sa.String(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("for_metadata", sa.Boolean(), nullable=False),
        sa.Column("for_chat", sa.Boolean(), nullable=False),
        sa.Column("checked_at", sa.DateTime(), nullable=True),
        sa.Column("check_result", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "mode IN ('schema', 'json', 'plain')", name=op.f("ck_llm_profiles_mode")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_profiles")),
        sa.UniqueConstraint("name_key", name=op.f("uq_llm_profiles_name_key")),
        sqlite_autoincrement=True,
    )
    for name in ("for_metadata", "for_chat"):
        op.create_index(
            op.f(f"ix_llm_profiles_{name}"),
            "llm_profiles",
            [name],
            unique=True,
            sqlite_where=sa.text(name),
        )
    op.create_table(
        "llm_answers",
        sa.Column("record_id", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("request_hash", sa.String(), nullable=False),
        sa.Column("question_hash", sa.String(), nullable=False),
        sa.Column("content_hash", sa.String(), nullable=False),
        sa.Column("answer", sa.JSON(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=True),
        sa.Column("set_id", sa.Integer(), nullable=False),
        sa.Column("set_version", sa.Integer(), nullable=False),
        _counter("tokens_input"),
        _counter("tokens_cached"),
        _counter("tokens_output"),
        sa.Column("cost", sa.Float(), nullable=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("stage IN ('base', 'extension')", name=op.f("ck_llm_answers_stage")),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["llm_profiles.id"],
            name=op.f("fk_llm_answers_profile_id_llm_profiles"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["record_id"],
            ["records.id"],
            name=op.f("fk_llm_answers_record_id_records"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("record_id", "stage", name=op.f("pk_llm_answers")),
    )
    op.create_table(
        "llm_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("only", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("profile_id", sa.Integer(), nullable=True),
        sa.Column("cap", sa.Float(), nullable=True),
        _counter("records"),
        _counter("done"),
        _counter("skipped"),
        _counter("failed"),
        _counter("calls"),
        _counter("tokens_input"),
        _counter("tokens_cached"),
        _counter("tokens_output"),
        sa.Column("cost", sa.Float(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("kind IN ('run', 'recompute', 'record')", name=op.f("ck_llm_jobs_kind")),
        sa.CheckConstraint("only IN ('missing', 'all')", name=op.f("ck_llm_jobs_only")),
        sa.CheckConstraint(
            "state IN ('active', 'paused', 'stopped', 'done')", name=op.f("ck_llm_jobs_state")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_llm_jobs_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["llm_profiles.id"],
            name=op.f("fk_llm_jobs_profile_id_llm_profiles"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["runs.id"], name=op.f("fk_llm_jobs_run_id_runs"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name=op.f("fk_llm_jobs_source_id_sources"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_jobs")),
        sqlite_autoincrement=True,
    )
    for name in ("source_id", "run_id", "state", "profile_id"):
        op.create_index(op.f(f"ix_llm_jobs_{name}"), "llm_jobs", [name])
    op.create_table(
        "llm_tasks",
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("record_id", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        _counter("attempts"),
        _counter("limited"),
        sa.Column("next_attempt", sa.DateTime(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.CheckConstraint(
            "state IN ('waiting', 'done', 'failed', 'skipped')", name=op.f("ck_llm_tasks_state")
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["llm_jobs.id"],
            name=op.f("fk_llm_tasks_job_id_llm_jobs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["record_id"],
            ["records.id"],
            name=op.f("fk_llm_tasks_record_id_records"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("job_id", "record_id", name=op.f("pk_llm_tasks")),
    )
    op.create_index(op.f("ix_llm_tasks_record_id"), "llm_tasks", ["record_id"])
    op.create_index(
        op.f("ix_llm_tasks_job_id_state_record_id"), "llm_tasks", ["job_id", "state", "record_id"]
    )
    # Not as a batch, as in 0005: the ids of removed sources stay unused.
    op.add_column(
        "sources", sa.Column("llm_enabled", sa.Boolean(), nullable=False, server_default="0")
    )
    op.execute(
        "ALTER TABLE sources ADD COLUMN llm_profile_id INTEGER "
        "CONSTRAINT fk_sources_llm_profile_id_llm_profiles REFERENCES llm_profiles (id)"
    )
    op.add_column("sources", sa.Column("llm_cap", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("sources", table_kwargs={"sqlite_autoincrement": True}) as batch:
        for name in ("llm_enabled", "llm_profile_id", "llm_cap"):
            batch.drop_column(name)
    for table in ("llm_tasks", "llm_jobs", "llm_answers", "llm_profiles"):
        op.drop_table(table)
