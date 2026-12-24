"""The figures of the queue for ``/metrics``. The pages by outcome are counted as they happen; the
states are read when somebody asks."""

from typing import Final

from prometheus_client import Counter, Gauge

from harvester.queue.store import QueueStore
from harvester.workers.service import WorkerService

PAGES: Final = Counter(
    "harvester_pages", "Attempts to read a page, by how they ended.", ["outcome"]
)
_TASKS: Final = Gauge("harvester_tasks", "Pages in the queue and read ones, by state.", ["state"])
_WORKERS: Final = Gauge(
    "harvester_worker_state", "1 for the present state of each worker.", ["worker_id", "state"]
)

for _outcome in ("done", "partial", "failed", "retried"):
    PAGES.labels(_outcome)  # shows 0 from the start


def read_states(store: QueueStore, workers: WorkerService) -> None:
    """Bring the states to the present. Uses the database and blocks."""
    for state, count in store.counts().items():
        _TASKS.labels(state).set(count)
    views = workers.list_workers()
    _WORKERS.clear()
    for view in views:
        _WORKERS.labels(str(view.id), view.state).set(1)
