"""Learning about the user from what they say, without being told to.

Runs on the timer, never while an answer is being made (right after it, when the
user asked to remember something the loop couldn't save), and only when it pays:
requests ("open YouTube") are set aside in code, and the rest wait until there
are a few of them. Then one short model session with no tools reads them and
says what is worth keeping, changing or, when memory is nearly full, dropping.

It is given only the user's own words and what is already known, never Groot's
answers, so nothing from mail, the calendar or the screen can become memory.
Changes go through the memory server like the user's own (`core/memories.py`),
land in the "Learned" section of profile.md and show in `groot history`.
"""

import asyncio
import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from groot.agent.prompt import LEARN_INSTRUCTIONS
from groot.core.jobs.base import JobResult
from groot.core.memories import FORGET_TOOL, LEARN_TOOL, REMEMBER_TOOL, Memories
from groot.domain.intent import tells_something
from groot.domain.permissions import PermissionLevel
from groot.domain.redact import redact_text
from groot.errors import ToolError
from groot.llm.base import BaseLLMProvider
from groot.memory.profile import hand_written, load_profile
from groot.storage.journal import Entry, Journal
from groot.storage.writes import Write, WriteLog

# The talk is over once nothing was asked for this long.
QUIET_FOR = timedelta(minutes=2)
# Read as soon as this many remarks wait, or the first has waited this long.
ENOUGH = 5
WAIT_AT_MOST = timedelta(minutes=30)
AT_ONCE = 40
# All learned facts together: every conversation starts by reading them.
LEARNED_CHARS = 2500
NEARLY_FULL = 0.8
DROP_AT_MOST = 5

_FACTS = {"type": "array", "items": {"type": "string"}}
_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "add": _FACTS,
        "replace": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "fact": {"type": "string"}},
                "required": ["id", "fact"],
                "additionalProperties": False,
            },
        },
        "drop": _FACTS,
    },
    "required": ["add", "replace", "drop"],
    "additionalProperties": False,
}


class LearnJob:
    def __init__(
        self,
        *,
        journal: Journal,
        provider: BaseLLMProvider,
        memories: Memories,
        writes: WriteLog,
        profile_path: Path,
    ) -> None:
        self._journal = journal
        self._provider = provider
        self._memories = memories
        self._writes = writes
        self._profile_path = profile_path
        # The timer and a request to remember may both start a pass.
        self._one_at_a_time = asyncio.Lock()

    async def run(self, now: datetime) -> JobResult:
        async with self._one_at_a_time:
            return await self._learn(now)

    async def _learn(self, now: datetime) -> JobResult:
        waiting = self._journal.unlearned()
        asked = any(e.remember for e in waiting)
        if not waiting or (now - waiting[-1].at < QUIET_FOR and not asked):
            return JobResult("", quiet=True)
        telling = [e for e in waiting if e.remember or tells_something(e.said)]
        self._journal.mark_learned(e for e in waiting if e not in telling)
        if not _worth_reading(telling, now):
            return JobResult("", quiet=True)
        telling = telling[-AT_ONCE:]
        known = {fact["id"]: fact["fact"] for fact in await self._memories.learned()}
        result = await self._provider.complete_structured(
            system=LEARN_INSTRUCTIONS, prompt=self._prompt(telling, known), schema=_SCHEMA
        )
        # A fact from remarks the user all asked to have remembered was asked for.
        tool = REMEMBER_TOOL if all(e.remember for e in telling) else LEARN_TOOL
        changed = await self._apply(result.data, known, now, tool)
        self._journal.mark_learned(telling)
        return JobResult(
            f"Learned from {len(telling)} remark(s): {changed} change(s) to memory.",
            usage=result.usage,
        )

    def _prompt(self, telling: Sequence[Entry], known: dict[str, str]) -> str:
        used = sum(map(len, known.values()))
        return json.dumps(
            {
                "profile": hand_written(load_profile(self._profile_path)),
                "known": [{"id": id, "fact": fact} for id, fact in known.items()],
                "memory_used": f"{used} of {LEARNED_CHARS} characters",
                "said": [{"text": e.said, "asked_to_remember": e.remember} for e in telling],
            },
            ensure_ascii=False,
        )

    async def _apply(
        self, data: dict[str, Any], known: dict[str, str], now: datetime, tool: str
    ) -> int:
        """Makes the changes that hold up; returns how many did."""
        changed = 0
        if sum(map(len, known.values())) > LEARNED_CHARS * NEARLY_FULL:
            for id in data["drop"][:DROP_AT_MOST]:
                changed += await self._forget(id, known, now)
        for change in data["replace"]:
            # Saved first, so a fact is never lost to one that can't be saved.
            if change["id"] in known and await self._save(change["fact"], known, now, tool):
                changed += await self._forget(change["id"], known, now)
        for fact in data["add"]:
            changed += await self._save(fact, known, now, tool)
        return changed

    async def _save(self, fact: str, known: dict[str, str], now: datetime, tool: str) -> bool:
        if redact_text(fact) != fact:
            return False
        if sum(map(len, known.values())) + len(fact) > LEARNED_CHARS:
            return False
        try:
            save = self._memories.remember if tool == REMEMBER_TOOL else self._memories.learn
            saved = await save(fact)
        except ToolError:
            return False
        if "noted" not in saved:
            return False
        known[saved["id"]] = saved["noted"]
        self._record(tool, saved["id"], now)
        return True

    async def _forget(self, id: str, known: dict[str, str], now: datetime) -> bool:
        if id not in known:
            return False
        try:
            await self._memories.forget(id)
        except ToolError:
            return False
        del known[id]
        self._record(FORGET_TOOL, id, now)
        return True

    def _record(self, tool: str, id: str, now: datetime) -> None:
        self._writes.record(Write(now, "learn", tool, PermissionLevel.PRIVATE_WRITE, id))


def _worth_reading(telling: Sequence[Entry], now: datetime) -> bool:
    return bool(telling) and (
        len(telling) >= ENOUGH
        or now - telling[0].at >= WAIT_AT_MOST
        or any(e.remember for e in telling)
    )
