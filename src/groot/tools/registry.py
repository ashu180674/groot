"""The server registry: which MCP servers the agent may use, and with what power.

There is one way to give Groot a capability: an entry in the registry. Groot's
own servers are entries in `config/servers.toml`, shipped with it. Servers you
add (Jira, Slack, GitHub, anything that speaks MCP) are entries in your own
`servers.toml` in the data directory, written by Settings → MCP Servers or
`groot mcp`. Both files share one schema and one loader, and the agent loop
never changes.

Some of Groot's own entries are `behind` another server: Google Calendar and
Gmail are reached only by the rules server, which filters what they return.
The hub never connects to them and the model never sees their tools; they are
listed, signed in to and turned on or off like any other server.

A server you add can only run a command or reach a web address, its results
always count as other people's text, and its tools can only be `read` (runs at
once) or a write you confirm first. Every tool you have not marked starts as
`irreversible_write`: shown in full, run only after you say yes.
"""

import json
import re
import sys
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from groot.config import LOOPBACK_HOSTS
from groot.domain.permissions import PermissionLevel
from groot.errors import ConfigError

SERVER_NAME = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
# Environment variable and HTTP header names a server you add may be given.
SECRET_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")

# The levels a server you add may use, and where its unmarked tools start.
ADDED_LEVELS = frozenset(
    {
        PermissionLevel.READ,
        PermissionLevel.REVERSIBLE_WRITE,
        PermissionLevel.IRREVERSIBLE_WRITE,
    }
)
ADDED_DEFAULT = PermissionLevel.IRREVERSIBLE_WRITE
# The only addresses a server you add may send your Google sign-in to.
GOOGLE_FILE_HOSTS = frozenset(
    {"drivemcp.googleapis.com", "docsmcp.googleapis.com", "sheetsmcp.googleapis.com"}
)
# A briefing is a short text on a phone: a server fills only so much of it.
MAX_BRIEFING_ENTRIES = 5

_HEADER = """\
# Your MCP servers, written by Groot (Settings → MCP Servers, or `groot mcp`).
# It holds tokens: keep it private. Groot's own servers are in config/servers.toml.
"""


