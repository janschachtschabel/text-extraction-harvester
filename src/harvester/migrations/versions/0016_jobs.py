"""Workers that a source has chosen, the proposals of a chat to stop a job, to change a metadata set
and to make a file, and what the list of all jobs needs to stay quick."""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

_KINDS = "'selection', 'source', 'metadata', 'set', 'settings', 'reading'"
_NEW = "'stop', 'set_change', 'file'"
_JOBS = ("runs", "discoveries", "judgements", "llm_jobs", "updates")


def upgrade() -> None:
    op.add_column("sources", sa.Column("worker_ids", sa.JSON(), nullable=True))
    _allow(f"{_KINDS}, {_NEW}")
    for table in _JOBS:
        op.create_index(op.f(f"ix_{table}_finished_at"), table, ["finished_at"])


def downgrade() -> None:
    for table in _JOBS:
        op.drop_index(op.f(f"ix_{table}_finished_at"), table)
    op.execute(f"DELETE FROM proposals WHERE kind IN ({_NEW})")  # noqa: S608
    _allow(_KINDS)
    op.drop_column("sources", "worker_ids")


def _allow(kinds: str) -> None:
    """The kinds of proposals. SQLite copies the table for this, which would forget the ids that
    were used once, so the last one is put back."""
    last = op.get_bind().scalar(sa.text("SELECT seq FROM sqlite_sequence WHERE name = 'proposals'"))
    with op.batch_alter_table("proposals", table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.drop_constraint(op.f("ck_proposals_kind"), type_="check")
        batch.create_check_constraint(op.f("ck_proposals_kind"), f"kind IN ({kinds})")
    if last is not None:
        op.execute("DELETE FROM sqlite_sequence WHERE name = 'proposals'")
        op.execute(f"INSERT INTO sqlite_sequence VALUES ('proposals', {int(last)})")  # noqa: S608
