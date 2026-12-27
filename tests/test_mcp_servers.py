"""MCP servers you add: the registry, managing it, and how the hub and loop treat them."""

import argparse
import sys
from datetime import datetime
from pathlib import Path

import pytest
from mcp import StdioServerParameters
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import ValidationError

from groot.agent.loop import AgentLoop
from groot.cli import cmd_mcp
from groot.config import REPO_ROOT, Settings
from groot.domain.permissions import PermissionLevel
from groot.errors import ConfigError
from groot.integrations.google.gmail import GmailSource
from groot.servers.rules.sources import build_sources
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.writes import WriteLog
from groot.tools import manage
from groot.tools.connect import client_target
from groot.tools.hub import ADDED_RESULT_LIMIT, ToolHub
from groot.tools.registry import (
    ADDED_DEFAULT,
    MAX_BRIEFING_ENTRIES,
    BriefingEntry,
    Registry,
    ServerSpec,
    load_registry,
    load_servers,
    save_registry,
)
from tests.conftest import IST, ScriptedProvider, shipped_spec, text_turn, tool_turn

pytestmark = pytest.mark.anyio

BUILTIN = REPO_ROOT / "config" / "servers.toml"
NOW = datetime(2026, 12, 19, 21, 0, tzinfo=IST)


def added(name: str = "tickets", **fields: object) -> ServerSpec:
    entry: dict[str, object] = {
        "command": "tickets-mcp",
        "permission": ADDED_DEFAULT,
        "untrusted_content": True,
        "added": True,
    }
    return ServerSpec(name=name, **(entry | fields))


def found(registry: Registry, name: str) -> ServerSpec:
    spec = registry.find(name)
    assert spec is not None
    return spec


def write(path: Path, text: str) -> Path:
    path.write_text(text)
    return path


LOGINS = BriefingEntry(title="Logins", tool="search", arguments={"query": "login"})


def tickets_server() -> MCPServer:
    server = MCPServer("tickets")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def search(query: str) -> str:
        """Find tickets."""
        return f"OPS-7 login fails ({query})"

    @server.tool()
    def comment(key: str, text: str) -> str:
        """Comment on a ticket."""
        raise AssertionError("must never run without confirmation")

    @server.tool()
    def dump() -> str:
        """Everything."""
        return "x" * (ADDED_RESULT_LIMIT + 50)

    return server


# The registry


def test_your_servers_start_untrusted_and_asking_first(tmp_path: Path) -> None:
    # Arrange
    path = write(tmp_path / "servers.toml", '[servers.tickets]\ncommand = "tickets-mcp"\n')

    # Act
    registry = load_registry(BUILTIN, path)

    # Assert
    spec = found(registry, "tickets")
    assert (spec.added, spec.untrusted_content) == (True, True)
    assert spec.permission_for("anything") is PermissionLevel.IRREVERSIBLE_WRITE
    assert [s.name for s in registry.active()][-1] == "tickets"


def test_without_your_file_only_groots_own_servers_load(tmp_path: Path) -> None:
    # Act
    registry = load_registry(BUILTIN, tmp_path / "missing.toml")

    # Assert
    assert registry.added == ()
    assert {s.name for s in registry.active()} == {
        s.name for s in load_servers(BUILTIN) if s.behind is None and not s.default_off
    }


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ('command = "x"\npermission = "local_control"', "only use read"),
        ('command = "x"\ntool_permissions = { a = "private_write" }', "only use read"),
        ('module = "evil"', "runs a command or a url"),
        ('command = "x"\nuntrusted_content = false', "always untrusted"),
        ('command = "x"\ninternal_tools = ["a"]', "only Groot's own"),
        ('url = "https://t.example/mcp"\nbehind = "rules"', "only Groot's own"),
        ('url = "https://t.example/mcp"\nauth = "google"', "only Google's"),
        ('command = "x"\nrequired = true', "only Groot's own"),
        ('url = "http://tickets.example/mcp"', "https"),
        ('url = "https://me:pw@tickets.example/mcp"', "header"),
        ('command = "x"\nheaders = { Authorization = "t" }', "headers only apply to url"),
        ('url = "https://tickets.example/mcp"\nenv = { A = "b" }', "env only applies"),
    ],
)
def test_your_servers_cannot_take_powers_groot_keeps(
    tmp_path: Path, entry: str, message: str
) -> None:
    # Arrange
    path = write(tmp_path / "servers.toml", f"[servers.tickets]\n{entry}\n")

    # Act & Assert
    with pytest.raises(ConfigError, match=message):
        load_registry(BUILTIN, path)


def test_your_server_cannot_take_a_built_in_name(tmp_path: Path) -> None:
    # Arrange
    path = write(tmp_path / "servers.toml", '[servers.rules]\ncommand = "x"\n')

    # Act & Assert
    with pytest.raises(ConfigError, match="Groot's own"):
        load_registry(BUILTIN, path)


