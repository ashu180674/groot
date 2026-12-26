"""Tools Groot makes for itself: written once, checked, kept, and run again by name.

When Groot can't do something with its tools and a short script could, the model
asks for one with `make_tool`, and a model picked for that writes it (agent/writer.py).
It is checked and, when it reaches nothing new, tried once before it is kept; a website
or a folder waits for the user's yes first. From then on any conversation runs it with
`run_made_tool`, and a timer can too.

The script runs in the sandbox of code mode (tools/sandbox.py) and is given only
the tools it said it uses and, for the access the user approved, the gate's three
functions (servers/toolbox/gate.py). Each call it makes goes to the agent loop
(`Call`), like any other. So a made tool can do nothing the model couldn't,
but for reading what was approved for it.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, tzinfo
from enum import Enum, auto
from typing import Any

from groot.agent.code import described
from groot.agent.code_run import HANDS_ON, Call, CodeRun, Function, Ran, as_functions
from groot.agent.signatures import signature
from groot.agent.writer import Job, ToolWriter, Written
from groot.domain.made import (
    GATE_FUNCTIONS,
    LOCAL_TIME,
    MAIN,
    MAKE_TOOL,
    RUN_MADE_TOOL,
    TOOLBOX,
    Scalar,
    ToolPlan,
    plan_from,
)
from groot.domain.permissions import PermissionLevel
from groot.errors import ToolError
from groot.llm.base import StructuredModel, ToolOutcome, ToolSpec
from groot.tools.hub import SEPARATOR, RegisteredTool, ToolHub
from groot.tools.sandbox import Sandbox

SAVE_TOOL = f"{TOOLBOX}{SEPARATOR}save_tool"
SAVE_TOOL_WITH_ACCESS = f"{TOOLBOX}{SEPARATOR}save_tool_with_access"
# Pages and files one run may read.
FETCHES = 20
# How much of the instructions the made tools may take, then their names alone.
INDEX_CHARS = 4_000
# What the writer of a tool may be told: the task, and Groot's tools in full. Past that
# each is one line of code.
TASK_CHARS = 4_000
DESCRIBED_CHARS = 60_000
# What a change gives back while a tool is only being tried.
PRETENDED = "not run while testing"

MAKE_TOOL_SPEC = ToolSpec(
    name=MAKE_TOOL,
    description=(
        "Have a small tool made for what your tools can't do. A Python script is written "
        "for it, checked, run, and kept for next time. It can read public websites (no key "
        "or sign-in) and text files in the user's folders, work things out, and call your "
        "other tools, except computer and desk. With a website or folder it waits for the "
        "user's yes and then runs; without, it runs now. Writing it can take a minute."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "task": {
                "type": "string",
                "maxLength": TASK_CHARS,
                "description": (
                    "All its writer is told: what to find or do, every value, name, website "
                    "and folder the user gave, what to return, and what may differ next time. "
                    "With `change`: what to change, and an error it had, word for word"
                ),
            },
            "change": {
                "type": "string",
                "description": "The name of a made tool to change, instead of making one",
            },
        },
        "required": ["task"],
        "additionalProperties": False,
    },
)

RUN_MADE_TOOL_SPEC = ToolSpec(
    name=RUN_MADE_TOOL,
    description="Run a tool you made (listed under <made_tools>) by its name.",
    input_schema={
        "type": "object",
        "properties": {"name": {"type": "string"}, "arguments": {"type": "object"}},
        "required": ["name"],
        "additionalProperties": False,
    },
)


class Changes(Enum):
    """What becomes of a change a script wants to make."""

    # As when the model asks for it itself: a yes first, where one is needed.
    ASK = auto()
    # It is only being tried: nothing is changed, and the script is told so.
    PRETEND = auto()
    # On a timer nobody is there to say yes.
    REFUSE = auto()


@dataclass(frozen=True)
class Kept:
    """A made tool as the toolbox keeps it."""

    id: str
    on: bool
    plan: ToolPlan


@dataclass(frozen=True)
class Ready:
    """A checked plan, and which of the toolbox's two ways to save it applies."""

    plan: ToolPlan
    tool_id: str | None
    saver: RegisteredTool

    def arguments(self) -> dict[str, object]:
        """What the save is called with: also exactly what the card shows."""
        fields: dict[str, object] = self.plan.model_dump(mode="json")
        if self.saver.spec.name == SAVE_TOOL:
            fields = {k: v for k, v in fields.items() if k not in ("sites", "folders")}
        return fields | ({"tool_id": self.tool_id} if self.tool_id else {})


