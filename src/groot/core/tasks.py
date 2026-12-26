"""The task board: every request as a task, queued, running or finished.

The handler opens a task when a request arrives, queues it behind a running
task on the Mac (one pointer, one task at a time), and closes it with its
outcome. Corrections the user makes while it runs and each step on the Mac are
recorded with it, so a task that was cut off can be picked up again
(`unfinished`). All of this goes through the tasks server's internal tools, so the
board is the same data the model reads with `tasks__list_tasks`, with all a plan
turned up. Without the tasks server the board does nothing and requests run as before.
"""

from dataclasses import dataclass
from typing import Any

from groot.errors import ToolError
from groot.tools.hub import ToolHub

BOARD_TOOL = "tasks__task_board"
TRACK_TOOL = "tasks__track_task"
UPDATE_TOOL = "tasks__update_task"
CORRECTION_TOOL = "tasks__add_correction"
DROP_TOOL = "tasks__drop_task"
STEP_TOOL = "tasks__add_step"
UNFINISHED_TOOL = "tasks__unfinished_task"
CUT_OFF_TOOL = "tasks__cut_off_tasks"


@dataclass(frozen=True)
class Unfinished:
    """A task that was cut off, and how far it got. Its steps, progress notes and plan
    may repeat what was on the screen: other people's text."""

    id: str
    title: str
    request: str
    background: bool
    # Whether the user stopped it, rather than an error or a restart.
    stopped: bool
    updated: str
    corrections: tuple[str, ...] = ()
    progress: tuple[str, ...] = ()
    steps: tuple[str, ...] = ()
    # The parts of its plan that are closed, with what each turned up, and the others.
    found: tuple[str, ...] = ()
    to_do: tuple[str, ...] = ()


class TaskBoard:
    def __init__(self, hub: ToolHub) -> None:
        self._hub = hub
        self._on = hub.lookup(TRACK_TOOL) is not None

    async def open(
        self, title: str, *, queued: bool, request: str | None = None, background: bool = False
    ) -> str | None:
        """A new task's id, or None without the tasks server. `request`, all the
        user asked, is kept until it is done, for a task that can be picked up."""
        if not self._on:
            return None
        result = await self._hub.call_internal_json(
            TRACK_TOOL,
            {
                "title": title,
                "status": "queued" if queued else "active",
                "request": request,
                "background": background,
            },
        )
        return str(result["task_id"])

    async def unfinished(self) -> Unfinished | None:
        """The latest task that was cut off, if it can still be picked up."""
        if not self._on:
            return None
        task = (await self._hub.call_internal_json(UNFINISHED_TOOL, {}))["task"]
        if task is None:
            return None
        return Unfinished(
            id=task["id"],
            title=task["title"],
            request=task["request"],
            background=task["background"],
            stopped=task["status"] == "stopped",
            updated=task["updated"],
            corrections=tuple(task["corrections"]),
            progress=tuple(task["progress"]),
            steps=tuple(task["steps"]),
            found=tuple(task["found"]),
            to_do=tuple(task["to_do"]),
        )

    async def set(
        self, task_id: str | None, status: str, *, background: bool | None = None
    ) -> None:
        """`background`, when given, says where the task goes on from here."""
        if task_id is not None:
            await self._hub.call_internal_json(
                UPDATE_TOOL, {"task_id": task_id, "status": status, "background": background}
            )

    async def correct(self, task_id: str | None, text: str) -> None:
        if task_id is not None:
            await self._hub.call_internal_json(CORRECTION_TOOL, {"task_id": task_id, "text": text})

    async def step(self, task_id: str | None, text: str) -> None:
        if task_id is not None:
            await self._hub.call_internal_json(STEP_TOOL, {"task_id": task_id, "text": text})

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
