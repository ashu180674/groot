"""The connection a ChatGPT-plan conversation keeps open, against a local WebSocket server."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Any

import httpx2
import openai
import pytest
from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from groot.agent.speech import SpokenReply
from groot.config import Settings
from groot.llm import chatgpt, chatgpt_connection
from groot.llm.base import (
    SCREENSHOT_LIMIT,
    SCREENSHOT_REMOVED,
    ImageInput,
    LLMSession,
    ToolOutcome,
    ToolSpec,
    Usage,
)
from groot.llm.chatgpt import ChatGPTProvider
from groot.llm.chatgpt_auth import ChatGPTTokens
from tests.conftest import openai_message, openai_response

pytestmark = pytest.mark.anyio

TOOLS = [ToolSpec(name="computer__click", description="d", input_schema={"type": "object"})]
CLICK = {
    "type": "function_call",
    "id": "fc_1",
    "call_id": "call_1",
    "name": "computer__click",
    "arguments": "{}",
    "status": "completed",
}
OVER_HTTP = "Over HTTP."
# What the service can do instead of answering.
CLOSES, REFUSES, SAYS_NOTHING = "closes", "refuses", "says nothing"
CLOSES_HALF_WAY = "closes half way"


def message_added(phase: str | None) -> str:
    item = {**openai_message(""), "phase": phase, "content": []}
    event = {"type": "response.output_item.added", "item": item, "output_index": 0}
    return json.dumps(event | {"sequence_number": 0})


def text_delta(text: str) -> str:
    return json.dumps(
        {
            "type": "response.output_text.delta",
            "delta": text,
            "item_id": "msg_1",
            "output_index": 0,
            "content_index": 0,
            "sequence_number": 0,
            "logprobs": [],
        }
    )


class Plan:
    """OpenAI's side: a WebSocket that answers each `response.create` with the
    next scripted output, and an HTTP endpoint that always answers."""

    def __init__(self, *script: list[dict[str, Any]] | str) -> None:
        self.script = list(script)
        # Every `response.create` that came over a connection, and which one.
        self.events: list[dict[str, Any]] = []
        self.connections: list[int] = []
        self.handshakes: list[dict[str, str]] = []
        self.asked = asyncio.Event()
        self.closed = asyncio.Event()
        self.accepts = True
        # The body of every request that came over HTTP instead.
        self.requests: list[dict[str, Any]] = []
        # What it has written when it closes half way.
        self.half = "Half a "
        # How long it takes to renew the hourly access token.
        self.renewal_seconds = 0.0

    def handshake(self, connection: ServerConnection, request: Request) -> Response | None:
        self.handshakes.append({name.lower(): value for name, value in request.headers.items()})
        return None if self.accepts else connection.respond(HTTPStatus.FORBIDDEN, "no")

    async def talk(self, socket: ServerConnection) -> None:
        number = len(self.handshakes)
        async for message in socket:
            event = json.loads(message)
            self.events.append(event)
            self.connections.append(number)
            self.asked.set()
            answer = [] if event.get("generate") is False else self.script.pop(0)
            if answer == CLOSES:
                break
            if answer == CLOSES_HALF_WAY:
                await socket.send(message_added("final_answer"))
                await socket.send(text_delta(self.half))
                break
            if answer == REFUSES:
                error = {"type": "invalid_request_error", "message": "no", "code": None}
                await socket.send(json.dumps({"type": "error", "status": 400, "error": error}))
            elif isinstance(answer, list):
                for item in answer:
                    if item["type"] == "message":
                        await socket.send(message_added(item.get("phase")))
                        await socket.send(text_delta(item["content"][0]["text"]))
                response = openai_response(answer, rid=f"r{len(self.events)}")
                await socket.send(json.dumps({"type": "response.completed", "response": response}))
        self.closed.set()

    async def renew(self, request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(self.renewal_seconds)
        return httpx2.Response(200, json={"access_token": "renewed-token"})

    def http(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        event = {
            "type": "response.completed",
            "sequence_number": 0,
            "response": openai_response([openai_message(OVER_HTTP)], rid="http"),
        }
        return httpx2.Response(
            200,
            content=f"event: response.completed\ndata: {json.dumps(event)}\n\n".encode(),
            headers={"content-type": "text/event-stream"},
        )


@asynccontextmanager
async def signed_in(
    plan: Plan,
    tmp_path: Path,
    *,
    keep: bool = True,
    fast: bool = False,
    token_seconds: float = 3600,
) -> AsyncIterator[ChatGPTProvider]:
    settings = Settings(
        timezone="Asia/Kolkata",
        data_dir=tmp_path,
        chatgpt_keep_connection=keep,
        chatgpt_fast_mode=fast,
        _env_file=None,
    )
    settings.chatgpt_auth_path.write_text(
        json.dumps(
            {
                "client_id": "oaiapp_test",
                "access_token": "plan-token",
                "refresh_token": "refresh-token",
                "expires_at": time.time() + token_seconds,
            }
        )
    )
    tokens = ChatGPTTokens(settings.chatgpt_auth_path, transport=httpx2.MockTransport(plan.renew))
    async with serve(plan.talk, "127.0.0.1", 0, process_request=plan.handshake) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        client = openai.AsyncOpenAI(
            api_key=tokens.access_token,
            base_url=f"http://127.0.0.1:{port}/v1",
            max_retries=0,
            http_client=openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(plan.http)),
        )
        yield ChatGPTProvider(settings, client, tokens)


async def until_ready(session: LLMSession, plan: Plan) -> None:
    """Has the session get ready, and waits until the service has said it is."""
    session.prepare()
    await plan.asked.wait()
    await asyncio.sleep(0.05)


def conversation(provider: ChatGPTProvider) -> LLMSession:
    session = provider.open_session(system="be brief", tools=TOOLS)
    session.add_user_text("click it")
    return session


async def test_fast_mode_holds_over_the_connection_and_without_it(tmp_path: Path) -> None:
    # Arrange
    plan = Plan([CLICK], CLOSES)

    async with signed_in(plan, tmp_path, fast=True) as provider:
        session = conversation(provider)

        # Act
        await session.complete()
        session.add_tool_outcomes([ToolOutcome("call_1", "Done.")])
        await session.complete()

    # Assert
    assert [event["service_tier"] for event in plan.events] == ["priority", "priority"]
    assert [request["service_tier"] for request in plan.requests] == ["priority"]


async def test_a_later_round_sends_only_what_is_new(tmp_path: Path) -> None:
    # Arrange
    plan = Plan([CLICK], [openai_message("Clicked.")])

    async with signed_in(plan, tmp_path) as provider:
        session = conversation(provider)

        # Act
        first = await session.complete()
        session.add_tool_outcomes([ToolOutcome("call_1", "Done.")])
        second = await session.complete()

    # Assert
    assert first.tool_calls[0].name == "computer__click"
    assert second.text == "Clicked."
    one, two = plan.events
    assert one["input"] == [{"role": "user", "content": "click it"}]
    assert "previous_response_id" not in one
    assert two["previous_response_id"] == "r1"
    assert two["input"] == [
        {"type": "function_call_output", "call_id": "call_1", "output": "Done."}
    ]
    assert (one["store"], one["instructions"]) == (False, "be brief")
    assert (len(plan.handshakes), plan.requests) == (1, [])
    assert plan.handshakes[0]["authorization"] == "Bearer plan-token"


async def test_the_reply_is_passed_on_as_it_is_written(tmp_path: Path) -> None:
    # Arrange
    plan = Plan([openai_message("Clicked.") | {"phase": "final_answer"}])
    heard: list[str] = []

    async with signed_in(plan, tmp_path) as provider:
        # Act
        turn = await conversation(provider).complete(heard.append)

    # Assert
    assert (turn.text, heard, plan.requests) == ("Clicked.", ["Clicked."], [])


@pytest.mark.parametrize("phase", ["commentary", None])
async def test_what_comes_ahead_of_a_step_is_not_passed_on(
    tmp_path: Path, phase: str | None
) -> None:
    # Arrange
    plan = Plan([openai_message("I'll click it. ") | {"phase": phase}, CLICK])
    heard: list[str] = []

    async with signed_in(plan, tmp_path) as provider:
        # Act
        turn = await conversation(provider).complete(heard.append)

    # Assert
    assert len(turn.tool_calls) == 1
    assert heard == []


async def test_a_reply_cut_off_half_way_is_not_passed_on_twice(tmp_path: Path) -> None:
    # Arrange
    plan = Plan(CLOSES_HALF_WAY)
    heard: list[str] = []

    async with signed_in(plan, tmp_path) as provider:
        # Act
        turn = await conversation(provider).complete(heard.append)

    # Assert
    assert (turn.text, heard, len(plan.requests)) == (OVER_HTTP, ["Half a "], 1)


async def test_a_sentence_said_before_the_cut_is_not_said_again(tmp_path: Path) -> None:
    # Arrange
    plan = Plan(CLOSES_HALF_WAY)
    plan.half = f"{OVER_HTTP} And th"
    said: list[str] = []
    reply = SpokenReply(said.append, may_stay_quiet=False)

    async with signed_in(plan, tmp_path) as provider:
        # Act
        turn = await conversation(provider).complete(reply.feed)
        whole = reply.finish(turn.text)

    # Assert
    assert (turn.text, len(plan.requests)) == (OVER_HTTP, 1)
    assert whole
    assert said == [OVER_HTTP]


async def test_getting_ready_sends_the_instructions_before_the_question(tmp_path: Path) -> None:
    # Arrange
    plan = Plan([openai_message("Clicked.")])

    async with signed_in(plan, tmp_path) as provider:
        reports: list[Usage | None] = []
        provider.on_prepared = reports.append
        session = provider.open_session(system="be brief", tools=TOOLS)

        # Act
        session.prepare()
        session.prepare()
        session.add_user_text("click it")
        turn = await session.complete()

    # Assert
    assert turn.text == "Clicked."
    assert reports == [Usage(input_tokens=40, cache_read_tokens=60, output_tokens=20)]
    ready, asked = plan.events
    assert (ready["generate"], ready["input"], ready["instructions"]) == (False, [], "be brief")
    assert asked["previous_response_id"] == "r1"
    assert asked["input"] == [{"role": "user", "content": "click it"}]
    assert len(plan.handshakes) == 1


async def test_a_conversation_that_is_ready_says_so_when_asked_again(tmp_path: Path) -> None:
    # Arrange
    plan = Plan()

    async with signed_in(plan, tmp_path) as provider:
        session = provider.open_session(system="be brief", tools=TOOLS)
        await until_ready(session, plan)

        # Act
        ready = session.prepare()
        await asyncio.sleep(0.05)

    # Assert
    assert ready
    assert len(plan.events) == 1


async def test_getting_ready_starts_again_once_the_connection_has_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    plan = Plan([openai_message("Clicked.")])

    async with signed_in(plan, tmp_path) as provider:
        session = provider.open_session(system="be brief", tools=TOOLS)
        with monkeypatch.context() as short:
            short.setattr(chatgpt_connection, "IDLE_SECONDS", 0.01)
            session.prepare()
            await asyncio.wait_for(plan.closed.wait(), 2)

        # Act
        session.prepare()
        session.add_user_text("click it")
        turn = await session.complete()

    # Assert
    assert turn.text == "Clicked."
    assert [event.get("generate") for event in plan.events] == [False, False, None]
    assert plan.connections == [1, 2, 2]


async def test_why_it_could_not_get_ready_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Arrange
    caplog.set_level(logging.INFO, logger="groot.llm.chatgpt")
    plan = Plan()
    plan.accepts = False

    async with signed_in(plan, tmp_path) as provider:
        session = conversation(provider)

        # Act
        session.prepare()
        await session.complete()

    # Assert
    assert "InvalidStatus" in caplog.text
    assert "click it" not in caplog.text


async def test_renewing_the_sign_in_does_not_cost_the_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(chatgpt, "OPEN_SECONDS", 0.3)
    plan = Plan([openai_message("Clicked.")])
    plan.renewal_seconds = 0.5

    async with signed_in(plan, tmp_path, token_seconds=0) as provider:
        # Act
        turn = await conversation(provider).complete()

    # Assert
    assert turn.text == "Clicked."
    assert plan.requests == []
    assert plan.handshakes[0]["authorization"] == "Bearer renewed-token"


async def test_getting_ready_sends_nothing_when_the_connection_is_still_good(
    tmp_path: Path,
) -> None:
    # Arrange
    plan = Plan([openai_message("Clicked.")])

    async with signed_in(plan, tmp_path) as provider:
        session = conversation(provider)
        await session.complete()

        # Act
        session.prepare()
        await asyncio.sleep(0.05)

    # Assert
    assert len(plan.events) == 1


@pytest.mark.parametrize("trouble", [CLOSES, REFUSES])
async def test_a_connection_that_fails_costs_no_answer(tmp_path: Path, trouble: str) -> None:
    # Arrange
    plan = Plan([CLICK], trouble, [openai_message("Back.")])

    async with signed_in(plan, tmp_path) as provider:
        session = conversation(provider)
        await session.complete()
        session.add_tool_outcomes([ToolOutcome("call_1", "Done.")])

        # Act
        second = await session.complete()
        session.add_user_text("and now?")
        third = await session.complete()

    # Assert
    assert second.text == OVER_HTTP
    assert [item.get("type") for item in plan.requests[0]["input"]] == [
        None,
        "function_call",
        "function_call_output",
    ]
    # The next round is back on a connection, which gets the whole transcript.
    assert third.text == "Back."
    assert plan.connections == [1, 1, 2]
    assert "previous_response_id" not in plan.events[2]
    assert len(plan.events[2]["input"]) == 5


async def test_a_service_that_goes_quiet_is_not_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(chatgpt_connection, "FIRST_EVENT_SECONDS", 0.05)

    async with signed_in(Plan(SAYS_NOTHING), tmp_path) as provider:
        # Act
        turn = await conversation(provider).complete()

    # Assert
    assert turn.text == OVER_HTTP


async def test_a_refused_connection_is_not_tried_again_at_once(tmp_path: Path) -> None:
    # Arrange
    plan = Plan()
    plan.accepts = False

    async with signed_in(plan, tmp_path) as provider:
        # Act
        turns = [await conversation(provider).complete() for _ in range(2)]

    # Assert
    assert [turn.text for turn in turns] == [OVER_HTTP, OVER_HTTP]
    assert len(plan.handshakes) == 1


async def test_a_stopped_round_leaves_nothing_behind_on_the_connection(tmp_path: Path) -> None:
    # Arrange
    plan = Plan(SAYS_NOTHING, [openai_message("Clicked.")])

    async with signed_in(plan, tmp_path) as provider:
        session = conversation(provider)
        stopped = asyncio.create_task(session.complete())
        await plan.asked.wait()
        stopped.cancel()
        await asyncio.wait({stopped})

        # Act
        turn = await session.complete()

    # Assert
    assert turn.text == "Clicked."
    assert plan.connections == [1, 2]
    assert plan.events[0]["input"] == plan.events[1]["input"]


async def test_cleared_screenshots_are_sent_as_they_are_now(tmp_path: Path) -> None:
    # Arrange
    plan = Plan(
        *([CLICK] for _ in range(SCREENSHOT_LIMIT + 1)),
        [openai_message("Clicked.")],
    )
    image = ImageInput("image/jpeg", "AAAA")

    async with signed_in(plan, tmp_path) as provider:
        session = conversation(provider)

        # Act
        for _ in range(SCREENSHOT_LIMIT + 1):
            await session.complete()
            session.add_tool_outcomes([ToolOutcome("call_1", "Done.", image=image)])
        await session.complete()

    # Assert
    before, after = plan.events[-2:]
    assert "previous_response_id" in before
    assert "previous_response_id" not in after
    assert SCREENSHOT_REMOVED in json.dumps(after["input"])
    assert len(plan.handshakes) == 1


async def test_an_unused_connection_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(chatgpt_connection, "IDLE_SECONDS", 0.05)
    plan = Plan([openai_message("Clicked.")])

    async with signed_in(plan, tmp_path) as provider:
        # Act
        await conversation(provider).complete()
        await asyncio.wait_for(plan.closed.wait(), 2)

    # Assert
    assert plan.closed.is_set()


async def test_a_connection_from_before_the_mac_slept_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    plan = Plan([CLICK], [openai_message("Clicked.")])

    async with signed_in(plan, tmp_path) as provider:
        session = conversation(provider)
        await session.complete()
        session.add_tool_outcomes([ToolOutcome("call_1", "Done.")])
        later = time.time() + 3600
        monkeypatch.setattr(chatgpt_connection, "now", lambda: later)

        # Act
        turn = await session.complete()

    # Assert
    assert turn.text == "Clicked."
    assert plan.connections == [1, 2]


async def test_the_connection_can_be_turned_off(tmp_path: Path) -> None:
    # Arrange
    plan = Plan()

    async with signed_in(plan, tmp_path, keep=False) as provider:
        session = conversation(provider)

        # Act
        session.prepare()
        turn = await session.complete()

    # Assert
    assert turn.text == OVER_HTTP
    assert plan.handshakes == []
