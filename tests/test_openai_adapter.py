import json
from pathlib import Path
from typing import Any

import httpx2
import openai
import pytest

from groot.config import Settings
from groot.errors import ConfigError, LLMError
from groot.llm.base import ImageInput, StopReason, ToolOutcome, ToolSpec, Usage
from groot.llm.openai import OpenAIProvider
from tests.conftest import openai_message as message
from tests.conftest import openai_response as response
from tests.conftest import sse

pytestmark = pytest.mark.anyio


def provider(
    tmp_path: Path, replies: list[httpx2.Response], sent: list[dict[str, Any]]
) -> OpenAIProvider:
    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return replies.pop(0)

    client = openai.AsyncOpenAI(
        api_key="test",
        max_retries=0,
        http_client=openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    settings = Settings(
        timezone="Asia/Kolkata", data_dir=tmp_path, openai_model="gpt-test", _env_file=None
    )
    return OpenAIProvider(settings, client)


TOOLS = [ToolSpec(name="rules__schedule", description="d", input_schema={"type": "object"})]


async def test_tool_round_trip_chains_responses(tmp_path: Path) -> None:
    # Arrange
    sent: list[dict[str, Any]] = []
    call = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "call_1",
        "name": "rules__schedule",
        "arguments": '{"start": "2026-12-10T00:00:00"}',
        "status": "completed",
    }
    llm = provider(
        tmp_path,
        [
            httpx2.Response(200, json=response([call], rid="resp_1")),
            httpx2.Response(200, json=response([message("Standup at 10.")], rid="resp_2")),
        ],
        sent,
    ).open_session(system="be brief", tools=TOOLS)
    llm.add_user_text("tomorrow?")

    # Act
    first = await llm.complete()
    llm.add_tool_outcomes([ToolOutcome("call_1", "nope", is_error=True)])
    second = await llm.complete()

    # Assert
    assert first.stop is StopReason.TOOL_USE
    (tool_call,) = first.tool_calls
    assert (tool_call.id, tool_call.arguments) == ("call_1", {"start": "2026-12-10T00:00:00"})
    assert first.usage == Usage(input_tokens=40, output_tokens=20, cache_read_tokens=60)
    assert (second.text, second.stop) == ("Standup at 10.", StopReason.END)
    one, two = sent
    assert one["instructions"] == "be brief"
    assert one["tools"][0]["name"] == "rules__schedule"
    assert "previous_response_id" not in one or one["previous_response_id"] is None
    assert two["previous_response_id"] == "resp_1"
    assert two["input"] == [
        {"type": "function_call_output", "call_id": "call_1", "output": "Error: nope"}
    ]


async def test_incomplete_response_maps_to_max_tokens(tmp_path: Path) -> None:
    # Arrange
    reply = response([message("partial")], rid="r", status="incomplete")
    llm = provider(tmp_path, [httpx2.Response(200, json=reply)], []).open_session(
        system="s", tools=[]
    )
    llm.add_user_text("hi")

    # Act
    result = await llm.complete()

    # Assert
    assert result.stop is StopReason.MAX_TOKENS


async def test_structured_output(tmp_path: Path) -> None:
    # Arrange
    sent: list[dict[str, Any]] = []
    reply = response([message('{"decisions": []}')], rid="r")
    llm = provider(tmp_path, [httpx2.Response(200, json=reply)], sent)

    # Act
    result = await llm.complete_structured(system="s", prompt="p", schema={"type": "object"})

    # Assert
    assert result.data == {"decisions": []}
    assert sent[0]["text"]["format"]["type"] == "json_schema"


async def test_api_errors_become_llm_errors(tmp_path: Path) -> None:
    # Arrange
    error = {"error": {"message": "bad key", "type": "invalid_request_error", "code": None}}
    llm = provider(tmp_path, [httpx2.Response(401, json=error)], []).open_session(
        system="s", tools=[]
    )
    llm.add_user_text("hi")

    # Act & Assert
    with pytest.raises(LLMError, match="credentials"):
        await llm.complete()


