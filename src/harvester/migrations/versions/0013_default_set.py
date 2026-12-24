"""Which metadata set new sources get, and the templates that nobody is offered. The start marks
the first default, since the templates come only then."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

_COLUMNS = ("is_default", "hidden")


def upgrade() -> None:
    for name in _COLUMNS:
        op.add_column(
            "metadata_sets", sa.Column(name, sa.Boolean(), nullable=False, server_default="0")
        )


def downgrade() -> None:
    for name in _COLUMNS:
        op.drop_column("metadata_sets", name)
