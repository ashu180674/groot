"""Made tools on a timer: a briefing of your own, or "tell me when...".

Nobody is there to say yes, so a tool run here can only read: the agent loop
refuses anything else. Code decides whether there is something to tell, by
comparing a digest of what the tool returned with the last one, so no result is
kept. If you asked for it in certain words, a model session with no tools writes
the message; otherwise the result goes out as it is. Like every notification it
loses its links and goes only to you.

"Tell me when" waits for the end of your quiet hours and says at most
`TOLD_A_DAY` things a day; one you set for a time of its own always arrives, as a
reminder does. A tool that fails three times in a row stops, and says so once.
"""

import asyncio
import hashlib
import json
import logging
import uuid
from datetime import datetime, time
from typing import Any

from groot.agent.loop import AgentLoop
from groot.agent.prompt import WORDING_INSTRUCTIONS
from groot.agent.values import to_text
from groot.core.jobs.base import JobResult, within
from groot.domain.made import TOOLBOX
from groot.errors import GrootError, LLMError, ToolError
from groot.llm.base import BaseLLMProvider, Usage
from groot.notify.base import Notifier
from groot.tools.hub import SEPARATOR, ToolHub

log = logging.getLogger(__name__)

DUE_TOOL = f"{TOOLBOX}{SEPARATOR}due_timers"
RECORD_TOOL = f"{TOOLBOX}{SEPARATOR}record_timer"
# Reminders wait while this runs: a few at a time, the rest a minute later.
AT_ONCE = 4
TOLD_A_DAY = 6
FOUND_CHARS = 8_000
SENT_CHARS = 1_500


class MadeToolsJob:
    def __init__(
        self,
        *,
        hub: ToolHub,
        agent: AgentLoop,
        provider: BaseLLMProvider,
        notifier: Notifier,
        quiet_hours: tuple[time, time] | None,
    ) -> None:
        self._hub = hub
        self._agent = agent
        self._provider = provider
        self._notifier = notifier
        self._quiet_hours = quiet_hours

    async def run(self, now: datetime) -> JobResult:
        if not self._notifier.enabled:
            return JobResult(summary="No notification channel configured.", quiet=True)
        due = (await self._hub.call_internal_json(DUE_TOOL, {}))["timers"]
        if self._quiet_hours and within(now.time(), *self._quiet_hours):
            due = [timer for timer in due if timer["tell"] == "every_time"]
        if not due:
            return JobResult(summary="Nothing due.", tools_called=[DUE_TOOL], quiet=True)
        result = JobResult(summary="", tools_called=[DUE_TOOL])
        told = await asyncio.gather(*(self._look(t, now, result) for t in due[:AT_ONCE]))
        result.summary = f"{len(told)} made tool(s) ran, {sum(told)} message(s) sent."
        # Looking and finding nothing new is not worth a row in the request log.
        result.quiet = not any(told) and not result.usage.output_tokens
        return result

    async def _look(self, timer: dict[str, Any], now: datetime, result: JobResult) -> bool:
        """Runs one timer's tool and tells you if there is something. Whether it did."""
        try:
            ran, run = await self._agent.run_made(
                timer["tool_id"],
                timer["arguments"],
                now=now,
                request_id=uuid.uuid4().hex,
                unattended=True,
            )
        except ToolError as exc:
            log.warning("made tool %s could not run (%s)", timer["tool_id"], type(exc).__name__)
            return await self._failed(timer)
        result.tools_called.extend(run.tools_called)
        if ran.outcome.is_error:
            log.warning("made tool %s failed on its timer", timer["tool_id"])
            return await self._failed(timer)
        found = bool(ran.value)
        seen = _digest(ran.value) if found else ""
        if not _worth_telling(timer, found=found, seen=seen):
            await self._record(timer, seen=seen)
            return False
        if timer["tell"] != "every_time" and timer["told_today"] >= TOLD_A_DAY:
            # Said tomorrow, if it still differs from what was last told.
            await self._record(timer, seen=timer["seen"])
            return False
        body = await self._message(timer, ran.value, result)
        await self._notifier.send(timer["title"], body)
        await self._record(timer, seen=seen, told=True)
        return True

    async def _message(self, timer: dict[str, Any], value: object, result: JobResult) -> str:
        if value is None or value is True:
            return "Done." if value is None else "It has happened."
        plain = _plain(value)
        if not timer["wording"]:
            return plain[:SENT_CHARS]
        session = self._provider.open_session(system=WORDING_INSTRUCTIONS, tools=[])
        session.add_user_text(
            json.dumps(
                {"title": timer["title"], "wanted": timer["wording"], "found": plain[:FOUND_CHARS]},
                ensure_ascii=False,
            )
        )
        try:
            turn = await session.complete()
        except LLMError as exc:
            log.warning("a made tool's result could not be written up (%s)", type(exc).__name__)
            return plain[:SENT_CHARS]
        result.usage += turn.usage or Usage()
        return turn.text.strip()[:SENT_CHARS] or plain[:SENT_CHARS]

    async def _failed(self, timer: dict[str, Any]) -> bool:
        kept = await self._record(timer, failed=True)
        if not kept["paused"]:
            return False
        await self._notifier.send(
            timer["title"],
            "This stopped: the tool behind it failed three times in a row. Ask Groot to fix "
            "it, or see Settings → Made by Groot.",
        )
        return True

    async def _record(self, timer: dict[str, Any], **how: object) -> dict[str, Any]:
        try:
            return await self._hub.call_internal_json(RECORD_TOOL, {"timer_id": timer["id"], **how})
        except GrootError as exc:
            log.warning("a timer could not be kept (%s)", type(exc).__name__)
            return {"paused": False}


def _worth_telling(timer: dict[str, Any], *, found: bool, seen: str) -> bool:
    match timer["tell"]:
        case "when_changed":
            # The first look only learns how things are.
            return bool(timer["seen"]) and found and seen != timer["seen"]
        case "when_found":
            return found and seen != timer["seen"]
        case _:
            return True


def _digest(value: object) -> str:
    text = json.dumps(value, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _plain(value: object) -> str:
    """A result as a person would write it down: a line for each item or field."""
    if isinstance(value, dict):
        return "\n".join(f"{key}: {_inline(item)}" for key, item in value.items())
    if isinstance(value, list | tuple | set | frozenset):
        return "\n".join(_inline(item) for item in value)
    return to_text(value, FOUND_CHARS)


def _inline(value: object) -> str:
    if isinstance(value, dict):
        return ", ".join(str(item) for item in value.values() if item not in (None, "", [], {}))
    if isinstance(value, list | tuple):
        return ", ".join(str(item) for item in value)
    return str(value)
