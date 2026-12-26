"""The data sources the rules server can be pointed at: Google, or local fixtures.

Google Calendar and Gmail are entries in the registry that sit behind this
server (`google_calendar`, `gmail`): it reads where they are from there, and
mail is on while `gmail` is on (Settings → MCP Servers, or `groot mcp`).

Fixture files are in Google's own shapes and name an `anchor_date`; every item
moves by the days between it and today, so "tomorrow" is always tomorrow.
"""

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from groot.config import Settings
from groot.domain.calendar import (
    HOLD_PREFIX,
    CalendarEvent,
    CalendarSource,
    CalendarWriter,
    HoldCalendar,
)
from groot.domain.mail import MailMessage, MailSender, MailSource
from groot.errors import ConfigError, ToolError
from groot.integrations.google.calendar import (
    GoogleCalendarSource,
    GoogleCalendarWriter,
    GoogleHoldCalendar,
    parse_event,
)
from groot.integrations.google.gmail import GmailSender, GmailSource, parse_message
from groot.integrations.google.mcp import GoogleMCP
from groot.integrations.google.oauth import GoogleTokenStore, OAuthClient
from groot.tools.registry import ServerSpec, load_registry

# The registry entries this server reads through.
CALENDAR_SERVER = "google_calendar"
MAIL_SERVER = "gmail"


def _shift_days(anchor: date, tz: ZoneInfo) -> timedelta:
    return timedelta(days=(datetime.now(tz).date() - anchor).days)


class FixtureCalendarSource:
    """Events from a JSON file in Google's list_events shape."""

    def __init__(self, path: Path, tz: ZoneInfo) -> None:
        raw = json.loads(path.read_text())
        self._anchor = date.fromisoformat(raw["anchor_date"])
        self._events = [parse_event(item, tz) for item in raw["events"]]
        self._tz = tz

    async def list_events(
        self, start: datetime, end: datetime, query: str | None = None
    ) -> list[CalendarEvent]:
        shift = _shift_days(self._anchor, self._tz)
        events = [
            e.model_copy(update={"start": e.start + shift, "end": e.end + shift})
            for e in self._events
        ]
        return _filter_events(events, start, end, query, self._tz)


class FixtureMailSource:
    """Messages from a JSON file in Gmail's message shape."""

    def __init__(self, path: Path, tz: ZoneInfo) -> None:
        raw = json.loads(path.read_text())
        self._anchor = date.fromisoformat(raw["anchor_date"])
        self._messages = [parse_message(item, tz) for item in raw["messages"]]
        self._tz = tz

    def _current(self) -> list[MailMessage]:
        shift = _shift_days(self._anchor, self._tz)
        return [m.model_copy(update={"received_at": m.received_at + shift}) for m in self._messages]

    async def search(self, since: datetime, limit: int) -> list[MailMessage]:
        # No upper bound: the fixture is a whole demo day, visible from midnight.
        found = [m for m in self._current() if since <= m.received_at]
        return sorted(found, key=lambda m: m.received_at, reverse=True)[:limit]

    async def get(self, message_ids: list[str]) -> list[MailMessage]:
        by_id = {m.id: m for m in self._current()}
        missing = [mid for mid in message_ids if mid not in by_id]
        if missing:
            raise ToolError(f"unknown message ids: {', '.join(missing)}")
        return [by_id[mid] for mid in message_ids]


@dataclass
class InMemoryHoldCalendar:
    """Holds kept in memory, for trying holds without Google."""

    tz: ZoneInfo

    def __post_init__(self) -> None:
        self._holds: dict[str, CalendarEvent] = {}

    async def create_hold(self, title: str, start: datetime, end: datetime) -> CalendarEvent:
        event = CalendarEvent(
            id=f"hold-{uuid.uuid4().hex[:8]}", title=f"{HOLD_PREFIX}{title}", start=start, end=end
        )
        self._holds[event.id] = event
        return event

    async def get_hold(self, event_id: str) -> CalendarEvent:
        if event_id not in self._holds:
            raise ToolError(f"event {event_id} is not a Groot hold")
        return self._holds[event_id]

    async def delete_hold(self, event_id: str) -> None:
        await self.get_hold(event_id)
        del self._holds[event_id]

    async def list_holds(self, start: datetime, end: datetime) -> list[CalendarEvent]:
        return _filter_events(list(self._holds.values()), start, end, None, self.tz)


def _filter_events(
    events: list[CalendarEvent], start: datetime, end: datetime, query: str | None, tz: ZoneInfo
) -> list[CalendarEvent]:
    terms = query.lower().split() if query else []
    return sorted(
        (e for e in events if e.overlaps(start, end, tz) and all(t in _haystack(e) for t in terms)),
        key=lambda e: e.bounds(tz)[0],
    )


def _haystack(event: CalendarEvent) -> str:
    parts = [event.title, event.location or ""]
    parts += [a.label() for a in event.attendees]
    return " ".join(parts).lower()


@dataclass(frozen=True)
class Sources:
    calendar: CalendarSource
    mail: MailSource | None
    holds: HoldCalendar | None
    # Event changes and sending mail need Google: fixtures never have them.
    events: CalendarWriter | None = None
    sender: MailSender | None = None


def build_sources(settings: Settings) -> Sources:
    tz = settings.tz
    upstream = load_registry(settings.servers_file, settings.added_servers_path).behind_server(
        "rules"
    )
    mail_on = MAIL_SERVER in upstream
    if settings.google_source == "fixture":
        fixtures = settings.fixtures_dir
        return Sources(
            calendar=FixtureCalendarSource(fixtures / "calendar.json", tz),
            mail=FixtureMailSource(fixtures / "mail.json", tz) if mail_on else None,
            holds=InMemoryHoldCalendar(tz) if settings.holds_enabled else None,
        )

    tokens = GoogleTokenStore(
        OAuthClient(
            client_id=settings.google_client_id,
            client_secret=settings.google_client_secret.get_secret_value(),
            redirect_port=settings.google_redirect_port,
        ),
        settings.google_token_path,
    )
    calendar_mcp = GoogleMCP(_url(upstream, CALENDAR_SERVER), tokens, "Google Calendar")
    gmail_mcp = GoogleMCP(_url(upstream, MAIL_SERVER), tokens, "Gmail") if mail_on else None
    calendars = settings.google_calendar_ids
    return Sources(
        calendar=GoogleCalendarSource(calendar_mcp, calendars, tz),
        mail=GmailSource(gmail_mcp, tz) if gmail_mcp else None,
        holds=(
            GoogleHoldCalendar(calendar_mcp, settings.holds_calendar_id, tz)
            if settings.holds_enabled
            else None
        ),
        events=(
            GoogleCalendarWriter(calendar_mcp, calendars, tz)
            if settings.calendar_writes_enabled
            else None
        ),
        # Sending goes through the same gmail entry, so it is off while gmail is.
        sender=GmailSender(gmail_mcp) if gmail_mcp and settings.mail_send_enabled else None,
    )


def _url(upstream: dict[str, ServerSpec], name: str) -> str:
    spec = upstream.get(name)
    if spec is None or spec.url is None:
        raise ConfigError(f"{name} must be a web address entry in the registry, behind rules")
    return spec.url
