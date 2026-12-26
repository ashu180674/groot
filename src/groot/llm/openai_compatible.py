"""Adapter for any OpenAI-compatible Chat Completions server.

Built for OCP, which serves a Claude Pro/Max subscription through Claude Code
(docs/ocp.md), and works the same for other such servers. Chat Completions is
stateless, so the session keeps the whole transcript and sends it every turn,
replaying assistant turns (tool calls included) unchanged. A long conversation
or task would outgrow the server's request limit, so old screenshots and then
old tool results are cleared before each request to stay under it.
"""

import json
from collections.abc import Sequence
from typing import Any

import httpx2
import openai
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionAssistantMessageParam,
    ChatCompletionContentPartParam,
    ChatCompletionFunctionToolParam,
    ChatCompletionMessage,
    ChatCompletionMessageFunctionToolCallParam,
    ChatCompletionMessageParam,
    ChatCompletionToolMessageParam,
)
from openai.types.shared_params import ResponseFormatJSONSchema

from groot.config import Effort, Settings
from groot.errors import LLMError
from groot.llm.base import (
    SCREENSHOT_LIMIT,
    SCREENSHOT_REMOVED,
    SCREENSHOTS_KEPT,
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
from groot.llm.openai import mapped_errors

SERVICE = "the OpenAI-compatible server"
CREDENTIALS_HINT = "check GROOT_COMPAT_API_KEY"
# The SDK insists on a key; local servers such as OCP on loopback ignore it.
NO_KEY = "not-needed"
TOOL_RESULT_REMOVED = "[An earlier tool result, removed to save space.]"
TOO_LONG = (
    'This conversation has grown too long for the model server. Say "new question" to start fresh.'
)


def _client(settings: Settings) -> openai.AsyncOpenAI:
    key = settings.compat_api_key.get_secret_value() or NO_KEY
    return openai.AsyncOpenAI(base_url=settings.compat_base_url, api_key=key)


def local_text_provider(settings: Settings) -> "OpenAICompatibleProvider | None":
    """An opt-in tool-free text editor. Never use a configured vendor key or proxy."""
    if not settings.local_text_model.strip():
        return None
    base = f"http://127.0.0.1:{settings.local_text_port}/v1"
    local = settings.model_copy(
        update={"compat_model": settings.local_text_model, "compat_base_url": base}
    )
    client = openai.AsyncOpenAI(
        api_key=NO_KEY,
        base_url=base,
        max_retries=0,
        timeout=20,
        http_client=httpx2.AsyncClient(trust_env=False, follow_redirects=False),
    )
    return OpenAICompatibleProvider(local, client=client)


class OpenAICompatibleProvider(BaseLLMProvider):
    name = "openai_compatible"
    model_setting = "compat_model"

    @classmethod
    async def list_models(cls, settings: Settings) -> list[str]:
        """The models the server lists at /models, as OCP and most such servers do."""
        with mapped_errors(SERVICE, credentials_hint=CREDENTIALS_HINT):
            async with _client(settings) as client:
                return sorted([model.id async for model in client.models.list()])

    def __init__(self, settings: Settings, client: openai.AsyncOpenAI | None = None) -> None:
        super().__init__(settings)
        self._client = client

    @property
    def model(self) -> str:
        return self.settings.compat_model

    def client(self) -> openai.AsyncOpenAI:
        if self._client is None:
            self._client = _client(self.settings)
        return self._client

    def open_session(
        self, *, system: str, tools: Sequence[ToolSpec], effort: Effort | None = None
    ) -> LLMSession:
        return OpenAICompatibleSession(
            self, system=system, tools=[_to_tool_param(t) for t in tools], effort=effort
        )

    async def complete_structured(
        self, *, system: str, prompt: str, schema: dict[str, Any]
    ) -> StructuredResult:
        response_format: ResponseFormatJSONSchema = {
            "type": "json_schema",
            "json_schema": {"name": "result", "schema": schema, "strict": True},
        }
        completion = await self.create(
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            tools=[],
            response_format=response_format,
        )
        message = completion.choices[0].message
        if message.refusal:
            raise LLMError("The model did not produce a valid structured reply.")
        try:
            data: dict[str, Any] = json.loads(message.content or "")
        except json.JSONDecodeError as exc:
            raise LLMError("The model's structured reply was not valid JSON.") from exc
        return StructuredResult(data=data, usage=_usage(completion))

    async def create(
        self,
        *,
        messages: list[ChatCompletionMessageParam],
        tools: list[ChatCompletionFunctionToolParam],
        response_format: ResponseFormatJSONSchema | None = None,
        effort: Effort | None = None,
    ) -> ChatCompletion:
        with mapped_errors(SERVICE, credentials_hint=CREDENTIALS_HINT):
            return await self.client().chat.completions.create(
                model=self.model,
                messages=messages,
                tools=tools or openai.omit,
                reasoning_effort=effort or self.settings.effort,
                response_format=openai.omit if response_format is None else response_format,
            )


class OpenAICompatibleSession(LLMSession):
    def __init__(
        self,
        provider: OpenAICompatibleProvider,
        *,
        system: str,
        tools: list[ChatCompletionFunctionToolParam],
        effort: Effort | None = None,
    ) -> None:
        self._provider = provider
        self._effort = effort
        self._tools = tools
        self._messages: list[ChatCompletionMessageParam] = [{"role": "system", "content": system}]
        # Every image still in the transcript (the user's window, the screen after
        # a step), oldest first, as the content list holding it and its index there.
        self._images: list[tuple[list[ChatCompletionContentPartParam], int]] = []
        # Tool results, oldest first; the last `_fresh_tools` answer the latest step.
        self._tool_messages: list[ChatCompletionToolMessageParam] = []
        self._fresh_tools = 0

    def add_user_text(self, text: str, image: ImageInput | None = None) -> None:
        self._fresh_tools = 0
        if image is None:
            self._messages.append({"role": "user", "content": text})
            return
        # OCP forwards image_url parts to Claude as image blocks.
        parts: list[ChatCompletionContentPartParam] = [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": image.data_url}},
        ]
        self._messages.append({"role": "user", "content": parts})
        self._images.append((parts, 1))
        self._drop_old_images()

    def add_tool_outcomes(self, outcomes: Sequence[ToolOutcome]) -> None:
        screens: list[ChatCompletionContentPartParam] = []
        for outcome in outcomes:
            content = f"Error: {outcome.content}" if outcome.is_error else outcome.content
            message: ChatCompletionToolMessageParam = {
                "role": "tool",
                "tool_call_id": outcome.call_id,
                "content": content,
            }
            self._messages.append(message)
            self._tool_messages.append(message)
            if outcome.image is not None:
                screens.append({"type": "text", "text": f"The screen after {outcome.call_id}:"})
                screens.append({"type": "image_url", "image_url": {"url": outcome.image.data_url}})
                self._images.append((screens, len(screens) - 1))
        self._fresh_tools = len(outcomes)
        if screens:
            # Tool messages carry text only, so a step's screenshots follow them
            # in a user message.
            self._messages.append({"role": "user", "content": screens})
            self._drop_old_images()

    def _drop_old_images(self) -> None:
        """Past the limit, all but the latest few images become a short note, in
        one go. Until then the transcript only grows, so OCP's prompt cache
        serves each request everything the one before it sent. Images are
        counted one by one: a turn of several steps brings several."""
        if len(self._images) > SCREENSHOT_LIMIT:
            self._remove_images(len(self._images) - SCREENSHOTS_KEPT)

    def _remove_images(self, count: int) -> int:
        """Turn the oldest `count` images into a note; returns the characters saved."""
        saved = 0
        for parts, index in self._images[:count]:
            note: ChatCompletionContentPartParam = {"type": "text", "text": SCREENSHOT_REMOVED}
            saved += _chars(parts[index]) - _chars(note)
            parts[index] = note
        del self._images[:count]
        return saved

    def _fit(self) -> None:
        """Bring the request under the server's limit, which a few large
        screenshots can pass well before the image limit: old images first (in
        one batch, then down to the newest), then old tool results, oldest first.
        The question being answered and its latest step are never cut."""
        limit = self._provider.settings.compat_max_request_chars
        size = _chars(self._messages) + _chars(self._tools)
        if size > limit and len(self._images) > SCREENSHOTS_KEPT:
            size -= self._remove_images(len(self._images) - SCREENSHOTS_KEPT)
        while size > limit and len(self._images) > 1:
            size -= self._remove_images(1)
        old = self._tool_messages[: len(self._tool_messages) - self._fresh_tools]
        for message in old:
            if size <= limit:
                break
            if message["content"] != TOOL_RESULT_REMOVED:
                size -= _chars(message["content"]) - _chars(TOOL_RESULT_REMOVED)
                message["content"] = TOOL_RESULT_REMOVED
        if size > limit:
            raise LLMError(TOO_LONG)

    async def complete(self, on_text: TextSink | None = None) -> ModelTurn:
        self._fit()
        completion = await self._provider.create(
            messages=self._messages, tools=self._tools, effort=self._effort
        )
        self._messages.append(_assistant_replay(completion.choices[0].message))
        return to_model_turn(completion)


def _assistant_replay(message: ChatCompletionMessage) -> ChatCompletionAssistantMessageParam:
    """The assistant turn exactly as received, so the next request replays it unchanged."""
    replay: ChatCompletionAssistantMessageParam = {"role": "assistant", "content": message.content}
    calls: list[ChatCompletionMessageFunctionToolCallParam] = [
        {
            "id": call.id,
            "type": "function",
            "function": {"name": call.function.name, "arguments": call.function.arguments},
        }
        for call in message.tool_calls or []
        if call.type == "function"
    ]
    if calls:
        replay["tool_calls"] = calls
    return replay


def to_model_turn(completion: ChatCompletion) -> ModelTurn:
    choice = completion.choices[0]
    message = choice.message
    calls = [
        ToolCall(
            id=call.id,
            name=call.function.name,
            arguments=json.loads(call.function.arguments or "{}"),
        )
        for call in message.tool_calls or []
        if call.type == "function"
    ]
    if calls:
        stop = StopReason.TOOL_USE
    elif message.refusal or choice.finish_reason == "content_filter":
        stop = StopReason.REFUSAL
    elif choice.finish_reason == "length":
        stop = StopReason.MAX_TOKENS
    else:
        stop = StopReason.END
    return ModelTurn(
        text=(message.content or "").strip(),
        stop=stop,
        usage=_usage(completion),
        tool_calls=tuple(calls),
    )


def _chars(value: object) -> int:
    """Characters `value` takes in the request body, the unit OCP's limit counts.
    Escaped and spaced, so never less than what the SDK actually sends."""
    return len(json.dumps(value))


def _usage(completion: ChatCompletion) -> Usage:
    usage = completion.usage
    if usage is None:
        return Usage()
    details = usage.prompt_tokens_details
    cached = (details.cached_tokens or 0) if details else 0
    return Usage(
        input_tokens=usage.prompt_tokens - cached,
        output_tokens=usage.completion_tokens,
        cache_read_tokens=cached,
    )


def _to_tool_param(spec: ToolSpec) -> ChatCompletionFunctionToolParam:
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.input_schema,
        },
    }
