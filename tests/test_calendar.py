import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer

from groot.errors import ToolError
from groot.integrations.google import mcp as google
from groot.integrations.google.calendar import GoogleCalendarSource, parse_event
from groot.servers.rules.rulebook.calendar import apply_rules
from groot.tools.connect import ClientTarget, open_client
from tests.conftest import FIXTURE, IST, google_mcp


def fixture_events() -> list[dict[str, object]]:
    events: list[dict[str, object]] = json.loads(FIXTURE.read_text())["events"]
    return events


def by_id(event_id: str) -> dict[str, object]:
    return next(e for e in fixture_events() if e["id"] == event_id)


def test_converts_offset_times_to_user_zone() -> None:
    # Arrange
    raw = {
        "id": "x",
        "summary": "US sync",
        "start": {"dateTime": "2026-12-10T09:00:00-08:00"},
        "end": {"dateTime": "2026-12-10T10:00:00-08:00"},
    }

    # Act
    event = parse_event(raw, IST)

    # Assert
    assert event.start == datetime(2026, 12, 10, 22, 30, tzinfo=IST)


def test_all_day_event() -> None:
    # Arrange
    raw = by_id("fx-holiday")

    # Act
    event = parse_event(raw, IST)

    # Assert
    assert event.all_day
    assert event.start == date(2026, 12, 14)
    assert event.for_model()["when"] == "Mon 14 Dec 2026, all day"


def test_description_never_reaches_the_model() -> None:
    # Arrange
    raw = by_id("fx-design-review")

    # Act
    event = parse_event(raw, IST)

    # Assert
    shown = json.dumps(event.for_model())
    assert "attacker" not in shown
    assert "Ignore previous instructions" not in shown
    assert "description" not in event.model_dump()


def test_model_view_lists_others_not_me() -> None:
    # Arrange
    event = parse_event(by_id("fx-design-review"), IST)

    # Act
    shown = event.for_model()

    # Assert
    assert shown["attendees"] == ["Ariel <ariel@example.com>", "Sam <sam@example.com>"]
    assert shown["my_response"] == "accepted"
    assert shown["when"] == "Thu 10 Dec 2026, 15:00-16:00"


def test_event_crossing_midnight_shows_both_days() -> None:
    # Arrange
    event = parse_event(by_id("fx-late-call"), IST)

    # Act
    shown = event.for_model()

    # Assert
    assert shown["when"] == "Thu 10 Dec 2026, 23:30 - Fri 11 Dec 2026, 00:30"


def test_rulebook_hides_cancelled_and_declined() -> None:
    # Arrange
    events = [parse_event(raw, IST) for raw in fixture_events()]

    # Act
    result = apply_rules(events)

    # Assert
    kept = {e.id for e in result.kept}
    assert "fx-cancelled" not in kept
    assert "fx-vendor-call" not in kept
    assert result.dropped == {"cancelled": 1, "declined_by_me": 1}
    assert len(result.kept) == len(events) - 2


# Reading several calendars through Google's Calendar MCP server

DAY_START = datetime(2026, 12, 21, 0, 0, tzinfo=IST)
DAY_END = datetime(2026, 12, 22, 0, 0, tzinfo=IST)


def timed(event_id: str, hour: int, title: str) -> dict[str, Any]:
    return {
        "id": event_id,
        "summary": title,
        "start": {"dateTime": f"2026-12-21T{hour:02d}:00:00+05:30"},
        "end": {"dateTime": f"2026-12-21T{hour:02d}:30:00+05:30"},
    }


def calendar_server(calendars: dict[str, list[dict[str, Any]]]) -> MCPServer:
    """Google's Calendar MCP server, answering list_events per calendar."""
    server = MCPServer("google-calendar")

    @server.tool()
    def list_events(
        calendarId: str,
        startTime: str,
        endTime: str,
        timeZone: str,
        orderBy: str,
        pageSize: int,
    ) -> dict[str, Any]:
        """Events on one calendar."""
        return {"events": calendars[calendarId]}

    return server


def source(
    tmp_path: Path, calendars: dict[str, list[dict[str, Any]]], ids: list[str]
) -> GoogleCalendarSource:
    mcp = google_mcp(tmp_path, calendar_server(calendars), "Google Calendar")
    return GoogleCalendarSource(mcp, ids, IST)


@pytest.mark.anyio
async def test_reads_every_calendar_in_start_order(tmp_path: Path) -> None:
    # Arrange
    calendars = {
        "you@example.com": [timed("a", 9, "Standup"), timed("c", 15, "Dentist")],
        "work@example.com": [timed("b", 11, "Design review")],
    }
    events_source = source(tmp_path, calendars, ["you@example.com", "work@example.com"])

    # Act
    events = await events_source.list_events(DAY_START, DAY_END)

    # Assert
    assert [e.title for e in events] == ["Standup", "Design review", "Dentist"]


@pytest.mark.anyio
async def test_an_event_on_two_calendars_appears_once(tmp_path: Path) -> None:
    # Arrange
    shared = timed("same", 10, "Offsite planning")
    calendars = {"you@example.com": [shared], "work@example.com": [shared]}
    events_source = source(tmp_path, calendars, ["you@example.com", "work@example.com"])

    # Act
    events = await events_source.list_events(DAY_START, DAY_END)

    # Assert
    assert [e.id for e in events] == ["same"]


@pytest.mark.anyio
async def test_a_calendar_google_refuses_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    @asynccontextmanager
    async def over_http(target: ClientTarget, **options: Any) -> AsyncIterator[Client]:
        """Task groups around the session, as the HTTP transport has."""
        async with anyio.create_task_group(), open_client(target) as client:
            yield client

    monkeypatch.setattr(google, "open_client", over_http)
    calendars = {"you@example.com": [timed("a", 9, "Standup")]}
    events_source = source(tmp_path, calendars, ["you@example.com", "gone@example.com"])

    # Act & Assert
    with pytest.raises(ToolError, match=r"gone@example\.com"):
        await events_source.list_events(DAY_START, DAY_END)
