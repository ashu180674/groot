"""Groot's whiteboard, as the clients draw it (docs/board.md).

The board server keeps the cards. This adds what a live card shows: the tool it names is
called by code, through the agent loop's own checks (`AgentLoop.read_live`), and what came
back is drawn from its shape (domain/board/data.py). So data on the board costs the model
nothing, and is kept in memory only.

A live card is read when it is drawn, when a client looks at the board, and after anything
Groot changed on the server it asks (`ToolHub.on_change`). Clients hear of every change by
asking for what is after the revision they have (`next`), as with core/finished.py.
"""

import asyncio
import json
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Any, Protocol

from pydantic import BaseModel

from groot.agent.follow import Changed, Followed, Reading
from groot.core.finished import BETWEEN_SECONDS
from groot.core.timeline import tool_words
from groot.domain.board.blocks import Block, BoardError
from groot.domain.board.data import View, drawn, said
from groot.domain.text import truncate
from groot.errors import ToolError
from groot.tools.hub import SEPARATOR, RegisteredTool, ToolHub, in_its_words

BOARD = "whiteboard"
# A card read this recently isn't read again only because someone looks.
FRESH_SECONDS = 20.0
# The same for what may ask a service elsewhere: a server the user added, or a made tool.
OUTSIDE_SECONDS = 300.0
ERROR_CHARS = 300
UNSEEN = "No screen shows the board right now: also give the answer in words."
NO_SCREEN = "No screen that can show the board is connected right now."


class Reads(Protocol):
    async def __call__(
        self, name: str, arguments: dict[str, object], *, now: datetime, request_id: str
    ) -> Reading: ...


class CardView(BaseModel):
    """One card, ready to draw."""

    id: str
    title: str
    kept: bool
    wide: bool
    changed: datetime
    blocks: list[Block]
    # The tool a live card asks, in words, and when it last answered.
    source: str = ""
    read_at: datetime | None = None
    # Why it couldn't be read the last time. What it showed before stays.
    problem: str = ""


class Window(BaseModel):
    """The last time the user had Groot open or close the board."""

    # Another each time, so a client does it once and never for an old one.
    id: str
    open: bool


class BoardView(BaseModel):
    revision: str
    cards: list[CardView]
    window: Window | None = None


@dataclass
class _Shown:
    """What a live card showed when it was last read."""

    blocks: Sequence[Block] = ()
    read_at: datetime | None = None
    problem: str = ""
    # When it was last asked, and how often: only the last answer counts.
    asked: float = float("-inf")
    times: int = 0


