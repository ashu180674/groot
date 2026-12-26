"""Provider registry. A new model vendor is a new adapter plus one line here."""

from groot.config import Settings
from groot.errors import ConfigError
from groot.llm.agent_cli import AgentCLI, ClaudeCode, Codex
from groot.llm.anthropic import AnthropicProvider
from groot.llm.base import BaseLLMProvider, StructuredModel
from groot.llm.chatgpt import ChatGPTProvider
from groot.llm.openai import OpenAIProvider
from groot.llm.openai_compatible import OpenAICompatibleProvider

PROVIDERS: dict[str, type[BaseLLMProvider]] = {
    AnthropicProvider.name: AnthropicProvider,
    ChatGPTProvider.name: ChatGPTProvider,
    OpenAIProvider.name: OpenAIProvider,
    OpenAICompatibleProvider.name: OpenAICompatibleProvider,
}
# Coding agents on this machine, which can write Groot's tools but not answer questions.
AGENTS: dict[str, type[AgentCLI]] = {ClaudeCode.name: ClaudeCode, Codex.name: Codex}
# Written by the provider that answers.
SAME = "same"


def build_provider(settings: Settings, name: str | None = None) -> BaseLLMProvider:
    return _provider_class(name or settings.llm_provider)(settings)


def writer_class(settings: Settings) -> type[StructuredModel]:
    """Who writes the tools Groot makes for itself (`tool_writer`)."""
    chosen = settings.tool_writer
    if chosen in AGENTS:
        return AGENTS[chosen]
    return _provider_class(settings.llm_provider if chosen == SAME else chosen)


def writer_model(settings: Settings) -> str:
    """The model they are written with: the one named, else the strongest there is."""
    writer = writer_class(settings)
    named = settings.tool_writer_model or writer.strongest
    if not named and issubclass(writer, BaseLLMProvider):
        named = str(getattr(settings, writer.model_setting))
    return named


def build_writer(settings: Settings, answering: BaseLLMProvider) -> StructuredModel:
    """The model that writes Groot's tools, with an effort of its own. `answering` is
    used again when it is the same provider: its connection and sign-in are shared."""
    writer = writer_class(settings)
    if not issubclass(writer, BaseLLMProvider):
        return AGENTS[settings.tool_writer](settings)
    chosen = settings.model_copy(
        update={
            writer.model_setting: writer_model(settings),
            "effort": settings.tool_writer_effort,
        }
    )
    if answering.name == writer.name:
        return answering.with_settings(chosen)
    return writer(chosen)


def _provider_class(name: str) -> type[BaseLLMProvider]:
    try:
        return PROVIDERS[name]
    except KeyError:
        known = ", ".join(sorted(PROVIDERS))
        raise ConfigError(f"unknown llm provider {name!r}; known: {known}") from None
