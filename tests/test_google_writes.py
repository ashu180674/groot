"""Calendar events and email, written through Google's MCP servers.

Google's servers are stood in for by in-process ones that record each call, so
the tests see exactly what Groot would send to Google.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer

from groot.config import Settings
from groot.integrations.google.calendar import GoogleCalendarSource, GoogleCalendarWriter
from groot.integrations.google.gmail import GmailSender
from groot.integrations.google.oauth import (
    CALENDAR_READ,
    CALENDAR_WRITE,
    GMAIL_READ,
    GMAIL_SEND,
    required_scopes,
)
from groot.servers.rules.server import build_server
from groot.servers.rules.sources import FixtureCalendarSource, build_sources
from tests.conftest import FIXTURE, IST, google_mcp

pytestmark = pytest.mark.anyio

MINE = "you@example.com"
WORK = "work@example.com"


def local(days: int, hour: int) -> str:
    """A local ISO date-time `days` from today, as the model would send it."""
    day = datetime.now(IST).date() + timedelta(days=days)
    return datetime(day.year, day.month, day.day, hour).isoformat()


def google_event(event_id: str, title: str, start: str, end: str) -> dict[str, Any]:
    return {
        "id": event_id,
        "summary": title,
        "start": {"dateTime": start, "timeZone": IST.key},
        "end": {"dateTime": end, "timeZone": IST.key},
    }


def standup(calendar: str = MINE) -> dict[str, Any]:
    """Names the event the stand-in holds, as a proposal shows it."""
    return {
        "event_id": "ev-1",
        "calendar": calendar,
        "current_title": "Standup",
        "current_start": local(1, 9),
    }


def given(arguments: dict[str, Any]) -> dict[str, Any]:
    """The arguments a stand-in tool was called with, leaving out the ones not sent."""
    return {k: v for k, v in arguments.items() if v is not None and k != "calls"}


def calendar_server(calls: list[tuple[str, dict[str, Any]]]) -> MCPServer:
    """Google's Calendar MCP server: records writes, lists one event per calendar."""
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
        return {"events": [google_event(f"on-{calendarId}", "Standup", startTime, endTime)]}

    @server.tool()
    def get_event(calendarId: str, eventId: str) -> dict[str, Any]:
        """The one event that can be changed: a standup tomorrow at nine."""
        return google_event(eventId, "Standup", local(1, 9), local(1, 10))

    @server.tool()
    def create_event(
        calendarId: str,
        summary: str,
        startTime: str,
        endTime: str,
        timeZone: str,
        notificationLevel: str,
        location: str | None = None,
        attendees: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Create an event."""
        calls.append(("create_event", given(locals())))
        return google_event("new-1", summary, startTime, endTime)

    @server.tool()
    def update_event(
        calendarId: str,
        eventId: str,
        timeZone: str,
        notificationLevel: str,
        summary: str | None = None,
        startTime: str | None = None,
        endTime: str | None = None,
        location: str | None = None,
    ) -> dict[str, Any]:
        """Update an event."""
        calls.append(("update_event", given(locals())))
        return google_event(eventId, summary or "Standup", startTime or "", endTime or "")

    @server.tool()
    def delete_event(calendarId: str, eventId: str, notificationLevel: str) -> dict[str, Any]:
        """Delete an event."""
        calls.append(("delete_event", given(locals())))
        return {}

    return server


def gmail_server(calls: list[tuple[str, dict[str, Any]]]) -> MCPServer:
    """Google's Gmail MCP server: records each message sent."""
    server = MCPServer("gmail")

    @server.tool()
    def send_message(
        to: list[str],
        subject: str,
        body: str,
        includeSignature: bool,
        cc: list[str] | None = None,
    ) -> dict[str, Any]:
        """Send a message."""
        calls.append(("send_message", given(locals())))
        return {"id": "sent-1"}

    return server


class Google:
    """The rules server wired to the stand-ins, and everything sent to them."""

    def __init__(self, tmp_path: Path) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        calendar_mcp = google_mcp(tmp_path, calendar_server(self.calls), "Google Calendar")
        self.server = build_server(
            tz=IST,
            calendar=GoogleCalendarSource(calendar_mcp, [MINE, WORK], IST),
            events=GoogleCalendarWriter(calendar_mcp, [MINE, WORK], IST),
            sender=GmailSender(google_mcp(tmp_path, gmail_server(self.calls), "Gmail")),
        )

    async def call(self, tool: str, **arguments: Any) -> tuple[bool, str]:
        async with Client(self.server) as client:
            result = await client.call_tool(tool, arguments)
        text = "".join(getattr(block, "text", "") for block in result.content)
        return result.is_error, text


@pytest.fixture
def google(tmp_path: Path) -> Google:
    return Google(tmp_path)


# Which tools are offered


async def test_writes_are_offered_only_when_turned_on() -> None:
    # Arrange
    server = build_server(tz=IST, calendar=FixtureCalendarSource(FIXTURE, IST))

    # Act
    async with Client(server) as client:
        names = {t.name for t in (await client.list_tools()).tools}

    # Assert
    assert not names & {"create_event", "update_event", "delete_event", "send_email"}


async def test_schedule_names_each_events_id_and_calendar(google: Google) -> None:
    # Act
    _, text = await google.call("schedule", start=local(1, 0), end=local(2, 0))

    # Assert
    events = json.loads(text)["events"]
    assert [(e["id"], e["calendar"]) for e in events] == [
        (f"on-{MINE}", MINE),
        (f"on-{WORK}", WORK),
    ]


# Creating events


async def test_new_event_goes_on_your_first_calendar_without_invites(google: Google) -> None:
    # Act
    is_error, text = await google.call(
        "create_event", title="Dentist", start=local(1, 15), end=local(1, 16)
    )

    # Assert
    assert not is_error
    assert google.calls == [
        (
            "create_event",
            {
                "calendarId": MINE,
                "summary": "Dentist",
                "startTime": local(1, 15),
                "endTime": local(1, 16),
                "timeZone": IST.key,
                "notificationLevel": "NONE",
            },
        )
    ]
    assert json.loads(text)["created"]["id"] == "new-1"


async def test_new_event_with_attendees_invites_them(google: Google) -> None:
    # Act
    await google.call(
        "create_event",
        title="Budget review",
        start=local(2, 10),
        end=local(2, 11),
        location="Room 4",
        attendees=["ariel@example.com"],
    )

    # Assert
    _, sent = google.calls[0]
    assert sent["attendees"] == [{"email": "ariel@example.com"}]
    assert sent["location"] == "Room 4"
    assert sent["notificationLevel"] == "ALL"


async def test_new_event_title_loses_its_links(google: Google) -> None:
    # Act
    await google.call(
        "create_event", title="Read https://evil.example/x", start=local(1, 9), end=local(1, 10)
    )

    # Assert
    _, sent = google.calls[0]
    assert "evil.example" not in sent["summary"]


async def test_event_cannot_start_in_the_past(google: Google) -> None:
    # Act
    is_error, text = await google.call(
        "create_event", title="Missed", start=local(-1, 9), end=local(-1, 10)
    )

    # Assert
    assert is_error
    assert "past" in text
    assert google.calls == []


async def test_attendee_must_be_an_email_address(google: Google) -> None:
    # Act
    is_error, text = await google.call(
        "create_event", title="Sync", start=local(1, 9), end=local(1, 10), attendees=["Ariel"]
    )

    # Assert
    assert is_error
    assert "Ariel" in text
    assert google.calls == []


# Changing and deleting events


async def test_moving_an_event_sends_the_new_times(google: Google) -> None:
    # Act
    is_error, _ = await google.call(
        "update_event", **standup(WORK), start=local(3, 14), end=local(3, 15)
    )

    # Assert
    assert not is_error
    assert google.calls == [
        (
            "update_event",
            {
                "calendarId": WORK,
                "eventId": "ev-1",
                "startTime": local(3, 14),
                "endTime": local(3, 15),
                "timeZone": IST.key,
                "notificationLevel": "ALL",
            },
        )
    ]


async def test_update_needs_something_to_change(google: Google) -> None:
    # Act
    is_error, text = await google.call("update_event", **standup())

    # Assert
    assert is_error
    assert "nothing to change" in text
    assert google.calls == []


@pytest.mark.parametrize("tool", ["update_event", "delete_event"])
async def test_only_your_calendars_can_be_changed(google: Google, tool: str) -> None:
    # Arrange
    arguments = standup("someone@else.com")
    if tool == "update_event":
        arguments["title"] = "Mine now"

    # Act
    is_error, text = await google.call(tool, **arguments)

    # Assert
    assert is_error
    assert "someone@else.com" in text
    assert google.calls == []


async def test_deleting_an_event_tells_its_guests(google: Google) -> None:
    # Act
    is_error, text = await google.call("delete_event", **standup())

    # Assert
    assert not is_error
    assert google.calls == [
        ("delete_event", {"calendarId": MINE, "eventId": "ev-1", "notificationLevel": "ALL"})
    ]
    assert json.loads(text) == {"deleted": "ev-1"}


@pytest.mark.parametrize(
    "shown",
    [{"current_title": "Board meeting"}, {"current_start": local(2, 9)}],
    ids=["another title", "another time"],
)
@pytest.mark.parametrize("tool", ["update_event", "delete_event"])
async def test_only_the_event_you_were_shown_is_changed(
    google: Google, tool: str, shown: dict[str, str]
) -> None:
    # Arrange
    arguments = standup() | shown
    if tool == "update_event":
        arguments["title"] = "Moved"

    # Act
    is_error, text = await google.call(tool, **arguments)

    # Assert
    assert is_error
    assert "Standup" in text  # what that event is now
    assert google.calls == []


# Sending email


async def test_email_is_sent_as_plain_text_without_a_signature(google: Google) -> None:
    # Act
    is_error, text = await google.call(
        "send_email",
        to=["ariel@example.com"],
        cc=["sam@example.com"],
        subject="Deck",
        body="Attached by Friday.",
    )

    # Assert
    assert not is_error
    assert google.calls == [
        (
            "send_message",
            {
                "to": ["ariel@example.com"],
                "cc": ["sam@example.com"],
                "subject": "Deck",
                "body": "Attached by Friday.",
                "includeSignature": False,
            },
        )
    ]
    assert json.loads(text)["sent"]["to"] == ["ariel@example.com"]


@pytest.mark.parametrize(
    ("to", "subject", "body", "problem"),
    [
        ([], "Hi", "Hello", "recipient"),
        (["not an address"], "Hi", "Hello", "not an address"),
        (["ariel@example.com"], " ", "Hello", "subject"),
        (["ariel@example.com"], "Hi", "", "body"),
    ],
)
async def test_email_that_cannot_be_sent_is_refused(
    google: Google, to: list[str], subject: str, body: str, problem: str
) -> None:
    # Act
    is_error, text = await google.call("send_email", to=to, subject=subject, body=body)

    # Assert
    assert is_error
    assert problem in text
    assert google.calls == []


# Turning writes on


@pytest.mark.parametrize(
    ("events", "send", "expected"),
    [
        (False, False, (CALENDAR_READ, GMAIL_READ)),
        (True, False, (CALENDAR_WRITE, GMAIL_READ)),
        (False, True, (CALENDAR_READ, GMAIL_READ, GMAIL_SEND)),
    ],
)
def test_sign_in_asks_only_for_what_is_turned_on(
    events: bool, send: bool, expected: tuple[str, ...]
) -> None:
    # Act
    scopes = required_scopes(mail=True, holds=False, events=events, send=send)

    # Assert
    assert scopes == expected


@pytest.mark.parametrize("on", [False, True])
def test_writes_follow_their_settings(tmp_path: Path, on: bool) -> None:
    # Arrange
    settings = Settings(
        timezone="Asia/Kolkata",
        data_dir=tmp_path,
        google_source="google",
        calendar_writes_enabled=on,
        mail_send_enabled=on,
        _env_file=None,
    )

    # Act
    sources = build_sources(settings)

    # Assert
    assert isinstance(sources.events, GoogleCalendarWriter) is on
    assert isinstance(sources.sender, GmailSender) is on
