"""Groot does several things at once: its own servers must not lose a change to it."""

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from mcp.server.mcpserver import MCPServer

from groot.servers.memory.server import build_server as build_memory_server
from groot.servers.memory.server import learned_facts
from groot.servers.reminders.server import build_server as build_reminders_server
from groot.servers.reminders.store import ReminderStore
from groot.servers.tasks.server import build_server as build_tasks_server
from groot.servers.tasks.store import TaskStore
from groot.servers.todos.server import build_server as build_todos_server
from groot.servers.todos.store import TodoStore
from tests.conftest import IST

pytestmark = pytest.mark.anyio

AT_ONCE = 60
WEEK = timedelta(days=7)


async def all_at_once(server: MCPServer, tool: str, argument: str, **others: object) -> None:
    calls = (
        server.call_tool(tool, {argument: f"number {n}", **others}) for n in range(1, AT_ONCE + 1)
    )
    await asyncio.gather(*calls)


async def test_facts_saved_at_the_same_moment_are_all_kept(tmp_path: Path) -> None:
    # Arrange
    profile = tmp_path / "profile.md"

    # Act
    await all_at_once(build_memory_server(profile), "remember", "fact")

    # Assert
    assert sorted(learned_facts(profile)) == sorted(f"number {n}" for n in range(1, AT_ONCE + 1))


async def test_changes_made_at_the_same_moment_are_all_kept(tmp_path: Path) -> None:
    # Arrange
    tasks = TaskStore(tmp_path / "tasks.db")
    todos = TodoStore(tmp_path / "todos.db")
    reminders = ReminderStore(tmp_path / "reminders.db")

    # Act
    await asyncio.gather(
        all_at_once(
            build_tasks_server(tasks, tz=IST, retention=WEEK),
            "track_task",
            "title",
            status="active",
        ),
        all_at_once(build_todos_server(todos, tz=IST, retention=WEEK), "add_todo", "text"),
        all_at_once(
            build_reminders_server(reminders, tz=IST, retention=WEEK),
            "create_reminder",
            "text",
            at=f"{datetime.now(IST) + timedelta(days=1):%Y-%m-%dT%H:%M}",
        ),
    )

    # Assert
    assert len(tasks.recent(finished=0)) == AT_ONCE
    assert len(todos.open()) == AT_ONCE
    assert len(reminders.upcoming()) == AT_ONCE
