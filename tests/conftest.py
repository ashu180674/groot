import json
import time
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx2
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from groot.config import REPO_ROOT, Effort, Settings
from groot.domain.calendar import HoldCalendar
from groot.errors import LLMError
from groot.integrations.google.mcp import GoogleMCP
from groot.integrations.google.oauth import GoogleTokenStore, OAuthClient
from groot.llm.base import (
    BaseLLMProvider,
    ImageInput,
    LLMSession,
    ModelTurn,
    StopReason,
    StructuredResult,
    TextSink,
    ToolCall,
    ToolOutcome,
    ToolSpec,
    Usage,
)
from groot.servers.computer.helper import HelperReply, Screenshot
from groot.servers.rules.server import build_server
from groot.servers.rules.sources import FixtureCalendarSource, FixtureMailSource
from groot.servers.toolbox.gate import Gate
from groot.servers.toolbox.server import build_server as build_toolbox_server
from groot.servers.toolbox.store import ToolboxStore
from groot.tools.registry import ServerSpec, load_servers

IST = ZoneInfo("Asia/Kolkata")
FIXTURE = REPO_ROOT / "config" / "fixtures" / "calendar.json"
MAIL_FIXTURE = REPO_ROOT / "config" / "fixtures" / "mail.json"
RULEBOOK_EXAMPLE = REPO_ROOT / "config" / "rulebook.example.toml"


def google_mcp(tmp_path: Path, server: MCPServer, service: str) -> GoogleMCP:
    """A signed-in GoogleMCP that reaches an in-process stand-in for Google's server."""
    token_path = tmp_path / "google-token.json"
    token_path.write_text(
        json.dumps({"access_token": "t", "refresh_token": "r", "expires_at": time.time() + 3600})
    )
    client = OAuthClient(client_id="c", client_secret="s", redirect_port=8766)
    return GoogleMCP(server, GoogleTokenStore(client, token_path), service)


def shipped_spec(name: str) -> ServerSpec:
    """A server's entry from the real config/servers.toml."""
    specs = {s.name: s for s in load_servers(REPO_ROOT / "config" / "servers.toml")}
    return specs[name]


def rules_server(holds: HoldCalendar | None = None) -> MCPServer:
    """The rules server over the fixtures and the example rulebook, in-process."""
    return build_server(
        tz=IST,
        calendar=FixtureCalendarSource(FIXTURE, IST),
        mail=FixtureMailSource(MAIL_FIXTURE, IST),
        rulebook_path=RULEBOOK_EXAMPLE,
        holds=holds,
    )


PUBLIC_ADDRESS = "93.184.215.14"


def web(
    answer: Callable[[httpx2.Request], httpx2.Response], *addresses: str, home: Path, data: Path
) -> Gate:
    """The gate over a stand-in for the web, where every name leads to `addresses`."""

    async def resolve(host: str) -> Sequence[str]:
        return addresses or (PUBLIC_ADDRESS,)

    return Gate(data_dir=data, home=home, transport=httpx2.MockTransport(answer), resolve=resolve)


def toolbox_server(
    settings: Settings, store: ToolboxStore | None = None, gate: Gate | None = None
) -> MCPServer:
    """The toolbox server, in-process, in memory unless given a store."""
    return build_toolbox_server(
        store or ToolboxStore(None),
        gate or Gate(data_dir=settings.data_dir),
        tz=IST,
        retention=timedelta(days=30),
    )


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        timezone="Asia/Kolkata",
        data_dir=tmp_path,
        google_source="fixture",
        _env_file=None,
    )


def openai_response(
    output: list[dict[str, Any]], *, rid: str, status: str = "completed"
) -> dict[str, Any]:
    return {
        "id": rid,
        "object": "response",
        "created_at": 0,
        "model": "gpt-test",
        "status": status,
        "output": output,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None,
        "usage": {
            "input_tokens": 100,
            "input_tokens_details": {"cached_tokens": 60},
            "output_tokens": 20,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 120,
        },
    }


