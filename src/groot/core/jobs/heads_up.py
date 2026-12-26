"""Heads-ups: deadlines and problems you would want to know about ahead of time.

No model is involved. What there is to say goes out as one short message, each
thing once, at most `per_day` times a day and never within an hour of the last.
It waits while you are in an event or your quiet hours last, and is never read
aloud. A source that cannot be read is left out rather than hiding the rest.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from groot.core.deadlines import deadlines
from groot.core.jobs.base import JobResult, local_iso, within
from groot.errors import GrootError
from groot.notify.base import Notifier
from groot.storage.proactive import ProactiveLog
from groot.storage.request_log import RequestLog
from groot.tools.hub import SEPARATOR, ToolHub

log = logging.getLogger(__name__)

WATCH_TOOL = "rules__calendar_watch"
BRIEFING_EVENT = "timer:morning_briefing"
TITLE = "Heads up"
MAX_LINES = 6
MIN_GAP = timedelta(hours=1)
# How far ahead two events at the same time are pointed out.
CLASHES_AHEAD = timedelta(days=2)


@dataclass(frozen=True)
class _Notice:
    key: str  # ids and dates only: it is kept, to say each thing once
    line: str


class HeadsUpJob:
    def __init__(
        self,
        *,
        hub: ToolHub,
        notifier: Notifier,
        log: ProactiveLog,
        requests: RequestLog,
        per_day: int,
        quiet_hours: tuple[time, time] | None,
    ) -> None:
        self._hub = hub
        self._notifier = notifier
        self._log = log
        self._requests = requests
        self._per_day = per_day
        self._quiet_hours = quiet_hours

    async def run(self, now: datetime) -> JobResult:
        reason = self._holds_back(now)
        if reason:
            return JobResult(summary=reason, quiet=True)
        tools: list[str] = []
        in_event, clashes = await self._calendar(now, tools)
        if in_event:
            return JobResult(summary="You are in an event.", tools_called=tools, quiet=True)
        notices = [
            *self._failed_briefing(now),
            *self._servers_down(now),
            *clashes,
            *(
                _Notice(deadline.key(now), deadline.line(now))
                for deadline in await deadlines(self._hub, now, tools)
                if deadline.worth_telling(now)
            ),
        ]
        told = self._log.told([notice.key for notice in notices])
        fresh = [notice for notice in notices if notice.key not in told]
        if not fresh:
            return JobResult(summary="Nothing new to point out.", tools_called=tools, quiet=True)
        await self._notifier.send(TITLE, _body([notice.line for notice in fresh]))
        self._log.mark_told([notice.key for notice in fresh], now)
        return JobResult(summary=f"{len(fresh)} heads-up(s) sent.", tools_called=tools)

    def _holds_back(self, now: datetime) -> str | None:
        """Why nothing may be said now, checked before anything is read."""
        if not self._notifier.enabled:
            return "No notification channel configured."
        if self._quiet_hours and within(now.time(), *self._quiet_hours):
            return "Quiet hours."
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        sent = self._log.heads_ups_since(min(today, now - MIN_GAP))
        if sent and now - sent[-1] < MIN_GAP:
            return "Said something less than an hour ago."
        if sum(moment >= today for moment in sent) >= self._per_day:
            return "Said enough for today."
        return None

    async def _calendar(self, now: datetime, tools: list[str]) -> tuple[bool, list[_Notice]]:
        if self._hub.lookup(WATCH_TOOL) is None:
            return False, []
        tools.append(WATCH_TOOL)
        try:
            seen = await self._hub.call_internal_json(
                WATCH_TOOL, {"start": local_iso(now), "end": local_iso(now + CLASHES_AHEAD)}
            )
        except GrootError as exc:
            log.warning("heads-up: %s failed (%s)", WATCH_TOOL, type(exc).__name__)
            return False, []
        return seen["in_event"], [
            _Notice(
                f"clash:{clash['key']}", f"Clash {clash['when']}: {' and '.join(clash['titles'])}"
            )
            for clash in seen["clashes"]
        ]

    def _failed_briefing(self, now: datetime) -> list[_Notice]:
        last = self._requests.last_run(BRIEFING_EVENT)
        if last is None or last.outcome != "error" or last.at.date() != now.date():
            return []
        line = f"The morning briefing failed at {last.at:%H:%M}. Logs… in Groot's menu says why."
        return [_Notice(f"briefing:{now:%Y-%m-%d}", line)]

    def _servers_down(self, now: datetime) -> list[_Notice]:
        """Servers you added that did not start: said once a week while it lasts."""
        return [
            _Notice(
                f"server:{name}:{now:%G-W%V}",
                f"The {name} server didn't start. See Settings → MCP Servers.",
            )
            for name in sorted(self._hub.problems)
            if SEPARATOR not in name
        ]


def _body(lines: list[str]) -> str:
    if len(lines) <= MAX_LINES:
        return "\n".join(lines)
    more = f"…and {len(lines) - MAX_LINES} more. Ask Groot what's due."
    return "\n".join([*lines[:MAX_LINES], more])