class MadeTools:
    """`refresh` it before the first conversation and after every change. `writer` is
    the model that writes them, built when one is to be written."""

    specs = (MAKE_TOOL_SPEC, RUN_MADE_TOOL_SPEC)

    def __init__(
        self, hub: ToolHub, sandbox: Sandbox, writer: Callable[[], StructuredModel], tz: tzinfo
    ) -> None:
        self._hub = hub
        self._sandbox = sandbox
        self._tz = tz
        # Never one made tool from another, nor the toolbox's own.
        self._callable = as_functions(
            tool
            for tool in hub.registered()
            if not tool.internal and tool.permission not in HANDS_ON and tool.server.name != TOOLBOX
        )
        self._writer = ToolWriter(writer, _in_full(self._callable))
        self.index = ""

    async def refresh(self) -> None:
        """Reads again which tools there are, for the conversations to come."""
        listed = (await self._ask("made_tools"))["tools"]
        lines = [f"{tool['call']}  # {tool['purpose']}" for tool in listed if tool["on"]]
        text = "\n".join(lines)
        if len(text) > INDEX_CHARS:
            text = ", ".join(tool["name"] for tool in listed if tool["on"])
        self.index = text

    async def find(self, *, name: str = "", tool_id: str = "") -> Kept:
        """Raises ToolError when there is no such tool."""
        found = await self._ask("made_tool", name=name, tool_id=tool_id)
        return Kept(found["id"], found["on"], ToolPlan.model_validate(found["plan"]))

    async def job(self, asked: Mapping[str, Any], now: datetime) -> Job:
        """What the model asked to have made. Raises ToolError."""
        task = str(asked.get("task") or "").strip()
        if not task or len(task) > TASK_CHARS:
            raise ToolError(f"task: say what it should do, in at most {TASK_CHARS} characters")
        if name := str(asked.get("change") or "").strip():
            return Job(task, now, changing=(await self.find(name=name)).plan)
        listed = (await self._ask("made_tools"))["tools"]
        return Job(task, now, taken=tuple(tool["name"] for tool in listed))

    async def write(self, job: Job) -> Written:
        """Raises LLMError or ConfigError when its writer can't."""
        return await self._writer.write(job)

    async def check(self, job: Job, written: Written) -> Ready:
        """What was written, checked by everything but running it. Raises ToolError."""
        fields = written.fields()
        if "changes" in fields:
            raise ToolError("changes: not something you set")
        if job.changing is not None:
            fields["name"] = job.changing.name
        plan = plan_from(fields)
        if unknown := [name for name in plan.uses if name not in self._callable]:
            raise ToolError(
                f"uses: {', '.join(unknown)} can't be called from a script. "
                f"These can: {', '.join(self._callable)}"
            )
        changes = any(
            self._callable[name].permission is not PermissionLevel.READ for name in plan.uses
        )
        # Its folders come back as they are on disk: what the user is shown is what is read.
        checked = await self._ask(
            "check_tool",
            plan=plan.model_copy(update={"changes": changes}).model_dump(mode="json"),
            change=job.changing is not None,
        )
        if (loaded := await self._sandbox.run(plan.script, {})).error is not None:
            raise ToolError(f"The script doesn't load.\n{loaded.error}")
        name = SAVE_TOOL_WITH_ACCESS if checked["with_access"] else SAVE_TOOL
        return Ready(ToolPlan.model_validate(checked["plan"]), checked["tool_id"], self._own(name))

    async def try_out(self, plan: ToolPlan, call_id: str, call: Call) -> Ran:
        """Run a tool that isn't kept yet, as its first run would."""
        return await self._run(plan, None, plan.first_run, call_id, call)

    async def run(
        self, tool: Kept, arguments: Mapping[str, object], call_id: str, call: Call
    ) -> Ran:
        """Run a kept tool. Raises ToolError when it can't be started."""
        if not tool.on:
            raise ToolError(
                f"{tool.plan.name} is turned off: only the user can turn it on, in "
                "Settings, Made by Groot"
            )
        ran = await self._run(tool.plan, tool.id, arguments, call_id, call)
        failed = _kind(ran.outcome.content) if ran.outcome.is_error else ""
        await self._ask("record_run", tool_id=tool.id, error=failed)
        return ran

    async def _run(
        self,
        plan: ToolPlan,
        tool_id: str | None,
        arguments: Mapping[str, object],
        call_id: str,
        call: Call,
    ) -> Ran:
        given = plan.arguments(arguments)
        run = CodeRun(call)
        functions: dict[str, Function] = {LOCAL_TIME: self._local_time}
        for name in plan.uses:
            if (tool := self._callable.get(name)) is None:
                raise ToolError(f"{plan.name} uses {name}, which isn't there now")
            functions[name] = run.function(tool)
        if tool_id is not None:
            for name in (
                *(GATE_FUNCTIONS[:1] if plan.sites else ()),
                *(GATE_FUNCTIONS[1:] if plan.folders else ()),
            ):
                functions[name] = run.function(
                    self._own(f"{TOOLBOX}{SEPARATOR}{name}"),
                    # Which tool asks is said here, where the script can't change it.
                    fixed={"tool_id": tool_id},
                    at_most=FETCHES,
                )
        code = f"{plan.script}\n\nawait {MAIN}({_as_arguments(given)})"
        return await run.run(self._sandbox, call_id, code, functions)

    async def _local_time(self) -> str:
        """The sandbox's own clock is in UTC, and it knows no time zones."""
        return datetime.now(self._tz).isoformat(timespec="seconds")

    def _own(self, name: str) -> RegisteredTool:
        tool = self._hub.lookup(name)
        if tool is None:
            raise ToolError("the toolbox server isn't running")
        return tool

    async def _ask(self, tool: str, **arguments: object) -> dict[str, Any]:
        return await self._hub.call_internal_json(f"{TOOLBOX}{SEPARATOR}{tool}", arguments)


def _in_full(tools: Mapping[str, RegisteredTool]) -> str:
    """Groot's tools for the writer, in full detail while that fits."""
    text = "\n\n".join(described(name, tool) for name, tool in tools.items())
    if len(text) <= DESCRIBED_CHARS:
        return text
    return "\n".join(
        signature(name, tool.spec.input_schema, tool.output_schema) for name, tool in tools.items()
    )


def failed_outcome(call_id: str, exc: ToolError) -> ToolOutcome:
    return ToolOutcome(call_id, str(exc).removeprefix(f"{TOOLBOX}{SEPARATOR}"), is_error=True)


def _as_arguments(given: Mapping[str, Scalar]) -> str:
    # Checked to be plain text, numbers or yes and no: their repr is Python's own way
    # to write them, and can't be anything else.
    return ", ".join(f"{name}={value!r}" for name, value in given.items())


def _kind(content: str) -> str:
    """The kind of failure (`KeyError`), never its message, which can hold what was read."""
    for line in reversed(content.splitlines()):
        name = line.partition(":")[0].strip()
        if name.isidentifier() and name.endswith(("Error", "Exception")):
            return name
    return "Failed"
