import json
import time
from pathlib import Path
from typing import Any

import httpx2
import openai
import pytest

from groot.config import Settings
from groot.errors import LLMError
from groot.llm.base import (
    SCREENSHOT_LIMIT,
    SCREENSHOT_REMOVED,
    SCREENSHOTS_KEPT,
    ImageInput,
    StopReason,
    ToolOutcome,
    ToolSpec,
)
from groot.llm.chatgpt import ChatGPTProvider
from groot.llm.chatgpt_auth import ChatGPTTokens
from groot.llm.registry import build_provider
from tests.conftest import openai_message, openai_response, sse

pytestmark = pytest.mark.anyio

TOOLS = [ToolSpec(name="rules__schedule", description="d", input_schema={"type": "object"})]
CALL = {
    "type": "function_call",
    "id": "fc_1",
    "call_id": "call_1",
    "name": "rules__schedule",
    "arguments": '{"start": "2026-12-20T00:00:00"}',
    "status": "completed",
}


def finished(output: list[dict[str, Any]], *, status: str = "completed") -> httpx2.Response:
    return sse(
        {"type": f"response.{status}", "response": openai_response(output, rid="r", status=status)}
    )


def signed_in(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "host_id": "urn:uuid:host",
                "client_id": "oaiapp_test",
                "access_token": "plan-token",
                "refresh_token": "refresh-token",
                "expires_at": time.time() + 3600,
            }
        )
    )
    return path


