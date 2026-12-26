"""Claude adapter. The only module that imports the Anthropic SDK."""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import anthropic
from anthropic.types.beta import (
    BetaContextManagementConfigParam,
    BetaImageBlockParam,
    BetaMessage,
    BetaMessageParam,
    BetaOutputConfigParam,
    BetaTextBlockParam,
    BetaToolParam,
    BetaToolResultBlockParam,
)

from groot.config import Effort, Settings
from groot.errors import LLMError
from groot.llm.base import (
    SCREENSHOT_LIMIT,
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

MAX_TOKENS = 16_000

# Server-side fallback: if the model declines for policy reasons, the API
# re-runs the request on a fallback model inside the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Clears old step screenshots on the API's side. Editing an earlier tool result
# here would invalidate the thinking blocks of every later turn (and can be
# refused); the API's own clearing does not count as an edit.
CONTEXT_EDITING_BETA = "context-management-2025-06-27"

_STOP_REASONS = {
    "end_turn": StopReason.END,
    "stop_sequence": StopReason.END,
    "tool_use": StopReason.TOOL_USE,
    "max_tokens": StopReason.MAX_TOKENS,
    "refusal": StopReason.REFUSAL,
}


@contextmanager
def mapped_errors() -> Iterator[None]:
    """Turn every SDK failure into LLMError."""
    try:
        yield
    except anthropic.AuthenticationError as exc:
        raise LLMError("Anthropic rejected the credentials; run `ant auth login`.") from exc
    except anthropic.RateLimitError as exc:
        raise LLMError("Anthropic rate limit reached; try again shortly.") from exc
    except anthropic.APIStatusError as exc:
        raise LLMError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise LLMError("Could not reach the Anthropic API.") from exc
    except anthropic.CredentialsError as exc:
        raise LLMError(f"Anthropic credentials are unusable: {exc}") from exc
    except TypeError as exc:
        # The SDK signals "no credentials configured" with a TypeError.
        if "authentication method" not in str(exc):
            raise
        raise LLMError(
            "No Anthropic credentials found; run `ant auth login` or set ANTHROPIC_API_KEY."
        ) from exc


class AnthropicProvider(BaseLLMProvider):
    name = "anthropic"
    model_setting = "anthropic_model"
    known_models = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2")
    strongest = "claude-opus-5-6"

    @classmethod
    async def list_models(cls, settings: Settings) -> list[str]:
        """Every model the account can use, newest first, as the Models API lists them."""
        with mapped_errors():
            async with anthropic.AsyncAnthropic() as client:
                return [model.id async for model in client.models.list()]

    def __init__(self, settings: Settings, client: anthropic.AsyncAnthropic | None = None) -> None:
        super().__init__(settings)
        self._client = client

    @property
    def model(self) -> str:
        return self.settings.anthropic_model

    def client(self) -> anthropic.AsyncAnthropic:
        """One client for the process, so connections are reused across requests.

        Built on first use, so a credential problem surfaces as an error on the
        request rather than stopping the service from starting. Credentials
        resolve from ANTHROPIC_API_KEY or an `ant auth login` profile.
        """
        if self._client is None:
            self._client = anthropic.AsyncAnthropic()
        return self._client

    def open_session(
        self, *, system: str, tools: Sequence[ToolSpec], effort: Effort | None = None
    ) -> LLMSession:
        return AnthropicSession(
            self,
            system=system,
            tools=[_to_tool_param(t) for t in tools],
            context_management=_clear_old_steps(tools),
            effort=effort,
        )

    async def complete_structured(
        self, *, system: str, prompt: str, schema: dict[str, Any]
    ) -> StructuredResult:
        response = await self.create(
            system=_system_blocks(system),
            messages=[{"role": "user", "content": prompt}],
            tools=[],
            output_config={
                "effort": self.settings.effort,
                "format": {"type": "json_schema", "schema": schema},
            },
        )
        if response.stop_reason == "refusal":
            raise LLMError("The model declined to answer.")
        text = "".join(b.text for b in response.content if b.type == "text")
        try:
            data: dict[str, Any] = json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMError("The model's structured reply was not valid JSON.") from exc
        return StructuredResult(data=data, usage=_usage(response))

    async def create(
        self,
        *,
        system: list[BetaTextBlockParam],
        messages: list[BetaMessageParam],
        tools: list[BetaToolParam],
        output_config: BetaOutputConfigParam,
        context_management: BetaContextManagementConfigParam | None = None,
    ) -> BetaMessage:
        """Send one Messages request, translating every SDK failure into LLMError."""
        betas = [FALLBACK_BETA]
        if context_management is not None:
            betas.append(CONTEXT_EDITING_BETA)
        with mapped_errors():
            return await self.client().beta.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=system,
                # Caches the growing transcript between rounds of one run.
                cache_control={"type": "ephemeral"},
                tools=tools,
                messages=messages,
                output_config=output_config,
                context_management=anthropic.omit
                if context_management is None
                else context_management,
                betas=betas,
                fallbacks="default",
            )


