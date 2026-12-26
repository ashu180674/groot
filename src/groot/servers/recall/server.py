"""The recall server: what the user asked before and what Groot answered.

A new conversation starts with the few exchanges its question is about
(`core/recap.py`). This is for the rest: another day, or something nobody
pointed at. Read-only, over the journal the service writes. An answer may
repeat other people's text, so the registry marks its results untrusted.
"""

from datetime import date, datetime, time, timedelta
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from groot.storage.journal import Entry, Journal

FOUND = 10
NOTHING = (
    "Nothing here for that. Before saying so, try other words or another day, and the "
    "workspace when it may have been written down."
)


def build_server(journal: Journal, *, tz: ZoneInfo) -> MCPServer:
    server = MCPServer("recall", instructions="Earlier questions and what Groot answered.")

    @server.tool()
    def search(
        words: Annotated[str, Field(max_length=200)] = "", day: date | None = None
    ) -> dict[str, Any]:
        """Look up earlier conversations: what the user asked and what you answered.
        By `words`, by `day` (YYYY-MM-DD), or both."""
        if day is None:
            found = _about(words, FOUND)
        else:
            start = datetime.combine(day, time(), tzinfo=tz)
            found = journal.since(start, start + timedelta(days=1))
            if words:
                about = {entry.id for entry in _about(words, FOUND * 10)}
                found = [entry for entry in found if entry.id in about]
            found = found[-FOUND:]
        if not found:
            return {"found": [], "note": NOTHING}
        return {"found": [_shown(entry, tz) for entry in found]}

    def _about(words: str, limit: int) -> list[Entry]:
        return journal.search(words, limit) or journal.search_joined(words, limit)

    return server


def _shown(entry: Entry, tz: ZoneInfo) -> dict[str, str]:
    return {
        "when": f"{entry.at.astimezone(tz):%a %d %b %Y %H:%M}",
        "asked": entry.said,
        "answered": entry.answered,
    }
