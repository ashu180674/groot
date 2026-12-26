"""What Groot's heads-ups need of the calendar: whether you are in an event, and
events that overlap. Internal: the model never sees this tool."""

import re
from datetime import datetime, timedelta
from itertools import combinations
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer

from groot.domain.calendar import CalendarEvent, CalendarSource
from groot.servers.rules.rulebook.calendar import apply_rules
from groot.servers.timeutil import window

MAX_WATCH = timedelta(days=7)
# Longer than this it is a block for the day (travel, on call), not a meeting.
LONGEST_MEETING = timedelta(hours=4)
# The part of a repeating event's id that says which occurrence it is.
_OCCURRENCE = re.compile(r"_\d{8}(T\d{6}Z?)?$")


def register_watch_tool(server: MCPServer, source: CalendarSource, tz: ZoneInfo) -> None:
    @server.tool()
    async def calendar_watch(start: str, end: str) -> dict[str, Any]:
        """Internal: whether the user is in an event at `start`, and which events overlap."""
        begin, finish = window(start, end, tz, max_span=MAX_WATCH)
        meetings = _meetings(apply_rules(await source.list_events(begin, finish)).kept, tz)
        return {
            "in_event": any(
                event.my_response in (None, "accepted") and first <= begin < last
                for event, first, last in meetings
            ),
            "clashes": [
                {
                    # The same two repeating events clash every week: that is one clash.
                    "key": f"{_series(one)}+{_series(other)}@{overlap:%H:%M}",
                    "when": f"{overlap:%a %d %b} {overlap:%H:%M}",
                    "titles": [one.title, other.title],
                }
                for (one, _, one_ends), (other, overlap, _) in combinations(meetings, 2)
                if begin < overlap < one_ends
            ],
        }


type _Meeting = tuple[CalendarEvent, datetime, datetime]


def _meetings(events: list[CalendarEvent], tz: ZoneInfo) -> list[_Meeting]:
    """Timed events in order of start, a copy on a second calendar left out."""
    found: dict[tuple[str, datetime, datetime], _Meeting] = {}
    for event in events:
        first, last = event.bounds(tz)
        if not event.all_day and last - first <= LONGEST_MEETING:
            found.setdefault((event.title.casefold(), first, last), (event, first, last))
    return sorted(found.values(), key=lambda meeting: meeting[1])


def _series(event: CalendarEvent) -> str:
    return _OCCURRENCE.sub("", event.id)