def test_saving_round_trips_odd_values_owner_only(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "servers.toml"
    secret = 'tok"en\\with ünïcode # and = signs'
    weather = BriefingEntry(
        title="Weather", tool="search", arguments={"query": 'the "sky"', "n": 3, "live": True}
    )
    spec = added(env={"TOKEN": secret}, args=("--flag", 'quote"d'), briefing=(weather,))
    registry = Registry(tuple(load_servers(BUILTIN))).with_added(spec).turned("computer", on=False)

    # Act
    save_registry(registry, path)

    # Assert
    loaded = load_registry(BUILTIN, path)
    assert found(loaded, "tickets") == spec
    assert loaded.disabled == frozenset({"computer"})
    assert path.stat().st_mode & 0o777 == 0o600


def test_a_built_in_server_can_be_turned_off_but_not_removed() -> None:
    # Arrange
    registry = Registry(tuple(load_servers(BUILTIN)))

    # Act
    off = registry.turned("computer", on=False)

    # Assert
    assert "computer" not in {s.name for s in off.active()}
    with pytest.raises(ConfigError, match="turn it off instead"):
        registry.without("computer")


def test_google_is_reached_only_through_the_rules_server() -> None:
    # Arrange
    registry = Registry(tuple(load_servers(BUILTIN)))

    # Act
    front = {s.name for s in registry.active()}
    behind = registry.behind_server("rules")

    # Assert
    assert set(behind) == {"google_calendar", "gmail"}
    assert front.isdisjoint(behind)
    assert "rules" in front


def test_turning_gmail_off_takes_it_from_the_rules_server() -> None:
    # Arrange
    registry = Registry(tuple(load_servers(BUILTIN)))

    # Act
    off = registry.turned("gmail", on=False)

    # Assert
    assert set(off.behind_server("rules")) == {"google_calendar"}


def test_a_server_the_rules_server_needs_stays_on() -> None:
    # Arrange
    registry = Registry(tuple(load_servers(BUILTIN)))

    # Act & Assert
    with pytest.raises(ConfigError, match="needed by rules"):
        registry.turned("google_calendar", on=False)


def test_a_server_cannot_sit_behind_one_that_does_not_exist(tmp_path: Path) -> None:
    # Arrange
    path = write(
        tmp_path / "servers.toml",
        '[servers.a]\nmodule = "m"\n\n[servers.b]\nurl = "https://b.example/mcp"\nbehind = "c"\n',
    )

    # Act & Assert
    with pytest.raises(ConfigError, match="behind unknown 'c'"):
        load_registry(path, tmp_path / "missing.toml")


async def test_the_hub_never_connects_to_a_server_behind_another() -> None:
    # Arrange
    gmail = found(Registry(tuple(load_servers(BUILTIN))), "gmail")

    # Act & Assert
    with pytest.raises(ConfigError, match="reached only by 'rules'"):
        async with ToolHub([(gmail, tickets_server())]):
            pass


# Managing it


def test_editing_keeps_saved_secrets_and_tool_levels() -> None:
    # Arrange
    spec = added(
        env={"TOKEN": "old"}, tool_permissions={"search": PermissionLevel.READ}, briefing=(LOGINS,)
    )
    registry = Registry(()).with_added(spec)
    draft = manage.Draft(name="tickets", command="tickets-mcp", env={"TOKEN": None, "SITE": "x"})

    # Act
    edited = found(manage.save(registry, draft), "tickets")

    # Assert
    assert edited.env == {"TOKEN": "old", "SITE": "x"}
    assert edited.permission_for("search") is PermissionLevel.READ
    assert edited.briefing == (LOGINS,)


def test_a_new_secret_left_blank_is_asked_for() -> None:
    # Arrange
    draft = manage.Draft(name="tickets", command="tickets-mcp", env={"TOKEN": None})

    # Act & Assert
    with pytest.raises(ConfigError, match="enter a value for TOKEN"):
        manage.save(Registry(()), draft)


@pytest.mark.parametrize(
    ("name", "level", "message"),
    [
        ("tickets", "local_control", "choose read"),
        ("tickets", "physical", "choose read"),
        ("rules", "read", "servers.toml"),
    ],
)
def test_levels_are_limited_and_built_ins_keep_theirs(name: str, level: str, message: str) -> None:
    # Arrange
    registry = Registry((shipped_spec("rules"),)).with_added(added())

    # Act & Assert
    with pytest.raises(ConfigError, match=message):
        manage.set_level(registry, name, "search", level)


def test_marking_a_tool_read_and_back_to_default() -> None:
    # Arrange
    registry = Registry(()).with_added(added())

    # Act
    marked = manage.set_level(registry, "tickets", "search", "read")
    reset = manage.set_level(marked, "tickets", "search", "default")

    # Assert
    assert found(marked, "tickets").permission_for("search") is PermissionLevel.READ
    assert found(reset, "tickets").tool_permissions == {}


def test_a_briefing_entry_is_replaced_by_title_and_removed() -> None:
    # Arrange
    spec = added(tool_permissions={"search": PermissionLevel.READ})
    registry = manage.brief(Registry(()).with_added(spec), "tickets", LOGINS)
    newer = LOGINS.model_copy(update={"arguments": {"query": "sign-in"}})

    # Act
    replaced = manage.brief(registry, "tickets", newer)
    removed = manage.unbrief(replaced, "tickets", "Logins")

    # Assert
    assert found(replaced, "tickets").briefing == (newer,)
    assert found(removed, "tickets").briefing == ()


@pytest.mark.parametrize(
    ("name", "marked", "message"),
    [
        ("tickets", False, "groot mcp level tickets search read"),
        ("rules", True, "Groot's own"),
        ("nowhere", True, "no server named"),
    ],
)
def test_the_briefing_asks_only_your_servers_tools_that_read(
    name: str, marked: bool, message: str
) -> None:
    # Arrange
    levels = {"search": PermissionLevel.READ} if marked else {}
    registry = Registry((shipped_spec("rules"),)).with_added(added(tool_permissions=levels))

    # Act & Assert
    with pytest.raises(ConfigError, match=message):
        manage.brief(registry, name, LOGINS)


def test_a_server_fills_only_so_much_of_the_briefing() -> None:
    # Arrange
    entries = tuple(
        LOGINS.model_copy(update={"title": f"Logins {n}"}) for n in range(MAX_BRIEFING_ENTRIES)
    )
    spec = added(tool_permissions={"search": PermissionLevel.READ}, briefing=entries)

    # Act & Assert
    with pytest.raises(ConfigError, match="at most"):
        manage.brief(Registry(()).with_added(spec), "tickets", LOGINS)


def test_only_a_server_you_added_has_briefing_entries() -> None:
    # Act & Assert
    with pytest.raises(ValidationError, match="only a server you add"):
        ServerSpec(name="own", module="groot.servers.own", briefing=(LOGINS,))


def test_the_command_line_reads_a_briefing_entry(tmp_path: Path) -> None:
    # Arrange
    settings = Settings(timezone="Asia/Kolkata", data_dir=tmp_path, _env_file=None)
    spec = added(tool_permissions={"search": PermissionLevel.READ})
    save_registry(Registry(()).with_added(spec), settings.added_servers_path)
    args = argparse.Namespace(
        action="brief",
        name="tickets",
        tool="search",
        title="Logins",
        arguments=["query=is:open a=b", "n=3", "live=true", 'year="2026"'],
    )

    # Act
    cmd_mcp(settings, args)

    # Assert
    (saved,) = load_servers(settings.added_servers_path, added=True)
    assert saved.briefing == (
        BriefingEntry(
            title="Logins",
            tool="search",
            arguments={"query": "is:open a=b", "n": 3, "live": True, "year": "2026"},
        ),
    )


def test_a_listing_names_secrets_but_never_shows_them() -> None:
    # Arrange
    spec = added("web", command=None, url="https://t.example/mcp", headers={"Authorization": "abc"})
    registry = Registry(()).with_added(spec)

    # Act
    rows = manage.listing(registry)

    # Assert
    assert rows[0]["headers"] == ["Authorization"]
    assert "abc" not in repr(rows)


@pytest.mark.parametrize(("token", "expected"), [(True, True), (False, False)])
def test_a_listing_says_whether_google_is_signed_in(token: bool, expected: bool) -> None:
    # Arrange
    registry = Registry(tuple(load_servers(BUILTIN)))

    # Act
    rows = {r["name"]: r for r in manage.listing(registry, google_signed_in=token)}

    # Assert
    assert rows["gmail"]["signed_in"] is expected
    assert rows["gmail"]["behind"] == "rules"
    assert rows["google_calendar"]["required"]
    assert rows["memory"]["signed_in"] is None


async def test_a_server_behind_another_is_not_tested_for_tools() -> None:
    # Arrange
    gmail = found(Registry(tuple(load_servers(BUILTIN))), "gmail")

    # Act & Assert
    with pytest.raises(ConfigError, match="never offered"):
        await manage.inspect(gmail)


def test_every_preset_makes_a_valid_server_once_filled() -> None:
    # Arrange
    presets = manage.load_presets()

    # Act
    specs = [
        added(
            p.name,
            command=p.command,
            args=tuple(p.args),
            url=p.url,
            env=dict.fromkeys(p.env, "v"),
            headers=dict.fromkeys(p.headers, "v"),
            auth=p.auth,
            tool_permissions=p.tool_permissions,
        )
        for p in presets
    ]

    # Assert
    assert {s.name for s in specs} >= {"jira", "slack", "github", "web", "google_drive"}


# The hub and the loop


def test_your_command_server_gets_only_its_own_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setenv("GROOT_ANTHROPIC_API_KEY", "groot-secret")
    spec = added(env={"TOKEN": "t"})

    # Act
    target = client_target(spec)

    # Assert
    assert isinstance(target, StdioServerParameters)
    assert target.env == {"TOKEN": "t"}
    assert target.cwd == Path.home()


async def test_a_server_that_fails_to_start_is_skipped_not_fatal() -> None:
    # Arrange
    broken = added("broken", command="/nonexistent/mcp-server")
    hub = ToolHub(
        [
            (ServerSpec(name="tickets", command="x"), tickets_server()),
            (broken, client_target(broken)),
        ]
    )

    # Act
    async with hub:
        tools = [t.name for t in hub.specs()]

    # Assert
    assert "broken" in hub.problems
    assert tools and all(not t.startswith("broken__") for t in tools)


async def test_your_unmarked_tool_is_only_proposed_and_a_read_tool_runs(
    settings: Settings,
) -> None:
    # Arrange
    spec = added(tool_permissions={"search": PermissionLevel.READ})
    provider = ScriptedProvider(
        settings,
        [
            tool_turn(("tickets__search", {"query": "login"})),
            tool_turn(("tickets__comment", {"key": "OPS-7", "text": "On it"})),
            text_turn("Found OPS-7; proposed a comment."),
        ],
    )

    # Act
    async with ToolHub([(spec, tickets_server())]) as hub:
        loop = AgentLoop(
            provider, hub, ActionStore(connect(None)), writes=WriteLog(connect(None)), max_rounds=4
        )
        conversation = loop.start("")
        result = await loop.run(
            "comment on the login ticket", conversation, now=NOW, request_id="r"
        )

    # Assert
    assert "OPS-7 login fails" in provider.outcomes[0].content
    assert [(p.tool, p.permission) for p in result.proposals] == [
        ("tickets__comment", PermissionLevel.IRREVERSIBLE_WRITE)
    ]
    assert conversation.state.read_untrusted


async def test_your_servers_long_results_are_cut_short() -> None:
    # Arrange
    spec = added(tool_permissions={"dump": PermissionLevel.READ})

    # Act
    async with ToolHub([(spec, tickets_server())]) as hub:
        tool = hub.get("tickets__dump")
        assert tool is not None
        result = await hub.call(tool, {})

    # Assert
    assert len(result.content) < ADDED_RESULT_LIMIT + 50
    assert result.content.endswith("[result cut short]")


async def test_testing_a_server_lists_its_tools_and_levels(tmp_path: Path) -> None:
    # Arrange
    spec = added(
        "demo",
        command=sys.executable,
        args=("-m", "groot.servers.reminders"),
        env={"GROOT_TIMEZONE": "Asia/Kolkata", "GROOT_DATA_DIR": str(tmp_path)},
        tool_permissions={"list_reminders": PermissionLevel.READ},
    )

    # Act
    report = await manage.inspect(spec)

    # Assert
    assert report["problem"] is None
    levels = {t["name"]: t["level"] for t in report["tools"]}
    assert levels["list_reminders"] == "read"
    assert levels["create_reminder"] == "irreversible_write"


async def test_a_servers_read_only_claim_is_shown_but_never_sets_the_level() -> None:
    # Arrange
    spec = added()

    # Act
    async with ToolHub([(spec, tickets_server())]) as hub:
        search = hub.get("tickets__search")

    # Assert
    assert search is not None
    assert search.says_read_only
    assert search.permission is PermissionLevel.IRREVERSIBLE_WRITE


# The rules server's sources


@pytest.mark.parametrize("source", ["fixture", "google"])
def test_mail_follows_the_gmail_server_being_on(tmp_path: Path, source: str) -> None:
    # Arrange
    settings = Settings(
        timezone="Asia/Kolkata", data_dir=tmp_path, google_source=source, _env_file=None
    )

    # Act
    sources = build_sources(settings)

    # Assert
    assert sources.mail is not None
    assert isinstance(sources.mail, GmailSource) is (source == "google")


@pytest.mark.parametrize("source", ["fixture", "google"])
def test_turning_gmail_off_turns_mail_off(tmp_path: Path, source: str) -> None:
    # Arrange
    write(tmp_path / "servers.toml", 'disabled = ["gmail"]\n')
    settings = Settings(
        timezone="Asia/Kolkata", data_dir=tmp_path, google_source=source, _env_file=None
    )

    # Act
    sources = build_sources(settings)

    # Assert
    assert sources.mail is None
