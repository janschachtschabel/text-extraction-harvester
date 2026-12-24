"""Metadata sets, vocabularies and the values of the records."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def _json(name: str) -> sa.Column[object]:
    """A JSON object that the rows of before get empty."""
    return sa.Column(name, sa.JSON(), nullable=False, server_default="{}")


def upgrade() -> None:
    op.create_table(
        "vocabularies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("name", sa.JSON(), nullable=False),
        sa.Column("closed", sa.Boolean(), nullable=False),
        sa.Column("builtin", sa.Boolean(), nullable=False),
        sa.Column("entries", sa.JSON(), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("edits", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vocabularies")),
        sa.UniqueConstraint("key", name=op.f("uq_vocabularies_key")),
        sqlite_autoincrement=True,
    )
    op.create_table(
        "metadata_sets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("builtin_key", sa.String(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("edits", sa.Integer(), nullable=False),
        sa.Column("definition", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_metadata_sets_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_metadata_sets")),
        sa.UniqueConstraint("builtin_key", name=op.f("uq_metadata_sets_builtin_key")),
        sa.UniqueConstraint("name", name=op.f("uq_metadata_sets_name")),
        sqlite_autoincrement=True,
    )
    op.create_table(
        "metadata_set_versions",
        sa.Column("set_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("definition", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["set_id"],
            ["metadata_sets.id"],
            name=op.f("fk_metadata_set_versions_set_id_metadata_sets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("set_id", "version", name=op.f("pk_metadata_set_versions")),
    )
    op.create_table(
        "record_metadata",
        sa.Column("record_id", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("set_id", sa.Integer(), nullable=True),
        sa.Column("set_version", sa.Integer(), nullable=True),
        sa.Column("fingerprint", sa.String(), nullable=True),
        sa.Column("values", sa.JSON(), nullable=False),
        sa.Column("notes", sa.JSON(), nullable=False),
        sa.Column("computed_at", sa.DateTime(), nullable=True),
        sa.Column("keeps_version", sa.Boolean(), nullable=False, server_default="0"),
        sa.CheckConstraint("state IN ('due', 'done')", name=op.f("ck_record_metadata_state")),
        sa.ForeignKeyConstraint(
            ["record_id"],
            ["records.id"],
            name=op.f("fk_record_metadata_record_id_records"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["set_id"],
            ["metadata_sets.id"],
            name=op.f("fk_record_metadata_set_id_metadata_sets"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("record_id", name=op.f("pk_record_metadata")),
    )
    op.create_index(op.f("ix_record_metadata_state"), "record_metadata", ["state"])
    op.create_index(
        op.f("ix_record_metadata_set_id_set_version"), "record_metadata", ["set_id", "set_version"]
    )
    op.create_table(
        "manual_values",
        sa.Column("record_id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("by", sa.Integer(), nullable=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["by"], ["users.id"], name=op.f("fk_manual_values_by_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["record_id"],
            ["records.id"],
            name=op.f("fk_manual_values_record_id_records"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("record_id", "key", name=op.f("pk_manual_values")),
    )
    # Not as a batch: a new table would forget the highest id, and that of a removed source would be
    # used again.
    op.execute(
        "ALTER TABLE sources ADD COLUMN metadata_set_id INTEGER "
        "CONSTRAINT fk_sources_metadata_set_id_metadata_sets REFERENCES metadata_sets (id)"
    )
    op.add_column("sources", sa.Column("extension", sa.String(), nullable=True))
    for name in ("fixed_values", "selectors", "import_map"):
        op.add_column("sources", _json(name))
    op.add_column("records", _json("selected_values"))
    op.add_column("exports", sa.Column("outdated", sa.Integer(), nullable=True))
    # The records of before get their metadata, too.
    op.execute(
        'INSERT INTO record_metadata (record_id, state, "values", notes) '
        "SELECT id, 'due', '{}', '{}' FROM records"
    )


def downgrade() -> None:
    op.drop_column("exports", "outdated")
    op.drop_column("records", "selected_values")
    with op.batch_alter_table("sources", table_kwargs={"sqlite_autoincrement": True}) as batch:
        for name in ("metadata_set_id", "extension", "fixed_values", "selectors", "import_map"):
            batch.drop_column(name)
    for table in (
        *("manual_values", "record_metadata", "metadata_set_versions"),
        *("metadata_sets", "vocabularies"),
    ):
        op.drop_table(table)
