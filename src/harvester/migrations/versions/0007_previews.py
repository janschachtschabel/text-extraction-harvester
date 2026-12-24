"""Preview images. The sources of before keep to what their pages name, so that an update takes no
screenshots by itself."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Not in a batch, which would forget the ids that were used once.
    op.execute(
        "ALTER TABLE sources ADD COLUMN preview VARCHAR DEFAULT 'page' NOT NULL "
        "CONSTRAINT ck_sources_preview "
        "CHECK (preview IN ('page_or_screenshot', 'screenshot', 'page', 'none'))"
    )
    op.add_column(
        "sources", sa.Column("preview_public", sa.Boolean(), nullable=False, server_default="1")
    )
    # As `own_image` finds it, or nearly: the next reading of the page says it exactly.
    op.execute("ALTER TABLE records ADD COLUMN own_image BOOLEAN DEFAULT '0' NOT NULL")
    op.execute(
        "UPDATE records SET own_image = 1 WHERE EXISTS ("
        "SELECT 1 FROM json_each(records.page_data, '$.images') AS one WHERE one.type = 'object' "
        "AND (CASE one.type WHEN 'object' THEN json_extract(one.value, '$.url') END) "
        "GLOB 'http*://[^/ ]*' "
        "AND json_extract(one.value, '$.url') NOT LIKE '% %')"
    )
    op.create_table(
        "previews",
        sa.Column("record_id", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("token", sa.String(), nullable=False),
        sa.Column("bytes", sa.Integer(), nullable=True),
        sa.Column("content_hash", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt", sa.DateTime(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "state IN ('waiting', 'done', 'failed', 'removed')", name=op.f("ck_previews_state")
        ),
        sa.ForeignKeyConstraint(
            ["record_id"],
            ["records.id"],
            name=op.f("fk_previews_record_id_records"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name=op.f("fk_previews_source_id_sources"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("record_id", name=op.f("pk_previews")),
        sa.UniqueConstraint("token", name=op.f("uq_previews_token")),
    )
    op.create_index(
        op.f("ix_previews_source_id_state_record_id"),
        "previews",
        ["source_id", "state", "record_id"],
    )


def downgrade() -> None:
    op.drop_table("previews")
    op.drop_column("records", "own_image")
    with op.batch_alter_table("sources", table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.drop_constraint(op.f("ck_sources_preview"), type_="check")
        batch.drop_column("preview")
        batch.drop_column("preview_public")
