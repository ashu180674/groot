"""Claude Code and Codex, run from their command lines on the user's own sign-in.

Each run works in an empty folder and is given nothing but what is sent on stdin: no
shell, no files, no settings or plugins of the user's, and none of Groot's environment.
The workspace server starts them on a confirmed job (servers/workspace/agents.py). Here
they are also a model that is asked one thing and answers as JSON, to write the tools
Groot makes for itself (agent/writer.py).
"""

import asyncio
import json
import os
import shutil
import signal
from abc import abstractmethod
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from groot.config import Settings
from groot.errors import LLMError, ToolError
from groot.llm.base import StructuredModel, StructuredResult, Usage

if TYPE_CHECKING:
    from groot.servers.improve.process import Ended

Agent = Literal["claude", "codex"]
REPLY_BYTES = 1_000_000
SCHEMA_FILE = "schema.json"
# What Codex may not do, by its own names for them.
_CODEX_OFF = (
    "shell_tool",
    "shell_snapshot",
    "hooks",
    "multi_agent",
    "multi_agent_v2",
    "view_image",
    "image_generation",
    "browser_use",
    "computer_use",
    "in_app_local_automation",
    "plugins",
    "remote_plugin",
    "apps",
    "skill_mcp_dependency_install",
)


def find(agent: Agent) -> str | None:
    """Where the agent is installed. An app opened at login has a bare PATH."""
    found = shutil.which(agent)
    if not found:
        folders = [Path.home() / ".local" / "bin"]
        if agent == "codex":
            folders.append(Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin"))
        found = shutil.which(agent, path=os.pathsep.join(map(str, folders)))
    return found if found and os.path.isabs(found) else None


def command(
    agent: Agent, system: str, *, web: bool = False, options: Sequence[str] = ()
) -> list[str]:
    """How to run it on what comes on stdin. Raises ToolError when it isn't installed."""
    if agent not in ("claude", "codex"):
        raise ToolError("Unknown agent")
    if (executable := find(agent)) is None:
        raise ToolError(f"Install {agent} on the service PATH and sign in first")
    if agent == "claude":
        return [
            executable,
            "--print",
            "--safe-mode",
            "--restricted",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--permission-mode",
            "dontAsk",
            "--tools",
            "WebSearch" if web else "",
            "--system-prompt",
            system,
            *(["--allowedTools", "WebSearch"] if web else []),
            *options,
        ]
    return [
        executable,
        "--ask-for-approval",
        "never",
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--no-subagents",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        *(flag for feature in _CODEX_OFF for flag in ("--disable", feature)),
        "-c",
        "project_doc_max_bytes=0",
        "-c",
        'web_search="live"' if web else 'web_search="disabled"',
        "-c",
        "developer_instructions=" + json.dumps(system),
        *options,
        "-",
    ]


@asynccontextmanager
async def running(
    args: Sequence[str], files: Mapping[str, str] | None = None
) -> AsyncIterator[asyncio.subprocess.Process]:
    """The agent at work in a folder of its own, holding only `files`. It and all it
    started are gone afterwards, however this ends."""
    with TemporaryDirectory(prefix="groot-run-") as directory:
        for name, text in (files or {}).items():
            (Path(directory) / name).write_text(text)
        env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(Path.home()),
            "LANG": "en_US.UTF-8",
        }
        # Claude Code needs USER to find its existing macOS Keychain login.
        if user := os.environ.get("USER"):
            env["USER"] = user
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=directory,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            yield process
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.communicate()


async def exchange(process: asyncio.subprocess.Process, prompt: bytes, limit: int) -> str:
    """Sends the prompt and returns everything it says. Raises ToolError."""
    assert process.stdin and process.stdout
    process.stdin.write(prompt)
    await process.stdin.drain()
    process.stdin.close()
    output = bytearray()
    while chunk := await process.stdout.read(65536):
        output.extend(chunk)
        if len(output) > limit:
            raise ToolError("Agent report exceeded size limit")
    text = output.decode(errors="replace").replace("\0", "").strip()
    if await process.wait() or not text:
        raise ToolError("Agent failed. Check CLI version, sign-in and usage limits")
    return text


