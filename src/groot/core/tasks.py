"""The task board: every request as a task, queued, running or finished.

The handler opens a task when a request arrives, queues it behind a running
task on the Mac (one pointer, one task at a time), and closes it with its
outcome. Corrections the user makes while it runs are recorded with it. All of
this goes through the tasks server's internal tools, so the board is the same
data the model reads with `tasks__list_tasks`, with all a plan turned up. Without
the tasks server the board does nothing and requests run as before.
"""

from typing import Any

from groot.errors import ToolError
from groot.tools.hub import ToolHub

BOARD_TOOL = "tasks__task_board"
TRACK_TOOL = "tasks__track_task"
UPDATE_TOOL = "tasks__update_task"
CORRECTION_TOOL = "tasks__add_correction"
DROP_TOOL = "tasks__drop_task"
CUT_OFF_TOOL = "tasks__cut_off_tasks"


class TaskBoard:
    def __init__(self, hub: ToolHub) -> None:
        self._hub = hub
        self._on = hub.lookup(TRACK_TOOL) is not None

    async def open(self, title: str, *, queued: bool) -> str | None:
        """A new task's id, or None without the tasks server."""
        if not self._on:
            return None
        status = "queued" if queued else "active"
        result = await self._hub.call_internal_json(TRACK_TOOL, {"title": title, "status": status})
        return str(result["task_id"])

    async def set(self, task_id: str | None, status: str) -> None:
        if task_id is not None:
            await self._hub.call_internal_json(UPDATE_TOOL, {"task_id": task_id, "status": status})

    async def correct(self, task_id: str | None, text: str) -> None:
        if task_id is not None:
            await self._hub.call_internal_json(CORRECTION_TOOL, {"task_id": task_id, "text": text})

    async def drop(self, task_id: str) -> None:
        """Forgets a task opened for words that were not meant for Groot."""
        await self._hub.call_internal_json(DROP_TOOL, {"task_id": task_id})

    async def cut_off(self) -> list[str]:
        """What went on in the background when Groot last went away, by title."""
        if not self._on:
            return []
        titles: list[str] = (await self._hub.call_internal_json(CUT_OFF_TOOL, {}))["titles"]
        return titles

    async def listing(self) -> dict[str, Any]:
        """The board as the helper and `groot tasks` show it."""
        if not self._on:
            return {"tasks": [], "context": []}
        try:
            return await self._hub.call_internal_json(BOARD_TOOL, {})
        except ToolError:
            return {"tasks": [], "context": []}
