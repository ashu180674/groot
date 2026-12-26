"""Hold tools: blocks on the assistant-owned calendar, shared with you.

These are writes. The registry marks them reversible_write, so the agent loop
turns every call into a proposal you must confirm before it runs.
"""

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from groot.domain.calendar import HoldCalendar
from groot.domain.text import strip_links, truncate
from groot.servers.rules.shown import require_shown
from groot.servers.timeutil import window

MAX_HOLD = timedelta(hours=12)
MAX_LIST = timedelta(days=62)
TITLE_LIMIT = 100


def register_hold_tools(server: MCPServer, holds: HoldCalendar, tz: ZoneInfo) -> None:
    @server.tool()
    async def create_hold(title: str, start: str, end: str) -> dict[str, Any]:
        """Block time on the assistant's calendar, which the user can see.

        Needs the user's confirmation. `start` and `end` are local ISO 8601
        date-times with no offset; a hold lasts at most 12 hours and cannot
        start in the past.
        """
        clean = truncate(strip_links(title), TITLE_LIMIT)
        if not clean:
            raise ToolError("title must not be empty")
        begin, finish = window(start, end, tz, max_span=MAX_HOLD)
        if begin < datetime.now(tz) - timedelta(minutes=5):
            raise ToolError("a hold cannot start in the past")
        event = await holds.create_hold(clean, begin, finish)
        return {"created": {"id": event.id, **event.for_model()}}

    @server.tool()
    async def remove_hold(hold_id: str, current_title: str, current_start: str) -> dict[str, Any]:
        """Remove a hold Groot created. Needs the user's confirmation.

        All three come from list_holds; `current_title` and `current_start`
        (local ISO 8601) show the user which hold it is.
        """
        require_shown(await holds.get_hold(hold_id), current_title, current_start, tz)
        await holds.delete_hold(hold_id)
        return {"removed": hold_id}

    @server.tool()
    async def list_holds(start: str, end: str) -> dict[str, Any]:
        """List holds Groot created in a time range, with their ids."""
        begin, finish = window(start, end, tz, max_span=MAX_LIST)
        events = await holds.list_holds(begin, finish)
        return {"holds": [{"id": e.id, **e.for_model()} for e in events]}
