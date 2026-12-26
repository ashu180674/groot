"""The sign-in for Google Drive, Docs and Sheets, and the presets that use it."""

import argparse
import json
import stat
import time
from pathlib import Path

import httpx2
import pytest

from groot.cli import cmd_mcp
from groot.config import Settings
from groot.domain.permissions import PermissionLevel
from groot.errors import AuthError, ConfigError
from groot.integrations.google import files
from groot.integrations.google.files import SCOPES, GoogleFiles, uses_files
from groot.integrations.google.oauth import OAuthClient
from groot.tools import manage
from groot.tools.hub import ToolHub
from groot.tools.registry import GOOGLE_FILE_HOSTS, Registry, ServerSpec, load_registry

pytestmark = pytest.mark.anyio

NAMES = ["google_drive", "google_docs", "google_sheets"]


def signed_in_with(path: Path, *hosts: str) -> GoogleFiles:
    scopes = {scope for host in hosts for scope in SCOPES[f"{host}mcp.googleapis.com"]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "refresh_token": "refresh",
                "access_token": "files-token",
                "expires_at": time.time() + 3600,
                "scope": " ".join(scopes),
            }
        )
    )
    return GoogleFiles(OAuthClient("id", "secret", 8766), path)


def connected() -> dict[str, ServerSpec]:
    return {spec.name: spec for spec in manage.connect(Registry(()), "google_drive").added}


def mcp_args(action: str, name: str) -> argparse.Namespace:
    return argparse.Namespace(action=action, name=name, json=False)


def test_drive_comes_with_docs_and_sheets_and_every_change_asks_first() -> None:
    # Act
    specs = connected()

    # Assert
    assert list(specs) == NAMES
    assert all(uses_files(spec) for spec in specs.values())
    assert specs["google_drive"].permission_for("search_files") is PermissionLevel.READ
    assert specs["google_docs"].permission_for("update_doc") is PermissionLevel.REVERSIBLE_WRITE
    clear = specs["google_sheets"].permission_for("batch_clear_values")
    assert clear is PermissionLevel.IRREVERSIBLE_WRITE


def test_connecting_again_keeps_the_levels_you_chose() -> None:
    # Arrange
    registry = manage.connect(Registry(()), "google_drive")
    registry = manage.set_level(registry, "google_drive", "search_files", "irreversible_write")

    # Act
    again = manage.connect(registry, "google_drive")

    # Assert
    assert again == registry


@pytest.mark.parametrize(("name", "message"), [("jira", "needs its tokens"), ("x", "no preset")])
def test_only_a_preset_with_nothing_to_fill_in_connects(name: str, message: str) -> None:
    # Act & Assert
    with pytest.raises(ConfigError, match=message):
        manage.connect(Registry(()), name)


def test_every_google_address_has_its_scopes_and_none_is_the_whole_drive() -> None:
    # Act
    asked = {scope.rpartition("/")[2] for scopes in SCOPES.values() for scope in scopes}

    # Assert
    assert set(SCOPES) == GOOGLE_FILE_HOSTS
    assert asked == {"drive.readonly", "drive.file", "documents", "spreadsheets"}


def test_a_server_added_after_the_sign_in_needs_a_new_one(tmp_path: Path) -> None:
    # Arrange
    google = signed_in_with(tmp_path / "token.json", "drive")
    specs = connected()

    # Act
    covered = {name: google.signed_in(spec) for name, spec in specs.items()}

    # Assert
    assert covered == {"google_drive": True, "google_docs": False, "google_sheets": False}
    with pytest.raises(AuthError, match="not signed in to google_docs"):
        google.signer(specs["google_docs"])


