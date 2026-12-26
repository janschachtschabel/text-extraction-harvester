"""When a scheduled update is due. No database and no clock."""

import re
from calendar import monthrange
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Final, Literal, Self, get_args
from zoneinfo import ZoneInfo

type Every = Literal["never", "daily", "weekly", "monthly", "yearly"]
type ScheduleProblem = Literal["schedule_invalid", "at_invalid", "day_invalid", "month_invalid"]

_AT: Final = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
_DAYS: Final[dict[str, range]] = {
    "weekly": range(7),
    "monthly": range(1, 32),
    "yearly": range(1, 32),
}


class ScheduleInputError(Exception):
    """These values make no schedule; ``problem`` says which one is wrong."""

    def __init__(self, problem: ScheduleProblem) -> None:
        super().__init__(problem)
        self.problem: ScheduleProblem = problem


@dataclass(frozen=True)
class Schedule:
    every: Every = "never"
    at: str | None = None  # "HH:MM" on the clocks of the zone; None only with "never"
    # weekly: 0 (Monday) to 6; monthly and yearly: 1 to 31, or the last one there is
    day: int | None = None
    month: int | None = None  # yearly: 1 to 12

    @classmethod
    def checked(
        cls,
        every: Every,
        at: str | None = None,
        day: int | None = None,
        month: int | None = None,
    ) -> Self:
        """From what a user has entered. What the schedule does not need is left out."""
        if every not in get_args(Every.__value__):
            raise ScheduleInputError("schedule_invalid")
        if every == "never":
            return cls()
        if at is None or not _AT.fullmatch(at):
            raise ScheduleInputError("at_invalid")
        if every not in _DAYS:
            return cls(every, at)
        if day not in _DAYS[every]:
            raise ScheduleInputError("day_invalid")
        if every != "yearly":
            return cls(every, at, day)
        if month is None or not 1 <= month <= 12:
            raise ScheduleInputError("month_invalid")
        return cls(every, at, day, month)


def next_after(schedule: Schedule, moment: datetime, zone: ZoneInfo) -> datetime | None:
    """The first time after ``moment``, in UTC; None: never. A day that a month lacks is its last
    one. A time that a clock change leaves out is the next one that exists; of one that comes
    twice only the first counts."""
    if schedule.every == "never" or schedule.at is None:
        return None
    at = time.fromisoformat(schedule.at)
    today = moment.astimezone(zone).date()
    return next(due for day in _days(schedule, today) if (due := _moment(day, at, zone)) > moment)


def _days(schedule: Schedule, today: date) -> Iterator[date]:
    """The days of the schedule from ``today`` on, without an end."""
    if schedule.every in ("monthly", "yearly"):
        year, month = today.year, today.month
        if schedule.every == "yearly":
            month = schedule.month or 1
        while True:
            last = monthrange(year, month)[1]
            yield date(year, month, min(schedule.day or 1, last))
            if schedule.every == "yearly":
                year += 1
            else:
                year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    step = 1
    if schedule.every == "weekly":
        step = 7
        today += timedelta(days=((schedule.day or 0) - today.weekday()) % 7)
    while True:
        yield today
        today += timedelta(days=step)


def _moment(day: date, at: time, zone: ZoneInfo) -> datetime:
    wanted = datetime.combine(day, at)
    while True:
        due = wanted.replace(tzinfo=zone).astimezone(UTC)
        if due.astimezone(zone).replace(tzinfo=None) == wanted:
            return due
        wanted += timedelta(minutes=1)