class AnthropicSession(LLMSession):
    """The transcript only ever grows: the API clears old step screenshots itself."""

    def __init__(
        self,
        provider: AnthropicProvider,
        *,
        system: str,
        tools: list[BetaToolParam],
        context_management: BetaContextManagementConfigParam | None = None,
        effort: Effort | None = None,
    ) -> None:
        self._provider = provider
        self._system = _system_blocks(system)
        self._tools = tools
        self._context_management = context_management
        self._output_config: BetaOutputConfigParam = {"effort": effort or provider.settings.effort}
        self._messages: list[BetaMessageParam] = []

    def add_user_text(self, text: str, image: ImageInput | None = None) -> None:
        if image is None:
            self._messages.append({"role": "user", "content": text})
            return
        self._messages.append(
            {"role": "user", "content": [_image_block(image), {"type": "text", "text": text}]}
        )

    def add_tool_outcomes(self, outcomes: Sequence[ToolOutcome]) -> None:
        # All results for one assistant turn go back in a single user message.
        self._messages.append({"role": "user", "content": [_tool_result(o) for o in outcomes]})

    async def complete(self, on_text: TextSink | None = None) -> ModelTurn:
        response = await self._provider.create(
            system=self._system,
            messages=self._messages,
            tools=self._tools,
            output_config=self._output_config,
            context_management=self._context_management,
        )
        # Append the reply unchanged: thinking blocks must be replayed as-is.
        self._messages.append({"role": "assistant", "content": response.content})
        return to_model_turn(response)


def to_model_turn(response: BetaMessage) -> ModelTurn:
    text_parts: list[str] = []
    calls: list[ToolCall] = []
    for block in response.content:
        if block.type == "text":
            text_parts.append(block.text)
        elif block.type == "tool_use":
            calls.append(ToolCall(id=block.id, name=block.name, arguments=dict(block.input)))
    return ModelTurn(
        text="".join(text_parts).strip(),
        stop=_STOP_REASONS.get(response.stop_reason or "", StopReason.OTHER),
        usage=_usage(response),
        tool_calls=tuple(calls),
    )


def _usage(response: BetaMessage) -> Usage:
    usage = response.usage
    return Usage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_input_tokens or 0,
        cache_write_tokens=usage.cache_creation_input_tokens or 0,
    )


def _tool_result(outcome: ToolOutcome) -> BetaToolResultBlockParam:
    if outcome.image is None:
        return {
            "type": "tool_result",
            "tool_use_id": outcome.call_id,
            "content": outcome.content,
            "is_error": outcome.is_error,
        }
    return {
        "type": "tool_result",
        "tool_use_id": outcome.call_id,
        "content": [_image_block(outcome.image), {"type": "text", "text": outcome.content}],
        "is_error": outcome.is_error,
    }


def _clear_old_steps(tools: Sequence[ToolSpec]) -> BetaContextManagementConfigParam | None:
    """The screenshot window (SCREENSHOT_LIMIT, SCREENSHOTS_KEPT), applied by the API.

    Only Mac steps are cleared: other tools' results, such as calendar lookups,
    stay for follow-up questions. None when the session has no Mac steps.
    """
    if not any(t.mac_step for t in tools):
        return None
    return {
        "edits": [
            {
                "type": "clear_tool_uses_20250919",
                "trigger": {"type": "tool_uses", "value": SCREENSHOT_LIMIT},
                "keep": {"type": "tool_uses", "value": SCREENSHOTS_KEPT},
                "exclude_tools": sorted(t.name for t in tools if not t.mac_step),
            }
        ]
    }


def _image_block(image: ImageInput) -> BetaImageBlockParam:
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": image.media_type, "data": image.data_base64},
    }


def _system_blocks(system: str) -> list[BetaTextBlockParam]:
    # The system block is identical across requests, so it is cached on its own.
    return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]


def _to_tool_param(spec: ToolSpec) -> BetaToolParam:
    return {"name": spec.name, "description": spec.description, "input_schema": spec.input_schema}
