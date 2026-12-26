"""Alembic environment. `harvester.db.migrate` passes the connection; there is no alembic.ini."""

from alembic import context

# The models put their tables into the metadata.
from harvester.accounts import models as _accounts  # noqa: F401
from harvester.chat import models as _chat  # noqa: F401
from harvester.db import Base
from harvester.exports import models as _exports  # noqa: F401
from harvester.feeds import models as _feeds  # noqa: F401
from harvester.llm import models as _llm  # noqa: F401
from harvester.metadata import models as _metadata  # noqa: F401
from harvester.previews import models as _previews  # noqa: F401
from harvester.proposals import models as _proposals  # noqa: F401
from harvester.queue import models as _queue  # noqa: F401
from harvester.records import models as _records  # noqa: F401
from harvester.rules import models as _rules  # noqa: F401
from harvester.selection import models as _selection  # noqa: F401
from harvester.sources import models as _sources  # noqa: F401
from harvester.updates import models as _updates  # noqa: F401
from harvester.workers import models as _workers  # noqa: F401

context.configure(
    connection=context.config.attributes["connection"],
    target_metadata=Base.metadata,
    render_as_batch=True,  # SQLite changes a table by copying it
)
with context.begin_transaction():
    context.run_migrations()
