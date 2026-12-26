"""Jobs that are over can leave the list."""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

_JOBS = ("runs", "discoveries", "judgements", "llm_jobs", "updates")


def upgrade() -> None:
    for table in _JOBS:
        op.add_column(table, sa.Column("hidden_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    for table in _JOBS:
        op.drop_column(table, "hidden_at")
