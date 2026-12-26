"""Managing the registry: what `groot mcp` and Settings → MCP Servers both use.

Every change goes through here, so the CLI and the Mac helper add, edit, test
and turn off servers the same way. Secret values (env and headers) go in and
are never read back: a listing shows only their names.
"""

import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from groot.config import REPO_ROOT
from groot.domain.permissions import PermissionLevel
from groot.errors import ConfigError
from groot.tools import oauth
from groot.tools.connect import client_target
from groot.tools.hub import GoogleSigner, ToolHub
from groot.tools.registry import (
    ADDED_DEFAULT,
    ADDED_LEVELS,
    MAX_BRIEFING_ENTRIES,
    BriefingEntry,
    Registry,
    ServerSpec,
)

PRESETS_PATH = REPO_ROOT / "config" / "mcp_presets.toml"


class Draft(BaseModel):
    """A server you add or edit, as the form or `groot mcp save` sends it.

    A secret whose value is None keeps the value already saved under that
    name; a name left out is removed.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    url: str | None = None
    env: dict[str, str | None] = Field(default_factory=dict)
    headers: dict[str, str | None] = Field(default_factory=dict)
    # Signs in through the browser (a web address only): `groot mcp login`.
    auth: Literal["oauth", "google"] | None = None


class Preset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    title: str
    about: str
    docs: str
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    url: str | None = None
    env: list[str] = Field(default_factory=list)
    headers: list[str] = Field(default_factory=list)
    hints: dict[str, str] = Field(default_factory=dict)
    auth: Literal["oauth", "google"] | None = None
    # The levels its tools start with, checked against the server's own documents.
    tool_permissions: dict[str, PermissionLevel] = Field(default_factory=dict)
    # Presets added together with this one.
    also: list[str] = Field(default_factory=list)


def listing(
    registry: Registry,
    *,
    google_signed_in: bool = False,
    auth_dir: Path | None = None,
    google_files: Callable[[ServerSpec], bool] | None = None,
) -> list[dict[str, Any]]:
    """Every server, Groot's own first, with secret names but never their values.

    `signed_in` is set only for a server whose token comes from a sign-in;
    `google_files` tells it for the Google servers you added.
    """

    def signed_in(spec: ServerSpec) -> bool | None:
        if spec.auth == "google":
            if spec.added:
                return google_files is not None and google_files(spec)
            return google_signed_in
        if spec.auth == "oauth":
            return auth_dir is not None and oauth.signed_in(auth_dir, spec)
        return None

    return [
        {
            "name": spec.name,
            "added": spec.added,
            "enabled": spec.name not in registry.disabled,
            "behind": spec.behind,
            "required": spec.required,
            "auth": spec.auth,
            "signed_in": signed_in(spec),
            "kind": "url" if spec.url else "command",
            "target": spec.target(),
            "command": spec.command,
            "args": list(spec.args),
            "url": spec.url,
            "env": sorted(spec.env),
            "headers": sorted(spec.headers),
            "permission": spec.permission.value,
            "tool_permissions": {k: v.value for k, v in sorted(spec.tool_permissions.items())},
            "briefing": [entry.model_dump() for entry in spec.briefing],
        }
        for spec in (*registry.builtin, *registry.added)
    ]


def save(registry: Registry, draft: Draft) -> Registry:
    """Adds your server, or edits it keeping its tool levels, briefing entries and
    unchanged secrets."""
    old = registry.find(draft.name)
    if old is not None and not old.added:
        raise ConfigError(f"{draft.name!r} is one of Groot's own servers; pick another name")
    try:
        spec = ServerSpec(
            name=draft.name,
            command=(draft.command or "").strip() or None,
            args=tuple(draft.args),
            url=(draft.url or "").strip() or None,
            env=_secrets(draft.env, old.env if old else {}),
            headers=_secrets(draft.headers, old.headers if old else {}),
            auth=draft.auth,
            permission=old.permission if old else ADDED_DEFAULT,
            tool_permissions=dict(old.tool_permissions) if old else {},
            briefing=old.briefing if old else (),
            untrusted_content=True,
            added=True,
        )
    except ValidationError as exc:
        raise ConfigError(_first_error(exc)) from None
    return registry.with_added(spec)


def connect(registry: Registry, name: str) -> Registry:
    """Adds a preset that needs nothing filled in, and those that go with it.
    One you already have stays as you set it."""
    presets = {preset.name: preset for preset in load_presets()}
    if name not in presets:
        raise ConfigError(f"no preset named {name!r}")
    for wanted in (name, *presets[name].also):
        preset = presets[wanted]
        if preset.env or preset.headers:
            raise ConfigError(f"{wanted!r} needs its tokens: use `groot mcp add`")
        if registry.find(wanted) is not None:
            continue
        draft = Draft(
            name=wanted,
            command=preset.command,
            args=preset.args,
            url=preset.url,
            auth=preset.auth,
        )
        registry = save(registry, draft)
        for tool, level in preset.tool_permissions.items():
            registry = set_level(registry, wanted, tool, level)
    return registry


def forget_sign_in(auth_dir: Path, name: str) -> None:
    """The browser sign-in goes with a server you removed, or whose address changed."""
    oauth.sign_out(auth_dir, name)


def set_level(registry: Registry, name: str, tool: str, level: str) -> Registry:
    """Sets one tool's level on your server; `default` returns it to asking first."""
    spec = _yours(registry, name, "its levels are in servers.toml")
    levels = dict(spec.tool_permissions)
    if level == "default":
        levels.pop(tool, None)
    else:
        try:
            chosen = PermissionLevel(level)
        except ValueError:
            raise ConfigError(f"unknown level {level!r}") from None
        if chosen not in ADDED_LEVELS:
            raise ConfigError("choose read, reversible_write, irreversible_write or default")
        levels[tool] = chosen
    return registry.with_added(spec.model_copy(update={"tool_permissions": levels}))


