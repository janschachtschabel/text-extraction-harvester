"""When a scheduled update is due next: pure functions of a moment and a time zone."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from harvester.updates.schedule import Schedule, ScheduleInputError, next_after

BERLIN = ZoneInfo("Europe/Berlin")


def local(text: str, fold: int = 0, zone: ZoneInfo = BERLIN) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=zone, fold=fold)


def following(schedule: Schedule, moment: datetime, count: int) -> list[str]:
    found = []
    for _ in range(count):
        after = next_after(schedule, moment, BERLIN)
        assert after is not None
        assert after > moment
        assert after.tzinfo is UTC
        moment = after
        found.append(f"{after.astimezone(BERLIN):%Y-%m-%d %H:%M}")
    return found


def test_never() -> None:
    assert next_after(Schedule(), local("2026-12-24T10:30"), BERLIN) is None


def test_daily() -> None:
    schedule = Schedule("daily", "06:00")
    assert following(schedule, local("2026-12-24T05:59"), 2) == [
        "2026-12-24 06:00",
        "2026-12-25 06:00",
    ]
    assert following(schedule, local("2026-12-24T06:00"), 1) == ["2026-12-25 06:00"]
    # The day is that of the zone, not of UTC.
    assert following(Schedule("daily", "00:30"), local("2026-12-31T23:50"), 1) == [
        "2027-01-01 00:30"
    ]


def test_weekly() -> None:
    monday = Schedule("weekly", "06:00", 0)  # the 24th is a Thursday
    assert following(monday, local("2026-12-24T10:30"), 2) == [
        "2026-12-28 06:00",
        "2027-01-04 06:00",
    ]
    thursday = Schedule("weekly", "10:30", 3)
    assert following(thursday, local("2026-12-24T10:29"), 2) == [
        "2026-12-24 10:30",
        "2026-12-31 10:30",
    ]


def test_a_day_that_the_month_lacks_is_its_last_one() -> None:
    schedule = Schedule("monthly", "06:00", 31)
    assert following(schedule, local("2027-01-31T06:00"), 4) == [
        "2027-02-28 06:00",
        "2027-03-31 06:00",
        "2027-04-30 06:00",
        "2027-05-31 06:00",
    ]
    assert following(Schedule("monthly", "06:00", 30), local("2028-02-01T00:00"), 1) == [
        "2028-02-29 06:00"
    ]
    assert following(Schedule("monthly", "06:00", 1), local("2026-12-24T00:00"), 1) == [
        "2027-01-01 06:00"
    ]


def test_yearly() -> None:
    schedule = Schedule("yearly", "06:00", 24, 12)
    assert following(schedule, local("2026-12-24T06:00"), 2) == [
        "2027-12-24 06:00",
        "2028-12-24 06:00",
    ]
    assert following(schedule, local("2026-12-24T05:00"), 1) == ["2026-12-24 06:00"]
    leap = Schedule("yearly", "06:00", 29, 2)
    assert following(leap, local("2027-01-01T00:00"), 3) == [
        "2027-02-28 06:00",
        "2028-02-29 06:00",
        "2029-02-28 06:00",
    ]


def test_a_time_that_the_clock_change_leaves_out_is_the_next_one_that_exists() -> None:
    schedule = Schedule("daily", "02:30")
    assert following(schedule, local("2027-03-27T12:00"), 2) == [
        "2027-03-28 03:00",
        "2027-03-29 02:30",
    ]


def test_a_time_that_comes_twice_counts_once() -> None:
    schedule = Schedule("daily", "02:30")
    first = next_after(schedule, local("2027-10-30T12:00"), BERLIN)
    assert first == local("2027-10-31T02:30", fold=0).astimezone(UTC)
    assert following(schedule, first, 1) == ["2027-11-01 02:30"]
    # Between the two, and at the second one.
    for moment in (first + timedelta(minutes=30), local("2027-10-31T02:30", fold=1)):
        assert following(schedule, moment, 1) == ["2027-11-01 02:30"]


def test_the_time_on_the_clock_stays_over_a_year() -> None:
    days = following(Schedule("daily", "06:00"), local("2027-01-01T00:00"), 365)
    assert len({one[:10] for one in days}) == 365
    assert {one[11:] for one in days} == {"06:00"}


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        (("daily", "24:00"), "at_invalid"),
        (("daily", "6:00"), "at_invalid"),
        (("daily", "06:00\n"), "at_invalid"),
        (("daily", "\u0660\u0666:00"), "at_invalid"),
        (("daily", None), "at_invalid"),
        (("weekly", "06:00", None), "day_invalid"),
        (("weekly", "06:00", 7), "day_invalid"),
        (("monthly", "06:00", 0), "day_invalid"),
        (("monthly", "06:00", 32), "day_invalid"),
        (("yearly", "06:00", 0, 1), "day_invalid"),
        (("yearly", "06:00", 1, None), "month_invalid"),
        (("yearly", "06:00", 1, 13), "month_invalid"),
        (("hourly", "06:00"), "schedule_invalid"),
    ],
)
def test_what_makes_no_schedule(values: tuple[str, ...], problem: str) -> None:
    with pytest.raises(ScheduleInputError) as caught:
        Schedule.checked(*values)  # type: ignore[arg-type]
    assert caught.value.problem == problem


def test_what_a_schedule_does_not_need_is_left_out() -> None:
    assert Schedule.checked("never", "06:00", 3) == Schedule()
    assert Schedule.checked("weekly", "06:00", 3, 5) == Schedule("weekly", "06:00", 3)
    assert Schedule.checked("daily", "06:00", 3, 5) == Schedule("daily", "06:00")
