"""The connection to a server you added, kept by a task of its own.

The MCP client runs its transport inside whoever opened it: when a sign-in runs
out or the network fails in the middle of a session, it cancels that task. Here
that is never the task that owns the hub, so only this server is lost, and the
next call connects again (with whatever sign-in there is by then).
"""

import asyncio
import logging
from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from typing import Any

from mcp import Client, MCPError
from mcp.types import CONNECTION_CLOSED

from groot.errors import ToolError
from groot.tools.connect import reason

log = logging.getLogger(__name__)

# How long a server may take to say goodbye.
CLOSE_SECONDS = 5.0


class Link:
    def __init__(
        self, name: str, opened: Callable[[], AbstractAsyncContextManager[Client]]
    ) -> None:
        """`opened` opens a new connection each time it is called."""
        self._name = name
        self._opened = opened
        self._connecting = asyncio.Lock()
        self._leave = asyncio.Event()
        self._client: Client | None = None
        self._keeper: asyncio.Task[None] | None = None

    async def run[T](self, work: Callable[[Client], Coroutine[object, object, T]]) -> T:
        """`work` with the connected client. Raises ToolError, saying why, when the server
        can't be reached or is lost meanwhile. Never tried twice: it may have been done."""
        client, keeper = await self._connected()
        doing = asyncio.create_task(work(client))
        try:
            await asyncio.wait({doing, keeper}, return_when=asyncio.FIRST_COMPLETED)
            if _cut_off(doing):
                # The call hears that before the task that knows why has ended.
                await asyncio.wait({keeper}, timeout=CLOSE_SECONDS)
            if keeper.done() and (not doing.done() or doing.cancelled() or doing.exception()):
                raise ToolError(_why(keeper))
            return doing.result()
        finally:
            doing.cancel()
            await asyncio.gather(doing, return_exceptions=True)

    async def close(self) -> None:
        self._leave.set()
        if self._keeper is not None:
            await asyncio.wait({self._keeper}, timeout=CLOSE_SECONDS)
            await _end(self._keeper)

    async def _connected(self) -> tuple[Client, asyncio.Task[None]]:
        async with self._connecting:
            if self._client is not None and self._keeper is not None and not self._keeper.done():
                return self._client, self._keeper
            ready: asyncio.Future[Client] = asyncio.get_running_loop().create_future()
            keeper = asyncio.create_task(self._keep(ready))
            keeper.add_done_callback(self._lost)
            either: set[asyncio.Future[Client] | asyncio.Future[None]] = {ready, keeper}
            try:
                await asyncio.wait(either, return_when=asyncio.FIRST_COMPLETED)
            except asyncio.CancelledError:
                await _end(keeper)
                raise
            if not ready.done():
                raise ToolError(_why(keeper))
            self._client, self._keeper = ready.result(), keeper
            return self._client, keeper

    async def _keep(self, ready: asyncio.Future[Client]) -> None:
        async with self._opened() as client:
            ready.set_result(client)
            await self._leave.wait()

    def _lost(self, keeper: asyncio.Task[None]) -> None:
        if not self._leave.is_set():
            # Its name only: an error may repeat what was asked.
            log.info("the connection to %s ended", self._name)
        if not keeper.cancelled():
            # Looked at, so asyncio doesn't report it again.
            keeper.exception()


def _cut_off(call: asyncio.Task[Any]) -> bool:
    if not call.done() or call.cancelled():
        return False
    failed = call.exception()
    return isinstance(failed, MCPError) and failed.code == CONNECTION_CLOSED


def _why(keeper: asyncio.Task[None]) -> str:
    failed = None if keeper.cancelled() else keeper.exception()
    return reason(failed) if failed is not None else "the connection was closed"


async def _end(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
