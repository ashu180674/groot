"""Google Calendar through Google's official Calendar MCP server.

Swappable: if the MCP server ever rejects your account type, a Workspace CLI
implementation of CalendarSource replaces this file and nothing else changes.
"""

from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from groot.domain.calendar import HOLD_MARKER, HOLD_PREFIX, Attendee, CalendarEvent
from groot.errors import ToolError
from groot.integrations.google.mcp import GoogleMCP, GoogleSession

PAGE_SIZE = 250
MAX_PAGES = 4


class GoogleCalendarSource:
    """Events from every calendar shared with the assistant account, as one list."""

    def __init__(self, mcp: GoogleMCP, calendar_ids: list[str], tz: ZoneInfo) -> None:
        self._mcp = mcp
        self._calendar_ids = calendar_ids
        self._tz = tz

    async def list_events(
        self, start: datetime, end: datetime, query: str | None = None
    ) -> list[CalendarEvent]:
        # A meeting on two of your calendars has the same id on both: keep one.
        events: dict[str, CalendarEvent] = {}
        async with self._mcp.session() as session:
            for calendar_id in self._calendar_ids:
                try:
                    raw = await list_raw_events(session, calendar_id, start, end, self._tz, query)
                except ToolError as exc:
                    # Never the others alone: a day would look free that isn't.
                    raise ToolError(f"calendar {calendar_id}: {exc}") from exc
                for item in raw:
                    events.setdefault(item["id"], parse_event(item, self._tz, calendar_id))
        return sorted(events.values(), key=lambda event: event.bounds(self._tz)[0])


class GoogleCalendarWriter:
    """Event changes on your calendars, through Google's Calendar MCP server.

    The assistant account can change only calendars shared with it as "Make
    changes to events"; Google refuses the rest.
    """

    def __init__(self, mcp: GoogleMCP, calendar_ids: list[str], tz: ZoneInfo) -> None:
        self._mcp = mcp
        self._calendar_ids = calendar_ids
        self._tz = tz

    @property
    def calendars(self) -> list[str]:
        return list(self._calendar_ids)

    async def create_event(
        self,
        calendar: str,
        title: str,
        start: datetime,
        end: datetime,
        *,
        location: str | None,
        attendees: list[str],
    ) -> CalendarEvent:
        arguments: dict[str, Any] = {
            "calendarId": calendar,
            "summary": title,
            "startTime": local_iso(start),
            "endTime": local_iso(end),
            "timeZone": self._tz.key,
            # Guests get an invite; an event only you are on sends nothing.
            "notificationLevel": "ALL" if attendees else "NONE",
        }
        if location:
            arguments["location"] = location
        if attendees:
            arguments["attendees"] = [{"email": email} for email in attendees]
        async with self._mcp.session() as session:
            created = await session.call("create_event", arguments)
        return parse_event(created, self._tz, calendar)

    async def get_event(self, calendar: str, event_id: str) -> CalendarEvent:
        async with self._mcp.session() as session:
            found = await session.call("get_event", {"calendarId": calendar, "eventId": event_id})
        return parse_event(found, self._tz, calendar)

    async def update_event(
        self,
        calendar: str,
        event_id: str,
        *,
        title: str | None,
        start: datetime | None,
        end: datetime | None,
        location: str | None,
    ) -> CalendarEvent:
        arguments: dict[str, Any] = {"calendarId": calendar, "eventId": event_id}
        if title is not None:
            arguments["summary"] = title
        if start is not None:
            arguments["startTime"] = local_iso(start)
        if end is not None:
            arguments["endTime"] = local_iso(end)
        if location is not None:
            arguments["location"] = location
        # Guests hear about the change, as they would from Google Calendar.
        arguments |= {"timeZone": self._tz.key, "notificationLevel": "ALL"}
        async with self._mcp.session() as session:
            updated = await session.call("update_event", arguments)
        return parse_event(updated, self._tz, calendar)

    async def delete_event(self, calendar: str, event_id: str) -> None:
        async with self._mcp.session() as session:
            await session.call(
                "delete_event",
                {"calendarId": calendar, "eventId": event_id, "notificationLevel": "ALL"},
            )


