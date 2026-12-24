"""The least time that reading takes: the largest website decides, or the workers do."""

from types import SimpleNamespace
from typing import Any

import pytest

from harvester.sources.reading import least_minutes


def website(selected: int, more: int = 0) -> Any:
    return SimpleNamespace(selected=selected, more=more)


def worker(group: str = "a", per_minute: int | None = None) -> Any:
    return SimpleNamespace(group=group, limits=SimpleNamespace(rate_limit_per_minute=per_minute))


@pytest.mark.parametrize(
    ("pages", "selected", "websites", "workers", "minutes"),
    [
        (1, 1, [website(1)], [worker()], 1),
        (600, 600, [website(600)], [worker()], 10),
        (600, 600, [website(600)], [], 10),  # nobody can read them yet
        (600, 600, [website(600)], [worker(), worker("b")], 5),  # from two addresses
        (600, 600, [website(600)], [worker(), worker("a")], 10),
        (600, 600, [website(300), website(300)], [worker()], 5),
        (60, 600, [website(600)], [worker()], 1),  # the others were read already
        (600, 600, [website(120), website(480, more=4)], [worker()], 2),
    ],
)
def test_least_minutes(
    pages: int, selected: int, websites: list[Any], workers: list[Any], minutes: int
) -> None:
    found = least_minutes(pages, selected, websites, workers, per_minute=60, at_once=2)
    assert found == minutes


def test_a_worker_that_allows_few_requests() -> None:
    slow = least_minutes(
        600, 600, [website(600)], [worker(per_minute=2)], per_minute=600, at_once=1
    )
    assert slow > 1
