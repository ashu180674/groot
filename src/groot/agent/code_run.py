"""One run of code in the sandbox: its tool calls, and what the model is told of it.

Shared by code the model writes for one question (agent/code.py) and the tools
it made to keep (agent/made.py). Every tool call is handed to the agent loop
(`Call`), which puts it through what the model's own calls go through.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field

from groot.agent.signatures import arguments_in_order, shape
from groot.agent.values import encodable, from_json, to_json, to_text
from groot.domain.permissions import PermissionLevel
from groot.errors import ToolError
from groot.llm.base import ToolOutcome
from groot.tools.hub import ADDED_RESULT_LIMIT, RegisteredTool
from groot.tools.sandbox import Sandbox

# Tool calls one run may make: enough to page through a long list.
CALLS = 60
# What one of them may be given, in characters.
ARGUMENT_CHARS = 100_000
# How much of a traceback comes back: a message can hold a whole result.
ERROR_CHARS = 4_000

# Done one at a time with the helper watching, never from code.
HANDS_ON = frozenset({PermissionLevel.LOCAL_CONTROL, PermissionLevel.LOCAL_INPUT})

# Runs one call for the code, through every check: its tool and its arguments.
type Call = Callable[[RegisteredTool, dict[str, object]], Awaitable[ToolOutcome]]
# What the code calls.
type Function = Callable[..., Awaitable[object]]


@dataclass(frozen=True)
class Ran:
    """How a run ended: what the model is told, and the value itself."""

    outcome: ToolOutcome
    value: object = None


@dataclass
class CodeRun:
    """The tool calls of one run: reads side by side, anything else alone and in order."""

    call: Call
    count: int = 0
    # What each tool last returned, for the model to see its shape if the code fails.
    returned: dict[str, object] = field(default_factory=dict)
    # What was changed or proposed, said back whatever the code does with it.
    changed: list[str] = field(default_factory=list)
    # Asked for and not begun.
    waiting: list[str] = field(default_factory=list)
    _reading: set[asyncio.Future[ToolOutcome]] = field(default_factory=set)
    _changing: set[asyncio.Future[ToolOutcome]] = field(default_factory=set)
    _turn: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def run(
        self, sandbox: Sandbox, call_id: str, code: str, functions: Mapping[str, Function]
    ) -> Ran:
        """Runs the code, whose tool calls go to `call`, and says what came of it."""
        try:
            finished = await sandbox.run(code, functions)
            await self.settled()
        finally:
            await self.dropped()
        # What was printed goes last: it is what may be cut off.
        printed = [f"Printed:\n{text}"] if (text := finished.printed.strip()) else []
        error, shown = finished.error, ""
        if error is None and finished.value is not None:
            try:
                shown = to_text(finished.value, ADDED_RESULT_LIMIT)
            except ToolError as exc:
                error = str(exc)
        if error is not None:
            parts = [*self.notes(), error[:ERROR_CHARS], *self.shapes(), *printed]
            return Ran(ToolOutcome(call_id, _short(parts), is_error=True))
        if finished.value is None and not printed:
            shown = "Nothing came back: end with the value you want to see."
        outcome = ToolOutcome(call_id, _short([*self.notes(), shown, *printed]))
        return Ran(outcome, finished.value)

    def function(
        self,
        tool: RegisteredTool,
        *,
        fixed: Mapping[str, object] | None = None,
        at_most: int | None = None,
    ) -> Function:
        """What the code calls `tool` with. `fixed` arguments are Groot's: the code
        neither sees nor changes them. `at_most`: how often it may be called."""
        given = dict(fixed or {})
        order = [n for n in arguments_in_order(tool.spec.input_schema) if n not in given]
        used = 0

        async def answer(*args: object, **kwargs: object) -> object:
            nonlocal used
            used += 1
            if at_most is not None and used > at_most:
                raise ToolError(f"Not run: at most {at_most} calls of {tool.tool_name} in one run.")
            if len(args) > len(order):
                raise ToolError(f"{tool.spec.name} takes {len(order)} arguments")
            if own := sorted(given.keys() & kwargs.keys()):
                raise ToolError(f"{tool.tool_name} has no argument {', '.join(own)}")
            named = dict(zip(order, args, strict=False)) | kwargs
            return await self._answer(tool, named | given)

        return answer

    async def _answer(self, tool: RegisteredTool, arguments: dict[str, object]) -> object:
        self.count += 1
        if self.count > CALLS:
            raise ToolError(f"Not run: at most {CALLS} tool calls in one run.")
        # As plain JSON: what is checked, shown to the user and kept is what is sent.
        given = to_json(arguments, ARGUMENT_CHARS)
        if len(given) > ARGUMENT_CHARS:
            raise ToolError(f"Not run: over {ARGUMENT_CHARS} characters of arguments.")
        arguments = json.loads(given)
        self.waiting.append(tool.spec.name)
        async with self._turn:
            if tool.permission is PermissionLevel.READ:
                self.waiting.remove(tool.spec.name)
                reading = asyncio.ensure_future(self.call(tool, arguments))
                self._reading.add(reading)
                reading.add_done_callback(self._reading.discard)
            else:
                # After what was asked for before it, as the model's own calls are.
                if self._reading:
                    await asyncio.wait(self._reading)
                self.waiting.remove(tool.spec.name)
                changing = asyncio.ensure_future(self._change(tool, arguments))
                self._changing.add(changing)
                changing.add_done_callback(self._changing.discard)
                outcome = await asyncio.shield(changing)
        if tool.permission is PermissionLevel.READ:
            outcome = await reading
        if outcome.is_error:
            raise ToolError(outcome.content)
        value = from_json(outcome.content)
        if tool.permission is PermissionLevel.READ:
            self.returned[tool.spec.name] = value
        return value

    async def _change(self, tool: RegisteredTool, arguments: dict[str, object]) -> ToolOutcome:
        outcome = await self.call(tool, arguments)
        if not outcome.is_error:
            self.changed.append(f"{tool.spec.name}: {outcome.content}")
        return outcome

    async def settled(self) -> None:
        """Once a change has begun it may have happened: it is seen through, and
        said back, even when the code ended without waiting for it."""
        await asyncio.gather(*self._changing, return_exceptions=True)

    async def dropped(self) -> None:
        """Gives up on what is still going on, as when the user says stop."""
        for changing in tuple(self._changing):
            changing.cancel()
        await self.settled()

    def notes(self) -> list[str]:
        lines = ["Changes asked for by the code:", *self.changed] if self.changed else []
        if self.waiting:
            lines.append(f"Not run, the code didn't wait for: {', '.join(self.waiting)}.")
        return lines

    def shapes(self) -> list[str]:
        lines = [f"- {name}: {shape(value)}" for name, value in self.returned.items()]
        return ["What the tools returned:", *lines] if lines else []


def as_functions(tools: Iterable[RegisteredTool]) -> dict[str, RegisteredTool]:
    """Each tool by the name code calls it: MCP allows a `-`, Python doesn't."""
    named: dict[str, RegisteredTool] = {}
    for tool in sorted(tools, key=lambda t: t.spec.name):
        name = plain = tool.spec.name.replace("-", "_")
        number = 2
        while name in named:
            name, number = f"{plain}_{number}", number + 1
        named[name] = tool
    return named


def _short(parts: Iterable[str]) -> str:
    text = encodable("\n".join(part for part in parts if part))
    if len(text) <= ADDED_RESULT_LIMIT:
        return text
    return text[:ADDED_RESULT_LIMIT] + "\n[cut short: return less, such as a count or fewer fields]"