class GoogleHoldCalendar:
    """Holds on the assistant account's own calendar, which is shared with you."""

    def __init__(self, mcp: GoogleMCP, calendar_id: str, tz: ZoneInfo) -> None:
        self._mcp = mcp
        self._calendar_id = calendar_id
        self._tz = tz

    async def create_hold(self, title: str, start: datetime, end: datetime) -> CalendarEvent:
        async with self._mcp.session() as session:
            created = await session.call(
                "create_event",
                {
                    "calendarId": self._calendar_id,
                    "summary": f"{HOLD_PREFIX}{title}",
                    "startTime": local_iso(start),
                    "endTime": local_iso(end),
                    "timeZone": self._tz.key,
                    "description": HOLD_MARKER,
                    "notificationLevel": "NONE",
                },
            )
        return parse_event(created, self._tz)

    async def get_hold(self, event_id: str) -> CalendarEvent:
        async with self._mcp.session() as session:
            event = await session.call(
                "get_event", {"calendarId": self._calendar_id, "eventId": event_id}
            )
        if HOLD_MARKER not in (event.get("description") or ""):
            raise ToolError(f"event {event_id} is not a Groot hold")
        return parse_event(event, self._tz)

    async def delete_hold(self, event_id: str) -> None:
        # Only ever delete what Groot created.
        await self.get_hold(event_id)
        async with self._mcp.session() as session:
            await session.call(
                "delete_event",
                {"calendarId": self._calendar_id, "eventId": event_id, "notificationLevel": "NONE"},
            )

    async def list_holds(self, start: datetime, end: datetime) -> list[CalendarEvent]:
        async with self._mcp.session() as session:
            raw = await list_raw_events(session, self._calendar_id, start, end, self._tz, None)
        return [
            parse_event(item, self._tz)
            for item in raw
            if HOLD_MARKER in (item.get("description") or "")
        ]


async def list_raw_events(
    session: GoogleSession,
    calendar_id: str,
    start: datetime,
    end: datetime,
    tz: ZoneInfo,
    query: str | None,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    page_token: str | None = None
    for _ in range(MAX_PAGES):
        # Google wants local times with no offset, plus the zone they are in.
        arguments: dict[str, Any] = {
            "calendarId": calendar_id,
            "startTime": local_iso(start),
            "endTime": local_iso(end),
            "timeZone": tz.key,
            "orderBy": "startTime",
            "pageSize": PAGE_SIZE,
        }
        if query:
            arguments["fullText"] = query
        if page_token:
            arguments["pageToken"] = page_token
        page = await session.call("list_events", arguments)
        events.extend(page.get("events", []))
        page_token = page.get("nextPageToken")
        if not page_token:
            break
    return events


def local_iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S")


def parse_event(raw: dict[str, Any], tz: ZoneInfo, calendar: str | None = None) -> CalendarEvent:
    """Map one Google event to CalendarEvent, keeping only what the model may see."""
    return CalendarEvent(
        id=raw["id"],
        title=raw.get("summary") or "(no title)",
        start=_parse_when(raw["start"], tz),
        end=_parse_when(raw["end"], tz),
        status=raw.get("status", "confirmed"),
        location=raw.get("location"),
        attendees=[
            Attendee(
                email=a["email"],
                name=a.get("displayName"),
                response=a.get("responseStatus"),
                organizer=a.get("organizer", False),
                is_me=a.get("self", False),
            )
            for a in raw.get("attendees", [])
        ],
        calendar=calendar,
    )


def _parse_when(value: dict[str, Any], tz: ZoneInfo) -> datetime | date:
    if "dateTime" not in value:
        return date.fromisoformat(value["date"])
    moment = datetime.fromisoformat(value["dateTime"])
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo(value["timeZone"]) if "timeZone" in value else tz)
    return moment.astimezone(tz)
