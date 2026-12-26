"""A tool Groot made for itself: what it is, and what it must hold to.

It is data, never code of Groot's own: a script that defines `async def main`,
what the script may reach, and what to call it with. The agent loop checks one
before it is tried, and the toolbox server checks it again before it is kept.
"""

import ast
import keyword
import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from groot.domain.redact import holds_secret, is_secret_name
from groot.errors import ToolError

SCRIPT_CHARS = 12_000
PURPOSE_CHARS = 120
MAX_PARAMETERS = 8
MAX_USES = 12
MAX_SITES = 5
MAX_FOLDERS = 5
TEXT_ARGUMENT_CHARS = 2_000
MAIN = "main"
# The server that keeps them, and what the model makes and runs one with.
TOOLBOX = "toolbox"
MAKE_TOOL = "make_tool"
RUN_MADE_TOOL = "run_made_tool"
# Every script can ask what time it is where the user is.
LOCAL_TIME = "local_time"
# What a script may be given beside Groot's tools, and so can't be a tool's name.
GATE_FUNCTIONS = ("fetch", "list_files", "read_file")

NAME = r"^[a-z][a-z0-9_]{2,39}$"
_HOST = re.compile(r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}")
_SECRET_CHARS = 8
_TOP_LEVEL = (
    ast.Import,
    ast.ImportFrom,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Assign,
    ast.AnnAssign,
)

type Scalar = str | bool | int | float
Kind = Literal["str", "int", "float", "bool"]
_KINDS: dict[Kind, tuple[type, ...]] = {
    "str": (str,),
    "int": (int,),
    "float": (float, int),
    "bool": (bool,),
}


class Parameter(BaseModel):
    """One argument of a made tool. Without a default it must be given."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,29}$")
    type: Kind = "str"
    description: str = Field(default="", max_length=200)
    default: Scalar | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if keyword.iskeyword(self.name):
            raise ValueError(f"{self.name!r} is a word of Python's own")
        if self.default is not None and not _is(self.default, self.type):
            raise ValueError(f"the default of {self.name!r} is not {self.type}")
        return self


class ToolPlan(BaseModel):
    """Everything there is to a made tool: what you approve, and what is kept."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=NAME)
    purpose: str = Field(min_length=1, max_length=PURPOSE_CHARS)
    script: str = Field(min_length=1)
    parameters: tuple[Parameter, ...] = Field(default=(), max_length=MAX_PARAMETERS)
    # Exact hosts it may read, and folders it may read files in.
    sites: tuple[str, ...] = Field(default=(), max_length=MAX_SITES)
    folders: tuple[str, ...] = Field(default=(), max_length=MAX_FOLDERS)
    # Groot's own tools it calls, by the names code calls them.
    uses: tuple[str, ...] = Field(default=(), max_length=MAX_USES)
    # Whether one of those changes something, so it can't run on a timer.
    changes: bool = False
    # What it is first run with.
    first_run: dict[str, Scalar] = Field(default_factory=dict)

    @field_validator("purpose")
    @classmethod
    def _one_line(cls, value: str) -> str:
        # It goes into the instructions, where it must not look like part of them.
        return re.sub(r"[<>\s]+", " ", value).strip()

    @field_validator("script")
    @classmethod
    def _short(cls, value: str) -> str:
        if len(value) > SCRIPT_CHARS:
            # Whoever wrote it needs to know how much has to go.
            raise ValueError(f"it is {len(value):,} characters long; {SCRIPT_CHARS:,} is the most")
        return value

    @field_validator("sites")
    @classmethod
    def _exact_hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        hosts = tuple(dict.fromkeys(host.strip().lower() for host in value))
        for host in hosts:
            if not _HOST.fullmatch(host):
                raise ValueError(
                    f"{host!r} is not a website's exact name, such as api.example.com "
                    "(no https://, path, port, * or IP address)"
                )
        return hosts

    @model_validator(mode="after")
    def _check(self) -> Self:
        names = [parameter.name for parameter in self.parameters]
        if len(set(names)) != len(names):
            raise ValueError("two parameters have the same name")
        _check_script(self.script, self.parameters)
        self.arguments(self.first_run)
        return self

    @property
    def has_access(self) -> bool:
        """Whether it reaches anything Groot can't without your yes."""
        return bool(self.sites or self.folders)

    def arguments(self, given: Mapping[str, object]) -> dict[str, Scalar]:
        """The arguments to run it with, defaults filled in. Raises ToolError."""
        known = {parameter.name: parameter for parameter in self.parameters}
        if unknown := sorted(set(given) - set(known)):
            raise ToolError(f"{self.name} has no argument {', '.join(unknown)}")
        chosen: dict[str, Scalar] = {}
        for name, parameter in known.items():
            value = given.get(name)
            if value is None:
                value = parameter.default
            if value is None:
                raise ToolError(f"{self.name} needs {name}")
            if not isinstance(value, str | bool | int | float) or not _is(value, parameter.type):
                raise ToolError(f"{name} must be {parameter.type}")
            if isinstance(value, str) and len(value) > TEXT_ARGUMENT_CHARS:
                raise ToolError(f"{name} may be at most {TEXT_ARGUMENT_CHARS} characters")
            chosen[name] = value
        return chosen

    def signature(self) -> str:
        """How it is called, on one line."""
        parts = [
            f"{p.name}: {p.type}" + ("" if p.default is None else f" = {p.default!r}")
            for p in self.parameters
        ]
        return f"{self.name}({', '.join(parts)})"


