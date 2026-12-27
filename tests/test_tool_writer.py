"""Who writes the tools Groot makes: the model chosen for it, or an agent on this machine."""

import asyncio
import json
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from groot.agent.steering import Steering
from groot.agent.writer import SCHEMA
from groot.config import Settings
from groot.errors import ConfigError, LLMError
from groot.llm import agent_cli
from groot.llm.agent_cli import ClaudeCode, Codex
from groot.llm.anthropic import AnthropicProvider
from groot.llm.chatgpt import ChatGPTProvider
from groot.llm.openai_compatible import OpenAICompatibleProvider
from groot.llm.registry import AGENTS, PROVIDERS, SAME, build_writer, writer_model
from groot.settings_catalog import catalog, change, live_suggestions

CLAUDE_REPLY: dict[str, Any] = {
    "type": "result",
    "is_error": False,
    "result": "{}",
    "structured_output": {"script": "x"},
    "usage": {
        "input_tokens": 2,
        "cache_creation_input_tokens": 30,
        "cache_read_input_tokens": 400,
        "output_tokens": 5,
    },
}
CODEX_REPLY: list[dict[str, Any]] = [
    {"type": "thread.started", "thread_id": "t"},
    {"type": "item.completed", "item": {"type": "reasoning", "text": "Hm."}},
    {"type": "item.completed", "item": {"type": "agent_message", "text": '{"script": "x"}'}},
    {
        "type": "turn.completed",
        "usage": {"input_tokens": 90, "cached_input_tokens": 60, "output_tokens": 5},
    },
]


# Which model it is


@pytest.mark.parametrize(
    ("changed", "model"),
    [
        ({}, "gpt-6.3-astra"),
        ({"tool_writer_model": "gpt-6.2-sol"}, "gpt-6.2-sol"),
        ({"tool_writer": "anthropic"}, "claude-opus-5-6"),
        ({"tool_writer": "openai_compatible", "compat_model": "qwen"}, "qwen"),
        ({"tool_writer": "claude_code"}, "opus"),
        ({"tool_writer": "codex", "tool_writer_model": "gpt-6.2-sol"}, "gpt-6.2-sol"),
    ],
)
def test_the_strongest_model_writes_unless_one_is_named(
    settings: Settings, changed: dict[str, str], model: str
) -> None:
    # Arrange
    chosen = settings.model_copy(
        update={"llm_provider": "chatgpt", "chatgpt_model": "gpt-6.1-terra"} | changed
    )

    # Act
    writer = build_writer(chosen, ChatGPTProvider(chosen))

    # Assert
    assert writer.model == writer_model(chosen) == model


def test_the_answering_model_keeps_its_own_model_and_effort(settings: Settings) -> None:
    # Arrange
    chosen = settings.model_copy(update={"llm_provider": "chatgpt", "effort": "low"})
    answering = ChatGPTProvider(chosen)

    # Act
    writer = build_writer(chosen, answering)

    # Assert
    assert isinstance(writer, ChatGPTProvider)
    assert (writer.settings.effort, answering.settings.effort) == ("high", "low")
    assert answering.model == chosen.chatgpt_model != writer.model


def test_one_chatgpt_sign_in_is_shared(settings: Settings) -> None:
    # Arrange
    chosen = settings.model_copy(update={"llm_provider": "chatgpt"})
    answering = ChatGPTProvider(chosen)

    # Act
    writer = build_writer(chosen, answering)

    # Assert
    assert isinstance(writer, ChatGPTProvider)
    assert writer._tokens is answering._tokens


def test_a_writer_that_is_not_set_up_says_so_only_when_asked_for(settings: Settings) -> None:
    # Arrange
    chosen = settings.model_copy(update={"tool_writer": "openai", "openai_model": ""})

    # Act & Assert
    with pytest.raises(ConfigError, match="GROOT_OPENAI_MODEL"):
        build_writer(chosen, AnthropicProvider(chosen))