def provider(
    tmp_path: Path,
    replies: list[httpx2.Response],
    sent: list[httpx2.Request],
    *,
    auth: Path | None = None,
    fast: bool = False,
) -> ChatGPTProvider:
    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return replies.pop(0)

    # Plain requests only: the open connection has its own tests.
    settings = Settings(
        timezone="Asia/Kolkata",
        data_dir=tmp_path,
        chatgpt_keep_connection=False,
        chatgpt_fast_mode=fast,
        _env_file=None,
    )
    tokens = ChatGPTTokens(auth or signed_in(settings.chatgpt_auth_path))
    client = openai.AsyncOpenAI(
        api_key=tokens.access_token,
        base_url="https://api.openai.com/v1",
        max_retries=0,
        http_client=openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return ChatGPTProvider(settings, client, tokens)


def body(request: httpx2.Request) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(request.content)
    return data


async def test_tool_round_trip_replays_the_whole_transcript(tmp_path: Path) -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    replies = [finished([CALL]), finished([openai_message("Dentist at 11.")])]
    llm = provider(tmp_path, replies, sent).open_session(system="be brief", tools=TOOLS)
    llm.add_user_text("tomorrow?")

    # Act
    first = await llm.complete()
    llm.add_tool_outcomes([ToolOutcome("call_1", '{"events": []}')])
    second = await llm.complete()

    # Assert
    assert first.stop is StopReason.TOOL_USE
    assert first.tool_calls[0].arguments == {"start": "2026-12-20T00:00:00"}
    assert (second.text, second.stop) == ("Dentist at 11.", StopReason.END)
    one, two = (body(request) for request in sent)
    assert sent[0].headers["authorization"] == "Bearer plan-token"
    assert (one["store"], one["stream"]) == (False, True)
    assert one["include"] == ["reasoning.encrypted_content"]
    assert "previous_response_id" not in one
    assert "max_output_tokens" not in one
    assert one["instructions"] == "be brief"
    assert two["input"] == [
        {"role": "user", "content": "tomorrow?"},
        CALL,
        {"type": "function_call_output", "call_id": "call_1", "output": '{"events": []}'},
    ]


async def test_incomplete_response_maps_to_max_tokens(tmp_path: Path) -> None:
    # Arrange
    reply = finished([openai_message("partial")], status="incomplete")
    llm = provider(tmp_path, [reply], []).open_session(system="s", tools=[])
    llm.add_user_text("hi")

    # Act
    result = await llm.complete()

    # Assert
    assert result.stop is StopReason.MAX_TOKENS


async def test_failed_response_is_an_llm_error(tmp_path: Path) -> None:
    # Arrange
    failed = openai_response([], rid="r", status="failed") | {
        "error": {"code": "server_error", "message": "overloaded"}
    }
    reply = sse({"type": "response.failed", "response": failed})
    llm = provider(tmp_path, [reply], []).open_session(system="s", tools=[])
    llm.add_user_text("hi")

    # Act & Assert
    with pytest.raises(LLMError, match="overloaded"):
        await llm.complete()


async def test_a_stream_that_ends_without_a_response_is_an_llm_error(tmp_path: Path) -> None:
    # Arrange
    reply = sse(
        {
            "type": "response.output_text.delta",
            "delta": "Hel",
            "item_id": "m",
            "output_index": 0,
            "content_index": 0,
            "logprobs": [],
        }
    )
    llm = provider(tmp_path, [reply], []).open_session(system="s", tools=[])
    llm.add_user_text("hi")

    # Act & Assert
    with pytest.raises(LLMError, match="cut off"):
        await llm.complete()


async def test_the_plan_usage_limit_says_so(tmp_path: Path) -> None:
    # Arrange
    error = {
        "error": {
            "message": "limit",
            "type": "usage_limit",
            "code": "subscription_sharing_usage_limit_exceeded",
        }
    }
    llm = provider(tmp_path, [httpx2.Response(429, json=error)], []).open_session(
        system="s", tools=[]
    )
    llm.add_user_text("hi")

    # Act & Assert
    with pytest.raises(LLMError, match="usage limit is reached"):
        await llm.complete()


async def test_signed_out_names_the_login_command_and_sends_nothing(tmp_path: Path) -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    llm = provider(tmp_path, [], sent, auth=tmp_path / "missing.json").open_session(
        system="s", tools=[]
    )
    llm.add_user_text("hi")

    # Act & Assert
    with pytest.raises(LLMError, match="groot chatgpt-login"):
        await llm.complete()
    assert sent == []


async def test_structured_output(tmp_path: Path) -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    llm = provider(tmp_path, [finished([openai_message('{"decisions": []}')])], sent)

    # Act
    result = await llm.complete_structured(system="s", prompt="p", schema={"type": "object"})

    # Assert
    assert result.data == {"decisions": []}
    assert body(sent[0])["text"]["format"]["type"] == "json_schema"
    assert "tools" not in body(sent[0])


async def test_past_the_limit_old_screenshots_go_in_one_batch(tmp_path: Path) -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    llm = provider(tmp_path, [finished([openai_message("Done.")])], sent).open_session(
        system="s", tools=TOOLS
    )
    llm.add_user_text("look", ImageInput("image/png", "WINDOW"))
    for step in range(SCREENSHOT_LIMIT):
        llm.add_tool_outcomes(
            [ToolOutcome(f"c{step}", "Clicked.", image=ImageInput("image/png", f"STEP{step}"))]
        )

    # Act
    await llm.complete()

    # Assert
    request = json.dumps(body(sent[0]))
    note = {"type": "input_text", "text": SCREENSHOT_REMOVED}
    assert request.count("data:image/png") == SCREENSHOTS_KEPT
    assert request.count(SCREENSHOT_REMOVED) == SCREENSHOT_LIMIT + 1 - SCREENSHOTS_KEPT
    assert body(sent[0])["input"][0]["content"][1] == note
    assert f"STEP{SCREENSHOT_LIMIT - 1}" in request


async def test_a_step_screenshot_is_part_of_the_tool_output(tmp_path: Path) -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    llm = provider(tmp_path, [finished([openai_message("Playing.")])], sent).open_session(
        system="s", tools=TOOLS
    )
    llm.add_tool_outcomes([ToolOutcome("c1", "Clicked.", image=ImageInput("image/jpeg", "AAAA"))])

    # Act
    await llm.complete()

    # Assert
    assert body(sent[0])["input"] == [
        {
            "type": "function_call_output",
            "call_id": "c1",
            "output": [
                {
                    "type": "input_image",
                    "image_url": "data:image/jpeg;base64,AAAA",
                    "detail": "auto",
                },
                {"type": "input_text", "text": "Clicked."},
            ],
        }
    ]


def test_registered_with_a_default_model(tmp_path: Path) -> None:
    # Arrange
    settings = Settings(
        timezone="Asia/Kolkata", data_dir=tmp_path, llm_provider="chatgpt", _env_file=None
    )

    # Act
    llm = build_provider(settings)

    # Assert
    assert isinstance(llm, ChatGPTProvider)
    assert llm.model == "gpt-6.1-terra"


async def test_plan_offers_only_the_models_it_lists_in_its_own_order(tmp_path: Path) -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    catalog = {
        "models": [
            {"slug": "gpt-6.3-astra", "visibility": "list", "supported_in_api": True},
            {"slug": "gpt-reserve", "visibility": "hide", "supported_in_api": True},
            {"slug": "gpt-6.2-sol", "visibility": "list", "supported_in_api": True},
            {"slug": "gpt-app-only", "visibility": "list", "supported_in_api": False},
            {"visibility": "list"},
        ]
    }
    llm = provider(tmp_path, [httpx2.Response(200, json=catalog)], sent)

    # Act
    models = await llm.plan_models()

    # Assert
    assert models == ["gpt-6.3-astra", "gpt-6.2-sol"]
    assert sent[0].url.path == "/v1/models"
    assert sent[0].headers["authorization"] == "Bearer plan-token"


async def test_a_model_list_that_cannot_be_read_is_an_error(tmp_path: Path) -> None:
    # Arrange
    llm = provider(tmp_path, [httpx2.Response(200, json={"data": []})], [])

    # Act & Assert
    with pytest.raises(LLMError, match="model list"):
        await llm.plan_models()


async def test_signed_out_lists_no_models_and_names_the_login_command(tmp_path: Path) -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    llm = provider(tmp_path, [], sent, auth=tmp_path / "missing.json")

    # Act & Assert
    with pytest.raises(LLMError, match="groot chatgpt-login"):
        await llm.plan_models()
    assert sent == []


async def test_conversations_with_the_same_prompt_share_a_cache_key(tmp_path: Path) -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    replies = [finished([openai_message("One.")]), finished([openai_message("Two.")])]
    chatgpt = provider(tmp_path, replies, sent)
    first = chatgpt.open_session(system="be brief", tools=TOOLS)
    second = chatgpt.open_session(system="be brief", tools=TOOLS)
    first.add_user_text("tomorrow?")
    second.add_user_text("Friday?")

    # Act
    await first.complete()
    await second.complete()

    # Assert
    one, two = (body(request) for request in sent)
    assert one["prompt_cache_key"].startswith("groot-")
    assert one["prompt_cache_key"] == two["prompt_cache_key"]


@pytest.mark.parametrize(
    ("fast", "tools", "tier"),
    [
        (True, TOOLS, "priority"),
        (False, TOOLS, None),
        (True, [], None),  # a job that only writes text: nobody is waiting for it
    ],
)
async def test_fast_mode_is_only_for_your_own_questions(
    tmp_path: Path, fast: bool, tools: list[ToolSpec], tier: str | None
) -> None:
    # Arrange
    sent: list[httpx2.Request] = []
    chatgpt = provider(tmp_path, [finished([openai_message("Done.")])], sent, fast=fast)
    session = chatgpt.open_session(system="be brief", tools=tools)
    session.add_user_text("tomorrow?")

    # Act
    await session.complete()

    # Assert
    assert body(sent[0]).get("service_tier") == tier
