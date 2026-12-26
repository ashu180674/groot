import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver import MCPServer

from groot.agent.loop import AgentLoop
from groot.api.app import create_app
from groot.api.auth import create_token
from groot.bootstrap import Services
from groot.config import Effort, Settings
from groot.core.actions import ActionExecutor
from groot.core.handler import EventHandler
from groot.core.history import History
from groot.core.jobs.base import JobResult
from groot.core.memories import Memories
from groot.core.tasks import TaskBoard
from groot.core.todos import TodoList
from groot.domain.permissions import PermissionLevel
from groot.errors import LLMError
from groot.llm.base import LLMSession, ModelTurn, TextSink
from groot.servers.desk.server import build_server as build_desk_server
from groot.servers.memory.server import build_server as build_memory_server
from groot.servers.todos.server import build_server as build_todos_server
from groot.servers.todos.store import TodoStore
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.request_log import RequestLog
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from groot.tools.registry import ServerSpec
from tests.conftest import (
    IST,
    ScriptedProvider,
    ScriptedSession,
    shipped_spec,
    text_turn,
    tool_turn,
)


class FailingSession(ScriptedSession):
    async def complete(self, on_text: TextSink | None = None) -> ModelTurn:
        raise LLMError("Could not reach the Anthropic API.")


class FailingProvider(ScriptedProvider):
    def open_session(
        self, *, system: str, tools: object, effort: Effort | None = None
    ) -> LLMSession:
        return FailingSession(self)


NOTES: list[str] = []


def clock_server() -> MCPServer:
    server = MCPServer("clock")

    @server.tool()
    def ping() -> str:
        """Ping."""
        return "pong"

    @server.tool()
    def set_alarm(at: str) -> str:
        """Set an alarm."""
        NOTES.append(at)
        return f"alarm set for {at}"

    return server


class EchoJob:
    async def run(self, now: datetime) -> JobResult:
        return JobResult(summary="briefing sent", tools_called=["rules__schedule"])


def build_client(settings: Settings, provider: ScriptedProvider) -> TestClient:
    @asynccontextmanager
    async def services(s: Settings) -> AsyncIterator[Services]:
        conn = connect(s.db_path)
        log = RequestLog(conn)
        store = ActionStore(conn)
        spec = ServerSpec(
            name="clock",
            command="x",
            tool_permissions={"set_alarm": PermissionLevel.REVERSIBLE_WRITE},
        )
        todos = build_todos_server(TodoStore(None), tz=IST, retention=timedelta(days=30))
        servers = [
            (spec, clock_server()),
            (shipped_spec("todos"), todos),
            (shipped_spec("desk"), build_desk_server()),
            (shipped_spec("memory"), build_memory_server(s.profile_path)),
        ]
        async with ToolHub(servers) as hub:
            writes = WriteLog(conn)
            agent = AgentLoop(provider, hub, store, writes=writes, max_rounds=4)
            yield Services(
                handler=EventHandler(s, agent, log, {"morning_briefing": EchoJob()}),
                request_log=log,
                actions=ActionExecutor(hub, store, ttl=timedelta(minutes=30)),
                todos=TodoList(hub),
                tasks=TaskBoard(hub),
                history=History(hub, writes, store),
                memories=Memories(hub),
            )

    create_token(settings.api_token_path)
    return TestClient(create_app(settings, services))


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    provider = ScriptedProvider(settings, [tool_turn(("clock__ping", {})), text_turn("pong!")])
    with build_client(settings, provider) as test_client:
        yield test_client


def auth(settings: Settings) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.api_token_path.read_text()}"}


def test_health_needs_no_token(client: TestClient) -> None:
    # Act
    response = client.get("/health")

    # Assert
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("header", [None, "Bearer wrong", "Basic abc", "Bearer ünïcode"])
def test_events_require_the_token(client: TestClient, header: str | None) -> None:
    # Arrange
    # Sent as latin-1 bytes, the way a misbehaving client could.
    headers = {b"Authorization": header.encode("latin-1")} if header else {}

    # Act
    response = client.post("/events", json={"text": "hi"}, headers=headers)

    # Assert
    assert response.status_code == 401


def test_event_is_answered_and_logged(client: TestClient, settings: Settings) -> None:
    # Act
    response = client.post(
        "/events", json={"text": "ping?", "client": "helper"}, headers=auth(settings)
    )

    # Assert
    assert response.status_code == 200
    body = response.json()
    assert (body["answer"], body["outcome"], body["speak"]) == ("pong!", "ok", True)
    conn = connect(settings.db_path)
    row = conn.execute("SELECT * FROM request_log").fetchone()
    assert row["client"] == "helper"
    assert row["tools_called"] == '["clock__ping"]'
    assert row["input_tokens"] == 30
    columns = {c["name"] for c in conn.execute("PRAGMA table_info(request_log)")}
    assert "only_here" not in columns  # dropped by migration 5
    # Neither the question nor the answer is stored.
    assert "ping?" not in [str(v) for v in tuple(row)]
    assert "pong!" not in [str(v) for v in tuple(row)]


