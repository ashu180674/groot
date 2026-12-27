import json
import os
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from groot.config import Settings
from groot.errors import LLMError
from groot.llm.anthropic import (
    CONTEXT_EDITING_BETA,
    FALLBACK_BETA,
    AnthropicProvider,
    AnthropicSession,
)
from groot.llm.base import (
    SCREENSHOT_LIMIT,
    SCREENSHOTS_KEPT,
    ImageInput,
    StopReason,
    ToolOutcome,
    ToolSpec,
    Usage,
)

pytestmark = pytest.mark.anyio


def message(content: list[dict[str, Any]], stop_reason: str) -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_read_input_tokens": 80,
            "cache_creation_input_tokens": 0,
        },
    }


def mock_provider(
    settings: Settings, replies: list[httpx2.Response], sent: list[dict[str, Any]]
) -> AnthropicProvider:
    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append({"body": json.loads(request.content), "headers": request.headers})
        return replies.pop(0)

    client = anthropic.AsyncAnthropic(
        api_key="test",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return AnthropicProvider(settings, client)


def session(
    settings: Settings, replies: list[httpx2.Response], sent: list[dict[str, Any]]
) -> AnthropicSession:
    return AnthropicSession(
        mock_provider(settings, replies, sent),
        system="be brief",
        tools=[{"name": "rules__schedule", "description": "d", "input_schema": {"type": "object"}}],
    )


async def test_tool_round_trip_wire_format(settings: Settings) -> None:
    # Arrange
    sent: list[dict[str, Any]] = []
    tool_reply = message(
        [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "tool_use", "id": "tu_1", "name": "rules__schedule", "input": {"a": 1}},
        ],
        "tool_use",
    )
    llm = session(
        settings,
        [
            httpx2.Response(200, json=tool_reply),
            httpx2.Response(200, json=message([{"type": "text", "text": "Free."}], "end_turn")),
        ],
        sent,
    )
    llm.add_user_text("am I free?")

    # Act
    first = await llm.complete()

    # Assert
    assert first.stop is StopReason.TOOL_USE
    (call,) = first.tool_calls
    assert (call.id, call.name, call.arguments) == ("tu_1", "rules__schedule", {"a": 1})
    assert first.usage == Usage(100, 20, 80, 0)

    # Act
    llm.add_tool_outcomes([ToolOutcome("tu_1", "[]")])
    second = await llm.complete()

    # Assert
    assert (second.text, second.stop) == ("Free.", StopReason.END)
    body = sent[1]["body"]
    assert body["model"] == "claude-opus-5-5"
    assert body["output_config"] == {"effort": "low"}
    assert body["fallbacks"] == "default"
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert body["cache_control"] == {"type": "ephemeral"}
    assert FALLBACK_BETA in sent[1]["headers"]["anthropic-beta"]
    # The assistant turn, thinking block included, is replayed unchanged.
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    assert body["messages"][1]["content"][0]["type"] == "thinking"
    assert body["messages"][2]["content"] == [
        {"type": "tool_result", "tool_use_id": "tu_1", "content": "[]", "is_error": False}
    ]


async def test_api_errors_become_llm_errors(settings: Settings) -> None:
    # Arrange
    error = {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}}
    llm = session(settings, [httpx2.Response(401, json=error)], [])
    llm.add_user_text("hi")

    # Act & Assert
    with pytest.raises(LLMError, match="credentials"):
        await llm.complete()


def bare_session(settings: Settings) -> AnthropicSession:
    llm = AnthropicSession(AnthropicProvider(settings), system="s", tools=[])
    llm.add_user_text("hi")
    return llm


@pytest.fixture
def no_credentials(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


async def test_no_credentials_at_all(
    settings: Settings, no_credentials: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Arrange
    # A machine that never ran `ant auth login`.
    no_credentials.delenv("ANTHROPIC_CONFIG_DIR", raising=False)
    no_credentials.setenv("HOME", os.fspath(tmp_path))
    no_credentials.setenv("XDG_CONFIG_HOME", os.fspath(tmp_path / ".config"))
    llm = bare_session(settings)

    # Act & Assert
    with pytest.raises(LLMError, match="No Anthropic credentials"):
        await llm.complete()


async def test_broken_profile(
    settings: Settings, no_credentials: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Arrange
    no_credentials.setenv("ANTHROPIC_CONFIG_DIR", os.fspath(tmp_path / "missing"))
    no_credentials.setenv("ANTHROPIC_PROFILE", "work")
    llm = bare_session(settings)

    # Act & Assert
    with pytest.raises(LLMError, match="unusable"):
        await llm.complete()


async def test_a_screenshot_goes_before_the_question(settings: Settings) -> None:
    # Arrange
    sent: list[dict[str, Any]] = []
    reply = message([{"type": "text", "text": "A login page."}], "end_turn")
    llm = session(settings, [httpx2.Response(200, json=reply)], sent)
    llm.add_user_text("what is this?", ImageInput("image/jpeg", "AAAA"))

    # Act
    await llm.complete()

    # Assert
    assert sent[0]["body"]["messages"][0]["content"] == [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "AAAA"}},
        {"type": "text", "text": "what is this?"},
    ]


def answering_session(settings: Settings, sent: list[dict[str, Any]]) -> AnthropicSession:
    reply = message([{"type": "text", "text": "Ok"}], "end_turn")
    llm = session(settings, [httpx2.Response(200, json=reply)], sent)
    llm.add_user_text("play it")
    return llm


async def test_a_step_screenshot_goes_back_in_the_tool_result(settings: Settings) -> None:
    # Arrange
    sent: list[dict[str, Any]] = []
    llm = answering_session(settings, sent)
    llm.add_tool_outcomes([ToolOutcome("tu_1", "Clicked.", image=ImageInput("image/jpeg", "AAAA"))])

    # Act
    await llm.complete()

    # Assert
    (result,) = sent[0]["body"]["messages"][1]["content"]
    assert result["content"] == [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "AAAA"}},
        {"type": "text", "text": "Clicked."},
    ]


