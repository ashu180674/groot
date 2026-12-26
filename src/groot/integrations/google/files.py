"""Google Drive, Docs and Sheets: one sign-in for the servers the user adds.

It is apart from the assistant's calendar and mail sign-in, with its own token,
so the user may choose another account here. The token goes only to Google's own
servers named below (`GOOGLE_FILE_HOSTS` in the registry checks the address).
"""

import json
from collections.abc import AsyncGenerator, Iterable
from pathlib import Path
from urllib.parse import urlsplit

import httpx2

from groot.config import Settings
from groot.errors import AuthError
from groot.integrations.google.oauth import (
    GoogleTokenStore,
    OAuthClient,
    granted_scopes,
    login,
)
from groot.tools.registry import ServerSpec

_API = "https://www.googleapis.com/auth/"
# Read every file, and change only the ones Groot made: never the full `drive` scope.
DRIVE = (f"{_API}drive.readonly", f"{_API}drive.file")
# What each server needs, as Google documents it. Editing a document or a
# spreadsheet that Groot did not make takes that kind's own scope.
SCOPES = {
    "drivemcp.googleapis.com": DRIVE,
    "docsmcp.googleapis.com": (*DRIVE, f"{_API}documents"),
    "sheetsmcp.googleapis.com": (*DRIVE, f"{_API}spreadsheets"),
}


def uses_files(spec: ServerSpec) -> bool:
    """Whether this is a server the user added that signs in here."""
    return spec.added and spec.auth == "google"


class GoogleFiles:
    def __init__(self, client: OAuthClient, token_path: Path) -> None:
        self._client = client
        self._path = token_path
        self._tokens = GoogleTokenStore(client, token_path)

    @classmethod
    def from_settings(cls, settings: Settings) -> "GoogleFiles":
        client = OAuthClient(
            client_id=settings.google_client_id,
            client_secret=settings.google_client_secret.get_secret_value(),
            redirect_port=settings.google_redirect_port,
        )
        return cls(client, settings.google_files_token_path)

    def signed_in(self, spec: ServerSpec) -> bool:
        """Whether the sign-in covers this server: one added since needs a new one."""
        return set(_scopes(spec)) <= granted_scopes(self._path)

    def signer(self, spec: ServerSpec) -> httpx2.Auth:
        """Signs each request to the server. Raises AuthError when not signed in for it."""
        if not self.signed_in(spec):
            raise AuthError(f"not signed in to {spec.name}: sign in from Settings → MCP Servers")
        return _Signed(self._tokens)

    def sign_in(self, specs: Iterable[ServerSpec]) -> None:
        """One sign-in in the browser that covers all of these servers."""
        wanted = dict.fromkeys(scope for spec in specs for scope in _scopes(spec))
        login(self._client, tuple(wanted), self._path, choose_account=True)
        if not set(wanted) <= granted_scopes(self._path):
            raise AuthError("some access was left unticked; sign in again and tick every box")

    def sign_out(self) -> bool:
        """Forgets the sign-in for all of them. Whether there was one."""
        existed = self._path.exists()
        self._path.unlink(missing_ok=True)
        return existed


class _Signed(httpx2.Auth):
    def __init__(self, tokens: GoogleTokenStore) -> None:
        self._tokens = tokens

    async def async_auth_flow(
        self, request: httpx2.Request
    ) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        request.headers["Authorization"] = f"Bearer {await self._tokens.access_token()}"
        response = yield request
        if response.status_code == httpx2.codes.FORBIDDEN and _is_answer(await response.aread()):
            # Google refuses a call (its API is off, a file isn't shared) with a whole MCP
            # answer that says why. The MCP client reads no answer that isn't a 200.
            response.status_code = httpx2.codes.OK


def _is_answer(body: bytes) -> bool:
    try:
        answer = json.loads(body)
    except ValueError:
        return False
    return isinstance(answer, dict) and "result" in answer


def _scopes(spec: ServerSpec) -> tuple[str, ...]:
    return SCOPES[urlsplit(spec.url or "").hostname or ""]