def openai_message(text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def sse(*events: dict[str, Any]) -> httpx2.Response:
    """A Responses API stream of these events."""
    body = "".join(
        f"event: {event['type']}\ndata: {json.dumps(event | {'sequence_number': n})}\n\n"
        for n, event in enumerate(events)
    )
    return httpx2.Response(
        200, content=body.encode(), headers={"content-type": "text/event-stream"}
    )


def text_turn(text: str) -> ModelTurn:
    return ModelTurn(text=text, stop=StopReason.END, usage=Usage(input_tokens=10, output_tokens=5))


def tool_turn(*calls: tuple[str, dict[str, object]]) -> ModelTurn:
    return ModelTurn(
        text="",
        stop=StopReason.TOOL_USE,
        usage=Usage(input_tokens=20, output_tokens=8, cache_read_tokens=4),
        tool_calls=tuple(
            ToolCall(id=f"call-{i}", name=name, arguments=args)
            for i, (name, args) in enumerate(calls)
        ),
    )


# Characters per piece when a scripted turn streams its text.
STREAM_PIECE = 7


class ScriptedSession(LLMSession):
    def __init__(self, provider: "ScriptedProvider") -> None:
        self._provider = provider

    def add_user_text(self, text: str, image: ImageInput | None = None) -> None:
        self._provider.user_texts.append(text)
        self._provider.user_images.append(image)

    def add_tool_outcomes(self, outcomes: Sequence[ToolOutcome]) -> None:
        self._provider.outcomes.extend(outcomes)

    async def complete(self, on_text: TextSink | None = None) -> ModelTurn:
        turn = self._provider.turns.pop(0)
        if self._provider.streams and on_text is not None:
            # As a streaming model would: a few characters at a time.
            for start in range(0, len(turn.text), STREAM_PIECE):
                on_text(turn.text[start : start + STREAM_PIECE])
        return turn

    def prepare(self) -> bool:
        self._provider.prepared.append(self)
        return True


class ScriptedProvider(BaseLLMProvider):
    """Plays back a fixed list of model turns and records what the loop sent."""

    name = "scripted"

    def __init__(
        self,
        settings: Settings,
        turns: list[ModelTurn],
        structured: Sequence[dict[str, Any] | LLMError] = (),
    ) -> None:
        super().__init__(settings)
        self.turns = turns
        # Answers to structured requests; an error in the list is raised.
        self.structured = list(structured)
        # Whether turns stream their text to the loop, as the ChatGPT adapter does.
        self.streams = False
        self.prompts: list[str] = []
        self.systems: list[str] = []
        self.tools: list[ToolSpec] = []
        self.user_texts: list[str] = []
        self.user_images: list[ImageInput | None] = []
        self.outcomes: list[ToolOutcome] = []
        self.efforts: list[Effort | None] = []
        # The sessions told that a question is on its way.
        self.prepared: list[LLMSession] = []

    def open_session(
        self, *, system: str, tools: Sequence[ToolSpec], effort: Effort | None = None
    ) -> LLMSession:
        self.systems.append(system)
        self.tools = list(tools)
        self.efforts.append(effort)
        return ScriptedSession(self)

    @property
    def model(self) -> str:
        return "scripted-1"

    async def complete_structured(
        self, *, system: str, prompt: str, schema: dict[str, Any]
    ) -> StructuredResult:
        self.systems.append(system)
        self.prompts.append(prompt)
        answer = self.structured.pop(0)
        if isinstance(answer, LLMError):
            raise answer
        return StructuredResult(data=answer, usage=Usage(50, 10))


class FakeHelper:
    """The Mac helper: records each step and answers `note` with a screenshot of
    `app` in front, or refuses with `refusal`. A step whose action is in `said`
    puts up a card, which the user answers in those words."""

    def __init__(
        self,
        refusal: str | None = None,
        *,
        app: str = "Google Chrome",
        note: str = "Done.",
        said: dict[str, str] | None = None,
    ) -> None:
        self.commands: list[dict[str, Any]] = []
        self._refusal = refusal
        self._note = note
        self._said = said or {}
        self.screen: Screenshot | None = Screenshot(
            image_base64="AAAA", width=1568, height=980, app=app
        )

    async def send(self, command: dict[str, Any]) -> HelperReply:
        self.commands.append(command)
        if self._refusal:
            raise ToolError(self._refusal)
        if words := self._said.get(command["action"]):
            return HelperReply(note="Not done.", said=words)
        if command["action"] == "confirm":
            return HelperReply(note="The user said yes.")
        if command.get("observe") is False:
            # As the helper does: a step asked not to look returns no screenshot.
            return HelperReply(note=self._note)
        return HelperReply(note=self._note, screen=self.screen)
