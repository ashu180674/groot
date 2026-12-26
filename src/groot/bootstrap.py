"""Composition root: the one place that wires settings, storage, tools, model and jobs."""

import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import timedelta

from groot.agent.loop import AgentLoop
from groot.config import Settings
from groot.core.actions import ActionExecutor
from groot.core.events import JobName
from groot.core.handler import EventHandler
from groot.core.history import History
from groot.core.jobs.base import Job
from groot.core.jobs.briefing import BriefingJob
from groot.core.jobs.learn import LearnJob
from groot.core.jobs.mail_alerts import MailAlertJob
from groot.core.jobs.purge import PurgeJob
from groot.core.jobs.reminders import ReminderJob
from groot.core.memories import Memories
from groot.core.tasks import TaskBoard
from groot.core.todos import TodoList
from groot.llm.registry import build_provider
from groot.notify.registry import build_notifier
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.journal import Journal
from groot.storage.proactive import ProactiveLog
from groot.storage.request_log import RequestLog
from groot.storage.trace import NO_TRACE, Trace, TraceLog, TraceLogHandler
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from groot.tools.registry import load_registry

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Services:
    handler: EventHandler
    request_log: RequestLog
    actions: ActionExecutor
    todos: TodoList
    tasks: TaskBoard
    history: History
    memories: Memories


@asynccontextmanager
async def open_hub(settings: Settings) -> AsyncIterator[ToolHub]:
    registry = load_registry(settings.servers_file, settings.added_servers_path)
    async with ToolHub.from_specs(registry.active()) as hub:
        for name, reason in hub.problems.items():
            # Names and reasons only: never a server's env or headers.
            log.warning("skipped MCP server or tool %s: %s", name, reason)
        servers = sorted({tool.server.name for tool in hub.registered()})
        log.info("connected %d tools from %s", len(hub.registered()), ", ".join(servers) or "none")
        yield hub


@contextmanager
def open_trace(settings: Settings) -> Iterator[Trace]:
    """The conversation trace, with retries and warnings logged during a
    request put on its timeline; off when `trace_enabled` is."""
    if not settings.trace_enabled:
        yield NO_TRACE
        return
    trace = TraceLog(settings.trace_db_path)
    trace.purge(timedelta(days=settings.trace_retention_days))
    handler = TraceLogHandler(trace)
    logging.getLogger().addHandler(handler)
    try:
        yield trace
    finally:
        logging.getLogger().removeHandler(handler)
        trace.close()


@contextmanager
def open_journal(settings: Settings) -> Iterator[Journal | None]:
    """The journal, or None (and nothing left on disk) when `journal_days` is 0."""
    if settings.journal_days == 0:
        for file in settings.data_dir.glob(f"{settings.journal_path.name}*"):
            file.unlink()
        yield None
        return
    journal = Journal(settings.journal_path)
    try:
        yield journal
    finally:
        journal.close()


@asynccontextmanager
async def open_services(settings: Settings) -> AsyncIterator[Services]:
    conn = connect(settings.db_path)
    try:
        async with open_hub(settings) as hub:
            with open_trace(settings) as trace, open_journal(settings) as journal:
                provider = build_provider(settings)
                log.info("model: %s %s", provider.name, provider.model)
                action_store = ActionStore(conn)
                proactive = ProactiveLog(conn)
                writes = WriteLog(conn)
                notifier = build_notifier(settings)
                memories = Memories(hub)
                jobs: dict[JobName, Job] = {
                    "morning_briefing": BriefingJob(
                        hub=hub,
                        provider=provider,
                        notifier=notifier,
                        log=proactive,
                        profile_path=settings.profile_path,
                    ),
                    "mail_alerts": MailAlertJob(hub=hub, notifier=notifier, log=proactive),
                    "reminders": ReminderJob(
                        hub=hub, notifier=notifier, aloud=settings.reminders_aloud
                    ),
                    "purge": PurgeJob(
                        log=proactive,
                        actions=action_store,
                        writes=writes,
                        retention=timedelta(days=settings.retention_days),
                        trace=trace,
                        trace_retention=timedelta(days=settings.trace_retention_days),
                        journal=journal,
                        journal_retention=timedelta(days=settings.journal_days),
                    ),
                }
                if journal is not None:
                    jobs["learn"] = LearnJob(
                        journal=journal,
                        provider=provider,
                        memories=memories,
                        writes=writes,
                        profile_path=settings.profile_path,
                    )
                agent = AgentLoop(
                    provider,
                    hub,
                    action_store,
                    writes=writes,
                    max_rounds=settings.max_tool_rounds,
                    control_rounds=settings.control_max_steps,
                    background_rounds=settings.background_max_steps,
                    trace=trace,
                    learns=settings.learns and settings.scheduler_enabled,
                )
                request_log = RequestLog(conn)
                board = TaskBoard(hub)
                yield Services(
                    handler=EventHandler(settings, agent, request_log, jobs, board, trace, journal),
                    request_log=request_log,
                    actions=ActionExecutor(
                        hub,
                        action_store,
                        ttl=timedelta(minutes=settings.action_ttl_minutes),
                        trace=trace,
                    ),
                    todos=TodoList(hub),
                    tasks=board,
                    history=History(hub, writes, action_store),
                    memories=memories,
                )
    finally:
        conn.close()
