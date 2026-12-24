"""How long a test waits, and how it finds code that is slow.

The tests also run where everything takes twice as long or longer: on the runners of GitHub, or
beside other work. So a limit must tell slow code from a slow computer:

- A test that waits for something waits long, for only a failure takes that long.
- Work of our own process is measured in the time of its processor (`cost_of`), which what runs
  beside it does not lengthen much. The limit is several times what the work needs.
- Whether somebody holds up others is compared with the length of the whole (`in_turns`).
- What the service does at which time is tested on a clock that is simulated
  (`queue_tools.SimulatedTime`)."""

import time
from collections.abc import Callable
from typing import Final

WAIT: Final = 90.0
"""Seconds that a test waits for something that must happen."""

WHOLE: Final = 300.0
"""Seconds for all of a test that waits more than once: more than `WAIT`, whose message says
more."""


def cost_of(work: Callable[[], object], limit: float, *, tries: int = 3) -> float:
    """The seconds of the processor that ``work`` takes, in all threads of this process: of the
    first try within ``limit``, else of the cheapest. What is slow by itself is so each time."""
    costs = []
    for _ in range(tries):
        began = time.process_time()
        work()
        costs.append(time.process_time() - began)
        if costs[-1] < limit:
            break
    return min(costs)


def in_turns(waits: list[float], whole: float) -> bool:
    """Whether nobody waited for a large part of ``whole``, the time of the work beside it."""
    return max(waits) < max(whole / 3, 1)
