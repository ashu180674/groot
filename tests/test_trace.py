"""The conversation trace: questions, replies and each step, redacted, never in the way."""

import logging
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer

from groot.agent.loop import AgentLoop
from groot.config import Settings
from groot.core.actions import ActionExecutor
from groot.core.events import UserMessage
from groot.core.handler import EventHandler
from groot.core.timeline import SLOW_TOOL_MS, Window, describe, outputs, timeline
from groot.domain.permissions import PermissionLevel
from groot.domain.redact import REDACTED, redact, redact_text
from groot.storage import trace as trace_module
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.request_log import RequestLog
from groot.storage.trace import CURRENT, TraceLog, TraceLogHandler
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from groot.tools.registry import ServerSpec
from tests.conftest import IST, ScriptedProvider, text_turn, tool_turn

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=IST)


def notes() -> list[tuple[ServerSpec, MCPServer]]:
    server = MCPServer("notes")

    @server.tool()
    def count() -> int:
        """Count notes."""
        return 3

    @server.tool()
    def add(text: str) -> str:
        """Add a note."""
        return "added"

    @server.tool()
    def broken() -> str:
        """Always fails."""
        raise ValueError("the notes file is locked")

    spec = ServerSpec(
        name="notes", command="x", tool_permissions={"add": PermissionLevel.REVERSIBLE_WRITE}
    )
    return [(spec, server)]


async def ask(
    settings: Settings,
    trace: TraceLog,
    text: str,
    *turns: Any,
    confirm: bool = False,
    overhearing: bool = False,
) -> str:
    provider = ScriptedProvider(settings, list(turns))
    async with ToolHub(notes()) as hub:
        conn = connect(None)
        store = ActionStore(conn)
        loop = AgentLoop(provider, hub, store, writes=WriteLog(conn), max_rounds=4, trace=trace)
        handler = EventHandler(settings, loop, RequestLog(conn), {}, trace=trace)
        result = await handler.handle(
            UserMessage(text=text, client="typed", overhearing=overhearing)
        )
        if confirm:
            executor = ActionExecutor(hub, store, ttl=timedelta(minutes=10), trace=trace)
            await executor.confirm(result.proposals[0].id, datetime.now(IST))
    trace.close()
    return result.request_id


def entries(settings: Settings) -> list[dict[str, Any]]:
    return timeline(settings.trace_db_path, IST, Window(), datetime.now(IST))


@pytest.mark.anyio
async def test_a_question_its_steps_and_the_reply_are_on_the_timeline(settings: Settings) -> None:
    # Arrange
    trace = TraceLog(settings.trace_db_path)

    # Act
    request_id = await ask(
        settings, trace, "How many notes?", tool_turn(("notes__count", {})), text_turn("3 notes.")
    )

    # Assert
    (entry,) = entries(settings)
    assert (entry["id"], entry["text"], entry["answer"]) == (
        request_id,
        "How many notes?",
        "3 notes.",
    )
    assert [(s["kind"], s["status"]) for s in entry["steps"]] == [
        ("conversation", "ok"),
        ("model", "tool_use"),
        ("tool", "ok"),
        ("model", "end"),
    ]
    assert entry["steps"][2]["detail"]["result"] == "3"
    assert entry["summary"].startswith("Typed question, answered in ")
    assert entry["summary"].endswith("2 model rounds and 1 tool call.")
    assert not entry["failed"]


@pytest.mark.anyio
async def test_a_failed_tool_is_highlighted_in_plain_words(settings: Settings) -> None:
    # Arrange
    trace = TraceLog(settings.trace_db_path)

    # Act
    await ask(settings, trace, "Break it", tool_turn(("notes__broken", {})), text_turn("Sorry."))

    # Assert
    (entry,) = entries(settings)
    assert entry["failed"]
    assert "1 tool call failed (notes: broken)." in entry["problems"]
    assert entry["steps"][2]["title"] == "Used notes: broken: failed"


@pytest.mark.anyio
async def test_a_confirmed_action_is_linked_to_the_question_that_proposed_it(
    settings: Settings,
) -> None:
    # Arrange
    trace = TraceLog(settings.trace_db_path)

    # Act
    await ask(
        settings,
        trace,
        "Note milk",
        tool_turn(("notes__add", {"text": "milk"})),
        text_turn("Confirm to add it."),
        confirm=True,
    )

    # Assert
    (entry,) = entries(settings)
    proposed = next(s for s in entry["steps"] if s["kind"] == "tool")
    action = next(s for s in entry["steps"] if s["kind"] == "action")
    assert proposed["status"] == "proposed"
    assert action["detail"]["action"] == proposed["detail"]["action"]
    assert (action["status"], action["detail"]["result"]) == ("executed", "added")
    assert not entry["waiting"]