def plan_from(fields: Mapping[str, Any]) -> ToolPlan:
    """A plan from what the model wrote. Raises ToolError with what is wrong."""
    try:
        return ToolPlan.model_validate(fields)
    except ValidationError as exc:
        raise ToolError(_told(exc)) from exc


def _told(exc: ValidationError) -> str:
    """What is wrong, without repeating the script back."""
    lines = []
    for error in exc.errors(include_url=False, include_input=False):
        where = ".".join(str(part) for part in error["loc"])
        said = error["msg"].removeprefix("Value error, ")
        lines.append(f"{where}: {said}" if where else said)
    return "; ".join(lines)


def _is(value: Scalar, kind: Kind) -> bool:
    if isinstance(value, bool):
        return kind == "bool"
    # Neither JSON nor a card can show these.
    if isinstance(value, float) and value - value != 0:
        return False
    return isinstance(value, _KINDS[kind])


def _check_script(script: str, parameters: Sequence[Parameter]) -> None:
    try:
        module = ast.parse(script)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise ValueError(f"the script is not Python: {exc}") from exc
    for number, node in enumerate(module.body):
        if number == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # a docstring
        if not isinstance(node, _TOP_LEVEL):
            raise ValueError(
                f"line {node.lineno}: only imports, constants and functions may stand "
                f"outside {MAIN}, which Groot calls itself"
            )
    mains = [n for n in module.body if isinstance(n, ast.AsyncFunctionDef) and n.name == MAIN]
    if len(mains) != 1:
        raise ValueError(f"the script must define `async def {MAIN}(...)` once")
    takes = mains[0].args
    names = [argument.arg for argument in (*takes.args, *takes.kwonlyargs)]
    wanted = [parameter.name for parameter in parameters]
    if takes.posonlyargs or takes.vararg or takes.kwarg or sorted(names) != sorted(wanted):
        raise ValueError(f"{MAIN} must take exactly the parameters: {', '.join(wanted) or 'none'}")
    for line in _secrets(module):
        raise ValueError(
            f"line {line}: it holds what looks like a password or key, which a tool never keeps"
        )


def _secrets(module: ast.Module) -> Iterator[int]:
    """Lines where a secret is written out: by its look, or by the name it is given."""
    for node in ast.walk(module):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and holds_secret(node.value)
        ):
            yield node.lineno
        named: list[tuple[str, ast.expr | None]] = []
        if isinstance(node, ast.Assign):
            named = [(t.id, node.value) for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            named = [(node.target.id, node.value)]
        elif isinstance(node, ast.keyword) and node.arg:
            named = [(node.arg, node.value)]
        elif isinstance(node, ast.Dict):
            named = [
                (key.value, value)
                for key, value in zip(node.keys, node.values, strict=True)
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
            ]
        for name, value in named:
            if (
                is_secret_name(name)
                and isinstance(value, ast.Constant)
                and isinstance(value.value, str)
                and len(value.value) >= _SECRET_CHARS
                and " " not in value.value
            ):
                yield value.lineno
