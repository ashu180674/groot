"""The improve server: what Groot does badly, and the work it does on itself.

The model can look, note a problem the user names, and propose to start work.
Nothing it returns was written by the coding agent: the summary, the diff and
the report are for the user to read, with `groot improve show`. Accepting or
rejecting a change is only ever a command, never a tool.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from groot.config import Settings
from groot.domain.improvement import RESTARTABLE, Finding, FindingState, Improvement, State
from groot.errors import GrootError
from groot.servers.improve import process
from groot.servers.improve.analysis import REPORTED, analyse, brief, report_problem, why_not
from groot.servers.improve.developer import ClaudeCode, Developer
from groot.servers.improve.runner import Board, Improver
from groot.servers.local import LocalServer
from groot.storage.improvements import ImprovementStore

SHOWN = 8

FindingRef = Annotated[str, Field(pattern=r"^f[0-9a-f]{6}$")]
ImprovementRef = Annotated[str, Field(pattern=r"^i[0-9a-f]{6}$")]


def claude_code(settings: Settings) -> Developer:
    return ClaudeCode(seconds=settings.improve_agent_minutes * 60, sandboxed=process.can_sandbox())


def build_server(
    settings: Settings,
    store: ImprovementStore,
    board: Board | None = None,
    *,
    developer: Callable[[Settings], Developer] = claude_code,
    improver: Improver | None = None,
) -> MCPServer:
    improver = improver or Improver(settings, store, board=board)
    running: set[asyncio.Task[Improvement]] = set()

    @asynccontextmanager
    async def lifespan(server: MCPServer) -> AsyncIterator[None]:
        store.recover(datetime.now(UTC))
        try:
            yield
        finally:
            for job in running:
                job.cancel()
            for job in list(running):
                with contextlib.suppress(asyncio.CancelledError):
                    await job

    server = LocalServer(
        "improve",
        instructions="Groot's own bugs and slow spots, and the work it does on its own code.",
        lifespan=lifespan,
    )

    @server.tool()
    def overview(days: Annotated[int, Field(ge=1, le=30)] = 7) -> dict[str, Any]:
        """What Groot itself does badly (failures, slowdowns, slow spots, reported
        bugs and ideas), measured from its own logs, worst first, and how work on
        fixing them is going. For questions about Groot's own speed or errors."""
        now = datetime.now(UTC)
        store.recover(now)
        scanned = analyse(settings, store, now, days=days)
        findings = [
            f for f in store.findings() if f.state in (FindingState.OPEN, FindingState.PLANNED)
        ]
        return {
            "days": days,
            "questions": scanned.requests,
            "findings": [_finding(f) for f in findings[:SHOWN]],
            "more_findings": max(0, len(findings) - SHOWN),
            "work": [_work(i) for i in store.improvements()[:SHOWN]],
        }

    @server.tool()
    def report(
        kind: Literal["bug", "suggestion"],
        title: Annotated[str, Field(min_length=3, max_length=100)],
        details: Annotated[str, Field(max_length=500)] = "",
    ) -> dict[str, Any]:
        """Note a problem or an idea about Groot itself that the user just told you
        ("mark that as a bug"), in their words. It is kept right away: say so. Leave out
        anything private: it may be sent to a coding agent."""
        with _explained():
            return _finding(report_problem(store, kind, title, details, datetime.now(UTC)))

    @server.tool()
    async def start(finding: FindingRef, title: str, details: str = "") -> dict[str, Any]:
        """Propose that Claude Code works on one finding, in a private copy of Groot's
        code, on the user's subscription. Give the finding's exact title, and its exact
        details if it has any: the user confirms them. It takes minutes, runs in the
        background and ends in a review."""
        with _explained():
            found = store.finding(finding)
            if found.title != title:
                raise ToolError(f"{finding} is titled {found.title!r}: propose it with that title")
            if found.area == REPORTED and found.advice.split() != details.split():
                # Noted without asking, so these words must be seen before they are sent.
                raise ToolError(
                    f"propose {finding} with its details, word for word: {found.advice!r}"
                )
            store.recover(datetime.now(UTC))
            waiting = [
                i
                for i in store.improvements()
                if i.finding_id == finding and i.state in RESTARTABLE
            ]
            if waiting and found.area == REPORTED and waiting[0].brief != brief(found):
                raise ToolError(
                    f"{finding} was noted again since {waiting[0].id} was planned. The user can "
                    f"read and start that one with `groot improve start {waiting[0].id}`"
                )
            by = developer(settings)
            item = waiting[0] if waiting else improver.plan(finding)
            improver.claim(item.id, by)
        job = asyncio.create_task(improver.work(item.id, by))
        running.add(job)
        job.add_done_callback(running.discard)
        return _work(store.get(item.id))

    @server.tool()
    def cancel(improvement: ImprovementRef) -> dict[str, Any]:
        """Stop work on an improvement that is queued or running."""
        with _explained():
            return _work(store.ask_to_stop(improvement, datetime.now(UTC)))

    return server


@contextmanager
def _explained() -> Iterator[None]:
    """Groot's own errors say what to do; MCP passes on only its own kind."""
    try:
        yield
    except GrootError as exc:
        raise ToolError(str(exc)) from exc


def _finding(finding: Finding) -> dict[str, Any]:
    return {
        "id": finding.id,
        "kind": finding.kind,
        "title": finding.title,
        **({"details": finding.advice} if finding.area == REPORTED and finding.advice else {}),
        "severity": finding.severity,
        "times": finding.occurrences,
        "state": finding.state.value,
        "can_start": finding.state is FindingState.OPEN and why_not(finding) is None,
        **({"why_not": reason} if (reason := why_not(finding)) else {}),
    }


def _work(item: Improvement) -> dict[str, Any]:
    shown: dict[str, Any] = {
        "id": item.id,
        "title": item.title,
        "state": item.state.value,
        "since": item.updated_at.isoformat(timespec="seconds"),
    }
    if item.error:
        shown["error"] = item.error
    if item.state is State.REVIEW:
        shown["next"] = f"The user reviews it with `groot improve show {item.id}`"
    return shown