def brief(registry: Registry, name: str, entry: BriefingEntry) -> Registry:
    """Has the morning briefing ask your server something, replacing the entry
    with the same title. The tool must be one you marked `read`: a briefing is
    written while nobody is there to confirm anything."""
    spec = _yours(registry, name, "the briefing asks those by itself")
    if spec.permission_for(entry.tool) is not PermissionLevel.READ:
        raise ConfigError(
            f"mark it as only reading first: groot mcp level {name} {entry.tool} read"
        )
    kept = [e for e in spec.briefing if e.title != entry.title]
    if len(kept) == MAX_BRIEFING_ENTRIES:
        raise ConfigError(f"a server has at most {MAX_BRIEFING_ENTRIES} briefing entries")
    return registry.with_added(spec.model_copy(update={"briefing": (*kept, entry)}))


def unbrief(registry: Registry, name: str, title: str) -> Registry:
    """Takes one entry of your server out of the morning briefing."""
    spec = _yours(registry, name, "the briefing asks those by itself")
    kept = tuple(e for e in spec.briefing if e.title != title)
    if len(kept) == len(spec.briefing):
        raise ConfigError(f"{name!r} has no briefing entry {title!r}")
    return registry.with_added(spec.model_copy(update={"briefing": kept}))


def _yours(registry: Registry, name: str, otherwise: str) -> ServerSpec:
    spec = registry.find(name)
    if spec is None:
        raise ConfigError(f"no server named {name!r}")
    if not spec.added:
        raise ConfigError(f"{name!r} is one of Groot's own servers: {otherwise}")
    return spec


async def inspect(
    spec: ServerSpec, *, auth_dir: Path | None = None, google: GoogleSigner | None = None
) -> dict[str, Any]:
    """Connects to one server, as the service would, and lists its tools and levels."""
    if spec.behind is not None:
        raise ConfigError(
            f"{spec.name!r} is reached only by {spec.behind!r}: its tools are never offered"
        )
    servers = [(spec.model_copy(update={"added": True}), client_target(spec))]
    async with ToolHub(servers, auth_dir=auth_dir, google=google) as hub:
        problem = hub.problems.get(spec.name)
        tools = [
            {
                "name": tool.tool_name,
                "description": tool.spec.description.strip().split("\n")[0][:200],
                "level": tool.permission.value,
                "says_read_only": tool.says_read_only,
            }
            for tool in sorted(hub.registered(), key=lambda t: t.tool_name)
        ]
    skipped = [n for n in hub.problems if n != spec.name]
    return {"name": spec.name, "problem": problem, "tools": tools, "skipped": skipped}


def load_presets(path: Path = PRESETS_PATH) -> list[Preset]:
    try:
        raw = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read the MCP presets: {exc}") from None
    try:
        return [Preset(name=name, **entry) for name, entry in raw.get("presets", {}).items()]
    except ValidationError as exc:
        raise ConfigError(f"{path}: {_first_error(exc)}") from None


def _secrets(sent: dict[str, str | None], saved: dict[str, str]) -> dict[str, str]:
    kept: dict[str, str] = {}
    for key, value in sent.items():
        if value is None:
            if key not in saved:
                raise ConfigError(f"enter a value for {key}")
            kept[key] = saved[key]
        elif value.strip():
            kept[key] = value.strip()
    return kept


def _first_error(exc: ValidationError) -> str:
    error = exc.errors()[0]
    return str(error.get("msg", "invalid server")).removeprefix("Value error, ")
