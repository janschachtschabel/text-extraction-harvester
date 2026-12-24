"""The real service with a clock that a test sets forward. The file in ``CLOCK_FILE`` holds how
many seconds it is ahead."""

import functools
import os
from datetime import datetime, timedelta
from pathlib import Path

from harvester import server
from harvester.app import create_public_app
from harvester.db import utcnow
from harvester.queue.timing import Alarm

_LOOK: timedelta = timedelta(seconds=0.2)


def _now() -> datetime:
    return utcnow() + timedelta(seconds=float(Path(os.environ["CLOCK_FILE"]).read_text()))


def main() -> None:
    wait_until = Alarm.wait_until

    async def look_often(self: Alarm, moment: datetime | None) -> None:
        """Nobody rings when the clock is set forward."""
        soon = _now() + _LOOK
        await wait_until(self, soon if moment is None else min(moment, soon))

    Alarm.wait_until = look_often  # type: ignore[method-assign]
    build = functools.partial(create_public_app, now=_now)
    server.create_public_app = build  # type: ignore[attr-defined]
    server.main()


if __name__ == "__main__":
    main()
