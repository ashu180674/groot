"""OpenAI adapter. The only module that imports the OpenAI SDK.

Uses the Responses API. The conversation is kept server-side and chained with
`previous_response_id`, so each request sends only the new input items.
"""

import json
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

import openai
from openai.types.responses import (
    FunctionToolParam,
    Response,
    ResponseFunctionCallOutputItemListParam,
    ResponseInputParam,
    ResponsesServerEvent,
    ResponseStreamEvent,
    ResponseTextConfigParam,
)
from openai.types.shared_params import Reasoning

from groot.config import Effort, Settings
from groot.errors import ConfigError, LLMError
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

MAX_OUTPUT_TOKENS = 16_000


class OpenAIProvider(BaseLLMProvider):
    name = "openai"
    model_setting = "openai_model"

    @classmethod
    async def list_models(cls, settings: Settings) -> list[str]:
        """Every model the API key can use, by name."""
        with mapped_errors("OpenAI", credentials_hint="check OPENAI_API_KEY"):
            try:
                client = openai.AsyncOpenAI()
            except openai.OpenAIError as exc:
                raise LLMError(f"OpenAI client could not start: {exc}") from exc
            async with client:
                return sorted([model.id async for model in client.models.list()])

    def __init__(self, settings: Settings, client: openai.AsyncOpenAI | None = None) -> None:
        super().__init__(settings)
        if not settings.openai_model:
            raise ConfigError("set GROOT_OPENAI_MODEL to use the openai provider")
        self._client = client
        self._may_stream = True

    @property
    def model(self) -> str:
        return self.settings.openai_model

    def client(self) -> openai.AsyncOpenAI:
        """Built on first use; reads OPENAI_API_KEY from the environment."""
        if self._client is None:
            try:
                self._client = openai.AsyncOpenAI()
            except openai.OpenAIError as exc:
                raise LLMError(f"OpenAI client could not start: {exc}") from exc
        return self._client

    def open_session(
        self, *, system: str, tools: Sequence[ToolSpec], effort: Effort | None = None
    ) -> LLMSession:
        return OpenAISession(
            self, system=system, tools=[to_tool_param(t) for t in tools], effort=effort
        )

    async def complete_structured(
        self, *, system: str, prompt: str, schema: dict[str, Any]
    ) -> StructuredResult:
        text_config: ResponseTextConfigParam = {
            "format": {"type": "json_schema", "name": "result", "schema": schema, "strict": True}
        }
        response = await self.create(
            instructions=system,
            input=[{"role": "user", "content": prompt}],
            tools=[],
            previous_response_id=None,
            text=text_config,
        )
        try:
            data: dict[str, Any] = json.loads(response.output_text)
        except json.JSONDecodeError as exc:
            raise LLMError("The model's structured reply was not valid JSON.") from exc
        return StructuredResult(data=data, usage=response_usage(response))

    async def create(
        self,
        *,
        instructions: str,
        input: ResponseInputParam,
        tools: list[FunctionToolParam],
        previous_response_id: str | None,
        text: ResponseTextConfigParam | None = None,
        effort: Effort | None = None,
        on_text: TextSink | None = None,
    ) -> Response:
        """The finished response, streamed when `on_text` wants the answer's
        text as it arrives and the account may stream this model."""
        reasoning: Reasoning = {"effort": effort or self.settings.effort}

        async def ask(*, streaming: bool) -> Response:
            reply = await self.client().responses.create(
                model=self.model,
                instructions=instructions,
                input=input,
                tools=tools,
                previous_response_id=previous_response_id,
                max_output_tokens=MAX_OUTPUT_TOKENS,
                reasoning=reasoning,
                text=openai.omit if text is None else text,
                stream=streaming,
            )
            if isinstance(reply, Response):
                return reply
            return await read_stream(reply, "OpenAI", on_text)

        with mapped_errors("OpenAI", credentials_hint="check OPENAI_API_KEY"):
            if on_text is not None and self._may_stream:
                try:
                    return await ask(streaming=True)
                except openai.BadRequestError as exc:
                    # OpenAI streams some models only to verified organizations.
                    if exc.param != "stream":
                        raise
                    self._may_stream = False
            return await ask(streaming=False)


@contextmanager
def mapped_errors(service: str, *, credentials_hint: str) -> Iterator[None]:
    """Turn OpenAI SDK errors into LLMError. Shared with the OpenAI-compatible adapter."""
    try:
        yield
    except openai.AuthenticationError as exc:
        raise LLMError(f"{service} rejected the credentials; {credentials_hint}.") from exc
    except openai.RateLimitError as exc:
        raise LLMError(f"{service} rate limit reached; try again shortly.") from exc
    except openai.APIStatusError as exc:
        raise LLMError(f"{service} error {exc.status_code}: {exc.message}") from exc
    except openai.APIConnectionError as exc:
        raise LLMError(f"Could not reach {service}.") from exc