class Board:
    def __init__(
        self,
        hub: ToolHub,
        read: Reads,
        tz: tzinfo,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._hub = hub
        self._read = read
        self._tz = tz
        self._clock = clock
        # What the server has. None: read it again before showing it.
        self._cards: list[dict[str, Any]] | None = None
        self._edition = 0
        # By the card's id and when it was changed: a card told to show something else
        # starts anew.
        self._shown: dict[tuple[str, str], _Shown] = {}
        # Of this run of the service, so a client never takes an older one's for it.
        self._run = uuid.uuid4().hex[:8]
        self._count = 0
        self._window: Window | None = None
        self._changed = asyncio.Event()
        self._waiting = 0
        self._heard = float("-inf")
        # Reading again on their own after a change.
        self.reading: set[asyncio.Task[None]] = set()

    @property
    def on(self) -> bool:
        return self._hub.lookup(f"{BOARD}{SEPARATOR}show") is not None

    @property
    def watched(self) -> bool:
        """Whether a client that shows the board is there."""
        return self._waiting > 0 or self._clock() - self._heard < BETWEEN_SECONDS

    async def close(self) -> None:
        for task in self.reading:
            task.cancel()
        await asyncio.gather(*self.reading, return_exceptions=True)

    # For clients

    async def view(self) -> BoardView:
        if not self.on:
            raise ToolError("the board is off: turn it on in Settings → MCP Servers")
        cards = await self._load()
        return BoardView(
            revision=self._revision,
            cards=[self._card(card) for card in cards],
            window=self._window,
        )

    async def next(self, after: str | None, wait: float) -> BoardView | None:
        """The board once it is no longer as it was at `after`. None: nothing changed
        in `wait` seconds."""
        self._waiting += 1
        try:
            async with asyncio.timeout(wait or None):
                while after == self._revision and wait:
                    self._changed.clear()
                    await self._changed.wait()
        except TimeoutError:
            return None
        finally:
            self._waiting -= 1
            self._heard = self._clock()
        return None if after == self._revision else await self.view()

    async def refresh(self, card_id: str | None = None) -> None:
        """Reads again what is live: one card, or all that weren't read just now."""
        cards = [card for card in await self._load() if card["live"]]
        if card_id is None:
            cards = [card for card in cards if self._is_due(card)]
        else:
            cards = [card for card in cards if card["id"] == card_id]
        await asyncio.gather(*(self._ask(card) for card in cards))

    async def keep(self, card_id: str, *, keep: bool) -> None:
        await self._change("keep_card", card_id=card_id, keep=keep)

    async def remove(self, card_id: str) -> None:
        await self._change("remove_card", card_id=card_id)

    async def restore(self, card_id: str) -> None:
        await self._change("put_back_card", card_id=card_id)

    async def clear(self) -> None:
        """Takes down everything that isn't kept."""
        await self._hub.call_user_json(f"{BOARD}{SEPARATOR}clear", {})

    # For the agent loop and the hub

    async def follow(self, change: Changed) -> Followed:
        """Opens or closes the board where it is shown. Reads what a card the model just
        made live shows, and tells the model what kind of thing it is. A card that can't be
        drawn is as if it was never made."""
        if change.tool.server.name != BOARD:
            return Followed()
        if change.tool.tool_name == "window":
            return self._turn(open=json.loads(change.result)["open"])
        if change.tool.tool_name != "show":
            return Followed()
        card_id = json.loads(change.result)["id"]
        card = next((card for card in await self._load() if card["id"] == card_id), None)
        if card is None:
            return Followed()
        line, untrusted = "", False
        if card["live"]:
            reading = await self._ask(card, now=change.now, request_id=change.request_id)
            untrusted = reading.untrusted
            if problem := self._of(card).problem:
                await self._change("not_drawn", card_id=card_id)
                return Followed(f"Not drawn: {problem}", failed=True, untrusted=untrusted)
            line = f"It shows {said(self._of(card).blocks)}."
        self._publish()
        if not self.watched:
            line = f"{line} {UNSEEN}".strip()
        return Followed(line, untrusted=untrusted)

    def changed(self, tool: RegisteredTool) -> None:
        """A tool changed something: what the board shows of its server is read again."""
        if tool.server.name == BOARD:
            self._cards = None
            self._edition += 1
            if tool.tool_name not in ("show", "window"):
                # A card just drawn is shown once it has been read, and the board opened
                # or closed, in `follow`.
                self._publish()
            return
        asking = f"{tool.server.name}{SEPARATOR}"
        for card in self._cards or ():
            if card["live"].startswith(asking):
                task = asyncio.ensure_future(self._again(card))
                self.reading.add(task)
                task.add_done_callback(self.reading.discard)

    # Inside

    @property
    def _revision(self) -> str:
        return f"{self._run}-{self._count}"

    def _turn(self, *, open: bool) -> Followed:
        if not self.watched:
            return Followed(NO_SCREEN, failed=True)
        self._publish()
        self._window = Window(id=self._revision, open=open)
        return Followed()

    def _publish(self) -> None:
        self._count += 1
        self._changed.set()

    async def _change(self, tool: str, **arguments: object) -> None:
        await self._hub.call_internal_json(f"{BOARD}{SEPARATOR}{tool}", arguments)

    async def _load(self) -> list[dict[str, Any]]:
        while (cards := self._cards) is None:
            edition = self._edition
            read = await self._hub.call_internal_json(f"{BOARD}{SEPARATOR}cards", {})
            if edition != self._edition:
                # Changed while it was read: this may be the board from before.
                continue
            cards = self._cards = read["cards"]
            keys = {_key(card) for card in cards}
            self._shown = {key: shown for key, shown in self._shown.items() if key in keys}
        return cards

    def _of(self, card: dict[str, Any]) -> _Shown:
        return self._shown.setdefault(_key(card), _Shown())

    def _is_due(self, card: dict[str, Any]) -> bool:
        tool = self._hub.lookup(card["live"])
        is_near = tool is not None and not tool.server.added
        since = self._clock() - self._of(card).asked
        return since > (FRESH_SECONDS if is_near else OUTSIDE_SECONDS)

    async def _again(self, card: dict[str, Any]) -> None:
        await self._ask(card)

    async def _ask(
        self, card: dict[str, Any], *, now: datetime | None = None, request_id: str = ""
    ) -> Reading:
        """Asks a live card's tool. Without a request there is no timeline to be on, so
        what it returned is nowhere but on the card."""
        shown = self._of(card)
        shown.asked = self._clock()
        shown.times = asking = shown.times + 1
        now = now or datetime.now(self._tz)
        reading = await self._read(card["live"], card["arguments"], now=now, request_id=request_id)
        if asking != shown.times:
            return reading
        try:
            if reading.failed:
                raise BoardError(reading.content)
            view: View = card["view"]
            shown.blocks = drawn(reading.content, view=view, fields=card["fields"], tz=self._tz)
            shown.read_at, shown.problem = now, ""
        except BoardError as exc:
            shown.problem = truncate(in_its_words(str(exc)), ERROR_CHARS)
        if not request_id:
            self._publish()
        return reading

    def _card(self, card: dict[str, Any]) -> CardView:
        shown = self._of(card) if card["live"] else _Shown()
        return CardView(
            id=card["id"],
            title=card["title"],
            kept=card["kept"],
            wide=card["wide"],
            changed=card["changed"],
            blocks=list(shown.blocks) if card["live"] else card["blocks"],
            source=tool_words(card["live"]) if card["live"] else "",
            read_at=shown.read_at,
            problem=shown.problem,
        )


def _key(card: dict[str, Any]) -> tuple[str, str]:
    return card["id"], card["changed"]
