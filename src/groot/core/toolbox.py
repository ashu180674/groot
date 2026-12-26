"""The tools Groot made, as you see and change them: Settings → Made by Groot and
`groot tools`. Also what happens once you approve one: it runs for the first time.

These are the user's own clicks. Turning a tool on, bringing one back, going back
to an older script and taking access away are internal tools, so the model can't.
"""

import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from groot.agent.loop import AgentLoop
from groot.agent.made import SAVE_TOOL, SAVE_TOOL_WITH_ACCESS
from groot.core.actions import Follow
from groot.domain.made import TOOLBOX
from groot.domain.text import truncate
from groot.errors import ToolError
from groot.storage.actions import PendingAction
from groot.tools.hub import SEPARATOR, ToolHub

# How much of a first run's result the card shows.
SHOWN_CHARS = 3_000


class Toolbox:
    def __init__(
        self,
        hub: ToolHub,
        changed: Callable[[], Awaitable[None]],
        *,
        works: bool = True,
        why_not: str = "",
    ) -> None:
        """`changed` is told after each change. `works` is false when no made tool
        can run here, and `why_not` says why."""
        self._hub = hub
        self._changed = changed
        self._works = works
        self._why_not = why_not

    async def listing(self) -> dict[str, Any]:
        """Every made tool in full, the deleted ones, and whether they can run."""
        about: dict[str, Any] = {"works": self._works, "why_not": self._why_not}
        if self._hub.lookup(_own("made_tools")) is None:
            return about | {"tools": [], "deleted": []}
        return about | await self._hub.call_internal_json(_own("made_tools"), {})

    async def turn(self, tool_id: str, *, on: bool) -> None:
        if on:
            await self._change("turn_on_tool", tool_id=tool_id)
        else:
            await self._asked("turn_off_tool", tool_id)

    async def delete(self, tool_id: str) -> None:
        await self._asked("delete_tool", tool_id)

    async def restore(self, tool_id: str) -> None:
        await self._change("restore_tool", tool_id=tool_id)

    async def go_back(self, tool_id: str) -> None:
        await self._change("go_back", tool_id=tool_id)

    async def remove_access(self, tool_id: str, access: str) -> None:
        await self._change("remove_access", tool_id=tool_id, access=access)

    async def cancel_timer(self, timer_id: str) -> None:
        await self._hub.call_user_json(_own("cancel_timer"), {"timer_id": timer_id})

    async def _asked(self, tool: str, tool_id: str) -> None:
        """A change the model may also make when asked: it goes by the tool's name."""
        listed = (await self.listing())["tools"]
        name = next((t["name"] for t in listed if t["id"] == tool_id), None)
        if name is None:
            raise ToolError(f"there is no made tool {tool_id!r}")
        await self._hub.call_user_json(_own(tool), {"name": name})
        await self._changed()

    async def _change(self, tool: str, **arguments: object) -> None:
        await self._hub.call_internal_json(_own(tool), arguments)
        await self._changed()


def after_confirming(agent: AgentLoop) -> dict[str, Follow]:
    """What follows your yes to a change of the made tools."""

    async def first_run(action: PendingAction, said: str, now: datetime) -> str:
        name = str(action.arguments["name"])
        arguments = action.arguments.get("first_run")
        try:
            ran, run = await agent.run_made(
                json.loads(said)["id"],
                arguments if isinstance(arguments, dict) else {},
                now=now,
                request_id=action.request_id,
                tainted=action.tainted,
            )
        except ToolError as exc:
            return f"Saved {name}, but it could not run: {exc}"
        result = truncate(ran.outcome.content, SHOWN_CHARS)
        if ran.outcome.is_error:
            return f"Saved {name}, but its first run failed. Ask Groot to fix it.\n{result}"
        if run.proposals:
            result += f"\n{len(run.proposals)} change(s) wait for your yes: see Actions."
        return result

    async def told(action: PendingAction, said: str, now: datetime) -> str:
        await agent.made_changed()
        return said

    return {
        SAVE_TOOL: first_run,
        SAVE_TOOL_WITH_ACCESS: first_run,
        _own("turn_off_tool"): told,
        _own("delete_tool"): told,
    }


def _own(tool: str) -> str:
    return f"{TOOLBOX}{SEPARATOR}{tool}"
