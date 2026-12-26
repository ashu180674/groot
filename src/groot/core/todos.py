"""The to-do list as the user's clients see it: list, and tick one off.

These are the user's own clicks, so they go through the hub's direct-call path,
which allows only read and private_write tools.
"""

from typing import Any

from groot.tools.hub import ToolHub

LIST_TOOL = "todos__list_todos"
COMPLETE_TOOL = "todos__complete_todo"


class TodoList:
    def __init__(self, hub: ToolHub) -> None:
        self._hub = hub

    async def open(self) -> list[dict[str, Any]]:
        todos: list[dict[str, Any]] = (await self._hub.call_user_json(LIST_TOOL, {}))["todos"]
        return todos

    async def done(self, todo_id: str) -> None:
        """Mark one done. Raises ToolError when there is no such open to-do."""
        await self._hub.call_user_json(COMPLETE_TOOL, {"todo_id": todo_id})