class AnswerText:
    """Passes on the text of the model's answer as it is written.

    What it writes ahead of a tool call ("I'll open Safari.") comes first and
    looks the same, so only a message the service marks as the final answer is
    passed on. Without a mark nothing is: the caller has the whole reply at the end.
    """

    def __init__(self, on_text: TextSink | None) -> None:
        self._on_text = on_text
        self._answers: set[str] = set()

    def feed(self, event: ResponseStreamEvent | ResponsesServerEvent) -> None:
        if self._on_text is None:
            return
        if event.type == "response.output_item.added":
            if event.item.type == "message" and event.item.phase == "final_answer":
                self._answers.add(event.item.id)
        elif event.type == "response.output_text.delta" and event.item_id in self._answers:
            self._on_text(event.delta)


async def read_stream(
    stream: AsyncIterator[ResponseStreamEvent],
    service: str,
    on_text: TextSink | None,
    *,
    explained: Mapping[str, str] | None = None,
) -> Response:
    """The finished response of a stream, its answer passed on as it arrives.

    A response that stopped early (`response.incomplete`) is returned for the
    caller to map; a failed or broken stream is an LLMError, in the words
    `explained` has for its code. Shared with the ChatGPT-plan adapter.
    """
    answer = AnswerText(on_text)
    async for event in stream:
        answer.feed(event)
        if event.type in ("response.completed", "response.incomplete"):
            return event.response
        if event.type == "response.failed":
            error = event.response.error
            raise LLMError(f"{service} failed: {error.message if error else 'unknown'}")
        if event.type == "error":
            known = (explained or {}).get(event.code or "")
            raise LLMError(known or f"{service} error: {event.message}")
    raise LLMError(f"The {service} reply was cut off; try again.")


class OpenAISession(LLMSession):
    def __init__(
        self,
        provider: OpenAIProvider,
        *,
        system: str,
        tools: list[FunctionToolParam],
        effort: Effort | None = None,
    ) -> None:
        self._provider = provider
        self._effort = effort
        self._system = system
        self._tools = tools
        self._pending: ResponseInputParam = []
        self._previous_id: str | None = None

    def add_user_text(self, text: str, image: ImageInput | None = None) -> None:
        if image is None:
            self._pending.append({"role": "user", "content": text})
            return
        self._pending.append(
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": text},
                    {"type": "input_image", "image_url": image.data_url, "detail": "auto"},
                ],
            }
        )

    def add_tool_outcomes(self, outcomes: Sequence[ToolOutcome]) -> None:
        # The transcript lives on OpenAI's side (previous_response_id), so a
        # step's screenshot stays in it: older ones cannot be dropped here.
        for outcome in outcomes:
            content = f"Error: {outcome.content}" if outcome.is_error else outcome.content
            output: str | ResponseFunctionCallOutputItemListParam = content
            if outcome.image is not None:
                output = [
                    {"type": "input_image", "image_url": outcome.image.data_url, "detail": "auto"},
                    {"type": "input_text", "text": content},
                ]
            self._pending.append(
                {"type": "function_call_output", "call_id": outcome.call_id, "output": output}
            )

    async def complete(self, on_text: TextSink | None = None) -> ModelTurn:
        response = await self._provider.create(
            instructions=self._system,
            input=self._pending,
            tools=self._tools,
            previous_response_id=self._previous_id,
            effort=self._effort,
            on_text=on_text,
        )
        self._previous_id = response.id
        self._pending = []
        return to_model_turn(response)


def to_model_turn(response: Response) -> ModelTurn:
    calls = [
        ToolCall(id=item.call_id, name=item.name, arguments=json.loads(item.arguments or "{}"))
        for item in response.output
        if item.type == "function_call"
    ]
    if calls:
        stop = StopReason.TOOL_USE
    elif response.status == "incomplete":
        reason = response.incomplete_details.reason if response.incomplete_details else None
        stop = StopReason.REFUSAL if reason == "content_filter" else StopReason.MAX_TOKENS
    else:
        stop = StopReason.END
    return ModelTurn(
        text=response.output_text.strip(),
        stop=stop,
        usage=response_usage(response),
        tool_calls=tuple(calls),
    )


def response_usage(response: Response) -> Usage:
    if response.usage is None:
        return Usage()
    cached = response.usage.input_tokens_details.cached_tokens
    return Usage(
        input_tokens=response.usage.input_tokens - cached,
        output_tokens=response.usage.output_tokens,
        cache_read_tokens=cached,
    )


def to_tool_param(spec: ToolSpec) -> FunctionToolParam:
    return {
        "type": "function",
        "name": spec.name,
        "description": spec.description,
        "parameters": spec.input_schema,
        "strict": False,
    }
