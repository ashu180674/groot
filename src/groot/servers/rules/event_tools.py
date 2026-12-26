"""Event tools: new, moved and cancelled events on your own calendars.

These are writes. The registry marks them reversible_write (create, update) and
irreversible_write (delete), so the agent loop turns every call into a proposal
you must confirm before it runs.
"""

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from groot.domain.calendar import CalendarEvent, CalendarWriter
from groot.domain.text import strip_links, truncate
from groot.servers.rules.addresses import addresses
from groot.servers.rules.shown import require_shown
from groot.servers.timeutil import parse_local, window

MAX_EVENT = timedelta(days=31)
PAST_GRACE = timedelta(minutes=5)
TITLE_LIMIT = 200
LOCATION_LIMIT = 200
MAX_ATTENDEES = 50


def register_event_tools(server: MCPServer, writer: CalendarWriter, tz: ZoneInfo) -> None:
    def calendar_of(calendar: str) -> str:
        if calendar not in writer.calendars:
            raise ToolError(
                f"{calendar} is not one of your calendars: {', '.join(writer.calendars)}"
            )
        return calendar

    def not_past(moment: datetime) -> datetime:
        if moment < datetime.now(tz) - PAST_GRACE:
            raise ToolError("an event cannot start in the past")
        return moment

    @server.tool()
    async def create_event(
        title: str,
        start: str,
        end: str,
        location: str = "",
        attendees: list[str] | None = None,
    ) -> dict[str, Any]:
        """Add an event to the user's calendar. Needs the user's confirmation.

        `start` and `end` are local ISO 8601 date-times with no offset. Each
        address in `attendees` is invited by email, so add guests only when the
        user named them.
        """
        clean = _title(title)
        begin, finish = window(start, end, tz, max_span=MAX_EVENT)
        guests = addresses(attendees or [], MAX_ATTENDEES)
        event = await writer.create_event(
            writer.calendars[0],
            clean,
            not_past(begin),
            finish,
            location=_location(location),
            attendees=guests,
        )
        return {"created": _shown(event)}

    @server.tool()
    async def update_event(
        event_id: str,
        calendar: str,
        current_title: str,
        current_start: str,
        title: str = "",
        start: str = "",
        end: str = "",
        location: str = "",
    ) -> dict[str, Any]:
        """Rename, move or relocate an event. Needs the user's confirmation.

        `event_id` and `calendar` come from schedule or find_events, and so do
        `current_title` and `current_start` (local ISO 8601), which show the user
        which event it is. Of the rest pass only what changes; moving just
        `start` keeps the event's length. Guests are told about the change.
        """
        begin = not_past(parse_local(start, tz)) if start else None
        finish = parse_local(end, tz) if end else None
        if begin and finish and finish <= begin:
            raise ToolError("end must be after start")
        if not (title.strip() or begin or finish or location.strip()):
            raise ToolError("nothing to change: pass a new title, start, end or location")
        place = calendar_of(calendar)
        require_shown(await writer.get_event(place, event_id), current_title, current_start, tz)
        event = await writer.update_event(
            place,
            event_id,
            title=_title(title) if title.strip() else None,
            start=begin,
            end=finish,
            location=_location(location),
        )
        return {"updated": _shown(event)}

    @server.tool()
    async def delete_event(
        event_id: str, calendar: str, current_title: str, current_start: str
    ) -> dict[str, Any]:
        """Cancel an event. Needs the user's confirmation; guests are told.

        All four come from schedule or find_events; `current_title` and
        `current_start` (local ISO 8601) show the user which event it is.
        """
        place = calendar_of(calendar)
        require_shown(await writer.get_event(place, event_id), current_title, current_start, tz)
        await writer.delete_event(place, event_id)
        return {"deleted": event_id}


def _title(title: str) -> str:
    clean = truncate(strip_links(title), TITLE_LIMIT)
    if not clean:
        raise ToolError("title must not be empty")
    return clean


def _location(location: str) -> str | None:
    return truncate(strip_links(location), LOCATION_LIMIT) or None


def _shown(event: CalendarEvent) -> dict[str, Any]:
    return {"id": event.id, "calendar": event.calendar, **event.for_model()}