class BriefingEntry(BaseModel):
    """One thing the morning briefing asks a server you added: which tool, with what."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1, max_length=60)
    tool: str
    arguments: dict[str, str | bool | int | float] = Field(default_factory=dict)


class ServerSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    # Exactly one way to reach the server.
    module: str | None = None  # a first-party server, run as `python -m <module>`
    command: str | None = None  # any stdio server
    args: tuple[str, ...] = ()
    url: str | None = None  # a Streamable HTTP server

    # Given to a stdio server as environment variables (tokens included).
    env: dict[str, str] = Field(default_factory=dict)
    # Sent with every request to a web address server, such as Authorization.
    headers: dict[str, str] = Field(default_factory=dict)
    permission: PermissionLevel = PermissionLevel.READ
    tool_permissions: dict[str, PermissionLevel] = Field(default_factory=dict)
    default_off: bool = False
    # True when results can carry text written by other people (mail, invites).
    untrusted_content: bool = False
    # The same for single tools of a server whose other results are Groot's own.
    untrusted_tools: tuple[str, ...] = ()
    # Once a run has read untrusted content, changes need the user's own words
    # or their yes.
    asked_only: bool = False
    # Once a run has read untrusted content, every change needs the user's yes.
    confirm_after_untrusted: bool = False
    # Tools Groot's own jobs may call but the model is never offered.
    internal_tools: tuple[str, ...] = ()
    # Tools that ask the user for a yes: a reply after one is always spoken.
    approval_tools: tuple[str, ...] = ()
    # Reached only by this other Groot server, never by the hub or the model.
    behind: str | None = None
    # Where a web address server's token comes from: a Google sign-in (Groot's own
    # for calendar and mail, another for Drive, Docs and Sheets if you add them), or
    # a browser sign-in to the server itself (`tools/oauth.py`), for yours too.
    auth: Literal["google", "oauth"] | None = None
    # Cannot be turned off: the server it sits behind needs it.
    required: bool = False
    # Added by you rather than shipped with Groot.
    added: bool = False
    # What the morning briefing asks this server, if you added it.
    briefing: tuple[BriefingEntry, ...] = Field(default=(), max_length=MAX_BRIEFING_ENTRIES)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not SERVER_NAME.match(self.name):
            raise ValueError(
                f"server name {self.name!r} must be lowercase letters, digits or _, max 24 chars"
            )
        targets = [t for t in (self.module, self.command, self.url) if t]
        if len(targets) != 1:
            raise ValueError(f"server {self.name!r} needs exactly one of module, command or url")
        if self.args and not self.command:
            raise ValueError(f"server {self.name!r}: args only apply to command")
        if self.headers and not self.url:
            raise ValueError(f"server {self.name!r}: headers only apply to url")
        if self.env and self.url:
            raise ValueError(f"server {self.name!r}: env only applies to module or command")
        if not all(SECRET_NAME.match(k) for k in (*self.env, *self.headers)):
            raise ValueError(f"server {self.name!r}: bad env or header name")
        if self.url:
            _check_url(self.name, self.url)
        if self.auth and not self.url:
            raise ValueError(f"server {self.name!r}: auth only applies to url")
        if self.behind == self.name:
            raise ValueError(f"server {self.name!r} cannot sit behind itself")
        if self.added:
            self._check_added()
        elif self.briefing:
            raise ValueError(f"server {self.name!r}: only a server you add has briefing entries")
        return self

    def _check_added(self) -> None:
        if self.module:
            raise ValueError(f"server {self.name!r}: a server you add runs a command or a url")
        levels = {self.permission, *self.tool_permissions.values()}
        if not levels <= ADDED_LEVELS:
            raise ValueError(
                f"server {self.name!r}: a server you add can only use read, "
                "reversible_write or irreversible_write"
            )
        if self.auth == "google" and urlsplit(self.url or "").hostname not in GOOGLE_FILE_HOSTS:
            raise ValueError(
                f"server {self.name!r}: only Google's Drive, Docs and Sheets servers "
                "get the Google sign-in"
            )
        if not self.untrusted_content:
            raise ValueError(f"server {self.name!r}: a server you add is always untrusted")
        if (
            self.internal_tools
            or self.asked_only
            or self.confirm_after_untrusted
            or self.untrusted_tools
            or self.approval_tools
            or self.behind
            or self.required
        ):
            raise ValueError(f"server {self.name!r}: only Groot's own servers set those options")

    def permission_for(self, tool_name: str) -> PermissionLevel:
        return self.tool_permissions.get(tool_name, self.permission)

    def untrusted(self, tool_name: str) -> bool:
        """Whether what this tool returns may be other people's text."""
        return self.untrusted_content or tool_name in self.untrusted_tools

    def stdio_command(self) -> tuple[str, list[str]] | None:
        if self.module:
            return sys.executable, ["-m", self.module]
        if self.command:
            return self.command, list(self.args)
        return None

    def target(self) -> str:
        """Where the server is, in words, without its secrets."""
        if self.url:
            parts = urlsplit(self.url)
            return f"{parts.scheme}://{parts.hostname}{parts.path}"
        if self.module:
            return f"python -m {self.module}"
        return " ".join([self.command or "", *self.args])


def _check_url(name: str, url: str) -> None:
    # Tokens travel with every request: https, or http only to this machine.
    parts = urlsplit(url)
    if parts.username or parts.password:
        raise ValueError(f"server {name!r}: put credentials in a header, not the url")
    if parts.scheme == "https" and parts.hostname:
        return
    if parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS:
        return
    raise ValueError(f"server {name!r}: url must be https, or http to this machine")


@dataclass(frozen=True)
class Registry:
    """Groot's own servers, the ones you added, and which of either you turned off."""

    builtin: tuple[ServerSpec, ...]
    added: tuple[ServerSpec, ...] = ()
    disabled: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        fronts = {s.name for s in self.builtin if s.behind is None}
        for spec in self.builtin:
            if spec.behind is not None and spec.behind not in fronts:
                raise ConfigError(f"server {spec.name!r} sits behind unknown {spec.behind!r}")

    def active(self) -> list[ServerSpec]:
        """The servers the hub connects to: on, and not behind another server."""
        return [s for s in self._on() if s.behind is None]

    def behind_server(self, name: str) -> dict[str, ServerSpec]:
        """The servers that are on and reached only by server `name`, by name."""
        return {s.name: s for s in self._on() if s.behind == name}

    def _on(self) -> list[ServerSpec]:
        return [s for s in (*self.builtin, *self.added) if s.name not in self.disabled]

    def find(self, name: str) -> ServerSpec | None:
        return next((s for s in (*self.builtin, *self.added) if s.name == name), None)

    def with_added(self, spec: ServerSpec) -> "Registry":
        """Adds a server, or replaces your server of the same name."""
        builtin = self.find(spec.name)
        if builtin is not None and not builtin.added:
            raise ConfigError(f"{spec.name!r} is one of Groot's own servers; pick another name")
        added = (*(s for s in self.added if s.name != spec.name), spec)
        return Registry(self.builtin, added, self.disabled)

    def without(self, name: str) -> "Registry":
        spec = self.find(name)
        if spec is None:
            raise ConfigError(f"no server named {name!r}")
        if not spec.added:
            raise ConfigError(f"{name!r} is one of Groot's own servers: turn it off instead")
        added = tuple(s for s in self.added if s.name != name)
        return Registry(self.builtin, added, self.disabled - {name})

    def turned(self, name: str, *, on: bool) -> "Registry":
        spec = self.find(name)
        if spec is None:
            raise ConfigError(f"no server named {name!r}")
        if spec.required and not on:
            raise ConfigError(f"{name!r} is needed by {spec.behind or 'Groot'} and stays on")
        disabled = self.disabled - {name} if on else self.disabled | {name}
        return Registry(self.builtin, self.added, disabled)


