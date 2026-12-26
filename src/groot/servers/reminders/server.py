"""The reminders server: "remind me to send the budget on Friday at 5".

Creating and cancelling change only Groot's own list, so the registry marks them
private_write and they run without a confirmation step. `due_reminders` and `mark_delivered` are
internal: Groot's reminders job calls them, the model never sees them.
"""

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from groot.domain.text import strip_links, truncate
from groot.domain.workspace import WorkspaceRef
from groot.servers.local import LocalServer
from groot.servers.reminders.recurrence import describe_repeat, next_occurrence, parse_repeat
from groot.servers.reminders.store import Reminder, ReminderStore
from groot.servers.timeutil import parse_local

TEXT_LIMIT = 200
MAX_AHEAD = timedelta(days=366)
GRACE = timedelta(minutes=1)


def build_server(store: ReminderStore, *, tz: ZoneInfo, retention: timedelta) -> MCPServer:
    server = LocalServer("reminders", instructions="Reminders the user asked for.")

    def shown(reminder: Reminder) -> dict[str, Any]:
        item: dict[str, Any] = {
            "id": reminder.id,
            "text": reminder.text,
            "at": f"{reminder.due_at.astimezone(tz):%a %d %b %Y %H:%M}",
        }
        if reminder.workspace_ref:
            item["workspace_ref"] = reminder.workspace_ref
        if reminder.repeat:
            rule = parse_repeat(reminder.repeat, reminder.between)
            item["repeats"] = describe_repeat(rule, reminder.first_at, tz)
            if reminder.until:
                item["until"] = reminder.until.isoformat()
        return item

    def following(reminder: Reminder, now: datetime) -> datetime | None:
        """When a repeating reminder is next due, or None once its series is over."""
        if not reminder.repeat:
            return None
        rule = parse_repeat(reminder.repeat, reminder.between)
        moment = next_occurrence(rule, reminder.first_at, now, tz)
        if reminder.until and moment.astimezone(tz).date() > reminder.until:
            return None
        return moment

    @server.tool()
    def create_reminder(
        text: str,
        at: str,
        repeat: str | None = None,
        until: str | None = None,
        between: str | None = None,
        workspace_ref: WorkspaceRef | None = None,
    ) -> dict[str, Any]:
        """Remind the user of something at a local date-time. Runs straight away.

        `text` is what they will be reminded of, in their words ("send the budget
        to Ariel"). `at` is a local ISO 8601 date-time with no offset, within a
        year from now: the first time it fires.
        workspace_ref optionally links a notebook item by id.

        To repeat, set `repeat` to one of: daily, weekdays, weekly:<days> (e.g.
        weekly:mon,thu), every:<N>m or every:<N>h (at least 15 minutes). `until` is an optional last
        local date (YYYY-MM-DD). `between` (only with every:) is a daily window
        such as 09:00-18:00, used only when the user gave one.
        """
        clean = truncate(strip_links(" ".join(text.split())), TEXT_LIMIT)
        if not clean:
            raise ToolError("text must not be empty")
        now = datetime.now(tz)
        moment = parse_local(at, tz)
        if moment < now - GRACE:
            raise ToolError("a reminder cannot be in the past")
        if moment > now + MAX_AHEAD:
            raise ToolError("a reminder can be at most a year ahead")
        last = _parse_date(until) if until else None
        if repeat:
            parse_repeat(repeat, between)
        elif between or last:
            raise ToolError("until and between apply only to repeating reminders")
        if last and last < moment.date():
            raise ToolError("until must not be before the first reminder")
        created = store.add(
            clean,
            moment,
            now,
            repeat=repeat,
            between=between,
            until=last,
            workspace_ref=workspace_ref,
        )
        return {"created": shown(created)}

    @server.tool()
    def list_reminders() -> dict[str, Any]:
        """List the user's upcoming reminders, soonest first, with their ids."""
        return {"reminders": [shown(r) for r in store.upcoming()]}

    @server.tool()
    def cancel_reminder(reminder_id: str) -> dict[str, Any]:
        """Cancel an upcoming reminder by id. Runs straight away."""
        if not store.cancel(reminder_id):
            raise ToolError(f"no upcoming reminder {reminder_id!r}")
        return {"cancelled": reminder_id}

    @server.tool()
    def due_reminders() -> dict[str, Any]:
        """Internal: reminders whose time has come and that were not delivered yet."""
        return {"reminders": [shown(r) for r in store.due(datetime.now(tz))]}

    @server.tool()
    def mark_delivered(reminder_ids: list[str]) -> dict[str, Any]:
        """Internal: record that these reminders reached the user.

        A repeating reminder moves to its next time instead, skipping any missed
        while the Mac slept.
        """
        now = datetime.now(tz)
        finished: list[str] = []
        for reminder_id in reminder_ids:
            reminder = store.get(reminder_id)
            if reminder is None:
                continue
            moment = following(reminder, now)
            if moment is None:
                finished.append(reminder_id)
            else:
                store.reschedule(reminder_id, moment)
        store.mark_delivered(finished, now, keep_until=now - retention)
        return {"delivered": reminder_ids}

    return server


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ToolError(f"{value!r} is not a date (YYYY-MM-DD)") from None
