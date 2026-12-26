"""Code mode: tools the model finds and calls from code it writes, in a sandbox.

Listing every tool of a big server (GitHub, Jira) in each request makes every
answer slower, a click on the Mac included, and what a tool returns goes
through the model even when it only counts it. So the tools of the servers the
user added are named in the instructions with one line each instead, and
the model calls them from Python with `run_code`: several in one turn, keeping
only what answers the question. This is Cloudflare's Code Mode
(https://blog.cloudflare.com/code-mode/) over the same registry and hub.

It adds no power. Every call the code makes is handed to the agent loop
(`Call`), which puts it through what the model's own calls go through: the
permission level, the user's yes, untrusted content, the trace. Steps on the
Mac and typing for the user can't be called from code: each of those is a turn
of its own, or a `do_steps`, with the helper watching.

Groot's own tools stay listed as they were. Taking them out was measured: it
gains little or nothing (docs/code-mode.md), and a tool that must be looked up
first costs a turn.
"""

import json
import re
from collections.abc import Mapping

from groot.agent.code_run import HANDS_ON, Call, CodeRun, Function, as_functions
from groot.agent.signatures import fields_of, signature
from groot.domain.permissions import Decision, RunState, decide
from groot.domain.text import truncate
from groot.llm.base import ToolOutcome, ToolSpec
from groot.tools.hub import SEPARATOR, RegisteredTool, ToolHub
from groot.tools.sandbox import Sandbox

RUN_CODE = "run_code"
FIND_TOOLS = "find_tools"
CODE_LIMIT = 12_000
# Definitions of added servers smaller than this, in characters, are listed like
# any other: too few to slow anything, and quicker to call.
LISTED_CHARS = 8_000
# How much of the instructions the signatures may take, then the bare names.
SIGNATURE_CHARS = 16_000
NAME_CHARS = 8_000
SUMMARY_CHARS = 100
FOUND = 6

RUN_CODE_SPEC = ToolSpec(
    name=RUN_CODE,
    description=(
        "Run Python that calls tools, and get back the value of its last expression "
        "(and anything printed). The only way to call the tools listed under "
        "<code_tools>; the other tools, except computer and desk, can be called in it "
        "too. Every tool is an async function taking keyword arguments: "
        'rows = await tool_name(state="open"). Do the whole job in one run: loop over '
        "pages, filter, count and join in the code, and end with only what answers the "
        "question. No files, network or packages; asyncio, json, re, math, datetime, "
        "collections and statistics can be imported."
    ),
    input_schema={
        "type": "object",
        "properties": {"code": {"type": "string", "maxLength": CODE_LIMIT}},
        "required": ["code"],
        "additionalProperties": False,
    },
)


def kept_for_code(hub: ToolHub) -> dict[str, RegisteredTool]:
    """The tools called from code rather than listed: those of the servers the
    user added, once there are enough of them to slow every answer."""
    added = {
        tool.spec.name: tool
        for tool in hub.registered()
        if tool.server.added and not tool.internal and tool.permission not in HANDS_ON
    }
    size = sum(
        len(t.spec.name) + len(t.spec.description) + len(json.dumps(t.spec.input_schema))
        for t in added.values()
    )
    return added if size > LISTED_CHARS else {}


class CodeMode:
    def __init__(self, hub: ToolHub, sandbox: Sandbox) -> None:
        self._sandbox = sandbox
        kept = kept_for_code(hub)
        self._servers = sorted({tool.server.name for tool in kept.values()})
        self._callable = as_functions(
            tool
            for tool in hub.registered()
            if not tool.internal and tool.permission not in HANDS_ON
        )
        # Fixed for the life of the service, so what the model is given caches.
        listed = [spec for spec in hub.specs() if spec.name not in kept]
        self.specs: list[ToolSpec] = sorted([*listed, RUN_CODE_SPEC], key=lambda spec: spec.name)
        self.index = _index({n: t for n, t in self._callable.items() if t.spec.name in kept})

    async def run(self, call_id: str, code: str, call: Call) -> ToolOutcome:
        """Run the model's code. Its tool calls go to `call`."""
        if len(code) > CODE_LIMIT:
            return ToolOutcome(call_id, f"Not run: over {CODE_LIMIT} characters.", is_error=True)
        run = CodeRun(call)
        functions: dict[str, Function] = {
            name: run.function(tool) for name, tool in self._callable.items()
        }
        functions[FIND_TOOLS] = self._find
        return (await run.run(self._sandbox, call_id, code, functions)).outcome

    async def _find(self, query: str = "", **_: object) -> str:
        """Full descriptions of the tools that match, best first."""
        words = set(re.findall(r"[a-z0-9]+", str(query).lower()))
        scored = [(_score(tool, words), name) for name, tool in self._callable.items()]
        best = sorted((-score, name) for score, name in scored if score)[:FOUND]
        if not best:
            return f"No tool matches. Servers: {', '.join(self._servers)}."
        return "\n\n".join(described(name, self._callable[name]) for _, name in best)


def _asks_first(tool: RegisteredTool) -> bool:
    return decide(tool.permission, RunState()) is Decision.CONFIRM


def _line(name: str, tool: RegisteredTool) -> str:
    return signature(name, tool.spec.input_schema, tool.output_schema)


def _summary(tool: RegisteredTool) -> str:
    """The first sentence of what the server says a tool does. Without it a model
    takes the name at its word, and searches where it should have listed."""
    text = re.sub(r"[<>\s]+", " ", tool.spec.description).strip()
    return truncate(re.split(r"(?<=[.!?]) ", text, maxsplit=1)[0], SUMMARY_CHARS)


def _index(tools: Mapping[str, RegisteredTool]) -> str:
    """The tools as signatures, or by name alone when there are too many."""
    groups: dict[str, list[str]] = {}
    for name, tool in tools.items():
        wait = "each call waits for the user's yes" if _asks_first(tool) else "run at once"
        groups.setdefault(f"{tool.server.name} ({wait}):", []).append(name)
    signatures = [
        line
        for heading, names in groups.items()
        for line in (heading, *(f"{_line(n, tools[n])}  # {_summary(tools[n])}" for n in names))
    ]
    names_only = [f"{heading} {', '.join(names)}" for heading, names in groups.items()]
    counts = [f"{heading} {len(names)} tools" for heading, names in groups.items()]
    for lines, limit in ((signatures, SIGNATURE_CHARS), (names_only, NAME_CHARS)):
        if len(text := "\n".join(lines)) <= limit:
            return text
    return "\n".join(counts)


def _score(tool: RegisteredTool, words: set[str]) -> int:
    """How well a tool fits what was searched for; its name says the most."""
    name = tool.spec.name.replace(SEPARATOR, "_").lower().split("_")
    about = tool.spec.description.lower()
    return sum(
        3 * any(part.startswith(word) or word.startswith(part) for part in name if part)
        + (word in about)
        for word in words
        if len(word) > 1
    )


def described(name: str, tool: RegisteredTool) -> str:
    """All there is to know to call a tool."""
    lines = [_line(name, tool), tool.spec.description.strip()]
    if _asks_first(tool):
        lines.append("Each call waits for the user's yes.")
    lines += [
        f"- {field}: {about['description']}"
        for field, about in fields_of(tool.spec.input_schema).items()
        if isinstance(about, dict) and about.get("description")
    ]
    return "\n".join(line for line in lines if line)
