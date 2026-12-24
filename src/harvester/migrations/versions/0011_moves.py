"""What tells the reader of a link that a page has come or gone, an error page from a new text, a
link that waits for an admin, and since when a language model has answered about a page."""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("pages", "moved_at", sa.DateTime()),
    ("records", "text_hash", sa.String()),
    ("records", "replaced_hash", sa.String()),
    ("feeds", "stopped_at", sa.DateTime()),
    ("llm_answers", "first_at", sa.DateTime()),
)
_INDEX = "ix_records_run_id_text_hash_replaced_hash"


def upgrade() -> None:
    for table, name, kind in _COLUMNS:
        op.add_column(table, sa.Column(name, kind, nullable=True))
    op.create_index(op.f(_INDEX), "records", ["run_id", "text_hash", "replaced_hash"])


def downgrade() -> None:
    op.drop_index(op.f(_INDEX), "records")
    for table, name, _ in _COLUMNS:
        op.drop_column(table, name)
