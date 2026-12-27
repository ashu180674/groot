"""Picking up an interrupted Mac task through the event handler."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest

from groot.agent.loop import AgentLoop
from groot.config import Settings
from groot.core.events import EventResult, UserMessage
from groot.core.handler import EventHandler
from groot.core.tasks import TaskBoard
from groot.errors import LLMError
from groot.llm.base import ModelTurn
from groot.servers.computer.server import build_server as build_computer_server
from groot.servers.memory.server import build_server as build_memory_server
from groot.servers.tasks.server import build_server as build_tasks_server
from groot.servers.tasks.store import NoteKind, Status, TaskStore
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.request_log import RequestLog
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from tests.conftest import IST, FakeHelper, shipped_spec, text_turn
from tests.test_steering import SlowProvider, Step

pytestmark = pytest.mark.anyio


@dataclass
class Rig:
    provider: SlowProvider
    helper: FakeHelper
    handler: EventHandler
    store: TaskStore

    async def say(self, text: str, **fields: Any) -> EventResult:
        event = {"text": text, "client": "helper", "can_control": True} | fields
        return await self.handler.handle(UserMessage(**event))


@asynccontextmanager
async def rig(
    settings: Settings,
    steps: list[Step],
    store: TaskStore | None = None,
    helper: FakeHelper | None = None,
    start_over_tokens: int = 100_000,
) -> AsyncIterator[Rig]:
    helper = helper or FakeHelper()
    store = store or TaskStore(None)
    provider = SlowProvider(settings, steps)
    servers = [
        (shipped_spec("computer"), build_computer_server(helper)),
        (shipped_spec("memory"), build_memory_server(settings.profile_path)),
        (shipped_spec("tasks"), build_tasks_server(store, tz=IST, retention=timedelta(days=7))),
    ]
    async with ToolHub(servers) as hub:
        conn = connect(None)
        loop = AgentLoop(
            provider,
            hub,
            ActionStore(conn),
            writes=WriteLog(conn),
            max_rounds=2,
            control_rounds=3,
            start_over_tokens=start_over_tokens,
        )
        handler = EventHandler(settings, loop, RequestLog(conn), {}, TaskBoard(hub))
        yield Rig(provider, helper, handler, store)
        await handler.close()


def failing() -> Callable[[], Any]:
    async def fail() -> ModelTurn:
        raise LLMError("Could not reach the model.")

    return fail


def cut_off(store: TaskStore, *, ago: timedelta = timedelta(minutes=5)) -> str:
    """A task that was cut off after one step."""
    now = datetime.now(IST) - ago
    task = store.add(
        "fill the budget sheet",
        Status.ACTIVE,
        now,
        request="fill the budget sheet with the Q3 numbers",
    )
    store.add_note(task.id, NoteKind.CORRECTION, "only the first tab", now)
    store.add_note(task.id, NoteKind.STEP, "Pressed “Q3 <tab>”", now)
    store.set_status(task.id, Status.INTERRUPTED, now)
    return task.id


async def test_a_task_can_be_picked_up_after_the_model_failed(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [failing(), text_turn("Done.")]) as groot:
        with pytest.raises(LLMError):
            await groot.say("draw a cat")

        # Act
        await groot.say("continue")

    # Assert
    assert groot.provider.user_texts[-1].count("draw a cat") == 1
    assert "it was cut off" in groot.provider.user_texts[-1]


async def test_continue_in_an_open_conversation_is_not_an_old_task(settings: Settings) -> None:
    # Arrange
    store = TaskStore(None)
    cut_off(store)
    async with rig(settings, [text_turn("One."), text_turn("Two.")], store) as groot:
        await groot.say("count for me")

        # Act
        await groot.say("continue")

    # Assert
    assert groot.provider.user_texts[-1].endswith("\n\ncontinue")


async def test_an_old_cut_off_task_is_not_picked_up(settings: Settings) -> None:
    # Arrange
    store = TaskStore(None)
    cut_off(store, ago=timedelta(days=2))
    async with rig(settings, [], store) as groot:
        # Act
        result = await groot.say("continue the last task")

    # Assert
    assert result.answer == "There is no unfinished task to go on with."


async def test_a_restart_cuts_off_whatever_was_running() -> None:
    # Arrange
    store = TaskStore(None)
    store.add("export the video", Status.ACTIVE, datetime.now(IST), request="export the video")

    # Act
    server = build_tasks_server(store, tz=IST, retention=timedelta(days=7))
    async with ToolHub([(shipped_spec("tasks"), server)]) as hub:
        found = await TaskBoard(hub).unfinished()

    # Assert
    assert found is not None
    assert (found.request, found.stopped) == ("export the video", False)


async def test_a_kept_request_is_redacted() -> None:
    # Arrange
    store = TaskStore(None)
    server = build_tasks_server(store, tz=IST, retention=timedelta(days=7))
    async with ToolHub([(shipped_spec("tasks"), server)]) as hub:
        # Act
        await TaskBoard(hub).open("log in", queued=False, request="log in, my password is hunter2")

    # Assert
    (task,) = store.recent(finished=0)
    assert task.request == "log in, my password is [redacted]"
