"""Composition root: the one place that wires settings, storage, tools, model and jobs."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import timedelta
from functools import partial

from groot.agent.code import CodeMode, kept_for_code
from groot.agent.loop import AgentLoop
from groot.agent.made import SAVE_TOOL, MadeTools
from groot.agent.plan import START_OVER_TOKENS
from groot.config import Settings
from groot.core.actions import ActionExecutor
from groot.core.board import Board
from groot.core.chat import Chat
from groot.core.events import JobName
from groot.core.finished import Finished
from groot.core.handler import EventHandler
from groot.core.history import History
from groot.core.jobs.base import Job
from groot.core.jobs.briefing import BriefingJob
from groot.core.jobs.heads_up import HeadsUpJob
from groot.core.jobs.learn import LearnJob
from groot.core.jobs.made_tools import MadeToolsJob
from groot.core.jobs.mail_alerts import MailAlertJob
from groot.core.jobs.purge import PurgeJob
from groot.core.jobs.reminders import ReminderJob
from groot.core.memories import Memories
from groot.core.privacy import Privacy
from groot.core.reminders import ReminderList
from groot.core.tasks import TaskBoard
from groot.core.todos import TodoList
from groot.core.toolbox import Toolbox, after_confirming
from groot.core.workspaces import Workspaces
from groot.errors import ChatError, ConfigError
from groot.integrations.google.files import GoogleFiles
from groot.llm.base import StructuredModel
from groot.llm.openai_compatible import local_text_provider
from groot.llm.registry import build_provider, build_writer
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
from groot.tools.sandbox import Sandbox

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Services:
    handler: EventHandler
    request_log: RequestLog
    actions: ActionExecutor
    todos: TodoList
    reminders: ReminderList
    tasks: TaskBoard
    history: History
    memories: Memories
    toolbox: Toolbox
    privacy: Privacy
    workspaces: Workspaces
    finished: Finished
    board: Board


@asynccontextmanager
async def open_hub(settings: Settings) -> AsyncIterator[ToolHub]:
    registry = load_registry(settings.servers_file, settings.added_servers_path)
    async with ToolHub.from_specs(
        registry.active(),
        auth_dir=settings.mcp_auth_dir,
        google=GoogleFiles.from_settings(settings).signer,
    ) as hub:
        for name, reason in hub.problems.items():
            # Names and reasons only: never a server's env or headers.
            log.warning("skipped MCP server or tool %s: %s", name, reason)
        servers = sorted({tool.server.name for tool in hub.registered()})
        log.info("connected %d tools from %s", len(hub.registered()), ", ".join(servers) or "none")
        yield hub


@asynccontextmanager
async def open_sandbox(settings: Settings, hub: ToolHub) -> AsyncIterator[Sandbox | None]:
    """The sandbox, when code mode or made tools have a use for it and it starts here."""
    code = settings.code_mode and bool(kept_for_code(hub))
    if not code and not makes_tools(settings, hub):
        yield None
        return
    async with AsyncExitStack() as stack:
        try:
            sandbox = await stack.enter_async_context(Sandbox(settings.sandbox_path))
        except ConfigError as exc:
            # Groot works without it: added tools are listed instead, and it makes none.
            log.warning("code mode and made tools are off: %s", exc)
            yield None
            return
        yield sandbox


def makes_tools(settings: Settings, hub: ToolHub) -> bool:
    return settings.make_tools and hub.lookup(SAVE_TOOL) is not None


def code_mode(settings: Settings, hub: ToolHub, sandbox: Sandbox | None) -> CodeMode | None:
    """Code mode, when it is on and there are tools it is worth having for."""
    kept = kept_for_code(hub) if settings.code_mode else {}
    if sandbox is None or not kept:
        return None
    log.info("code mode: %d tools are called from code", len(kept))
    return CodeMode(hub, sandbox)


async def made_tools(
    settings: Settings, hub: ToolHub, sandbox: Sandbox | None, writer: Callable[[], StructuredModel]
) -> MadeTools | None:
    """The tools Groot makes for itself, when that is on and they can run."""
    if sandbox is None or not makes_tools(settings, hub):
        return None
    made = MadeTools(hub, sandbox, writer, settings.tz)
    await made.refresh()
    return made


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
        async with (
            open_hub(settings) as hub,
            open_sandbox(settings, hub) as sandbox,
            AsyncExitStack() as stack,
        ):
            local = local_text_provider(settings)
            if local is not None:
                stack.push_async_callback(local.client().close)
            with open_trace(settings) as trace, open_journal(settings) as journal:
                provider = build_provider(settings)
                log.info("model: %s %s", provider.name, provider.model)
                action_store = ActionStore(conn)
                proactive = ProactiveLog(conn)
                writes = WriteLog(conn)
                notifier = build_notifier(settings)
                memories = Memories(hub)
                request_log = RequestLog(conn)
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
                    "heads_up": HeadsUpJob(
                        hub=hub,
                        notifier=notifier,
                        log=proactive,
                        requests=request_log,
                        per_day=settings.heads_ups_per_day,
                        quiet_hours=settings.quiet_window,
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
                        hub=hub,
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
                writer = partial(build_writer, settings, provider)
                made = await made_tools(settings, hub, sandbox, writer)
                agent = AgentLoop(
                    provider,
                    hub,
                    action_store,
                    writes=writes,
                    max_rounds=settings.max_tool_rounds,
                    control_rounds=settings.control_max_steps,
                    background_rounds=settings.background_max_steps,
                    planned_rounds=settings.planned_max_steps,
                    start_over_tokens=settings.context_token_budget or START_OVER_TOKENS,
                    trace=trace,
                    learns=settings.learns and settings.scheduler_enabled,
                    code=code_mode(settings, hub, sandbox),
                    made=made,
                )
                if made is not None:
                    jobs["made_tools"] = MadeToolsJob(
                        hub=hub,
                        agent=agent,
                        provider=provider,
                        notifier=notifier,
                        quiet_hours=settings.quiet_window,
                    )
                tasks = TaskBoard(hub)
                board = Board(hub, agent.read_live, settings.tz)
                hub.on_change, agent.follow = board.changed, board.follow
                stack.push_async_callback(board.close)
                workspaces = Workspaces(hub, settings.workspace_files)
                finished = Finished()
                handler = EventHandler(
                    settings,
                    agent,
                    request_log,
                    jobs,
                    tasks,
                    trace,
                    journal,
                    local=local,
                    finished=finished,
                )
                await handler.tell_cut_off()
                stack.push_async_callback(handler.close)
                yield Services(
                    handler=handler,
                    request_log=request_log,
                    actions=ActionExecutor(
                        hub,
                        action_store,
                        ttl=timedelta(minutes=settings.action_ttl_minutes),
                        trace=trace,
                        then=after_confirming(agent),
                    ),
                    todos=TodoList(hub),
                    reminders=ReminderList(hub),
                    tasks=tasks,
                    history=History(hub, writes, action_store),
                    memories=memories,
                    toolbox=Toolbox(
                        hub,
                        agent.made_changed,
                        works=made is not None,
                        why_not=_why_none_run(settings, sandbox),
                    ),
                    privacy=Privacy(
                        settings,
                        hub,
                        workspaces,
                        journal,
                        trace,
                        handler.forget_conversation,
                    ),
                    workspaces=workspaces,
                    finished=finished,
                    board=board,
                )
    finally:
        conn.close()


async def talk_on_discord(settings: Settings, services: Services) -> None:
    """The user's chat with Groot on Discord, for as long as the service runs. Whatever
    goes wrong with it stays in it: the rest of Groot goes on."""
    # Loaded only by those who use it: it brings an HTTP client of its own.
    from groot.integrations.discord.bot import DiscordBot

    bot = DiscordBot(settings.discord_bot_token.get_secret_value(), settings.discord_seen_path)
    chat = Chat(
        services.handler,
        services.actions,
        services.finished,
        bot,
        tz=settings.tz,
        client="discord",
    )
    telling = asyncio.create_task(chat.tell_finished())
    try:
        await bot.run(chat)
    except ChatError as exc:
        log.error("Discord is off until Groot restarts: %s", exc)
    except Exception:
        log.exception("Discord is off until Groot restarts")
    finally:
        telling.cancel()
        await asyncio.gather(telling, return_exceptions=True)


def _why_none_run(settings: Settings, sandbox: Sandbox | None) -> str:
    """Why no made tool runs here, for the page that lists them. Empty when they do."""
    if not settings.make_tools:
        return "Making tools is turned off."
    if sandbox is None:
        return "The sandbox made tools run in doesn't start on this machine."
    return ""
