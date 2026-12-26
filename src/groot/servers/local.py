"""A server that keeps something of the user's on this machine, whole.

MCPServer runs each call to a plain function in a thread of its own, and Groot does
several things at once. Two calls would then share one database transaction, or read
the same file and each write it back without what the other added. Here they take
turns, so what a call has read still holds when it writes.
"""

import functools
import inspect
import threading
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from mcp.server.mcpserver import MCPServer

type Lifespan = Callable[[MCPServer], AbstractAsyncContextManager[None]]


class LocalServer(MCPServer):
    def __init__(self, name: str, *, instructions: str, lifespan: Lifespan | None = None) -> None:
        self._turn = threading.Lock()
        super().__init__(name, instructions=instructions, lifespan=lifespan)

    def add_tool(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        # An `async` tool waits for something elsewhere, such as a website: it must not
        # hold up the others, nor keep anything over a wait.
        if inspect.iscoroutinefunction(fn):
            super().add_tool(fn, *args, **kwargs)
            return

        @functools.wraps(fn)
        def in_turn(*given: Any, **named: Any) -> Any:
            with self._turn:
                return fn(*given, **named)

        super().add_tool(in_turn, *args, **kwargs)
