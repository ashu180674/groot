"""Checking that an event is still the one a proposal showed.

An event's id means nothing to the user, so changing or cancelling one also
takes its title and start as they are now: that is what the proposal shows, and
the change runs only if the event with that id still matches.
"""

from zoneinfo import ZoneInfo

from mcp.server.mcpserver.exceptions import ToolError

from groot.domain.calendar import CalendarEvent
from groot.domain.text import same_words
from groot.servers.timeutil import parse_local


def require_shown(event: CalendarEvent, title: str, start: str, tz: ZoneInfo) -> None:
    if not same_words(event.title, title) or event.bounds(tz)[0] != parse_local(start, tz):
        now = event.for_model()
        raise ToolError(
            f"nothing changed: that event is {now['title']!r}, {now['when']}, not what was "
            "shown. Look it up again and propose it anew"
        )
