"""How long it takes to read pages, before it begins."""

import math
from collections.abc import Sequence

from harvester.queue.limits import RequestBudget
from harvester.sources.tree import TreeNode
from harvester.workers.client import MAX_BATCH_URLS
from harvester.workers.service import WorkerView


def least_minutes(
    pages: int,
    selected: int,
    websites: Sequence[TreeNode],
    workers: Sequence[WorkerView],
    *,
    per_minute: int,
    at_once: int,
) -> int:
    """The least time for ``pages`` of the ``selected`` ones. ``websites``: the first rows of the
    tree; ``workers``: those that can read them. A website gets so many pages per minute from
    every address in the internet, so the website with the most pages decides, unless the workers
    allow too few requests for all of them."""
    groups = len({one.group for one in workers}) or 1
    number = sum(row.more or 1 for row in websites) or 1
    # Of the largest one some may have been read already, but no more than of all together.
    largest = max((row.selected for row in websites if not row.more), default=0)
    largest = max(largest - (selected - pages), math.ceil(pages / number))
    minutes = largest / (per_minute * groups)
    if workers:
        batch = min(at_once * number, MAX_BATCH_URLS)
        minutes = max(minutes, pages / sum(_most_pages(one, batch) for one in workers))
    return max(math.ceil(minutes), 1)


def _most_pages(worker: WorkerView, batch: int) -> float:
    budget = RequestBudget()
    budget.per_minute = worker.limits.rate_limit_per_minute
    return budget.most_pages(batch)
