"""Opening an MCP client session: the one place Groot connects to any server.

The hub uses it for every server the model may use, and the rules server for
the ones behind it (Google Calendar, Gmail), so a command, a web address and
its headers are handled the same way everywhere.
"""

import os
from collections.abc import AsyncIterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import httpx2
from mcp import Client, StdioServerParameters
from mcp.client import Transport
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver import MCPServer

from groot.config import REPO_ROOT
from groot.tools.registry import ServerSpec

type ClientTarget = MCPServer | StdioServerParameters | str

# Matches the MCP SDK's defaults: a web server may hold a response stream open.
READ_TIMEOUT = 300.0


def client_target(spec: ServerSpec) -> ClientTarget:
    stdio = spec.stdio_command()
    if stdio is None:
        assert spec.url is not None  # ServerSpec guarantees exactly one target
        return spec.url
    command, args = stdio
    if spec.added:
        # Only the SDK's safe default environment and the entry's own env:
        # never Groot's settings, and not run from Groot's checkout.
        return StdioServerParameters(command=command, args=args, env=spec.env, cwd=Path.home())
    # Child servers inherit only a safe default environment, so forward Groot's
    # own settings explicitly, then the entry's env on top.
    env = {k: v for k, v in os.environ.items() if k.startswith("GROOT_")} | spec.env
    return StdioServerParameters(command=command, args=args, env=env, cwd=REPO_ROOT)


def root_cause(exc: BaseException) -> BaseException:
    """What went wrong inside the MCP client, which wraps it in groups of its tasks."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def reason(exc: BaseException) -> str:
    """Why a server can't be used, in one line, without tracebacks."""
    exc = root_cause(exc)
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return text[:200]


@asynccontextmanager
async def open_client(
    target: ClientTarget,
    *,
    headers: Mapping[str, str] | None = None,
    auth: httpx2.Auth | None = None,
    answer_seconds: float | None = None,
) -> AsyncIterator[Client]:
    """A connected client. Headers go with every request to a web address, and
    `auth` (a browser sign-in's tokens, `tools/oauth.py`) signs each one.

    `answer_seconds` bounds each reply; None keeps the SDK's default.
    """
    async with AsyncExitStack() as stack:
        server: ClientTarget | Transport = target
        if isinstance(target, str) and (headers or auth):
            http = await stack.enter_async_context(
                httpx2.AsyncClient(
                    headers=dict(headers or {}),
                    auth=auth,
                    timeout=httpx2.Timeout(answer_seconds or 30.0, read=READ_TIMEOUT),
                )
            )
            server = streamable_http_client(target, http_client=http)
        yield await stack.enter_async_context(Client(server, read_timeout_seconds=answer_seconds))