@pytest.mark.anyio
async def test_secrets_are_redacted_before_they_are_stored(settings: Settings) -> None:
    # Arrange
    trace = TraceLog(settings.trace_db_path)
    question = "My password is hunter2 and my key is sk-ant-abcdefghijklmnopqrstuvwx"

    # Act
    await ask(settings, trace, question, text_turn("Card 4111 1111 1111 1111 noted."))

    # Assert
    stored = settings.trace_db_path.read_bytes()
    assert b"hunter2" not in stored
    assert b"abcdefghijklmnop" not in stored
    assert b"4111 1111" not in stored


@pytest.mark.anyio
async def test_words_not_meant_for_groot_are_not_kept(settings: Settings) -> None:
    # Arrange
    trace = TraceLog(settings.trace_db_path)
    turn = text_turn("[not for me] They are talking about kal.")

    # Act
    await ask(settings, trace, "kal milte hain bhai", turn, overhearing=True)

    # Assert
    (entry,) = entries(settings)
    assert (entry["text"], entry["outcome"]) == ("", "overheard")
    assert "kal" not in str(entry)


def test_recording_never_waits_for_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    stuck = threading.Event()
    monkeypatch.setattr(trace_module, "_apply", lambda *_: stuck.wait())
    trace = TraceLog(tmp_path / "trace.db", max_pending=10)

    # Act
    started = time.perf_counter()
    for index in range(1000):
        trace.step("r1", "tool", f"t{index}")
    elapsed = time.perf_counter() - started

    # Assert
    stuck.set()
    trace.close()
    assert elapsed < 0.5
    # At most one batch was taken before the disk stuck, and one queue filled.
    assert trace.dropped >= 1000 - trace_module.BATCH - 10


