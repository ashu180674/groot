"""What Groot did: every write that ran, with what it refers to looked up now,
and every write you confirmed that failed.

Writes that ran without asking come from the write log (kind and id only);
confirmed writes come from the proposals you confirmed, which already hold
their arguments. A reminder, to-do or fact's text is read from its own list at
the moment history is shown, so once it is cancelled, done or forgotten its
entry says so instead of keeping a copy.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from groot.errors import ToolError
from groot.storage.actions import ActionStatus, ActionStore, PendingAction
from groot.storage.writes import Write, WriteLog
from groot.tools.hub import ToolHub

LABELS = {
    "workspace__edit": "Updated notebook",
    "workspace__start_run": "Started agent",
    "workspace__cancel_run": "Stopped agent",
    "reminders__create_reminder": "Set a reminder",
    "reminders__cancel_reminder": "Cancelled a reminder",
    "todos__add_todo": "Added a to-do",
    "todos__complete_todo": "Ticked off a to-do",
    "todos__remove_todo": "Removed a to-do",
    "memory__remember": "Remembered a fact",
    "memory__learn": "Picked up a fact",
    "memory__forget": "Forgot a fact",
    "memory__revise": "Rewrote a fact",
    "toolbox__save_tool": "Made or changed a tool",
    "toolbox__save_tool_with_access": "Made or changed a tool",
    "toolbox__turn_off_tool": "Turned off a tool",
    "toolbox__delete_tool": "Deleted a tool",
    "toolbox__schedule_tool": "Put a tool on a timer",
    "toolbox__cancel_timer": "Cancelled a tool's timer",
    "whiteboard__show": "Drew on the board",
    "whiteboard__clear": "Changed what is on the board",
    "whiteboard__window": "Opened or closed the board",
    "desk__fill_field": "Typed into a field",
    "rules__create_hold": "Added a hold",
    "rules__remove_hold": "Removed a hold",
    "rules__create_event": "Added an event",
    "rules__update_event": "Changed an event",
    "rules__delete_event": "Cancelled an event",
    "rules__send_email": "Sent an email",
}

# Read tools listing things writes point at: (tool, list key, text key).
_LISTS = (
    ("reminders__list_reminders", "reminders", "text"),
    ("todos__list_todos", "todos", "text"),
    ("memory__list_memories", "facts", "fact"),
    ("toolbox__show_tools", "tools", "name"),
    ("whiteboard__look", "cards", "title"),
)

GONE = "(no longer listed)"

_ARGUMENT_ORDER = (
    "current_title",
    "current_start",
    "title",
    "subject",
    "to",
    "text",
    "start",
    "end",
)


@dataclass(frozen=True)
class HistoryEntry:
    at: datetime
    what: str
    detail: str
    # True for writes you confirmed; False for those that ran without asking.
    confirmed: bool
    # Confirmed, but it did not work.
    failed: bool = False


def label(tool: str) -> str:
    return LABELS.get(tool, f"Ran {tool}")


class History:
    def __init__(self, hub: ToolHub, writes: WriteLog, actions: ActionStore) -> None:
        self._hub = hub
        self._writes = writes
        self._actions = actions

    async def since(self, cutoff: datetime) -> list[HistoryEntry]:
        """Everything Groot changed from `cutoff` on, oldest first."""
        texts = await self._current_texts()
        entries = [self._unasked(w, texts) for w in self._writes.since(cutoff)]
        entries += [self._confirmed(a) for a in self._actions.confirmed_since(cutoff)]
        return sorted(entries, key=lambda e: e.at)

    async def _current_texts(self) -> dict[str, str]:
        """Id to text for everything listed right now."""
        texts: dict[str, str] = {}
        for tool, key, text_key in _LISTS:
            if self._hub.get(tool) is None:
                continue
            try:
                items: list[dict[str, Any]] = (await self._hub.call_user_json(tool, {}))[key]
            except ToolError:
                continue
            texts.update({item["id"]: item[text_key] for item in items})
            # A made tool's timers are listed with it, each by its own title.
            texts.update({t["id"]: t["title"] for item in items for t in item.get("timers", ())})
        return texts

    @staticmethod
    def _unasked(write: Write, texts: dict[str, str]) -> HistoryEntry:
        detail = "" if write.ref is None else texts.get(write.ref, GONE)
        if write.tool == "workspace__edit":
            detail = write.ref or ""
        return HistoryEntry(write.created_at, label(write.tool), detail, confirmed=False)

    @staticmethod
    def _confirmed(action: PendingAction) -> HistoryEntry:
        # Confirmed writes are already stored in full: show what ran, title first.
        args = action.arguments
        if action.tool.startswith("toolbox__save_tool"):
            # Not its script: Tools on the board has that.
            args = {k: args[k] for k in ("name", "purpose", "sites", "folders") if k in args}
        first = [k for k in _ARGUMENT_ORDER if k in args]
        keys = first + sorted(k for k in args if k not in _ARGUMENT_ORDER)
        detail = " · ".join(_text(args[k]) for k in keys if args[k] not in ("", [], None))
        at = action.decided_at or action.created_at
        failed = action.status is ActionStatus.FAILED
        return HistoryEntry(at, label(action.tool), detail, confirmed=True, failed=failed)


def _text(value: object) -> str:
    return ", ".join(map(str, value)) if isinstance(value, list) else str(value)
