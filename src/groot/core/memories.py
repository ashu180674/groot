"""What Groot has learned about you, as the helper's Memory page sees it: list,
add in your own words, and forget one.

These are the user's own clicks and typing, so they go through the hub's
direct-call path, which allows only read and private_write tools. Nothing read
from mail, calendar or the screen comes this way: only text the user typed.
"""

from typing import Any

from groot.errors import ToolError
from groot.tools.hub import ToolHub

LIST_TOOL = "memory__list_memories"
REMEMBER_TOOL = "memory__remember"
LEARN_TOOL = "memory__learn"
FORGET_TOOL = "memory__forget"


class Memories:
    def __init__(self, hub: ToolHub) -> None:
        self._hub = hub

    async def learned(self) -> list[dict[str, str]]:
        """Each learned fact with its id, since when and how it is known, oldest first."""
        facts: list[dict[str, str]] = (await self._hub.call_user_json(LIST_TOOL, {}))["facts"]
        return facts

    async def remember(self, fact: str) -> dict[str, Any]:
        """Save one fact the user typed.

        Raises ToolError when it is empty or too long, or memory is full.
        """
        return await self._hub.call_user_json(REMEMBER_TOOL, {"fact": fact})

    async def learn(self, fact: str) -> dict[str, Any]:
        """Save one fact the learning job picked up from what the user said."""
        return await self._hub.call_internal_json(LEARN_TOOL, {"fact": fact})

    async def forget(self, fact_id: str) -> None:
        """Forget exactly the fact with this id. Raises ToolError when there is none.

        The memory server forgets the fact most like the words it is given, so
        it is handed the fact's own text, and only once that fact is still listed.
        """
        fact = next((f["fact"] for f in await self.learned() if f["id"] == fact_id), None)
        if fact is None:
            raise ToolError(f"no remembered fact {fact_id!r}")
        await self._hub.call_user_json(FORGET_TOOL, {"fact": fact})
