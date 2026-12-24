"""Search orders: what they ask for, and the snippets of their hits."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sources", sa.Column("search", sa.JSON(), nullable=True))
    op.add_column("pages", sa.Column("snippet", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("pages", "snippet")
    op.drop_column("sources", "search")