async def test_step_screenshots_are_never_edited_in_the_transcript(settings: Settings) -> None:
    # Arrange
    sent: list[dict[str, Any]] = []
    llm = answering_session(settings, sent)
    for step in range(SCREENSHOT_LIMIT + 1):
        llm.add_tool_outcomes(
            [ToolOutcome(f"tu_{step}", "Done.", image=ImageInput("image/jpeg", "AAAA"))]
        )

    # Act
    await llm.complete()

    # Assert
    results = [m["content"][0]["content"] for m in sent[0]["body"]["messages"][1:]]
    assert len(results) == SCREENSHOT_LIMIT + 1
    assert all(r[0]["type"] == "image" for r in results)


MAC_STEP = ToolSpec("computer__click", "Click.", {"type": "object"}, mac_step=True)
LOOKUP = ToolSpec("rules__schedule", "Schedule.", {"type": "object"})


async def send_first_request(
    settings: Settings, tools: list[ToolSpec], sent: list[dict[str, Any]]
) -> None:
    reply = message([{"type": "text", "text": "Ok"}], "end_turn")
    llm = mock_provider(settings, [httpx2.Response(200, json=reply)], sent).open_session(
        system="be brief", tools=tools
    )
    llm.add_user_text("play it")
    await llm.complete()


async def test_the_api_clears_old_mac_steps_and_nothing_else(settings: Settings) -> None:
    # Arrange
    sent: list[dict[str, Any]] = []

    # Act
    await send_first_request(settings, [LOOKUP, MAC_STEP], sent)

    # Assert
    assert sent[0]["body"]["context_management"] == {
        "edits": [
            {
                "type": "clear_tool_uses_20250919",
                "trigger": {"type": "tool_uses", "value": SCREENSHOT_LIMIT},
                "keep": {"type": "tool_uses", "value": SCREENSHOTS_KEPT},
                "exclude_tools": ["rules__schedule"],
            }
        ]
    }
    assert CONTEXT_EDITING_BETA in sent[0]["headers"]["anthropic-beta"]


async def test_without_mac_steps_nothing_is_cleared(settings: Settings) -> None:
    # Arrange
    sent: list[dict[str, Any]] = []

    # Act
    await send_first_request(settings, [LOOKUP], sent)

    # Assert
    assert "context_management" not in sent[0]["body"]
    assert CONTEXT_EDITING_BETA not in sent[0]["headers"]["anthropic-beta"]


def fake_client(monkeypatch: pytest.MonkeyPatch, reply: httpx2.Response) -> None:
    real = anthropic.AsyncAnthropic

    def build() -> anthropic.AsyncAnthropic:
        return real(
            api_key="test",
            max_retries=0,
            http_client=anthropic.DefaultAsyncHttpxClient(
                transport=httpx2.MockTransport(lambda request: reply)
            ),
        )

    monkeypatch.setattr(anthropic, "AsyncAnthropic", build)


async def test_lists_the_models_the_account_can_use(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    page = {
        "data": [
            {"type": "model", "id": i, "display_name": i, "created_at": "2026-11-01T00:00:00Z"}
            for i in ("claude-opus-5-5", "claude-haiku-5-5")
        ],
        "has_more": False,
        "first_id": "claude-opus-5-5",
        "last_id": "claude-haiku-5-5",
    }
    fake_client(monkeypatch, httpx2.Response(200, json=page))

    # Act
    models = await AnthropicProvider.list_models(settings)

    # Assert
    assert models == ["claude-opus-5-5", "claude-haiku-5-5"]


async def test_listing_models_with_bad_credentials_is_an_llm_error(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    error = {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}}
    fake_client(monkeypatch, httpx2.Response(401, json=error))

    # Act & Assert
    with pytest.raises(LLMError, match="rejected the credentials"):
        await AnthropicProvider.list_models(settings)