class AgentCLI(StructuredModel):
    """A coding agent asked for one thing, with no tools: its model, on its own plan."""

    agent: ClassVar[Agent]
    label: ClassVar[str]

    def __init__(self, settings: Settings) -> None:
        self._model = settings.tool_writer_model or self.strongest
        self._effort = settings.tool_writer_effort

    @property
    def model(self) -> str:
        return self._model

    @abstractmethod
    def options(self, schema: str) -> list[str]:
        """Its own flags for the model, the effort and the shape of the reply."""

    @abstractmethod
    def read(self, output: str) -> StructuredResult:
        """What it printed, as data. Raises ValueError, KeyError or TypeError."""

    async def complete_structured(
        self, *, system: str, prompt: str, schema: dict[str, Any]
    ) -> StructuredResult:
        shape = json.dumps(schema)
        try:
            args = command(self.agent, system, options=self.options(shape))
            async with running(args, {SCHEMA_FILE: shape}) as process:
                output = await exchange(process, prompt.encode(), REPLY_BYTES)
        except (ToolError, OSError) as exc:
            raise LLMError(
                f"{self.label} could not do it. Check that it is installed, signed in and "
                f"within its usage limit, and that it offers {self.model}."
            ) from exc
        try:
            return self.read(output)
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMError(f"{self.label}'s reply was not in the form asked for.") from exc


class ClaudeCode(AgentCLI):
    name = "claude_code"
    agent = "claude"
    label = "Claude Code"
    # Names Claude Code keeps pointing at the latest of each.
    known_models = ("opus", "fable", "sonnet")
    strongest = "opus"

    def options(self, schema: str) -> list[str]:
        return [
            "--model",
            self.model,
            "--effort",
            self._effort,
            "--output-format",
            "json",
            "--json-schema",
            schema,
        ]

    def read(self, output: str) -> StructuredResult:
        said = json.loads(output)
        used = said["usage"]
        return StructuredResult(
            data=dict(said["structured_output"]),
            usage=Usage(
                input_tokens=used["input_tokens"],
                output_tokens=used["output_tokens"],
                cache_read_tokens=used["cache_read_input_tokens"],
                cache_write_tokens=used["cache_creation_input_tokens"],
            ),
        )


class Codex(AgentCLI):
    name = "codex"
    agent = "codex"
    label = "Codex"
    known_models = ("gpt-6.3-astra", "gpt-6.2-sol")
    strongest = "gpt-6.3-astra"

    def options(self, schema: str) -> list[str]:
        return [
            "--model",
            self.model,
            "-c",
            f"model_reasoning_effort={json.dumps(self._effort)}",
            "--output-schema",
            SCHEMA_FILE,
            "--json",
        ]

    def read(self, output: str) -> StructuredResult:
        """One event a line: the last message is the reply, and the end has the count."""
        events = [json.loads(line) for line in output.splitlines()]
        items = [event["item"] for event in events if event["type"] == "item.completed"]
        replies = [item["text"] for item in items if item["type"] == "agent_message"]
        used = next(event["usage"] for event in events if event["type"] == "turn.completed")
        return StructuredResult(
            data=dict(json.loads(replies.pop())),
            usage=Usage(
                input_tokens=used["input_tokens"] - used["cached_input_tokens"],
                output_tokens=used["output_tokens"],
                cache_read_tokens=used["cached_input_tokens"],
            ),
        )


def _edit_command(model: str, policy: str) -> list[str]:
    if (executable := find("claude")) is None:
        raise ToolError("Install claude on the service PATH and sign in first")
    return [
        executable,
        "--print",
        "--safe-mode",
        "--restricted",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--disable-slash-commands",
        "--permission-mode",
        "acceptEdits",
        "--tools",
        "Read,Edit,Write,Glob,Grep",
        "--output-format",
        "stream-json",
        "--verbose",
        *(["--model", model] if model else []),
        "--system-prompt",
        policy,
    ]


async def edit_copy(
    *,
    model: str,
    policy: str,
    prompt: str,
    sandboxed: bool,
    repo: Path,
    data: Path,
    work: Path,
    log: Path,
    seconds: float,
    heard: Callable[[str], None],
) -> "Ended":
    from groot.servers.improve import process

    args = _edit_command(model, policy)
    if sandboxed:
        args = process.for_agent(args, repo=repo, data=data, work=work)
    # No API key: it uses the sign-in it already has, never a metered key.
    env = {
        name: value
        for name in ("PATH", "HOME", "USER", "TMPDIR")
        if (value := os.environ.get(name))
    }
    return await process.run(
        args,
        cwd=work,
        env={**env, "LANG": "en_US.UTF-8"},
        log=log,
        seconds=seconds,
        stdin=prompt,
        on_line=heard,
    )
