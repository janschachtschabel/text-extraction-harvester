"""``www.example.org`` and ``example.org`` are one website for the rate and the pauses, a pause
knows the pages that caused it, and what is open follows the agreement of its source."""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

# As in `site_of`: www.de keeps its name.
_WWW = "host LIKE 'www.%.%'"
_OVER = """contract AND state IN ('active', 'paused')
    AND source_id IN (SELECT id FROM sources WHERE NOT contract)"""


def upgrade() -> None:
    op.add_column(
        "site_pauses", sa.Column("causes", sa.JSON(), nullable=False, server_default="[]")
    )
    op.execute(f"UPDATE tasks SET host = substr(host, 5) WHERE {_WWW}")  # noqa: S608
    # Of two pauses the longer one holds.
    op.execute(
        f"""INSERT INTO site_pauses (host, until, step)
        SELECT substr(host, 5), until, step FROM site_pauses WHERE {_WWW}
        ON CONFLICT (host) DO UPDATE SET
            until = max(until, excluded.until), step = max(step, excluded.step)"""  # noqa: S608
    )
    op.execute(f"DELETE FROM site_pauses WHERE {_WWW}")  # noqa: S608
    # So far a run kept full extraction after it was switched off at the source.
    op.execute(
        f"""UPDATE tasks SET state = 'queued', worker_id = NULL, job_row_id = NULL,
        item_index = NULL
        WHERE state = 'sent' AND run_id IN (SELECT id FROM runs WHERE {_OVER})"""  # noqa: S608
    )
    op.execute(
        f"""UPDATE runs SET contract = 0, options = json_set(options, '$.contract', json('false'))
        WHERE {_OVER}"""  # noqa: S608
    )
    op.execute(
        """UPDATE discoveries SET stage = json_set(stage, '$.contract', json('true'))
        WHERE state IN ('waiting', 'running') AND job_id IS NOT NULL
            AND source_id IN (SELECT id FROM sources WHERE contract)"""
    )


def downgrade() -> None:
    op.drop_column("site_pauses", "causes")  # the shorter names stay: they are websites, too
