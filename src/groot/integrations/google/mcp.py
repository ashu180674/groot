"""Google's official MCP servers, reached with the assistant account's token.

Where they are comes from the registry (`google_calendar` and `gmail` in
config/servers.toml); the connection is the same one the hub uses.
"""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp import Client
from mcp.types import CallToolResult, TextContent

from groot.errors import ToolError
from groot.integrations.google.oauth import GoogleTokenStore
from groot.tools.connect import ClientTarget, open_client


class GoogleMCP:
    """Opens a short-lived MCP session per operation, with a fresh access token."""

    def __init__(self, target: ClientTarget, tokens: GoogleTokenStore, service: str) -> None:
        self._target = target
        self._tokens = tokens
        self._service = service

    @asynccontextmanager
    async def session(self) -> AsyncIterator["GoogleSession"]:
        headers = {"Authorization": f"Bearer {await self._tokens.access_token()}"}
        refused: ToolError | None = None
        async with open_client(self._target, headers=headers) as client:
            try:
                yield GoogleSession(client, self._service)
            except ToolError as exc:
                # Raised in here, it would come out of the HTTP client's task groups
                # wrapped in theirs, and what Google said would be lost.
                refused = exc
        if refused is not None:
            raise refused


class GoogleSession:
    def __init__(self, client: Client, service: str) -> None:
        self._client = client
        self._service = service

    async def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return payload(await self._client.call_tool(tool, arguments), self._service)


def payload(result: CallToolResult, service: str) -> dict[str, Any]:
    text = "\n".join(b.text for b in result.content if isinstance(b, TextContent))
    if result.is_error:
        raise ToolError(f"{service}: {text or 'unknown error'}")
    if isinstance(result.structured_content, dict):
        return result.structured_content
    if not text.strip():
        return {}
    try:
        data: dict[str, Any] = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ToolError(f"{service} returned a result that is not JSON") from exc
    return data
