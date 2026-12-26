"""What the agent loop and Groot's whiteboard tell each other (core/board.py).

The loop has none of the board's own code. After a change of Groot's own data it asks whether
something follows from it, and gets a line for the model back. Drawing a live card is
one: what it shows is read by code, with the loop's checks, and the model only hears
what kind of thing came.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

from groot.tools.hub import RegisteredTool


@dataclass(frozen=True)
class Reading:
    """What a tool that only reads returned to Groot's own code."""

    # The reason, when it failed.
    content: str
    failed: bool = False
    # Whether other people may have written it.
    untrusted: bool = False


@dataclass(frozen=True)
class Changed:
    """A change that was just made, unasked."""

    tool: RegisteredTool
    arguments: Mapping[str, object]
    result: str
    now: datetime
    request_id: str


@dataclass(frozen=True)
class Followed:
    # Said to the model with the tool's own result. Empty: nothing more to say.
    line: str = ""
    failed: bool = False
    untrusted: bool = False


type Follow = Callable[[Changed], Awaitable[Followed]]
