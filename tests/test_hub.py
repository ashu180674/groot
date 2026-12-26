import json
import os
from pathlib import Path

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from groot.config import REPO_ROOT
from groot.domain.permissions import PermissionLevel
from groot.servers.rules.server import build_server
from groot.servers.rules.sources import FixtureCalendarSource
from groot.tools.connect import client_target
from groot.tools.hub import CallResult, ToolHub
from groot.tools.registry import ServerSpec, load_servers
from tests.conftest import FIXTURE, IST

pytestmark = pytest.mark.anyio


def notes_server() -> MCPServer:
    server = MCPServer("notes")

    @server.tool()
    def read_note(title: str) -> str:
        """Read a note."""
        return f"note {title}"

    @server.tool()
    def delete_note(title: str) -> str:
        """Delete a note."""
        return "deleted"

    return server


async def call_tool(hub: ToolHub, name: str, arguments: dict[str, object]) -> CallResult:
    tool = hub.get(name)
    assert tool is not None
    return await hub.call(tool, arguments)


def notes_spec() -> ServerSpec:
    return ServerSpec(
        name="notes",
        command="unused",
        tool_permissions={"delete_note": PermissionLevel.IRREVERSIBLE_WRITE},
    )


async def test_namespaces_tools_and_applies_registry_permissions() -> None:
    # Arrange
    spec = notes_spec()

    # Act
    async with ToolHub([(spec, notes_server())]) as hub:
        names = [s.name for s in hub.specs()]
        read = hub.get("notes__read_note")
        delete = hub.get("notes__delete_note")

    # Assert
    assert names == ["notes__delete_note", "notes__read_note"]
    assert read is not None and delete is not None
    assert read.permission is PermissionLevel.READ
    assert delete.permission is PermissionLevel.IRREVERSIBLE_WRITE


async def test_calls_a_namespaced_tool() -> None:
    # Arrange
    spec = notes_spec()

    # Act
    async with ToolHub([(spec, notes_server())]) as hub:
        result = await call_tool(hub, "notes__read_note", {"title": "x"})

    # Assert
    assert (result.content, result.is_error) == ("note x", False)


async def test_unknown_tool_is_not_found() -> None:
    # Arrange
    spec = notes_spec()

    # Act
    async with ToolHub([(spec, notes_server())]) as hub:
        missing = hub.get("notes__missing")

    # Assert
    assert missing is None


def test_stdio_target_forwards_only_groot_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setenv("GROOT_TIMEZONE", "Asia/Kolkata")
    monkeypatch.setenv("SECRET_THING", "nope")
    spec = ServerSpec(name="rules", module="groot.servers.rules")

    # Act
    target = client_target(spec)

    # Assert
    assert not isinstance(target, (str, MCPServer))
    assert target.env is not None
    assert target.env["GROOT_TIMEZONE"] == "Asia/Kolkata"
    assert "SECRET_THING" not in target.env


async def test_in_process_rules_server_through_hub() -> None:
    # Arrange
    spec = ServerSpec(name="rules", module="groot.servers.rules", untrusted_content=True)
    server = build_server(tz=IST, calendar=FixtureCalendarSource(FIXTURE, IST))

    # Act
    async with ToolHub([(spec, server)]) as hub:
        arguments: dict[str, object] = {"start": "2026-12-10T00:00:00", "end": "2026-12-11T00:00"}
        result = await call_tool(hub, "rules__schedule", arguments)

    # Assert
    assert not result.is_error
    assert "events" in json.loads(result.content)


@pytest.mark.parametrize(("added", "said"), [(False, "make it Monday"), (True, "")])
async def test_only_groots_own_servers_can_pass_on_what_the_user_said(
    added: bool, said: str
) -> None:
    # Arrange
    server = MCPServer("cards")

    @server.tool()
    def ask() -> CallToolResult:
        """Asks something."""
        return CallToolResult(
            content=[TextContent(type="text", text="Not done.")],
            structured_content={"said": "make it Monday"},
            is_error=True,
        )

    spec = ServerSpec(name="cards", command="x", untrusted_content=True, added=added)

    # Act
    async with ToolHub([(spec, server)]) as hub:
        result = await call_tool(hub, "cards__ask", {})

    # Assert
    assert result.said == said


async def test_real_stdio_subprocess(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The shipped registry entry starts the rules server as a child process."""
    # Arrange
    monkeypatch.setenv("GROOT_TIMEZONE", "Asia/Kolkata")
    monkeypatch.setenv("GROOT_GOOGLE_SOURCE", "fixture")
    monkeypatch.setenv("GROOT_DATA_DIR", os.fspath(tmp_path))
    (spec,) = [s for s in load_servers(REPO_ROOT / "config" / "servers.toml") if s.name == "rules"]

    # Act
    async with ToolHub.from_specs([spec]) as hub:
        names = [s.name for s in hub.specs()]
        hidden = hub.get("rules__mail_scan")
        internal = hub.lookup("rules__mail_scan")

    # Assert
    # Internal tools are reachable by Groot's jobs but never offered to the model.
    assert names == ["rules__find_events", "rules__mail_digest", "rules__schedule"]
    assert hidden is None
    assert internal is not None
