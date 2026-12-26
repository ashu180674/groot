"""Heads-ups: deadlines and problems told ahead, once, together and rarely."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from groot.config import Settings
from groot.core.jobs.briefing import BriefingJob
from groot.core.jobs.heads_up import HeadsUpJob
from groot.core.scheduler import schedules_from
from groot.domain.calendar import Attendee, CalendarEvent
from groot.errors import NotifyError
from groot.llm.base import Usage
from groot.notify.base import Notifier, NullNotifier
from groot.servers.rules.server import build_server as rules_over
from groot.servers.rules.sources import _filter_events
from groot.servers.todos.server import build_server as todos_over
from groot.servers.todos.store import TodoStore
from groot.servers.workspace.server import build_server as workspace_over
from groot.servers.workspace.store import Notebook
from groot.storage.database import connect
from groot.storage.proactive import ProactiveLog
from groot.storage.request_log import TIMER_CLIENT, RequestLog, RequestRecord
from groot.tools.hub import ToolHub
from tests.conftest import IST, ScriptedProvider, shipped_spec, text_turn
from tests.test_jobs import RecordingNotifier

pytestmark = pytest.mark.anyio

# To-dos and notebook items are written "now" by their servers' clocks.
TODAY = datetime.now(IST).replace(hour=11, minute=0, second=0, microsecond=0)
TOMORROW = TODAY + timedelta(days=1)
LAST_WEEK = TODAY - timedelta(days=7)


class Calendar:
    def __init__(self, *events: CalendarEvent) -> None:
        self.events = list(events)
        self.asked = 0

    async def list_events(
        self, start: datetime, end: datetime, query: str | None = None
    ) -> list[CalendarEvent]:
        self.asked += 1
        return _filter_events(self.events, start, end, query, IST)


def event(
    title: str, start: datetime, *, minutes: int = 60, id: str = "", response: str = "accepted"
) -> CalendarEvent:
    me = Attendee(email="you@example.com", response=response, is_me=True)
    return CalendarEvent(
        id=id or title.lower().replace(" ", "-"),
        title=title,
        start=start,
        end=start + timedelta(minutes=minutes),
        attendees=[me],
    )


class Rig:
    """The job over real servers, with everything it reads from."""

    def __init__(self, hub: ToolHub, calendar: Calendar, book: Notebook, todos: TodoStore) -> None:
        self.hub, self.calendar, self.book, self.todos = hub, calendar, book, todos
        self.notifier: Notifier = RecordingNotifier()
        self.conn = connect(None)
        self.log = ProactiveLog(self.conn)
        self.requests = RequestLog(self.conn)

    def job(self, *, per_day: int = 3, quiet: str = "22:00-08:00") -> HeadsUpJob:
        settings = Settings(
            timezone="Asia/Kolkata", heads_ups_per_day=per_day, quiet_hours=quiet, _env_file=None
        )
        return HeadsUpJob(
            hub=self.hub,
            notifier=self.notifier,
            log=self.log,
            requests=self.requests,
            per_day=settings.heads_ups_per_day,
            quiet_hours=settings.quiet_window,
        )

    @property
    def said(self) -> list[str]:
        assert isinstance(self.notifier, RecordingNotifier)
        assert {title for title, _ in self.notifier.sent} <= {"Heads up"}
        return [body for _, body in self.notifier.sent]

    def item(self, title: str, due: datetime, *, added: datetime = LAST_WEEK) -> None:
        spaces = self.book.find("space")["entries"]
        space = spaces[0]["id"] if spaces else self.book.edit({"kind": "space", "title": "S"})["id"]
        doc = self.book.edit({"kind": "document", "title": "Plan", "container": space})["id"]
        ref = self.book.edit(
            {"kind": "item", "title": title, "container": doc, "due": due.date().isoformat()}
        )["id"]
        with self.book.db:
            self.book.db.execute(
                "UPDATE entries SET created=? WHERE id=?", (added.isoformat(), ref)
            )


@asynccontextmanager
async def rig(tmp_path: Path, *events: CalendarEvent) -> AsyncIterator[Rig]:
    calendar, book, todos = (
        Calendar(*events),
        Notebook(tmp_path / "workspace.db", IST),
        TodoStore(None),
    )
    servers = [
        (shipped_spec("rules"), rules_over(tz=IST, calendar=calendar)),
        (shipped_spec("todos"), todos_over(todos, tz=IST, retention=timedelta(days=30))),
        (shipped_spec("workspace"), workspace_over(book)),
    ]
    async with ToolHub(servers) as hub:
        yield Rig(hub, calendar, book, todos)


# What is worth saying


async def test_deadlines_are_told_the_day_before_together_and_once(tmp_path: Path) -> None:
    # Arrange
    async with rig(tmp_path) as r:
        r.item("Review the paper", TOMORROW)
        r.item("Renew the domain", TODAY - timedelta(days=2))
        r.item("Plan the offsite", TODAY + timedelta(days=9))
        r.todos.add("send Ariel the deck", TOMORROW.replace(hour=17), LAST_WEEK)
        r.todos.add("someday", None, LAST_WEEK)

        # Act
        first = await r.job().run(TODAY)
        later = await r.job().run(TODAY + timedelta(hours=3))

    # Assert
    overdue = TODAY - timedelta(days=2)
    assert r.said == [
        f"Overdue since {overdue:%a %d %b}: Renew the domain\n"
        "Due tomorrow: Review the paper\n"
        "Due tomorrow 17:00: send Ariel the deck"
    ]
    assert not first.quiet
    assert later.quiet


async def test_what_you_only_just_wrote_down_is_not_repeated_to_you(tmp_path: Path) -> None:
    # Arrange
    async with rig(tmp_path) as r:
        r.item("Review the paper", TOMORROW, added=TODAY)
        r.todos.add("send Ariel the deck", TOMORROW, TODAY)

        # Act
        await r.job().run(TODAY)

    # Assert
    assert r.said == []


async def test_an_overdue_todo_had_its_nudge_already(tmp_path: Path) -> None:
    # Arrange
    async with rig(tmp_path) as r:
        r.todos.add("send Ariel the deck", TODAY - timedelta(days=1), LAST_WEEK)

        # Act
        await r.job().run(TODAY)

    # Assert
    assert r.said == []


async def test_two_meetings_at_once_are_pointed_out(tmp_path: Path) -> None:
    # Arrange
    at_three = TODAY.replace(hour=15)
    events = (
        event("Design review", at_three),
        event("1:1 Ariel", at_three + timedelta(minutes=30), response="needsAction"),
        # Neither of these clashes: declined, and the same meeting on a second calendar.
        event("Town hall", at_three, response="declined"),
        event("Design review", at_three, id="copy"),
        event("Dentist", at_three + timedelta(hours=2)),
    )
    async with rig(tmp_path, *events) as r:
        # Act
        await r.job().run(TODAY)
        await r.job().run(TODAY + timedelta(hours=2))

    # Assert
    assert r.said == [f"Clash {TODAY:%a %d %b} 15:30: Design review and 1:1 Ariel"]


async def test_a_weekly_clash_is_not_repeated_every_week(tmp_path: Path) -> None:
    # Arrange
    def meetings(day: datetime) -> list[CalendarEvent]:
        at_three = day.replace(hour=15)
        stamp = f"{day:%Y%m%d}T093000Z"
        return [
            event("Design review", at_three, id=f"abc_{stamp}"),
            event("1:1 Ariel", at_three, id=f"def_{stamp}"),
        ]

    next_week = TODAY + timedelta(days=7)
    async with rig(tmp_path, *meetings(TODAY), *meetings(next_week)) as r:
        # Act
        await r.job().run(TODAY)
        await r.job().run(next_week)

    # Assert
    assert len(r.said) == 1


async def test_a_block_for_the_day_neither_clashes_nor_holds_anything_back(tmp_path: Path) -> None:
    # Arrange
    events = (
        event("Travel", TODAY.replace(hour=9), minutes=9 * 60),
        event("Dentist", TODAY.replace(hour=15)),
    )
    async with rig(tmp_path, *events) as r:
        r.item("Review the paper", TOMORROW)

        # Act
        await r.job().run(TODAY)

    # Assert
    assert r.said == ["Due tomorrow: Review the paper"]


async def test_a_failed_briefing_is_not_silent(tmp_path: Path) -> None:
    # Arrange
    async with rig(tmp_path) as r:
        for moment, outcome in ((TODAY - timedelta(days=1), "ok"), (TODAY, "error")):
            r.requests.add(
                RequestRecord(
                    id=outcome,
                    created_at=moment,
                    client=TIMER_CLIENT,
                    event_type="timer:morning_briefing",
                    provider="p",
                    model="m",
                    outcome=outcome,
                    tools_called=[],
                    usage=Usage(),
                    latency_ms=1,
                )
            )

        # Act
        await r.job().run(TODAY + timedelta(minutes=15))

    # Assert
    assert r.said == ["The morning briefing failed at 11:00. Logs… in Groot's menu says why."]


async def test_a_server_that_did_not_start_is_pointed_out(tmp_path: Path) -> None:
    # Arrange
    async with rig(tmp_path) as r:
        r.hub.problems = {"jira": "bad token abc123", "slack__odd.name": "name not accepted"}

        # Act
        await r.job().run(TODAY)

    # Assert
    assert r.said == ["The jira server didn't start. See Settings → MCP Servers."]


async def test_a_calendar_that_cannot_be_read_does_not_hide_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async def fails(*args: object, **kwargs: object) -> list[CalendarEvent]:
        raise RuntimeError("offline")

    monkeypatch.setattr(Calendar, "list_events", fails)
    async with rig(tmp_path) as r:
        r.item("Review the paper", TOMORROW)

        # Act
        await r.job().run(TODAY)

    # Assert
    assert r.said == ["Due tomorrow: Review the paper"]


async def test_a_long_list_is_cut_short(tmp_path: Path) -> None:
    # Arrange
    async with rig(tmp_path) as r:
        for number in range(30):
            r.item(f"Task {number}", TODAY - timedelta(days=1))

        # Act
        await r.job().run(TODAY)
        await r.job().run(TODAY + timedelta(hours=2))

    # Assert
    (body,) = r.said
    assert len(body.splitlines()) == 7
    assert body.endswith("…and 24 more. Ask Groot what's due.")


# When to say it


@pytest.mark.parametrize(
    ("hour", "quiet", "told"),
    [
        (23, "22:00-08:00", False),
        (7, "22:00-08:00", False),
        (8, "22:00-08:00", True),
        (13, "12:00-14:00", False),
        (23, "", True),
    ],
)
async def test_quiet_hours_are_kept(tmp_path: Path, hour: int, quiet: str, told: bool) -> None:
    # Arrange
    async with rig(tmp_path) as r:
        r.item("Review the paper", TOMORROW)

        # Act
        await r.job(quiet=quiet).run(TODAY.replace(hour=hour))

    # Assert
    assert bool(r.said) is told
    # Held back without asking Google anything.
    assert bool(r.calendar.asked) is told


async def test_it_waits_until_your_meeting_is_over(tmp_path: Path) -> None:
    # Arrange
    async with rig(tmp_path, event("Standup", TODAY, minutes=30)) as r:
        r.item("Review the paper", TOMORROW)
        await r.job().run(TODAY + timedelta(minutes=15))
        during = list(r.said)

        # Act
        await r.job().run(TODAY + timedelta(minutes=30))

    # Assert
    assert during == []
    assert r.said == ["Due tomorrow: Review the paper"]


async def test_messages_are_spaced_out_and_capped_for_the_day(tmp_path: Path) -> None:
    # Arrange
    async with rig(tmp_path) as r:
        job, told_at = r.job(per_day=2), []
        for number, minutes in enumerate((0, 15, 60, 120)):
            r.item(f"Task {number}", TODAY - timedelta(days=1))
            before = len(r.said)
            await job.run(TODAY + timedelta(minutes=minutes))
            if len(r.said) > before:
                told_at.append(minutes)

        # Act
        await job.run(TOMORROW)

    # Assert
    # 15 is too soon after the first; 120 is over the day's two; the next day starts afresh.
    assert told_at == [0, 60]
    assert r.said[-1].endswith(": Task 3")


async def test_what_could_not_be_sent_is_tried_again(tmp_path: Path) -> None:
    # Arrange
    class Down(Notifier):
        name = "down"

        async def _deliver(self, title: str, body: str) -> None:
            raise NotifyError("offline")

    async with rig(tmp_path) as r:
        r.item("Review the paper", TOMORROW)
        r.notifier = Down()
        with pytest.raises(NotifyError):
            await r.job().run(TODAY)
        r.notifier = RecordingNotifier()

        # Act
        await r.job().run(TODAY + timedelta(minutes=15))

    # Assert
    assert r.said == ["Due tomorrow: Review the paper"]


async def test_without_a_channel_nothing_is_marked_as_told(tmp_path: Path) -> None:
    # Arrange
    async with rig(tmp_path) as r:
        r.item("Review the paper", TOMORROW)
        r.notifier = NullNotifier()

        # Act
        result = await r.job().run(TODAY)

    # Assert
    assert result.quiet
    assert r.conn.execute("SELECT count(*) FROM told").fetchone()[0] == 0


# The briefing carries what is due, so it is not said twice


async def test_the_briefing_lists_what_is_due_and_heads_ups_do_not_repeat_it(
    tmp_path: Path, settings: Settings
) -> None:
    # Arrange
    provider = ScriptedProvider(settings, [text_turn("Renew the domain today.")])
    async with rig(tmp_path) as r:
        r.item("Renew the domain", TODAY - timedelta(days=2))
        r.item("Review the paper", TOMORROW)
        r.todos.add("send Ariel the deck", TODAY.replace(hour=17), TODAY)
        briefing = BriefingJob(
            hub=r.hub,
            provider=provider,
            notifier=NullOnce(),
            log=r.log,
            profile_path=settings.profile_path,
        )

        # Act
        await briefing.run(TODAY.replace(hour=9))
        await r.job().run(TODAY)

    # Assert
    payload: dict[str, Any] = json.loads(provider.user_texts[0].split("</context>\n\n", 1)[1])
    overdue = TODAY - timedelta(days=2)
    assert payload["due"] == [
        f"Overdue since {overdue:%a %d %b}: Renew the domain",
        "Due today 17:00: send Ariel the deck",
    ]
    assert r.said == ["Due tomorrow: Review the paper"]


class NullOnce(RecordingNotifier):
    """The briefing's own channel, apart from the heads-ups'."""


# Settings and schedule


@pytest.mark.parametrize("value", ["22-8", "25:00-08:00", "22:00", "22:00-22:00"])
def test_quiet_hours_must_be_two_clock_times(value: str) -> None:
    # Act & Assert
    with pytest.raises(ValidationError, match=r"HH:MM-HH:MM|hour must be"):
        Settings(timezone="Asia/Kolkata", quiet_hours=value, _env_file=None)


@pytest.mark.parametrize(
    ("channel", "per_day", "scheduled"),
    [("macos", 3, True), ("macos", 0, False), ("none", 3, False)],
)
def test_heads_ups_need_a_channel_and_a_daily_number(
    tmp_path: Path, channel: str, per_day: int, scheduled: bool
) -> None:
    # Arrange
    settings = Settings(
        timezone="Asia/Kolkata",
        data_dir=tmp_path,
        notify_channel=channel,
        heads_ups_per_day=per_day,
        _env_file=None,
    )

    # Act
    jobs = [schedule.job for schedule in schedules_from(settings)]

    # Assert
    assert ("heads_up" in jobs) is scheduled
