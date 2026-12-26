"""The link to the macOS helper, which does every step on the user's Mac.

The helper listens on loopback only and writes its port and a fresh token to
`helper.json` in the data directory (readable only by the user) each time it
starts. It acts only while it is waiting for an answer to a question it sent,
and refuses everything after the user presses Esc.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx2
from mcp.server.mcpserver.exceptions import ToolError

NOT_RUNNING = "The Groot helper isn't running on this Mac, so Groot can't control it."
# Long enough for the user to answer a confirmation the helper is showing.
TIMEOUT_SECONDS = 120.0


@dataclass(frozen=True)
class Pointer:
    """The user's own pointer, in the screenshot's pixels; `inside` is False when
    it is beyond the picture (x and y then sit on the nearest edge)."""

    x: int
    y: int
    inside: bool


@dataclass(frozen=True)
class Region:
    """The part of the previous screenshot a zoom shows, in that screenshot's pixels."""

    x: int
    y: int
    width: int
    height: int
    zoom: float


@dataclass(frozen=True)
class Screenshot:
    """The display the task's app is on, as a JPEG, in the pixels the model clicks in."""

    image_base64: str
    width: int
    height: int
    app: str
    # Which display this is, of how many: 1 is the main display.
    display: int = 1
    displays: int = 1
    display_name: str = ""
    pointer: Pointer | None = None
    region: Region | None = None


@dataclass(frozen=True)
class HelperReply:
    note: str
    screen: Screenshot | None = None
    # Where the helper's time went, in ms: "act", "settle", "capture".
    timings: dict[str, int] = field(default_factory=dict)
    # What a window holds, for a background step: it is read, never pictured.
    window: str = ""
    # What the user answered the step's card with, when it was neither a yes nor
    # a no ("change Friday to Monday"). The step was then not done.
    said: str = ""


class Helper(Protocol):
    async def send(self, command: dict[str, Any]) -> HelperReply:
        """Run one step on the Mac. Raises ToolError with the helper's reason if
        refused; a card the user answered in their own words is a reply (`said`)."""
        ...


class HttpHelper:
    def __init__(
        self,
        link_path: Path,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        timeout: float = TIMEOUT_SECONDS,
    ):
        self._link_path = link_path
        self._timeout = timeout
        self._transport = transport
        # One client for the server's life: building one per step costs more
        # than the step's own trip over loopback.
        self._http: httpx2.AsyncClient | None = None

    def _client(self) -> httpx2.AsyncClient:
        if self._http is None:
            self._http = httpx2.AsyncClient(timeout=self._timeout, transport=self._transport)
        return self._http

    async def send(self, command: dict[str, Any]) -> HelperReply:
        # Read per call: the helper writes a new port and token each launch.
        try:
            link = json.loads(self._link_path.read_text())
            url = f"http://127.0.0.1:{int(link['port'])}/control"
            token = str(link["token"])
        except (OSError, ValueError, KeyError, TypeError):
            raise ToolError(NOT_RUNNING) from None
        try:
            response = await self._client().post(
                url, json=command, headers={"Authorization": f"Bearer {token}"}
            )
            body: dict[str, Any] = response.json()
        except httpx2.ConnectError:
            raise ToolError(NOT_RUNNING) from None
        except (httpx2.HTTPError, ValueError) as exc:
            raise ToolError(f"The Groot helper did not answer: {type(exc).__name__}") from None
        if not body.get("ok"):
            reason = str(body.get("error") or "The Groot helper refused that step.")
            said = body.get("said")
            if isinstance(said, str) and said.strip():
                return HelperReply(reason, timings=_timings(body.get("timing")), said=said.strip())
            raise ToolError(reason)
        return parse_reply(body)


def parse_reply(body: dict[str, Any]) -> HelperReply:
    timings = _timings(body.get("timing"))
    screen = body.get("screen")
    if not isinstance(screen, dict):
        return HelperReply(
            note=str(body.get("note", "")), window=str(body.get("window", "")), timings=timings
        )
    return HelperReply(
        note=str(body.get("note", "")),
        screen=Screenshot(
            image_base64=str(screen["image_base64"]),
            width=int(screen["width"]),
            height=int(screen["height"]),
            app=str(screen.get("app", "")),
            display=int(screen.get("display", 1)),
            displays=int(screen.get("displays", 1)),
            display_name=str(screen.get("display_name", "")),
            pointer=_pointer(screen.get("pointer")),
            region=_region(screen.get("region"), screen.get("zoom")),
        ),
        timings=timings,
    )


def _timings(value: object) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    return {
        str(name): int(ms)
        for name, ms in value.items()
        if isinstance(ms, int | float) and not isinstance(ms, bool) and 0 <= ms < 600_000
    }


def _pointer(value: object) -> Pointer | None:
    if not isinstance(value, dict):
        return None
    try:
        return Pointer(int(value["x"]), int(value["y"]), bool(value.get("inside", True)))
    except (KeyError, TypeError, ValueError):
        return None


def _region(value: object, zoom: object) -> Region | None:
    if not isinstance(value, dict):
        return None
    try:
        return Region(
            int(value["x"]),
            int(value["y"]),
            int(value["width"]),
            int(value["height"]),
            float(zoom) if isinstance(zoom, int | float) else 1.0,
        )
    except (KeyError, TypeError, ValueError):
        return None
