"""The task board: queued, running and finished tasks, their notes and context."""

import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from groot.core.tasks import TaskBoard
from groot.servers.tasks.server import build_server
from groot.servers.tasks.store import MIGRATIONS, Status, TaskStore
from groot.tools.hub import RegisteredTool, ToolHub
from tests.conftest import IST, shipped_spec

pytestmark = pytest.mark.anyio


@asynccontextmanager
async def board(store: TaskStore) -> AsyncIterator[tuple[TaskBoard, ToolHub]]:
    server = build_server(store, tz=IST, retention=timedelta(days=7))
    async with ToolHub([(shipped_spec("tasks"), server)]) as hub:
        yield TaskBoard(hub), hub


def tool(hub: ToolHub, name: str) -> RegisteredTool:
    found = hub.get(f"tasks__{name}")
    if found is None:
        raise LookupError(name)
    return found


async def test_a_task_moves_from_queued_to_done() -> None:
    # Arrange
    store = TaskStore(None)
    async with board(store) as (tasks, _):
        task_id = await tasks.open("rename the deck", queued=True)
        await tasks.set(task_id, "active")

        # Act
        await tasks.set(task_id, "done")
        listing = await tasks.listing()

    # Assert
    assert [(t["title"], t["status"]) for t in listing["tasks"]] == [("rename the deck", "done")]


async def test_the_model_sees_tasks_but_cannot_open_or_close_them() -> None:
    # Arrange
    async with board(TaskStore(None)) as (_, hub):
        # Act
        offered = {spec.name for spec in hub.specs()}

    # Assert
    assert {"tasks__list_tasks", "tasks__note_progress", "tasks__save_context"} <= offered
    assert not offered & {
        "tasks__track_task",
        "tasks__update_task",
        "tasks__add_correction",
        "tasks__drop_task",
        "tasks__unfinished_task",
        "tasks__cut_off_tasks",
        "tasks__add_step",
    }


async def test_progress_notes_and_context_are_kept_for_later() -> None:
    # Arrange
    store = TaskStore(None)
    async with board(store) as (tasks, hub):
        task_id = await tasks.open("fill the budget sheet", queued=False)
        await hub.call(
            tool(hub, "note_progress"), {"task_id": task_id, "note": "Filled 3 of 5 rows"}
        )
        await hub.call(tool(hub, "save_context"), {"text": "The budget is the Q3 tab"})

        # Act
        listing = await tasks.listing()

    # Assert
    (task,) = listing["tasks"]
    assert task["notes"] == [{"kind": "progress", "text": "Filled 3 of 5 rows"}]
    assert [c["text"] for c in listing["context"]] == ["The budget is the Q3 tab"]


async def test_a_note_for_an_unknown_task_is_refused() -> None:
    # Arrange
    async with board(TaskStore(None)) as (_, hub):
        note = tool(hub, "note_progress")

        # Act
        result = await hub.call(note, {"task_id": "t000000", "note": "x"})

    # Assert
    assert result.is_error


async def test_tasks_left_open_by_a_stopped_service_count_as_interrupted() -> None:
    # Arrange
    store = TaskStore(None)
    store.add("half done", Status.ACTIVE, datetime.now(IST) - timedelta(hours=1))

    # Act
    async with board(store) as (tasks, _):
        listing = await tasks.listing()

    # Assert
    assert [t["status"] for t in listing["tasks"]] == ["interrupted"]


async def test_without_the_tasks_server_the_board_does_nothing() -> None:
    # Arrange
    async with ToolHub([]) as hub:
        tasks = TaskBoard(hub)

        # Act
        task_id = await tasks.open("anything", queued=False)
        listing = await tasks.listing()

    # Assert
    assert task_id is None
    assert listing == {"tasks": [], "context": []}


def test_starting_again_closes_only_tasks_nobody_is_working_on(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "tasks.db"
    now = datetime(2026, 12, 23, 10, 0, tzinfo=IST)
    just_now = now - timedelta(minutes=1)
    # The service, still running, and one that has gone (this process has only just started).
    service, gone = TaskStore(path, owner=os.getppid()), TaskStore(path)
    idle = service.add("open notes", Status.ACTIVE, now - timedelta(hours=1))
    live = service.add("open mail", Status.ACTIVE, just_now)
    cut_off = gone.add("fill the sheet", Status.ACTIVE, just_now)

    # Act
    gone.close_open(now)

    # Assert
    statuses = [found.status for t in (idle, live, cut_off) if (found := gone.get(t.id))]
    assert statuses == [Status.INTERRUPTED, Status.ACTIVE, Status.INTERRUPTED]


@pytest.mark.parametrize("version", [1, 2, 3])
def test_tasks_kept_before_the_upgrade_are_still_there(tmp_path: Path, version: int) -> None:
    # Arrange
    path = tmp_path / "tasks.db"
    conn = sqlite3.connect(path)
    for script in MIGRATIONS[:version]:
        conn.executescript(script)
    conn.execute(f"PRAGMA user_version = {version}")
    at = "2026-12-22T04:30:00+00:00"
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at, updated_at)"
        " VALUES ('t1', 'draw a cat', 'stopped', ?, ?)",
        (at, at),
    )
    conn.commit()
    conn.close()

    # Act
    (task,) = TaskStore(path).recent(finished=5)

    # Assert
    assert (task.id, task.status, task.request, task.background) == (
        "t1",
        Status.STOPPED,
        None,
        False,
    )
