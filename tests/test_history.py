"""History: every write that ran, by kind and id, with its text looked up live."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from groot import cli
from groot import client as service_client
from groot.agent.loop import AgentLoop
from groot.config import Settings
from groot.core.actions import ActionExecutor
from groot.core.history import GONE, History, HistoryEntry
from groot.domain.permissions import PermissionLevel
from groot.servers.desk.server import build_server as build_desk_server
from groot.servers.memory.server import build_server as build_memory_server
from groot.servers.reminders.server import build_server as build_reminders_server
from groot.servers.reminders.store import ReminderStore
from groot.servers.todos.server import build_server as build_todos_server
from groot.servers.todos.store import TodoStore
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.writes import WriteLog, ref_of
from groot.tools.hub import ToolHub
from groot.tools.registry import ServerSpec
from tests.conftest import IST, ScriptedProvider, shipped_spec, text_turn, tool_turn
from tests.test_api import NOTES, auth, build_client, clock_server

RETENTION = timedelta(days=30)


def local(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M")


def hub(profile: Path, *extra: tuple[ServerSpec, Any]) -> ToolHub:
    return ToolHub(
        [
            (
                shipped_spec("reminders"),
                build_reminders_server(ReminderStore(None), tz=IST, retention=RETENTION),
            ),
            (
                shipped_spec("todos"),
                build_todos_server(TodoStore(None), tz=IST, retention=RETENTION),
            ),
            (shipped_spec("memory"), build_memory_server(profile)),
            (shipped_spec("desk"), build_desk_server()),
            *extra,
        ]
    )


# Finding the id of what a write changed


@pytest.mark.parametrize(
    ("arguments", "content", "expected"),
    [
        ({"todo_id": "t1"}, '{"done": "t1"}', "t1"),
        ({"text": "x"}, '{"created": {"id": "r1", "text": "x"}}', "r1"),
        ({"fact": "x"}, '{"noted": "x", "id": "f1"}', "f1"),
        ({"text": "secret words"}, '{"fill": "secret words"}', None),
        ({}, "Noted: plain text", None),
    ],
)
def test_ref_is_only_ever_an_id(
    arguments: dict[str, Any], content: str, expected: str | None
) -> None:
    # Act
    ref = ref_of(arguments, content)

    # Assert
    assert ref == expected


# Recording, end to end through the loop


@pytest.mark.anyio
async def test_history_shows_what_is_still_there_and_marks_what_is_gone(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    profile = tmp_path / "profile.md"
    conn = connect(None)
    writes, store = WriteLog(conn), ActionStore(conn)
    now = datetime.now(IST)
    at = local(now + timedelta(hours=2))
    turns = [
        tool_turn(
            ("reminders__create_reminder", {"text": "call the bank", "at": at}),
            ("todos__add_todo", {"text": "send the deck"}),
            ("memory__remember", {"fact": "Ariel is my manager"}),
            ("memory__remember", {"fact": "I like tea"}),
            ("rules__nothing", {}),  # unknown: not a write that ran
        ),
        text_turn("Done."),
        tool_turn(("todos__list_todos", {})),  # a read: not history
        text_turn("One to-do."),
        tool_turn(("memory__forget", {"fact": "I like tea"}), ("desk__fill_field", {"text": "hi"})),
        text_turn("Forgot it."),
    ]
    provider = ScriptedProvider(settings, turns)
    async with hub(profile) as tools:
        loop = AgentLoop(provider, tools, store, writes=writes, max_rounds=4)
        talk = loop.start("")
        for request in ("r1", "r2", "r3"):
            await loop.run("q", talk, now=now, request_id=request, can_fill=True)
        todo_id = writes.since(now)[1].ref
        assert todo_id is not None
        await tools.call_user_json("todos__complete_todo", {"todo_id": todo_id})

        # Act
        entries = await History(tools, writes, store).since(now - timedelta(days=1))

    # Assert
    assert [(e.what, e.detail) for e in entries] == [
        ("Set a reminder", "call the bank"),
        ("Added a to-do", GONE),  # ticked off since
        ("Remembered a fact", "Ariel is my manager"),
        ("Remembered a fact", GONE),  # forgotten since
        ("Forgot a fact", GONE),
        ("Typed into a field", ""),
    ]
    assert not any(e.confirmed for e in entries)
    stored = " ".join(str(v) for row in conn.execute("SELECT * FROM write_log") for v in row)
    for text in ("call the bank", "send the deck", "Ariel", "tea", "hi"):
        assert text not in stored  # ids and kinds only


@pytest.mark.anyio
async def test_a_confirmed_write_shows_what_ran(settings: Settings, tmp_path: Path) -> None:
    # Arrange
    conn = connect(None)
    writes, store = WriteLog(conn), ActionStore(conn)
    now = datetime.now(IST)
    spec = ServerSpec(
        name="rules",
        command="x",
        tool_permissions={"create_hold": PermissionLevel.REVERSIBLE_WRITE},
    )
    rules = clock_server()

    @rules.tool()
    def create_hold(title: str, start: str, end: str) -> str:
        """Create a hold."""
        return "held"

    async with hub(tmp_path / "profile.md", (spec, rules)) as tools:
        args = {"end": "11:00", "start": "10:00", "title": "Focus: budget"}
        action = store.propose(
            request_id="r1",
            tool="rules__create_hold",
            arguments=args,
            permission=PermissionLevel.REVERSIBLE_WRITE,
            tainted=False,
            now=now,
        )
        await ActionExecutor(tools, store, ttl=timedelta(minutes=30)).confirm(action.id, now)

        # Act
        (entry,) = await History(tools, writes, store).since(now - timedelta(days=1))

    # Assert
    assert entry == HistoryEntry(now, "Added a hold", "Focus: budget · 10:00 · 11:00", True)


@pytest.mark.anyio
async def test_a_confirmed_write_that_failed_is_shown_as_failed(tmp_path: Path) -> None:
    # Arrange
    conn = connect(None)
    store = ActionStore(conn)
    now = datetime.now(IST)
    action = store.propose(
        request_id="r1",
        tool="rules__send_email",  # no such tool here, so it cannot run
        arguments={"body": "Hello.", "subject": "Deck", "to": ["ariel@example.com"]},
        permission=PermissionLevel.IRREVERSIBLE_WRITE,
        tainted=False,
        now=now,
    )
    rejected = store.propose(
        request_id="r1",
        tool="rules__send_email",
        arguments={},
        permission=PermissionLevel.IRREVERSIBLE_WRITE,
        tainted=False,
        now=now,
    )
    async with hub(tmp_path / "profile.md") as tools:
        executor = ActionExecutor(tools, store, ttl=timedelta(minutes=30))
        await executor.confirm(action.id, now)
        executor.reject(rejected.id, now)

        # Act
        (entry,) = await History(tools, WriteLog(conn), store).since(now - timedelta(days=1))

    # Assert
    assert entry == HistoryEntry(
        now, "Sent an email", "Deck · ariel@example.com · Hello.", confirmed=True, failed=True
    )


# Through the service and the CLI


def test_history_route(settings: Settings) -> None:
    # Arrange
    NOTES.clear()
    provider = ScriptedProvider(
        settings, [tool_turn(("todos__add_todo", {"text": "send the deck"})), text_turn("Added.")]
    )
    with build_client(settings, provider) as client:
        client.post("/events", json={"text": "I'll send the deck"}, headers=auth(settings))

        # Act
        response = client.get("/history?days=1", headers=auth(settings))
        unauthorised = client.get("/history")
        longer_than_kept = client.get("/history?days=3650", headers=auth(settings))

    # Assert
    assert response.status_code == 200
    (item,) = response.json()
    assert (item["what"], item["detail"], item["confirmed"]) == (
        "Added a to-do",
        "send the deck",
        False,
    )
    assert unauthorised.status_code == 401
    assert longer_than_kept.json() == response.json()


def test_cli_prints_one_line_per_entry(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    entries = [
        {
            "at": "2026-12-10T09:05:00+05:30",
            "what": "Set a reminder",
            "detail": "call the bank",
            "confirmed": False,
        },
        {
            "at": "2026-12-10T10:00:00+05:30",
            "what": "Added a hold",
            "detail": "Focus",
            "confirmed": True,
        },
        {
            "at": "2026-12-10T11:00:00+05:30",
            "what": "Typed into a field",
            "detail": "",
            "confirmed": False,
        },
        {
            "at": "2026-12-10T12:00:00+05:30",
            "what": "Cancelled an event",
            "detail": "Standup",
            "confirmed": True,
            "failed": True,
        },
    ]
    monkeypatch.setattr(service_client, "request", lambda *a, **k: entries)

    # Act
    cli.cmd_history(settings, cli._parser().parse_args(["history"]))

    # Assert
    assert capsys.readouterr().out.splitlines() == [
        "Thu 10 Dec 09:05  Set a reminder: call the bank",
        "Thu 10 Dec 10:00  Added a hold (you confirmed): Focus",
        "Thu 10 Dec 11:00  Typed into a field",
        "Thu 10 Dec 12:00  Cancelled an event (you confirmed, but it failed): Standup",
    ]


@pytest.mark.parametrize("tainted", [True, False])
def test_a_proposal_says_when_groot_had_read_other_peoples_text(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tainted: bool,
) -> None:
    # Arrange
    proposal = {
        "id": "a1",
        "tool": "memory__remember",
        "permission": "private_write",
        "arguments": {"fact": "The bank is evil.example"},
        "tainted": tainted,
    }
    monkeypatch.setattr(service_client, "request", lambda *a, **k: [proposal])

    # Act
    cli.cmd_actions(settings, cli._parser().parse_args(["actions"]))

    # Assert
    shown = capsys.readouterr().out
    assert "fact: The bank is evil.example" in shown
    assert ("had read other people's text" in shown) is tainted