def written(text: str, *, phase: str | None) -> list[dict[str, Any]]:
    """The events of one message, word by word."""
    item = message("") | {"phase": phase, "content": []}
    place = {"output_index": 0, "content_index": 0, "item_id": item["id"], "logprobs": []}
    return [
        {"type": "response.output_item.added", "output_index": 0, "item": item},
        *(
            {"type": "response.output_text.delta", "delta": f"{word} ", **place}
            for word in text.split()
        ),
    ]


@pytest.mark.parametrize(
    ("phase", "spoken"), [("final_answer", ["Standup ", "at ", "10. "]), ("commentary", [])]
)
async def test_only_the_answer_is_passed_on_as_it_is_written(
    tmp_path: Path, phase: str, spoken: list[str]
) -> None:
    # Arrange
    sent: list[dict[str, Any]] = []
    done = response([message("Standup at 10.")], rid="resp_1")
    reply = sse(
        *written("Standup at 10.", phase=phase), {"type": "response.completed", "response": done}
    )
    llm = provider(tmp_path, [reply], sent).open_session(system="s", tools=[])
    llm.add_user_text("tomorrow?")
    heard: list[str] = []

    # Act
    turn = await llm.complete(heard.append)

    # Assert
    assert heard == spoken
    assert turn.text == "Standup at 10."
    assert sent[0]["stream"] is True


async def test_an_account_that_may_not_stream_gets_the_whole_answer(tmp_path: Path) -> None:
    # Arrange
    sent: list[dict[str, Any]] = []
    refused = {
        "error": {
            "message": "Your organization must be verified to stream this model.",
            "type": "invalid_request_error",
            "param": "stream",
            "code": "unsupported_value",
        }
    }
    whole = [response([message(text)], rid=text) for text in ("One.", "Two.")]
    replies = [httpx2.Response(400, json=refused), *(httpx2.Response(200, json=w) for w in whole)]
    llm = provider(tmp_path, replies, sent).open_session(system="s", tools=[])
    heard: list[str] = []

    # Act
    llm.add_user_text("one?")
    first = await llm.complete(heard.append)
    llm.add_user_text("two?")
    second = await llm.complete(heard.append)

    # Assert
    assert (first.text, second.text, heard) == ("One.", "Two.", [])
    # Asked to stream once, and not again after the refusal.
    assert [bool(request.get("stream")) for request in sent] == [True, False, False]


async def test_a_stream_that_breaks_is_an_llm_error(tmp_path: Path) -> None:
    # Arrange
    reply = sse(*written("Standup at", phase="final_answer"))
    llm = provider(tmp_path, [reply], []).open_session(system="s", tools=[])
    llm.add_user_text("tomorrow?")

    # Act & Assert
    with pytest.raises(LLMError, match="cut off"):
        await llm.complete(lambda text: None)


def test_needs_a_model_name(settings: Settings) -> None:
    # Act & Assert
    with pytest.raises(ConfigError, match="GROOT_OPENAI_MODEL"):
        OpenAIProvider(settings)


async def test_a_screenshot_is_an_input_image(tmp_path: Path) -> None:
    # Arrange
    sent: list[dict[str, Any]] = []
    reply = response([message("A login page.")], rid="r")
    llm = provider(tmp_path, [httpx2.Response(200, json=reply)], sent).open_session(
        system="s", tools=[]
    )
    llm.add_user_text("what is this?", ImageInput("image/jpeg", "AAAA"))

    # Act
    await llm.complete()

    # Assert
    assert sent[0]["input"][0]["content"] == [
        {"type": "input_text", "text": "what is this?"},
        {"type": "input_image", "image_url": "data:image/jpeg;base64,AAAA", "detail": "auto"},
    ]


async def test_a_step_screenshot_is_part_of_the_tool_output(tmp_path: Path) -> None:
    # Arrange
    sent: list[dict[str, Any]] = []
    reply = response([message("Playing.")], rid="r")
    llm = provider(tmp_path, [httpx2.Response(200, json=reply)], sent).open_session(
        system="s", tools=TOOLS
    )
    llm.add_tool_outcomes([ToolOutcome("c1", "Clicked.", image=ImageInput("image/jpeg", "AAAA"))])

    # Act
    await llm.complete()

    # Assert
    assert sent[0]["input"] == [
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