async def test_each_request_carries_the_files_token(tmp_path: Path) -> None:
    # Arrange
    signer = signed_in_with(tmp_path / "token.json", "drive").signer(connected()["google_drive"])
    sent: list[str] = []

    def google(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.headers["authorization"])
        return httpx2.Response(200)

    # Act
    async with httpx2.AsyncClient(auth=signer, transport=httpx2.MockTransport(google)) as http:
        await http.get("https://drivemcp.googleapis.com/mcp/v1self")

    # Assert
    assert sent == ["Bearer files-token"]


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ('{"jsonrpc": "2.0", "id": 1, "result": {"isError": true}}', 200),
        ('{"jsonrpc": "2.0", "id": 1, "error": {"code": 403}}', 403),
        ("<html>Forbidden</html>", 403),
    ],
)
async def test_a_refusal_that_says_why_is_read_as_an_answer(
    tmp_path: Path, body: str, status: int
) -> None:
    # Arrange
    signer = signed_in_with(tmp_path / "token.json", "drive").signer(connected()["google_drive"])
    google = httpx2.MockTransport(lambda _: httpx2.Response(403, text=body))

    # Act
    async with httpx2.AsyncClient(auth=signer, transport=google) as http:
        response = await http.post("https://drivemcp.googleapis.com/mcp/v1self")

    # Assert
    assert response.status_code == status
    assert response.text == body


async def test_without_the_sign_in_the_servers_are_skipped_not_fatal(tmp_path: Path) -> None:
    # Arrange
    google = GoogleFiles(OAuthClient("id", "secret", 8766), tmp_path / "none.json")

    # Act
    async with ToolHub.from_specs(list(connected().values()), google=google.signer) as hub:
        problems = dict(hub.problems)

    # Assert
    assert list(problems) == NAMES
    assert all("sign in from Settings" in reason for reason in problems.values())


@pytest.mark.parametrize("granted", ["all", "some"])
def test_one_sign_in_covers_all_three_and_says_when_a_box_was_left_unticked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, granted: str
) -> None:
    # Arrange
    path = tmp_path / "token.json"
    asked: list[tuple[str, ...]] = []

    def login(
        client: OAuthClient, scopes: tuple[str, ...], token_path: Path, *, choose_account: bool
    ) -> None:
        asked.append(scopes)
        signed_in_with(
            token_path, *(["drive", "docs", "sheets"] if granted == "all" else ["drive"])
        )

    monkeypatch.setattr(files, "login", login)
    google = GoogleFiles(OAuthClient("id", "secret", 8766), path)
    specs = connected()

    # Act
    failed = ""
    try:
        google.sign_in(specs.values())
    except AuthError as exc:
        failed = str(exc)

    # Assert
    assert len(asked) == 1 and len(asked[0]) == 4
    assert ("tick every box" in failed) is (granted == "some")
    assert all(google.signed_in(spec) for spec in specs.values()) is (granted == "all")


def test_the_sign_in_goes_only_with_the_last_google_server(settings: Settings) -> None:
    # Arrange
    cmd_mcp(settings, mcp_args("connect", "google_drive"))
    token = settings.google_files_token_path
    signed_in_with(token, "drive", "docs", "sheets")

    # Act
    left = []
    for name in NAMES:
        cmd_mcp(settings, mcp_args("remove", name))
        left.append(token.exists())

    # Assert
    assert left == [True, True, False]


def test_signing_out_of_one_is_signing_out_of_all(settings: Settings) -> None:
    # Arrange
    cmd_mcp(settings, mcp_args("connect", "google_drive"))
    signed_in_with(settings.google_files_token_path, "drive", "docs", "sheets")
    settings.google_token_path.write_text("{}")

    # Act
    cmd_mcp(settings, mcp_args("logout", "google_docs"))

    # Assert
    registry = load_registry(settings.servers_file, settings.added_servers_path)
    google = GoogleFiles.from_settings(settings)
    rows = manage.listing(registry, google_signed_in=True, google_files=google.signed_in)
    signed_in = {row["name"]: row["signed_in"] for row in rows}
    assert [signed_in[name] for name in NAMES] == [False] * 3
    # Calendar and mail keep theirs.
    assert signed_in["gmail"] is True
    assert settings.google_token_path.exists()
    assert stat.S_IMODE(settings.added_servers_path.stat().st_mode) == 0o600
