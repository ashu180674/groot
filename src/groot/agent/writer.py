"""Who writes the script of a made tool: a model of its own, given time to think.

The model that answers is picked to be quick. A tool is written once and used for
months, so it only says what it needs (`make_tool`'s `task`), and the script is written
by the model chosen for that (`tool_writer`), on a higher effort. It is asked with no
tools and returns the whole tool as data, which is then checked and tried like
anything a model writes (agent/made.py). What went wrong goes back to it once or twice.
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from groot.agent.prompt import time_context, tool_writer_prompt
from groot.domain.made import ToolPlan
from groot.errors import ToolError
from groot.llm.base import StructuredModel, Usage

# How often it may write one tool: the first time, and after hearing what was wrong.
WRITINGS = 3

_VALUE = {"anyOf": [{"type": kind} for kind in ("string", "number", "boolean")]}
_TEXTS = {"type": "array", "items": {"type": "string"}}


def _exactly(**properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


# Every field is always there: some providers take no other schema.
SCHEMA = _exactly(
    problem={"type": "string"},
    name={"type": "string"},
    purpose={"type": "string"},
    script={"type": "string"},
    parameters={
        "type": "array",
        "items": _exactly(
            name={"type": "string"},
            type={"type": "string", "enum": ["str", "int", "float", "bool"]},
            description={"type": "string"},
            default={"anyOf": [*_VALUE["anyOf"], {"type": "null"}]},
        ),
    },
    sites=_TEXTS,
    folders=_TEXTS,
    uses=_TEXTS,
    first_run={"type": "array", "items": _exactly(name={"type": "string"}, value=_VALUE)},
)


@dataclass(frozen=True)
class Job:
    """One tool to write. `changing` is the one it replaces, by the same name."""

    task: str
    now: datetime
    taken: tuple[str, ...] = ()
    changing: ToolPlan | None = None
    writings: int = 0
    # The last writing, and what was wrong with it.
    last: dict[str, Any] | None = None
    wrong: str = ""

    def again(self, written: dict[str, Any], wrong: str) -> "Job":
        return replace(self, writings=self.writings + 1, last=written, wrong=wrong)


@dataclass(frozen=True)
class Written:
    reply: dict[str, Any]
    provider: str
    model: str
    usage: Usage
    ms: float

    @property
    def problem(self) -> str:
        """Why it can't be made at all, in the writer's words. Empty when it can."""
        return str(self.reply.get("problem") or "").strip()

    def fields(self) -> dict[str, Any]:
        """The tool as a plan has it (domain/made.py). Raises ToolError."""
        try:
            return {key: value for key, value in self.reply.items() if key != "problem"} | {
                "parameters": [
                    {key: value for key, value in parameter.items() if value is not None}
                    for parameter in self.reply["parameters"]
                ],
                "first_run": {given["name"]: given["value"] for given in self.reply["first_run"]},
            }
        except (KeyError, TypeError, AttributeError) as exc:
            raise ToolError("the reply was not in the form asked for") from exc


class ToolWriter:
    """`model` is asked for when there is something to write: a wrong setting then
    fails that one tool, not the service. `tools` describes Groot's own."""

    def __init__(self, model: Callable[[], StructuredModel], tools: str) -> None:
        self._model = model
        self._system = tool_writer_prompt(tools)

    async def write(self, job: Job) -> Written:
        """Raises LLMError when the model fails, ConfigError when it isn't set up."""
        model = self._model()
        asked: dict[str, Any] = {"now": time_context(job.now), "task": job.task}
        if job.changing is not None:
            asked["change"] = job.changing.model_dump(mode="json")
        elif job.taken:
            asked["names_taken"] = job.taken
        if job.last is not None:
            asked["last_try"] = {"written": job.last, "wrong": job.wrong}
        started = time.monotonic()
        result = await model.complete_structured(
            system=self._system, prompt=json.dumps(asked, ensure_ascii=False), schema=SCHEMA
        )
        ms = (time.monotonic() - started) * 1000
        return Written(result.data, model.name, model.model, result.usage, ms)
