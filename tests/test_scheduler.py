"""The weekday morning briefing window: 30 minutes from BRIEFING_TIME, Monday to Friday, once a day."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from jarvis import scheduler

MONDAY, TUESDAY, SATURDAY = datetime(2026, 7, 6), datetime(2026, 7, 7), datetime(2026, 7, 4)  # summer: Paris is UTC+2


class EndOfTest(Exception):
    pass


def run_clock(monkeypatch, instants: list[datetime], briefing_time: str = "08:00", timezone: str = "UTC", failing: bool = False) -> int:
    """Runs the scheduler loop, one tick per instant (given in UTC); returns how many times the briefing was sent."""
    upcoming = iter(instants)
    clock = [next(upcoming)]

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    async def sleep(_seconds: float) -> None:  # the next tick: the clock moves on, and the test ends with the last instant
        try:
            clock[0] = next(upcoming)
        except StopIteration:
            raise EndOfTest from None

    monkeypatch.setattr(scheduler, "datetime", FakeDatetime)
    monkeypatch.setattr(scheduler, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(scheduler.store, "due", lambda now: [])
    monkeypatch.setattr(scheduler.settings, "briefing_time", briefing_time)
    monkeypatch.setattr(scheduler.settings, "timezone", timezone)
    sent: list[int] = []

    async def briefing() -> None:
        sent.append(1)
        if failing:
            raise RuntimeError("Claude is unreachable")

    async def deliver(text: str) -> None:
        raise AssertionError("no reminder is due")

    with pytest.raises(EndOfTest):
        asyncio.run(scheduler.run(deliver, briefing))
    return len(sent)


def at(day: datetime, hour: int, minute: int = 0) -> datetime:
    return day.replace(hour=hour, minute=minute, tzinfo=UTC)


@pytest.mark.parametrize(("hour", "minute", "sent"), [
    (7, 59, 0),   # not yet
    (8, 0, 1),    # the window opens at BRIEFING_TIME
    (8, 29, 1),   # still inside it
    (8, 30, 0),   # closed: the owner is not briefed on yesterday's news at lunch
    (14, 0, 0),
])
def test_the_window_is_thirty_minutes_after_the_briefing_time(monkeypatch, hour, minute, sent):
    assert run_clock(monkeypatch, [at(MONDAY, hour, minute)]) == sent


def test_nothing_is_sent_on_a_weekend(monkeypatch):
    assert run_clock(monkeypatch, [at(SATURDAY, 8, 5), at(SATURDAY + timedelta(days=1), 8, 5)]) == 0


def test_it_is_sent_once_a_day(monkeypatch):
    ticks = [at(MONDAY, 8, 1), at(MONDAY, 8, 2), at(MONDAY, 8, 20)]
    assert run_clock(monkeypatch, ticks) == 1


def test_it_is_sent_again_the_next_day(monkeypatch):
    ticks = [at(MONDAY, 8, 1), at(MONDAY, 8, 20), at(TUESDAY, 8, 1), at(TUESDAY, 8, 2)]
    assert run_clock(monkeypatch, ticks) == 2


def test_the_window_follows_the_owners_time_zone(monkeypatch):
    # 06:10 UTC is 08:10 in Paris (summer time), but 02:10 in New York
    assert run_clock(monkeypatch, [at(MONDAY, 6, 10)], timezone="Europe/Paris") == 1
    assert run_clock(monkeypatch, [at(MONDAY, 6, 10)], timezone="America/New_York") == 0


def test_a_custom_briefing_time(monkeypatch):
    assert run_clock(monkeypatch, [at(MONDAY, 7, 45)], briefing_time="07:30") == 1
    assert run_clock(monkeypatch, [at(MONDAY, 8, 5)], briefing_time="07:30") == 0


def test_an_empty_briefing_time_disables_the_briefing(monkeypatch):
    assert run_clock(monkeypatch, [at(MONDAY, 8, 5)], briefing_time="") == 0


def test_a_failing_briefing_does_not_stop_the_loop_nor_repeat(monkeypatch):
    assert run_clock(monkeypatch, [at(MONDAY, 8, 1), at(MONDAY, 8, 2), at(TUESDAY, 8, 1)], failing=True) == 2
