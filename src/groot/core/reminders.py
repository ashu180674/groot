"""The reminders still to come as the user's clients see them: list, and cancel one.

These are the user's own clicks, so they go through the hub's direct-call path,
which allows only read and private_write tools.
"""

from typing import Any

from groot.tools.hub import ToolHub

LIST_TOOL = "reminders__list_reminders"
CANCEL_TOOL = "reminders__cancel_reminder"


class ReminderList:
    def __init__(self, hub: ToolHub) -> None:
        self._hub = hub

    async def upcoming(self) -> list[dict[str, Any]]:
        listed: list[dict[str, Any]] = (await self._hub.call_user_json(LIST_TOOL, {}))["reminders"]
        return listed

    async def cancel(self, reminder_id: str) -> None:
        """Cancel one, and with it every time it would repeat. Raises ToolError when
        there is no such reminder to come."""
        await self._hub.call_user_json(CANCEL_TOOL, {"reminder_id": reminder_id})