def load_servers(path: Path, *, added: bool = False) -> list[ServerSpec]:
    raw = _read(path)
    specs: list[ServerSpec] = []
    for name, entry in raw.get("servers", {}).items():
        if added:
            entry = {"permission": ADDED_DEFAULT, "untrusted_content": True, **entry, "added": True}
        try:
            specs.append(ServerSpec(name=name, **entry))
        except (ValidationError, TypeError) as exc:
            raise ConfigError(f"{path}: server {name!r}: {exc}") from exc
    return specs


def load_registry(builtin_path: Path, added_path: Path) -> Registry:
    """Groot's own servers, then yours from `added_path` if it exists."""
    builtin = load_servers(builtin_path)
    defaults = {s.name for s in builtin if s.default_off}
    if not added_path.exists():
        return Registry(tuple(builtin), disabled=frozenset(defaults))
    added = load_servers(added_path, added=True)
    taken = {s.name for s in builtin}
    for spec in added:
        if spec.name in taken:
            raise ConfigError(f"{added_path}: {spec.name!r} is one of Groot's own servers")
    raw = _read(added_path)
    enabled = raw.get("enabled", [])
    if not isinstance(enabled, list) or not all(isinstance(n, str) for n in enabled):
        raise ConfigError(f"{added_path}: enabled must be a list of server names")
    disabled = raw.get("disabled", [])
    if not isinstance(disabled, list) or not all(isinstance(n, str) for n in disabled):
        raise ConfigError(f"{added_path}: disabled must be a list of server names")
    return Registry(tuple(builtin), tuple(added), frozenset(disabled) | (defaults - set(enabled)))


def save_registry(registry: Registry, added_path: Path) -> None:
    """Writes your servers and what is off, owner-only, checked before replacing the file."""
    added_path.parent.mkdir(parents=True, exist_ok=True)
    enabled = sorted(
        s.name for s in registry.builtin if s.default_off and s.name not in registry.disabled
    )
    text = _HEADER + f"enabled = {_value(enabled)}\n" + _toml(registry.added, registry.disabled)
    with NamedTemporaryFile(mode="w", dir=added_path.parent, delete_on_close=False) as file:
        file.write(text)
        file.close()
        candidate = Path(file.name)
        load_servers(candidate, added=True)
        candidate.replace(added_path)


def _read(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise ConfigError(f"server registry not found: {path}") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def _toml(added: Iterable[ServerSpec], disabled: Iterable[str]) -> str:
    lines = [f"disabled = {_value(sorted(disabled))}"]
    for spec in added:
        lines += ["", f"[servers.{spec.name}]"]
        fields: dict[str, object] = {
            "command": spec.command,
            "args": list(spec.args),
            "url": spec.url,
            "env": spec.env,
            "headers": spec.headers,
            "auth": spec.auth,
            "permission": spec.permission.value,
            "tool_permissions": {k: v.value for k, v in sorted(spec.tool_permissions.items())},
            "briefing": [entry.model_dump() for entry in spec.briefing],
        }
        lines += [f"{key} = {_value(value)}" for key, value in fields.items() if value]
    return "\n".join(lines) + "\n"


def _value(value: object) -> str:
    """A TOML value: JSON's strings, numbers, true and false are valid TOML."""
    if isinstance(value, str | bool | int | float):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    if isinstance(value, Mapping):
        return "{ " + ", ".join(f"{_value(k)} = {_value(v)}" for k, v in value.items()) + " }"
    raise ConfigError(f"cannot write {type(value).__name__} to the registry")
