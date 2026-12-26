"""The morning briefing: today's calendar, the mail that matters, what is due and what you
had it ask the servers you added (the weather, reviews waiting for you), sent to your phone.

The run reads untrusted mail and then sends a message, so the model gets no
tools at all here: code gathers the data, the model only writes text, and code
sends that text, stripped of links, to you on each configured channel.
"""

import asyncio
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path

from groot.agent.prompt import BRIEFING_INSTRUCTIONS, time_context, with_profile
from groot.agent.triage import triage
from groot.core.deadlines import deadlines
from groot.core.jobs.base import JobResult, local_iso
from groot.errors import ToolError
from groot.llm.base import BaseLLMProvider
from groot.memory.profile import load_profile
from groot.notify.base import Notifier
from groot.storage.proactive import BriefingRecord, ProactiveLog
from groot.tools.hub import SEPARATOR, ToolHub
from groot.tools.registry import BriefingEntry

log = logging.getLogger(__name__)

SCHEDULE_TOOL = "rules__schedule"
MAIL_SCAN_TOOL = "rules__mail_scan"
MAX_MAIL_LOOKBACK = timedelta(days=13)
MAX_DUE = 10
# How much of one answer from a server you added the briefing is written from.
MAX_FOUND = 4_000
NOT_FOUND = "(could not be read this morning)"


class BriefingJob:
    def __init__(
        self,
        *,
        hub: ToolHub,
        provider: BaseLLMProvider,
        notifier: Notifier,
        log: ProactiveLog,
        profile_path: Path,
    ) -> None:
        self._hub = hub
        self._provider = provider
        self._notifier = notifier
        self._log = log
        self._profile_path = profile_path

    async def run(self, now: datetime) -> JobResult:
        result = JobResult(summary="")
        profile = load_profile(self._profile_path)

        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        calendar = await self._hub.read_json(
            SCHEDULE_TOOL,
            {"start": local_iso(day_start), "end": local_iso(day_start + timedelta(days=1))},
        )
        result.tools_called.append(SCHEDULE_TOOL)
        events = calendar.get("events", [])

        mail: list[dict[str, object]] = []
        rulebook_surfaced = judged_surfaced = 0
        if self._hub.lookup(MAIL_SCAN_TOOL) is not None:
            since = max(
                self._log.last_briefing_at() or now - timedelta(days=1), now - MAX_MAIL_LOOKBACK
            )
            scan = await self._hub.read_json(
                MAIL_SCAN_TOOL, {"since": local_iso(since.astimezone(now.tzinfo))}
            )
            result.tools_called.append(MAIL_SCAN_TOOL)
            triaged = await triage(self._provider, scan.get("messages", []), profile=profile)
            result.usage += triaged.usage
            for decision in triaged.surfaced:
                visible = {k: v for k, v in decision.item.items() if k not in ("rule", "id")}
                mail.append({**visible, "why": decision.reason})
                if decision.by_rule:
                    rulebook_surfaced += 1
                else:
                    judged_surfaced += 1

        due = [
            deadline
            for deadline in await deadlines(self._hub, now, result.tools_called)
            if deadline.due.date() <= now.date()
        ]
        due_lines = [deadline.line(now) for deadline in due[-MAX_DUE:]]
        if len(due) > MAX_DUE:
            due_lines.append(f"…and {len(due) - MAX_DUE} more that are older")

        gathered: dict[str, object] = {
            "events_today": events,
            "due": due_lines,
            "mail_that_matters": mail,
        }
        if more := await self._more(result.tools_called):
            gathered["more"] = more

        session = self._provider.open_session(
            system=with_profile(BRIEFING_INSTRUCTIONS, profile), tools=[]
        )
        session.add_user_text(
            f"<context>\n{time_context(now)}\n</context>\n\n"
            + json.dumps(gathered, ensure_ascii=False)
        )
        turn = await session.complete()
        result.usage += turn.usage

        sent = self._notifier.enabled
        if sent:
            await self._notifier.send(f"Briefing, {now:%a %d %b}", turn.text)
            # The heads-ups leave out what the briefing covered.
            self._log.mark_told([deadline.key(now) for deadline in due], now, in_briefing=True)
        self._log.record_briefing(
            BriefingRecord(
                created_at=now,
                local_date=now.date(),
                events=len(events),
                rulebook_surfaced=rulebook_surfaced,
                judged_surfaced=judged_surfaced,
                sent=sent,
            )
        )
        result.summary = turn.text if not sent else f"Briefing sent:\n{turn.text}"
        return result

    async def _more(self, called: list[str]) -> list[dict[str, str]]:
        """What the servers you added answer to their briefing entries, asked
        side by side. One that can't answer never holds up the rest."""

        async def ask(tool: str, entry: BriefingEntry) -> dict[str, str]:
            try:
                found = await self._hub.read_text(tool, dict(entry.arguments))
            except ToolError:
                # Its name only: why it failed is in the server's own words.
                log.warning("briefing: %s could not be read", tool)
                found = NOT_FOUND
            return {"title": entry.title, "found": found[:MAX_FOUND]}

        asked = [
            (f"{server.name}{SEPARATOR}{entry.tool}", entry)
            for server in self._hub.servers
            for entry in server.briefing
        ]
        called.extend(tool for tool, _ in asked)
        return await asyncio.gather(*(ask(tool, entry) for tool, entry in asked))