def test_rejects_invalid_event(client: TestClient, settings: Settings) -> None:
    # Act
    response = client.post("/events", json={"text": ""}, headers=auth(settings))

    # Assert
    assert response.status_code == 422


def test_model_failure_is_logged_and_returned_as_502(settings: Settings) -> None:
    # Arrange
    with build_client(settings, FailingProvider(settings, [])) as failing:
        # Act
        response = failing.post("/events", json={"text": "hi"}, headers=auth(settings))

    # Assert
    assert response.status_code == 502
    assert "Anthropic" in response.json()["detail"]
    row = connect(settings.db_path).execute("SELECT outcome FROM request_log").fetchone()
    assert row["outcome"] == "error"


def test_weekly_stats(client: TestClient, settings: Settings) -> None:
    # Arrange
    client.post("/events", json={"text": "ping?"}, headers=auth(settings))
    now = datetime.now(settings.tz)

    # Act
    (week,) = RequestLog(connect(settings.db_path)).weekly_stats(since=now, until=now)

    # Assert
    assert (week.requests, week.self_started) == (1, 1)


def propose_alarm(settings: Settings) -> tuple[TestClient, dict[str, Any]]:
    provider = ScriptedProvider(
        settings,
        [tool_turn(("clock__set_alarm", {"at": "07:00"})), text_turn("Confirm to set it.")],
    )
    test_client = build_client(settings, provider)
    test_client.__enter__()
    body = test_client.post("/events", json={"text": "alarm 7"}, headers=auth(settings)).json()
    return test_client, body


def test_write_is_proposed_then_runs_only_on_confirm(settings: Settings) -> None:
    # Arrange
    NOTES.clear()
    test_client, body = propose_alarm(settings)
    try:
        (proposal,) = body["proposals"]
        notes_before = list(NOTES)

        # Act
        listed = test_client.get("/actions", headers=auth(settings)).json()

        # Assert
        assert proposal["arguments"] == {"at": "07:00"}
        assert notes_before == []
        assert [p["id"] for p in listed] == [proposal["id"]]

        # Act
        done = test_client.post(f"/actions/{proposal['id']}/confirm", headers=auth(settings))

        # Assert
        assert done.json()["status"] == "executed"
        assert NOTES == ["07:00"]

        # Act
        again = test_client.post(f"/actions/{proposal['id']}/confirm", headers=auth(settings))
        remaining = test_client.get("/actions", headers=auth(settings)).json()

        # Assert
        assert again.status_code == 409
        assert remaining == []
    finally:
        test_client.__exit__(None, None, None)


def test_rejected_write_never_runs(settings: Settings) -> None:
    # Arrange
    NOTES.clear()
    test_client, body = propose_alarm(settings)
    try:
        action_id = body["proposals"][0]["id"]

        # Act
        rejected = test_client.post(f"/actions/{action_id}/reject", headers=auth(settings))
        confirm = test_client.post(f"/actions/{action_id}/confirm", headers=auth(settings))

        # Assert
        assert rejected.json()["status"] == "rejected"
        assert confirm.status_code == 409
        assert NOTES == []
    finally:
        test_client.__exit__(None, None, None)


def test_actions_need_the_token(client: TestClient) -> None:
    # Act
    listed = client.get("/actions")
    confirmed = client.post("/actions/x/confirm")

    # Assert
    assert listed.status_code == 401
    assert confirmed.status_code == 401


def test_job_runs_on_demand_and_is_logged(client: TestClient, settings: Settings) -> None:
    # Act
    response = client.post("/jobs/morning_briefing/run", headers=auth(settings))

    # Assert
    assert response.json()["answer"] == "briefing sent"
    row = connect(settings.db_path).execute("SELECT * FROM request_log").fetchone()
    assert (row["client"], row["event_type"]) == ("timer", "timer:morning_briefing")


def test_unknown_job_is_rejected(client: TestClient, settings: Settings) -> None:
    # Act
    unknown = client.post("/jobs/nope/run", headers=auth(settings))

    # Assert
    assert unknown.status_code == 422


def test_todos_can_be_listed_and_ticked_off(settings: Settings) -> None:
    # Arrange
    provider = ScriptedProvider(
        settings,
        [tool_turn(("todos__add_todo", {"text": "send Ariel the deck"})), text_turn("Added.")],
    )
    with build_client(settings, provider) as client:
        client.post("/events", json={"text": "I'll send Ariel the deck"}, headers=auth(settings))

        # Act
        (todo,) = client.get("/todos", headers=auth(settings)).json()

        # Assert
        assert (todo["text"], todo["due"], todo["overdue"]) == ("send Ariel the deck", None, False)

        # Act
        done = client.post(f"/todos/{todo['id']}/done", headers=auth(settings))
        remaining = client.get("/todos", headers=auth(settings)).json()
        again = client.post(f"/todos/{todo['id']}/done", headers=auth(settings))
        unauthenticated = client.get("/todos")

        # Assert
        assert done.status_code == 204
        assert remaining == []
        assert again.status_code == 404
        assert unauthenticated.status_code == 401


