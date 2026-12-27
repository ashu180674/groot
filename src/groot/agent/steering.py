"""Steering a run while it works: stop, pause, resume, correct.

The user can talk over a task. Each of these lands here from `handle(event)`,
and the loop looks at it at safe points only: before a model call, while
waiting for one (which a stop or a correction cancels: nothing was appended
to the transcript yet, so it stays valid), and before each tool call. A step
already sent to the Mac is never cut off halfway by a correction: it is
short, and a half-done click is worse than a finished one. Instead the loop
releases anything held and makes the model look again before it acts. A step
that waits (a wait, a batch, a countdown) is given up on at a stop, and the
helper is told to end it.
"""

import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Any, Literal

# A paused task waits this long for "resume", then stops by itself, so a
# forgotten pause never leaves the helper's control open.
PAUSE_LIMIT_SECONDS = 600.0

type Interruption = Literal["stopped", "corrected"]


@dataclass
class Steering:
    """What the user said to a run in progress. One per run; safe to share
    between the request doing the run and the ones steering it."""

    # Whether the user has asked for something to be done after this run.
    followed: bool = False
    # Whether the latest correction came without Groot's name: it may be other talk.
    overheard: bool = False
    _stopped: bool = False
    _paused: bool = False
    _corrections: list[str] = field(default_factory=list)
    _changed: asyncio.Event = field(default_factory=asyncio.Event)
    _resumed: asyncio.Event = field(default_factory=asyncio.Event)
    _halted: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def stopped(self) -> bool:
        return self._stopped

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def corrected(self) -> bool:
        return bool(self._corrections)

    def stop(self) -> None:
        self._stopped = True
        self._paused = False
        self._resumed.set()
        self._changed.set()
        self._halted.set()

    def pause(self) -> None:
        if self._stopped:
            return
        self._paused = True
        self._resumed.clear()

    def resume(self) -> None:
        self._paused = False
        self._resumed.set()

    def correct(self, text: str, *, overheard: bool = False) -> None:
        """The user's own words, changing or adding to what they asked."""
        self.overheard = overheard and (self.overheard or not self._corrections)
        self._corrections.append(text)
        # A correction is also a resume: the user is back and has said what next.
        self.resume()
        self._changed.set()

    def take_corrections(self) -> list[str]:
        taken, self._corrections = self._corrections, []
        if not self._stopped:
            self._changed.clear()
        return taken

    async def race[T](self, work: Awaitable[T]) -> T | Interruption:
        """`work`, unless a stop or a correction comes first: it is then
        cancelled and the reason returned."""
        if self._stopped:
            return "stopped"
        if self._corrections:
            return "corrected"
        task = asyncio.ensure_future(work)
        if await _finishes(task, self._changed):
            return task.result()
        return "stopped" if self._stopped else "corrected"

    async def unless_stopped[T](self, work: Awaitable[T]) -> T | Literal["stopped"]:
        """`work`, unless a stop comes first: it is then given up on. A
        correction lets it finish."""
        if self._stopped:
            return "stopped"
        task = asyncio.ensure_future(work)
        if await _finishes(task, self._halted):
            return task.result()
        return "stopped"

    async def hold_while_paused(self) -> bool:
        """Waits out a pause. True when there was one (the screen may have
        changed meanwhile); a pause left too long becomes a stop."""
        if not self._paused:
            return False
        try:
            await asyncio.wait_for(self._resumed.wait(), PAUSE_LIMIT_SECONDS)
        except TimeoutError:
            self.stop()
        return True


async def _finishes[T](task: asyncio.Future[T], given_up: asyncio.Event) -> bool:
    """Whether `task` ends before `given_up` is set. It is never left running, also
    when whoever waits for it is cancelled."""
    signal = asyncio.ensure_future(given_up.wait())
    either: set[asyncio.Future[Any]] = {task, signal}
    try:
        await asyncio.wait(either, return_when=asyncio.FIRST_COMPLETED)
        return task.done()
    finally:
        signal.cancel()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
