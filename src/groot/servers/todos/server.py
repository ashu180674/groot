"""The to-dos server: things the user said they would do.

The model adds a to-do when the user says they will do something ("I'll send
Ariel the deck Friday"). Changes touch only Groot's own list, so they run
without a confirmation step, but the registry marks the server asked_only: once
a run has read mail, invites or the screen, one the user didn't ask for waits
for their yes. `due_todos` and
`mark_nudged` are internal: Groot's reminders job nudges with them. So is
`dated_todos`, for the briefing and the heads-ups.
"""

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from groot.domain.text import strip_links, truncate
from groot.domain.workspace import WorkspaceRef
from groot.servers.local import LocalServer
from groot.servers.timeutil import parse_local
from groot.servers.todos.store import Todo, TodoStore

TEXT_LIMIT = 200
MAX_AHEAD = timedelta(days=366)
GRACE = timedelta(minutes=1)


def build_server(store: TodoStore, *, tz: ZoneInfo, retention: timedelta) -> MCPServer:
    server = LocalServer("todos", instructions="Things the user said they would do.")

    def shown(todo: Todo, now: datetime) -> dict[str, Any]:
        due = todo.due_at
        return {
            "id": todo.id,
            **({"workspace_ref": todo.workspace_ref} if todo.workspace_ref else {}),
            "text": todo.text,
            "due": f"{due.astimezone(tz):%a %d %b %Y %H:%M}" if due else None,
            "overdue": due is not None and due <= now,
        }

    @server.tool()
    def add_todo(
        text: str, due: str | None = None, workspace_ref: WorkspaceRef | None = None
    ) -> dict[str, Any]:
        """Add something the user said they would do to their to-do list. Runs straight away.

        `text` is the task in their words ("send Ariel the deck"). `due` is a
        local ISO 8601 date-time with no offset, only if they said when.
        workspace_ref optionally links a notebook item by id.
        """
        clean = truncate(strip_links(" ".join(text.split())), TEXT_LIMIT)
        if not clean:
            raise ToolError("text must not be empty")
        now = datetime.now(tz)
        moment = parse_local(due, tz) if due else None
        if moment is not None and moment < now - GRACE:
            raise ToolError("a due time cannot be in the past")
        if moment is not None and moment > now + MAX_AHEAD:
            raise ToolError("a due time can be at most a year ahead")
        return {"added": shown(store.add(clean, moment, now, workspace_ref=workspace_ref), now)}

    @server.tool()
    def list_todos() -> dict[str, Any]:
        """List the user's open to-dos with their ids: overdue first, then by due time."""
        now = datetime.now(tz)
        return {"todos": [shown(t, now) for t in store.open()]}

    @server.tool()
    def complete_todo(todo_id: str) -> dict[str, Any]:
        """Mark a to-do done by id. Runs straight away."""
        now = datetime.now(tz)
        if not store.complete(todo_id, now, keep_until=now - retention):
            raise ToolError(f"no open to-do {todo_id!r}")
        return {"done": todo_id}

    @server.tool()
    def remove_todo(todo_id: str) -> dict[str, Any]:
        """Remove a to-do the user no longer means to do, by id. Runs straight away."""
        if not store.remove(todo_id):
            raise ToolError(f"no open to-do {todo_id!r}")
        return {"removed": todo_id}

    @server.tool()
    def due_todos() -> dict[str, Any]:
        """Internal: to-dos whose time has come and that were not nudged yet."""
        now = datetime.now(tz)
        return {"todos": [shown(t, now) for t in store.due(now)]}

    @server.tool()
    def dated_todos(before: str) -> dict[str, Any]:
        """Internal: open to-dos due before a local time, with when each was added."""
        limit = parse_local(before, tz)
        return {
            "todos": [
                {
                    "id": todo.id,
                    "text": todo.text,
                    "due": todo.due_at.isoformat(),
                    "added": todo.created_at.isoformat(),
                }
                for todo in store.open()
                if todo.due_at is not None and todo.due_at < limit
            ]
        }

    @server.tool()
    def mark_nudged(todo_ids: list[str]) -> dict[str, Any]:
        """Internal: record that the user was nudged about these to-dos."""
        store.mark_nudged(todo_ids, datetime.now(tz))
        return {"nudged": todo_ids}

    return server
