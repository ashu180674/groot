import sys
from pathlib import Path

import pytest

from groot.config import REPO_ROOT
from groot.domain.permissions import PermissionLevel
from groot.errors import ConfigError
from groot.storage.telemetry import OWN_SERVERS
from groot.tools.registry import load_registry, load_servers, save_registry


def write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "servers.toml"
    path.write_text(body)
    return path


def test_shipped_registry_loads() -> None:
    # Arrange
    path = REPO_ROOT / "config" / "servers.toml"

    # Act
    specs = {s.name: s for s in load_servers(path)}

    # Assert
    assert set(specs) == {
        "rules",
        "toolbox",
        "google_calendar",
        "gmail",
        "memory",
        "recall",
        "reminders",
        "todos",
        "tasks",
        "workspace",
        "improve",
        "whiteboard",
        "desk",
        "computer",
    }
    assert set(specs) == OWN_SERVERS
    rules, memory, reminders = specs["rules"], specs["memory"], specs["reminders"]
    # Google is reached only by the rules server, with the Google sign-in.
    for name in ("google_calendar", "gmail"):
        assert specs[name].behind == "rules"
        assert specs[name].auth == "google"
        assert (specs[name].url or "").startswith("https://")
    assert specs["google_calendar"].required
    assert not specs["gmail"].required
    assert rules.permission is PermissionLevel.READ
    assert rules.untrusted_content
    assert rules.stdio_command() == (sys.executable, ["-m", "groot.servers.rules"])
    # Holds are writes: proposed, never run without confirmation.
    assert rules.permission_for("create_hold") is PermissionLevel.REVERSIBLE_WRITE
    assert rules.permission_for("remove_hold") is PermissionLevel.REVERSIBLE_WRITE
    # Events and email reach other people: proposed, and run only once confirmed.
    assert rules.permission_for("create_event") is PermissionLevel.REVERSIBLE_WRITE
    assert rules.permission_for("update_event") is PermissionLevel.REVERSIBLE_WRITE
    assert rules.permission_for("delete_event") is PermissionLevel.IRREVERSIBLE_WRITE
    assert rules.permission_for("send_email") is PermissionLevel.IRREVERSIBLE_WRITE
    assert set(rules.internal_tools) == {"mail_scan", "mail_lookup", "calendar_watch"}
    # Memory saves itself, but after other people's text only what the user asked for.
    assert memory.permission_for("remember") is PermissionLevel.PRIVATE_WRITE
    assert memory.permission_for("forget") is PermissionLevel.PRIVATE_WRITE
    assert memory.asked_only
    # Work on Groot's own code is proposed first.
    improve = specs["improve"]
    assert improve.permission_for("start") is PermissionLevel.IRREVERSIBLE_WRITE
    assert improve.permission_for("anything_new") is PermissionLevel.IRREVERSIBLE_WRITE
    # By voice Groot has nearly always seen the screen: looking and noting still work.
    assert improve.permission_for("report") is PermissionLevel.PRIVATE_WRITE
    assert improve.permission_for("overview") is PermissionLevel.PRIVATE_WRITE
    assert not improve.asked_only
    # Reminders are Groot's own list: no confirmation; delivery is Groot's own job.
    assert reminders.permission_for("create_reminder") is PermissionLevel.PRIVATE_WRITE
    assert reminders.permission_for("cancel_reminder") is PermissionLevel.PRIVATE_WRITE
    assert set(reminders.internal_tools) == {"due_reminders", "mark_delivered"}
    assert not reminders.asked_only
    # To-dos come only from the user's own words.
    todos = specs["todos"]
    assert todos.asked_only
    assert todos.permission_for("add_todo") is PermissionLevel.PRIVATE_WRITE
    assert set(todos.internal_tools) == {"due_todos", "mark_nudged", "dated_todos"}
    workspace = specs["workspace"]
    assert workspace.untrusted_content
    assert workspace.permission_for("edit") is PermissionLevel.PRIVATE_WRITE
    for name in ("find", "read", "runs"):
        assert workspace.permission_for(name) is PermissionLevel.READ
    for name in ("start_run", "cancel_run"):
        assert workspace.permission_for(name) is PermissionLevel.IRREVERSIBLE_WRITE
    # Filling a field is done by the client and never submits.
    assert specs["desk"].permission is PermissionLevel.LOCAL_INPUT
    # Steps on the Mac run unasked, guarded by the helper, and taint the run.
    computer = specs["computer"]
    assert computer.permission is PermissionLevel.LOCAL_CONTROL
    assert computer.untrusted_content
    assert not computer.tool_permissions


def test_tool_permission_overrides_server_default(tmp_path: Path) -> None:
    # Arrange
    path = write(
        tmp_path,
        """
        [servers.notes]
        command = "notes-mcp"
        tool_permissions = { delete_note = "irreversible_write" }
        """,
    )

    # Act
    (spec,) = load_servers(path)
    read_level = spec.permission_for("read_note")
    delete_level = spec.permission_for("delete_note")

    # Assert
    assert read_level is PermissionLevel.READ
    assert delete_level is PermissionLevel.IRREVERSIBLE_WRITE


@pytest.mark.parametrize(
    "body",
    [
        '[servers.x]\nmodule = "a"\nurl = "https://b"\n',  # two targets
        '[servers.x]\npermission = "read"\n',  # no target
        '[servers.X]\nmodule = "a"\n',  # bad name
        '[servers.x]\nmodule = "a"\npermission = "admin"\n',  # unknown level
        '[servers.x]\nmodule = "a"\nsurprise = true\n',  # unknown key
    ],
)
def test_invalid_entries_are_rejected(tmp_path: Path, body: str) -> None:
    # Arrange
    path = write(tmp_path, body)

    # Act & Assert
    with pytest.raises(ConfigError):
        load_servers(path)


def test_missing_file(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "nope.toml"

    # Act & Assert
    with pytest.raises(ConfigError, match="not found"):
        load_servers(path)


def test_improve_only_starts_after_opt_in(tmp_path: Path) -> None:
    # Arrange
    shipped = REPO_ROOT / "config" / "servers.toml"
    user = write(tmp_path, 'disabled = ["desk"]')
    initial = load_registry(shipped, user)

    # Act
    save_registry(initial.turned("improve", on=True), user)
    saved = load_registry(shipped, user)

    # Assert
    assert "improve" in initial.disabled
    assert "improve" not in saved.disabled
    assert "desk" in saved.disabled