def test_an_sdk_retry_lands_on_the_request_being_answered(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Arrange
    caplog.set_level(logging.INFO, logger="anthropic._base_client")
    trace = TraceLog(tmp_path / "trace.db")
    trace.begin("r1", client="voice", kind="question", text="hi")
    handler = TraceLogHandler(trace)
    sdk = logging.getLogger("anthropic._base_client")
    sdk.addHandler(handler)
    token = CURRENT.set("r1")

    # Act
    sdk.info("Retrying request to %s in %f seconds", "/v1/messages", 0.5)

    # Assert
    CURRENT.reset(token)
    sdk.removeHandler(handler)
    trace.close()
    (entry,) = timeline(tmp_path / "trace.db", IST, Window(), datetime.now(IST))
    (step,) = entry["steps"]
    assert (step["kind"], step["name"]) == ("retry", "anthropic._base_client")
    assert "/v1/messages" in step["detail"]["message"]
    assert "1 retry on the way." in entry["problems"]


def test_a_slow_step_is_flagged() -> None:
    # Arrange
    started = NOW.timestamp()
    row: dict[str, Any] = {
        "id": "r1",
        "parent": None,
        "started_at": started,
        "client": "voice",
        "kind": "question",
        "text": "open mail",
        "answer": "Opened.",
        "outcome": "ok",
        "latency_ms": 5000,
        "error": None,
        "details": {},
        "steps": [
            {
                "id": 1,
                "at": started + 1,
                "kind": "tool",
                "name": "computer__open_app",
                "status": "ok",
                "duration_ms": SLOW_TOOL_MS + 1,
                "detail": {},
            }
        ],
    }

    # Act
    entry = describe(row, IST, NOW)

    # Assert
    assert entry["slow"] and entry["steps"][0]["slow"]
    assert entry["problems"] == ["Slow: Used computer: open app took 3.0 s."]


@pytest.mark.parametrize(
    ("kind", "status", "name", "detail", "title"),
    [
        ("asked", "ok", "memory__revise", {}, "Checked that you asked for memory: revise"),
        (
            "asked",
            "unsure",
            "memory__revise",
            {},
            "Couldn't tell that you asked for memory: revise: shown to you",
        ),
        (
            "answered",
            "ok",
            "computer__confirm",
            {"said": "make it Monday"},
            "You answered the card with “make it Monday”",
        ),
    ],
)
def test_steps_say_what_happened_in_plain_words(
    kind: str, status: str, name: str, detail: dict[str, object], title: str
) -> None:
    # Arrange
    started = NOW.timestamp() - 60
    step = {"id": 1, "at": started, "kind": kind, "name": name, "status": status}
    row: dict[str, Any] = {
        "id": "r1",
        "parent": None,
        "started_at": started,
        "client": "voice",
        "kind": "question",
        "text": "merge them",
        "answer": "Merged.",
        "outcome": "ok",
        "latency_ms": 900,
        "error": None,
        "details": {},
        "steps": [step | {"duration_ms": 5, "detail": detail}],
    }

    # Act
    entry = describe(row, IST, NOW)

    # Assert
    assert entry["steps"][0]["title"] == title
    assert not entry["failed"]


@pytest.mark.parametrize(
    ("text", "kept", "gone"),
    [
        ("Authorization: Bearer abc.def.ghijklmnop", "Bearer [redacted]", "ghijklmnop"),
        ("api_key=XYZ123456", "api_key=[redacted]", "XYZ123456"),
        ("login(password='hunter 2', n=1)", "password='[redacted]', n=1", "hunter"),
        ('jar = {"x_cookie": "abc123"}', '"x_cookie": "[redacted]"', "abc123"),
        ("{'token': 'it\\'s me'}", "{'token': '[redacted]'}", "me"),
        ("author = 'Priya'", "author = 'Priya'", "[redacted]"),
        ("token ghp_abcdefghijklmnopqrstuvwxyz0123", "[api key]", "ghp_abc"),
        ("mail raj.kumar@example.com", "r***@example.com", "raj.kumar"),
        ("pay 4111-1111-1111-1111", "[card number]", "4111"),
        ("call at 10:30 on 2026-12-23", "10:30 on 2026-12-23", "[card"),
    ],
)
def test_redaction_drops_secrets_and_keeps_ordinary_text(text: str, kept: str, gone: str) -> None:
    # Act
    redacted = redact_text(text)

    # Assert
    assert kept in redacted
    assert gone not in redacted


def test_values_under_secret_names_are_dropped_whatever_they_hold() -> None:
    # Act
    redacted = redact({"clientSecret": "plain", "headers": {"X-Auth-Token": "t"}, "title": "Lunch"})

    # Assert
    assert redacted == {
        "clientSecret": REDACTED,
        "headers": {"X-Auth-Token": REDACTED},
        "title": "Lunch",
    }


@pytest.mark.anyio
async def test_overheard_words_never_reach_the_trace_writer(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    writes: list[str] = []
    apply = trace_module._apply

    def record(conn: Any, op: str, args: tuple[Any, ...]) -> None:
        writes.append(str(args))
        apply(conn, op, args)

    monkeypatch.setattr(trace_module, "_apply", record)
    trace = TraceLog(settings.trace_db_path, max_pending=1)
    turn = text_turn("A private reply. [not for me]")

    # Act
    await ask(settings, trace, "private question", turn, overhearing=True)

    # Assert
    assert writes
    assert "private" not in str(writes)


@pytest.mark.anyio
async def test_an_accepted_follow_up_keeps_its_trace(settings: Settings) -> None:
    # Arrange
    trace = TraceLog(settings.trace_db_path)

    # Act
    await ask(settings, trace, "And Friday?", text_turn("Free."), overhearing=True)

    # Assert
    (entry,) = entries(settings)
    assert (entry["text"], entry["answer"]) == ("And Friday?", "Free.")
    assert entry["steps"][-1]["detail"]["text"] == "Free."


@pytest.mark.anyio
async def test_what_each_tool_returned_can_be_looked_at(settings: Settings) -> None:
    # Arrange
    trace = TraceLog(settings.trace_db_path)
    await ask(
        settings,
        trace,
        "How many notes?",
        tool_turn(("notes__count", {}), ("notes__broken", {})),
        text_turn("3 notes."),
    )

    # Act
    broken, count = outputs(settings.trace_db_path, IST, Window(), datetime.now(IST))

    # Assert
    assert (count["tool"], count["question"], count["failed"]) == (
        "notes: count",
        "How many notes?",
        False,
    )
    assert count["blocks"] == [
        {"kind": "stats", "items": [{"label": "", "value": "3", "note": ""}]}
    ]
    assert broken["failed"]


def test_what_the_board_drew_is_not_among_what_tools_returned(settings: Settings) -> None:
    # Arrange
    trace = TraceLog(settings.trace_db_path)
    now = datetime.now(IST)
    trace.begin("r1", client="typed", kind="message", text="show me")
    for name, status in (("whiteboard__show", "ok"), ("whiteboard__show", "error"), ("a__b", "ok")):
        trace.step("r1", "tool", name, status=status, detail={"result": "{}"})
    trace.close()

    # Act
    found = outputs(settings.trace_db_path, IST, Window(), now)

    # Assert
    assert [(output["tool"], output["failed"]) for output in found] == [
        ("a: b", False),
        ("whiteboard: show", True),
    ]
