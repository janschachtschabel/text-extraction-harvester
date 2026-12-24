"""Waiting for an event or a moment, whichever comes first."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Protocol

type Clock = Callable[[], datetime]
type Sleep = Callable[[float], Awaitable[None]]


class InThread(Protocol):
    """Runs a function that uses the database in the dispatcher's own thread."""

    async def __call__[**P, T](
        self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> T: ...


class Alarm:
    """A bell that ends a wait. A ring that nobody waited for ends the next wait."""

    def __init__(self, now: Clock, sleep: Sleep) -> None:
        self._now = now
        self._sleep = sleep
        self._rung = asyncio.Event()

    def ring(self) -> None:
        self._rung.set()

    async def wait_until(self, moment: datetime | None) -> None:
        """Wait for a ring, at most until ``moment``."""
        waits: list[asyncio.Future[object]] = [asyncio.ensure_future(self._rung.wait())]
        if moment is not None:
            seconds = max((moment - self._now()).total_seconds(), 0.0)
            waits.append(asyncio.ensure_future(self._sleep(seconds)))
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for one in waits:
                one.cancel()
        self._rung.clear()
