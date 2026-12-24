"""Proposals, judgements and chats, what they have cost, and a rule that asks."""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The first profile was marked for a chat that did not exist yet. An admin chooses it, since
    # every user can spend money through it.
    op.execute(sa.text("UPDATE llm_profiles SET for_chat = 0"))
    op.create_table(
        "chats",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=True),
        sa.Column("source_name", sa.String(), nullable=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("waits_for", sa.JSON(), nullable=True),
        sa.Column("tries", sa.Integer(), nullable=False),
        sa.Column("cap", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("active_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("state IN ('idle', 'working', 'waiting')", name=op.f("ck_chats_state")),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name=op.f("fk_chats_source_id_sources"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_chats_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chats")),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f("ix_chats_source_id"), "chats", ["source_id"])
    op.create_index(op.f("ix_chats_state"), "chats", ["state"])
    op.create_index(op.f("ix_chats_user_id"), "chats", ["user_id"])
    op.create_table(
        "chat_messages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("chat_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("content", sa.String(), nullable=False),
        sa.Column("calls", sa.JSON(), nullable=True),
        sa.Column("call_id", sa.String(), nullable=True),
        sa.Column("once", sa.String(), nullable=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "role IN ('user', 'assistant', 'tool', 'event')", name=op.f("ck_chat_messages_role")
        ),
        sa.ForeignKeyConstraint(
            ["chat_id"],
            ["chats.id"],
            name=op.f("fk_chat_messages_chat_id_chats"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_messages")),
        sa.UniqueConstraint("chat_id", "once", name=op.f("uq_chat_messages_chat_id_once")),
        sqlite_autoincrement=True,
    )
    op.create_table(
        "judgements",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("chat_id", sa.Integer(), nullable=True),
        sa.Column("among", sa.String(), nullable=False),
        sa.Column("wish", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("progress", sa.JSON(), nullable=False),
        sa.Column("cap", sa.Float(), nullable=True),
        sa.Column("automatic", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "among IN ('all', 'open', 'selected')", name=op.f("ck_judgements_among")
        ),
        sa.CheckConstraint(
            "state IN ('waiting', 'judging', 'done', 'failed', 'cancelled')",
            name=op.f("ck_judgements_state"),
        ),
        sa.ForeignKeyConstraint(
            ["chat_id"], ["chats.id"], name=op.f("fk_judgements_chat_id_chats"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_judgements_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name=op.f("fk_judgements_source_id_sources"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_judgements")),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f("ix_judgements_chat_id"), "judgements", ["chat_id"])
    op.create_index(op.f("ix_judgements_source_id_state"), "judgements", ["source_id", "state"])
    op.create_index(op.f("ix_judgements_state"), "judgements", ["state"])
    op.create_table(
        "llm_usage",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=True),
        sa.Column("purpose", sa.String(), nullable=False),
        sa.Column("chat_id", sa.Integer(), nullable=True),
        sa.Column("judgement_id", sa.Integer(), nullable=True),
        sa.Column("source_id", sa.Integer(), nullable=True),
        sa.Column("tokens_input", sa.Integer(), nullable=False),
        sa.Column("tokens_cached", sa.Integer(), nullable=False),
        sa.Column("tokens_output", sa.Integer(), nullable=False),
        sa.Column("cost", sa.Float(), nullable=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("purpose IN ('chat', 'selection')", name=op.f("ck_llm_usage_purpose")),
        sa.ForeignKeyConstraint(
            ["chat_id"], ["chats.id"], name=op.f("fk_llm_usage_chat_id_chats"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["judgement_id"],
            ["judgements.id"],
            name=op.f("fk_llm_usage_judgement_id_judgements"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["llm_profiles.id"],
            name=op.f("fk_llm_usage_profile_id_llm_profiles"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name=op.f("fk_llm_usage_source_id_sources"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_usage")),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f("ix_llm_usage_at"), "llm_usage", ["at"])
    op.create_index(op.f("ix_llm_usage_chat_id"), "llm_usage", ["chat_id"])
    op.create_index(op.f("ix_llm_usage_judgement_id"), "llm_usage", ["judgement_id"])
    op.create_index(op.f("ix_llm_usage_profile_id"), "llm_usage", ["profile_id"])
    op.create_index(op.f("ix_llm_usage_source_id"), "llm_usage", ["source_id"])
    op.create_table(
        "proposals",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=True),
        sa.Column("chat_id", sa.Integer(), nullable=True),
        sa.Column("judgement_id", sa.Integer(), nullable=True),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("mark", sa.String(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("decided_by", sa.Integer(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('selection', 'source', 'metadata', 'set', 'settings', 'reading')",
            name=op.f("ck_proposals_kind"),
        ),
        sa.CheckConstraint(
            "state IN ('open', 'working', 'accepted', 'declined', 'expired', 'replaced', "
            "'unclear')",
            name=op.f("ck_proposals_state"),
        ),
        sa.ForeignKeyConstraint(
            ["chat_id"], ["chats.id"], name=op.f("fk_proposals_chat_id_chats"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_proposals_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["users.id"],
            name=op.f("fk_proposals_decided_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["judgement_id"],
            ["judgements.id"],
            name=op.f("fk_proposals_judgement_id_judgements"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name=op.f("fk_proposals_source_id_sources"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_proposals")),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f("ix_proposals_chat_id"), "proposals", ["chat_id"])
    op.create_index(op.f("ix_proposals_judgement_id"), "proposals", ["judgement_id"])
    op.create_index(op.f("ix_proposals_source_id_state"), "proposals", ["source_id", "state"])
    op.create_index(op.f("ix_proposals_state"), "proposals", ["state"])
    # SQLite copies the table for this; nothing refers to it.
    with op.batch_alter_table("selection_rules") as batch:
        batch.alter_column("take", existing_type=sa.Boolean(), nullable=True)
    op.create_index(
        op.f("ix_pages_source_id_origin_decided_by"), "pages", ["source_id", "origin", "decided_by"]
    )
    op.add_column("pages", sa.Column("doubt", sa.String(), nullable=True))
    op.create_index(op.f("ix_pages_source_id_moved_at"), "pages", ["source_id", "moved_at"])
    op.create_index(
        "ix_pages_doubt",
        "pages",
        ["source_id", "decision"],
        sqlite_where=sa.text("doubt IS NOT NULL"),
    )
    op.add_column("sources", sa.Column("wish", sa.String(), nullable=True))
    op.add_column("sources", sa.Column("check_fit", sa.Boolean(), nullable=True))
    # Also a copy: SQLAlchemy does not see "ON DELETE" at a column that was added. It would forget
    # the ids that were used once, so the last one is put back.
    last = op.get_bind().scalar(sa.text("SELECT seq FROM sqlite_sequence WHERE name = 'updates'"))
    with op.batch_alter_table("updates", table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.add_column(sa.Column("judgement_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            op.f("fk_updates_judgement_id_judgements"),
            "judgements",
            ["judgement_id"],
            ["id"],
            ondelete="SET NULL",
        )
    if last is not None:
        op.execute("DELETE FROM sqlite_sequence WHERE name = 'updates'")
        op.execute(f"INSERT INTO sqlite_sequence VALUES ('updates', {int(last)})")  # noqa: S608
    op.create_index(op.f("ix_updates_judgement_id"), "updates", ["judgement_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_updates_judgement_id"), "updates")
    with op.batch_alter_table("updates", table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.drop_column("judgement_id")
    op.drop_column("sources", "check_fit")
    op.drop_column("sources", "wish")
    op.drop_index("ix_pages_doubt", "pages")
    op.drop_index(op.f("ix_pages_source_id_moved_at"), "pages")
    op.drop_column("pages", "doubt")
    op.drop_index(op.f("ix_pages_source_id_origin_decided_by"), "pages")
    # What such a rule holds back is open already.
    op.execute("UPDATE pages SET decided_by = NULL WHERE decision = 'open'")
    op.execute("DELETE FROM selection_rules WHERE take IS NULL")
    with op.batch_alter_table("selection_rules") as batch:
        batch.alter_column("take", existing_type=sa.Boolean(), nullable=False)
    for table in ("proposals", "llm_usage", "judgements", "chat_messages", "chats"):
        op.drop_table(table)
