"""What is over and of no use any more goes once a day, in portions between which others can write.

- Proposals and judgements that ended before a moment. What a judgement has cost stays: the rows of
  `LlmUsage` only lose the name of what they were for.
- The searches for pages, except the last ten of a source.
- Logins that have ended.

Chats stay, and so does what is still going on or is still needed.
"""

from datetime import datetime
from typing import Any, Final

import structlog
from sqlalchemy import ColumnElement, and_, delete, exists, func, or_, select
from sqlalchemy.orm import aliased

from harvester.accounts.models import LoginSession
from harvester.db import Base, Database
from harvester.proposals.models import KEPT_OPEN, Proposal
from harvester.selection.models import Judgement
from harvester.sources.models import Discovery
from harvester.updates.models import Update

KEPT_DISCOVERIES: Final = 10  # of a source
_PORTION: Final = 500

_log = structlog.get_logger(__name__)


def clean_some(database: Database, now: datetime, ended_before: datetime | None) -> bool:
    """Remove a portion; False: nothing is left. ``ended_before``: None keeps the proposals and
    the judgements."""
    steps: list[tuple[type[Base], Any, ColumnElement[bool]]] = [
        (LoginSession, LoginSession.id, LoginSession.expires_at <= now),
        (Discovery, Discovery.id, _OLD_DISCOVERY),
    ]
    if ended_before is not None:
        # The proposals first, since a judgement stays as long as its proposal.
        steps.append((Proposal, Proposal.id, _is_old_proposal(ended_before)))
        steps.append((Judgement, Judgement.id, _is_old_judgement(ended_before)))
    for table, key, is_old in steps:
        with database.read() as session:  # so that nobody waits when there is nothing
            ids = session.scalars(select(key).where(is_old).limit(_PORTION)).all()
        if not ids:
            continue
        with database.write() as session:
            gone = session.scalars(
                delete(table).where(key.in_(ids), is_old).returning(key),
                execution_options={"synchronize_session": False},
            ).all()
        if gone:
            _log.info("rows_cleaned_up", table=table.__tablename__, rows=len(gone))
            return True
    return False


_IS_OPEN_UPDATE: Final = Update.finished_at.is_(None)
_later: Final = aliased(Discovery)
_ENDED: Final = ("finished", "failed", "cancelled")
_OLD_DISCOVERY: Final = and_(
    Discovery.state.in_(_ENDED),
    Discovery.job_id.is_(None),  # else the worker still has to delete the job
    select(func.count())
    .where(_later.source_id == Discovery.source_id, _later.id > Discovery.id)
    .scalar_subquery()
    >= KEPT_DISCOVERIES,
    # The next one compares itself with the last one that went well.
    or_(
        Discovery.state != "finished",
        exists().where(
            *(_later.source_id == Discovery.source_id, _later.id > Discovery.id),
            _later.state == "finished",
        ),
    ),
    ~exists().where(Update.discovery_id == Discovery.id, _IS_OPEN_UPDATE),
)


def _is_old_proposal(before: datetime) -> ColumnElement[bool]:
    ended_at = func.coalesce(Proposal.decided_at, Proposal.created_at)
    return or_(
        and_(
            Proposal.state.not_in(("open", "working")),
            ended_at < before,
            # Else a chat has not heard yet what came of the reading.
            func.json_extract(Proposal.result, "$.reads").is_(None),
        ),
        # Nobody has looked at it for so long that nobody can accept it any more.
        and_(Proposal.state == "open", Proposal.created_at < before - KEPT_OPEN),
    )


def _is_old_judgement(before: datetime) -> ColumnElement[bool]:
    return and_(
        Judgement.finished_at < before,
        ~exists().where(Proposal.judgement_id == Judgement.id),
        ~exists().where(Update.judgement_id == Judgement.id, _IS_OPEN_UPDATE),
        # Without the last one of its own accord the hits would be judged, and paid, once more.
        or_(
            ~Judgement.automatic,
            exists().where(
                Discovery.source_id == Judgement.source_id,
                Discovery.created_at > Judgement.created_at,
            ),
        ),
    )