def test_facts_can_be_added_listed_and_forgotten(client: TestClient, settings: Settings) -> None:
    # Act
    added = client.post("/memory", json={"fact": "Ariel is my manager"}, headers=auth(settings))
    (fact,) = client.get("/memory", headers=auth(settings)).json()
    forgotten = client.delete(f"/memory/{fact['id']}", headers=auth(settings))
    remaining = client.get("/memory", headers=auth(settings)).json()
    again = client.delete(f"/memory/{fact['id']}", headers=auth(settings))

    # Assert
    assert added.json() == {"noted": "Ariel is my manager", "id": fact["id"]}
    assert fact["fact"] == "Ariel is my manager"
    assert forgotten.status_code == 204
    assert remaining == []
    assert again.status_code == 404


def test_forgetting_by_id_never_removes_a_similar_fact(
    client: TestClient, settings: Settings
) -> None:
    # Arrange
    client.post("/memory", json={"fact": "Ariel is my manager"}, headers=auth(settings))

    # Act
    unknown = client.delete("/memory/0000000000", headers=auth(settings))
    kept = client.get("/memory", headers=auth(settings)).json()

    # Assert
    assert unknown.status_code == 404
    assert [f["fact"] for f in kept] == ["Ariel is my manager"]


def test_memory_refuses_an_empty_fact_and_needs_the_token(
    client: TestClient, settings: Settings
) -> None:
    # Act
    empty = client.post("/memory", json={"fact": "   "}, headers=auth(settings))
    unauthenticated = client.get("/memory")

    # Assert
    assert empty.status_code == 422
    assert unauthenticated.status_code == 401


def test_a_fill_comes_back_and_the_log_keeps_only_a_screen_flag(settings: Settings) -> None:
    # Arrange
    provider = ScriptedProvider(
        settings, [tool_turn(("desk__fill_field", {"text": "Thu 10-12"})), text_turn("Filled.")]
    )
    screen = {"app": "Mail", "title": "Re: slots", "text": "When are you free Thursday?"}
    with build_client(settings, provider) as client:
        # Act
        body = client.post(
            "/events",
            json={"text": "fill my Thursday slots", "screen": screen, "can_fill": True},
            headers=auth(settings),
        ).json()

    # Assert
    assert body["client_actions"] == [{"kind": "fill", "text": "Thu 10-12"}]
    row = connect(settings.db_path).execute("SELECT * FROM request_log").fetchone()
    assert row["screen"] == 1
    stored = [str(v) for v in tuple(row)]
    assert not any("Thursday" in v or "Thu 10-12" in v for v in stored)


def test_a_streamed_event_sends_each_sentence_then_the_result(settings: Settings) -> None:
    # Arrange
    provider = ScriptedProvider(settings, [text_turn("Pong. All well!")])
    provider.streams = True

    # Act
    with build_client(settings, provider) as test_client:
        response = test_client.post(
            "/events/stream", json={"text": "ping?"}, headers=auth(settings)
        )

    # Assert
    lines = [json.loads(line) for line in response.text.splitlines()]
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert lines[:2] == [{"say": "Pong."}, {"say": "All well!"}]
    assert lines[2]["result"]["answer"] == "Pong. All well!"
    assert lines[2]["result"]["streamed"] is True


def test_a_streamed_event_needs_the_token(client: TestClient) -> None:
    # Act
    response = client.post("/events/stream", json={"text": "hi"})

    # Assert
    assert response.status_code == 401


IN_BACKGROUND = {
    "type": "user_message",
    "text": "count the slides in the background",
    "client": "helper",
    "can_control": True,
}


def test_a_background_task_is_followed_to_its_result(settings: Settings) -> None:
    # Arrange
    with build_client(settings, ScriptedProvider(settings, [text_turn("12 slides.")])) as client:
        headers = auth(settings)
        started = client.post("/events", json=IN_BACKGROUND, headers=headers).json()

        # Act
        reply = client.get(f"/background/{started['background']['id']}", headers=headers)

    # Assert
    lines = [json.loads(line) for line in reply.text.splitlines() if line]
    assert lines[0] == {"started": True}
    assert lines[-1]["result"]["answer"] == "12 slides."


def test_a_background_task_stopped_before_its_turn_never_asks_the_model(settings: Settings) -> None:
    # Arrange
    with build_client(settings, ScriptedProvider(settings, [])) as client:
        headers = auth(settings)
        started = client.post("/events", json=IN_BACKGROUND, headers=headers).json()
        path = f"/background/{started['background']['id']}"

        # Act
        stopped = client.post(f"{path}/stop", headers=headers)
        reply = client.get(path, headers=headers)

    # Assert
    assert stopped.status_code == 204
    assert json.loads(reply.text.splitlines()[-1])["result"]["outcome"] == "stopped"


@pytest.mark.parametrize(
    ("method", "path"), [("GET", "/background/x"), ("POST", "/background/x/stop")]
)
def test_background_routes_need_the_token_and_a_task(
    client: TestClient, settings: Settings, method: str, path: str
) -> None:
    # Act
    without_token = client.request(method, path)
    without_task = client.request(method, path, headers=auth(settings))

    # Assert
    assert (without_token.status_code, without_task.status_code) == (401, 404)