def test_every_field_is_required_as_strict_schemas_want() -> None:
    # Arrange
    def objects(part: Any) -> Iterator[dict[str, Any]]:
        if isinstance(part, dict):
            if part.get("type") == "object":
                yield part
            for inner in part.values():
                yield from objects(inner)
        elif isinstance(part, list):
            for inner in part:
                yield from objects(inner)

    # Act
    found = list(objects(SCHEMA))

    # Assert
    assert len(found) == 3
    assert all(set(o["required"]) == set(o["properties"]) for o in found)
    assert not any(o["additionalProperties"] for o in found)


# Claude Code and Codex


def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str, code: int = 0) -> Path:
    """An agent that notes how it was run and prints `output`."""
    program = tmp_path / "agent"
    program.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        f"note = pathlib.Path({str(tmp_path / 'note.json')!r})\n"
        "files = {p.name: p.read_text() for p in pathlib.Path().iterdir()}\n"
        "note.write_text(json.dumps({'args': sys.argv[1:], 'prompt': sys.stdin.read(), "
        "'env': sorted(os.environ), 'files': files}))\n"
        f"print({output!r})\n"
        f"sys.exit({code})\n"
    )
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(agent_cli, "find", lambda agent: str(program))
    return tmp_path / "note.json"


@pytest.mark.anyio
async def test_claude_code_writes_with_no_tools_and_none_of_groots_secrets(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    note = installed(tmp_path, monkeypatch, json.dumps(CLAUDE_REPLY))
    monkeypatch.setenv("GROOT_SECRET", "hidden")
    writer = ClaudeCode(settings.model_copy(update={"tool_writer_effort": "max"}))

    # Act
    result = await writer.complete_structured(system="Be good", prompt="Rate?", schema=SCHEMA)

    # Assert
    ran = json.loads(note.read_text())
    args = ran["args"]
    after = {flag: args[args.index(flag) + 1] for flag in ("--tools", "--model", "--effort")}
    assert after == {"--tools": "", "--model": "opus", "--effort": "max"}
    assert json.loads(args[args.index("--json-schema") + 1]) == SCHEMA
    assert "--restricted" in args and "--strict-mcp-config" in args
    assert ran["prompt"] == "Rate?" and "Rate?" not in args
    assert not [name for name in ran["env"] if name.startswith("GROOT_")]
    assert result.data == {"script": "x"}
    used = result.usage
    assert (used.input_tokens, used.cache_read_tokens, used.cache_write_tokens) == (2, 400, 30)


@pytest.mark.anyio
async def test_codex_writes_with_no_shell_and_the_shape_in_a_file(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    note = installed(tmp_path, monkeypatch, "\n".join(map(json.dumps, CODEX_REPLY)))

    # Act
    result = await Codex(settings).complete_structured(system="Be good", prompt="?", schema=SCHEMA)

    # Assert
    ran = json.loads(note.read_text())
    args = ran["args"]
    assert args[args.index("--model") + 1] == "gpt-6.3-astra"
    assert 'model_reasoning_effort="high"' in args
    assert args[args.index("--sandbox") + 1] == "read-only" and "shell_tool" in args
    assert json.loads(ran["files"][args[args.index("--output-schema") + 1]]) == SCHEMA
    assert result.data == {"script": "x"}
    assert (result.usage.input_tokens, result.usage.cache_read_tokens) == (30, 60)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("output", "code", "why"),
    [
        ("Usage limit reached", 1, "within its usage limit, and that it offers opus"),
        ("Usage limit reached", 0, "not in the form asked for"),
        (json.dumps(CLAUDE_REPLY | {"structured_output": None}), 0, "not in the form asked for"),
    ],
)
async def test_an_agent_that_fails_says_what_to_check_and_not_what_it_printed(
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    output: str,
    code: int,
    why: str,
) -> None:
    # Arrange
    installed(tmp_path, monkeypatch, output, code)

    # Act
    with pytest.raises(LLMError) as failed:
        await ClaudeCode(settings).complete_structured(system="", prompt="", schema=SCHEMA)

    # Assert
    assert why in str(failed.value) and "reached" not in str(failed.value)


@pytest.mark.anyio
async def test_an_agent_given_up_on_is_not_left_running() -> None:
    # Arrange
    pids: list[int] = []
    started = asyncio.Event()

    async def work() -> None:
        async with agent_cli.running(["/bin/sleep", "60"]) as process:
            pids.append(process.pid)
            started.set()
            await process.wait()

    steer = Steering()
    racing = asyncio.create_task(steer.race(work()))
    await asyncio.wait_for(started.wait(), 5)

    # Act
    racing.cancel()
    await asyncio.gather(racing, return_exceptions=True)

    # Assert
    with pytest.raises(ProcessLookupError):
        os.kill(pids[0], 0)


# Choosing it in Settings


def rows(settings: Settings, env: Path) -> dict[str, Any]:
    return {entry["name"]: entry for entry in catalog(settings, env)["settings"]}


def test_settings_offers_every_writer_and_its_models(settings: Settings, tmp_path: Path) -> None:
    # Arrange
    chosen = settings.model_copy(update={"tool_writer": "claude_code"})

    # Act
    shown = rows(chosen, tmp_path / ".env")

    # Assert
    assert set(shown["tool_writer"]["choices"]) == {SAME, *AGENTS, *PROVIDERS}
    assert set(shown["tool_writer"]["labels"]) == {SAME, *AGENTS, *PROVIDERS}
    assert shown["tool_writer_model"]["suggestions"] == ["opus", "fable", "sonnet"]
    assert shown["tool_writer_effort"]["value"] == "high"


@pytest.mark.parametrize(
    ("writer", "found", "note"),
    [
        (SAME, None, "Written with gpt-6.3-astra."),
        ("anthropic", None, "Written with claude-opus-5-6."),
        ("codex", "/bin/codex", "Written with gpt-6.3-astra."),
        ("codex", None, "Codex isn't installed on this machine."),
        ("nobody", None, ""),
    ],
)
def test_settings_says_which_model_writes_now(
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    writer: str,
    found: str | None,
    note: str,
) -> None:
    # Arrange
    monkeypatch.setattr(agent_cli, "find", lambda agent: found)
    chosen = settings.model_copy(update={"tool_writer": writer})

    # Act
    shown = rows(chosen, tmp_path / ".env")

    # Assert
    assert shown["tool_writer"]["note"] == note


def test_another_writer_starts_with_its_own_strongest_model(tmp_path: Path) -> None:
    # Arrange
    env = tmp_path / ".env"
    env.write_text("GROOT_TIMEZONE=Asia/Kolkata\nGROOT_TOOL_WRITER_MODEL=opus\n")

    # Act
    change(env, "tool_writer", "codex")

    # Assert
    assert env.read_text() == "GROOT_TIMEZONE=Asia/Kolkata\nGROOT_TOOL_WRITER=codex\n"


@pytest.mark.anyio
async def test_the_model_menu_lists_what_the_writers_account_offers(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async def listed(cls: type, settings: Settings) -> list[str]:
        return ["qwen", "llama"]

    async def nothing(cls: type, settings: Settings) -> list[str]:
        return []

    for provider in PROVIDERS.values():
        monkeypatch.setattr(provider, "list_models", classmethod(nothing))
    monkeypatch.setattr(OpenAICompatibleProvider, "list_models", classmethod(listed))
    monkeypatch.setattr("groot.voice.audio.device_names", lambda kind: [])
    chosen = settings.model_copy(update={"tool_writer": "openai_compatible"})

    # Act
    found = await live_suggestions(chosen)

    # Assert
    assert found["tool_writer_model"] == ["qwen", "llama"]
