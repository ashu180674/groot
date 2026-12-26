import asyncio
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from groot.config import Settings
from groot.core.events import TimerEvent
from groot.core.scheduler import Schedule, Scheduler, schedules_from
from tests.conftest import IST

pytestmark = pytest.mark.anyio


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=IST)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (at(9, 6), at(9, 7, 30)),
        (at(9, 7, 30), at(10, 7, 30)),
        (at(9, 23), at(10, 7, 30)),
    ],
)
def test_daily_schedule_is_today_if_still_ahead_else_tomorrow(
    now: datetime, expected: datetime
) -> None:
    # Arrange
    briefing = Schedule("morning_briefing", daily_at=time(7, 30))

    # Act
    result = briefing.next_after(now)

    # Assert
    assert result == expected


def test_interval_schedule() -> None:
    # Arrange
    alerts = Schedule("mail_alerts", every=timedelta(minutes=10))

    # Act
    result = alerts.next_after(at(9, 6))

    # Assert
    assert result == at(9, 6, 10)


def test_schedules_from_settings(tmp_path: Path) -> None:
    # Arrange
    settings = Settings(
        timezone="Asia/Kolkata",
        data_dir=tmp_path,
        briefing_time="06:45",
        alert_interval_minutes=0,
        _env_file=None,
    )

    # Act
    jobs = {s.job: s for s in schedules_from(settings)}

    # Assert
    assert set(jobs) == {"purge", "morning_briefing", "learn"}
    assert jobs["morning_briefing"].daily_at == time(6, 45)


@pytest.mark.parametrize(
    "destinations",
    [
        {"notify_channel": "macos"},
        {"discord_bot_token": "token"},
        {"notify_channel": "macos", "discord_bot_token": "token"},
    ],
    ids=["banners", "discord", "both"],
)
def test_reminders_are_checked_once_per_minute_wherever_they_go(
    tmp_path: Path, destinations: dict[str, Any]
) -> None:
    # Arrange
    settings = Settings(timezone="Asia/Kolkata", data_dir=tmp_path, _env_file=None, **destinations)

    # Act
    intervals = [s.every for s in schedules_from(settings) if s.job == "reminders"]

    # Assert
    assert intervals == [timedelta(minutes=1)]


class FakeClock:
    """Time that passes only as the scheduler sleeps, until `until`."""

    def __init__(self, start: datetime, until: datetime) -> None:
        self.now = start
        self.until = until

    def __call__(self, tz: ZoneInfo) -> datetime:
        return self.now.astimezone(tz)

    async def sleep(self, seconds: float) -> None:
        # The jobs that are due get their turn first.
        await asyncio.sleep(0)
        if self.now >= self.until:
            raise asyncio.CancelledError
        self.now += timedelta(seconds=seconds)


async def run_until(scheduler: Scheduler) -> None:
    with pytest.raises(asyncio.CancelledError):
        await scheduler.run()


async def test_runs_jobs_on_time_and_survives_a_failing_job() -> None:
    # Arrange
    clock = FakeClock(at(9, 7, 0), until=at(9, 7, 45))
    fired: list[tuple[str, datetime]] = []

    async def fire(event: TimerEvent) -> None:
        fired.append((event.job, clock.now))
        if event.job == "mail_alerts":
            raise RuntimeError("Telegram is down")

    scheduler = Scheduler(
        fire,
        [
            Schedule("morning_briefing", daily_at=time(7, 30)),
            Schedule("mail_alerts", every=timedelta(minutes=10)),
        ],
        IST,
        sleep=clock.sleep,
        clock=clock,
    )

    # Act
    await run_until(scheduler)

    # Assert
    assert fired == [
        ("mail_alerts", at(9, 7, 10)),
        ("mail_alerts", at(9, 7, 20)),
        ("morning_briefing", at(9, 7, 30)),
        ("mail_alerts", at(9, 7, 30)),
        ("mail_alerts", at(9, 7, 40)),
    ]


async def test_a_slow_job_holds_up_no_other_and_is_not_started_twice() -> None:
    # Arrange
    clock = FakeClock(at(9, 7, 0), until=at(9, 7, 4))
    fired: list[tuple[str, datetime]] = []

    async def fire(event: TimerEvent) -> None:
        fired.append((event.job, clock.now))
        if event.job == "learn":
            await asyncio.Event().wait()

    scheduler = Scheduler(
        fire,
        [
            Schedule("learn", every=timedelta(minutes=1)),
            Schedule("reminders", every=timedelta(minutes=1)),
        ],
        IST,
        sleep=clock.sleep,
        clock=clock,
    )

    # Act
    await run_until(scheduler)

    # Assert
    assert [when for job, when in fired if job == "learn"] == [at(9, 7, 1)]
    assert [when for job, when in fired if job == "reminders"] == [
        at(9, 7, minute) for minute in (1, 2, 3, 4)
    ]


async def test_missed_runs_fire_once_after_sleep() -> None:
    # Arrange
    clock = FakeClock(at(9, 7, 0), until=at(11, 7, 45))
    fired: list[datetime] = []
    naps = 0

    async def sleep(seconds: float) -> None:
        nonlocal naps
        naps += 1
        # The laptop sleeps through the night on the first nap.
        await clock.sleep(timedelta(hours=26).total_seconds() if naps == 1 else seconds)

    async def fire(event: TimerEvent) -> None:
        fired.append(clock.now)

    scheduler = Scheduler(
        fire, [Schedule("morning_briefing", daily_at=time(7, 30))], IST, sleep=sleep, clock=clock
    )

    # Act
    await run_until(scheduler)

    # Assert
    # One catch-up run on waking, then back on the daily rhythm.
    assert fired == [at(10, 9, 0), at(11, 7, 30)]


@pytest.mark.parametrize(
    ("journal_days", "learn_from_talk", "learns"),
    [(30, True, True), (30, False, False), (0, True, False)],
)
def test_learning_needs_the_journal_and_its_setting(
    tmp_path: Path, journal_days: int, learn_from_talk: bool, learns: bool
) -> None:
    # Arrange
    settings = Settings(
        timezone="Asia/Kolkata",
        data_dir=tmp_path,
        journal_days=journal_days,
        learn_from_talk=learn_from_talk,
        _env_file=None,
    )

    # Act
    jobs = [schedule.job for schedule in schedules_from(settings)]

    # Assert
    assert ("learn" in jobs) is learns
