"""Work that goes on while the user does something else.

A run starts in front: a client waits for its answer. It leaves for the background
when it is about to take long (a tool being made), has taken long, or the user wants
to say something else. The client then has its reply at once and the run works on, with
the same tools and the same checks. Only one thing changes: the user has turned to
something else, so it can no longer act on their Mac or type into their field. Its
answer is told when it is done (core/finished.py).
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from groot.agent.steering import Steering
from groot.llm.base import ToolSpec

# Runs that go on beside the one in front. One more stays in front until it is done.
AT_ONCE = 3

BACKGROUND_WORK = "background_work"
BACKGROUND_WORK_SPEC = ToolSpec(
    name=BACKGROUND_WORK,
    description=(
        "Stop work of yours that goes on in the background, or pass on to it what the user "
        "just said about it, word for word. Your context lists that work, when there is any."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "do": {"type": "string", "enum": ["stop", "pass_on"]},
        },
        "required": ["id", "do"],
        "additionalProperties": False,
    },
)


class Front:
    """Whether a run is still in front, and whether it can leave."""

    def __init__(self, may_leave: Callable[[], bool] = lambda: False) -> None:
        """`may_leave`: whether there is room in the background, and somebody to tell."""
        self._may_leave = may_leave
        self._left = asyncio.Event()
        self._held = False
        # For now it stays: its answer has begun, or may yet turn out not to be wanted.
        self.kept = False
        self._wish = ""
        # What the user is told as it leaves.
        self.line = ""

    @property
    def left(self) -> bool:
        return self._left.is_set()

    def hold(self) -> bool:
        """The run is about to act where the user is: on their Mac or in their field.
        It then stays in front. False once it has left: it can't any more."""
        if self.left:
            return False
        self._held = True
        return True

    def leave(self, line: str = "", *, anyway: bool = False) -> bool:
        """Go on in the background, telling the user `line`. False when it can't.
        `anyway`: also after it acted on the Mac, which it is then done with."""
        if self.left:
            return True
        if self.kept or (self._held and not anyway) or not self._may_leave():
            return False
        self.line = line
        self._left.set()
        return True

    def leave_when_able(self, line: str) -> None:
        """Leave now, or else as its next step begins."""
        if not self.leave(line):
            self._wish = line

    def go_on(self) -> None:
        """Its next step begins, away from the Mac. What it said so far led up to that:
        its answer is still to come."""
        self.kept = False
        if self._wish:
            self.leave(self._wish)

    async def wait_left(self) -> None:
        await self._left.wait()


@dataclass(eq=False)
class Work:
    """A run, as the user knows it."""

    id: str
    title: str
    since: datetime
    steering: Steering


class Background:
    def __init__(self) -> None:
        self._works: list[Work] = []

    @property
    def full(self) -> bool:
        return len(self._works) >= AT_ONCE

    @property
    def only(self) -> Work | None:
        """The one that goes on, when there is just one."""
        return self._works[0] if len(self._works) == 1 else None

    def add(self, work: Work) -> None:
        self._works.append(work)

    def remove(self, work: Work) -> None:
        self._works.remove(work)

    def stop(self, work_id: str) -> Work | None:
        """The work that was stopped; None when there is none by that id."""
        if (work := self._find(work_id)) is not None:
            work.steering.stop()
        return work

    def pass_on(self, work_id: str, words: list[str]) -> Work | None:
        """`words` are the user's own: the run follows them as it would a correction."""
        if (work := self._find(work_id)) is not None:
            for said in words:
                work.steering.correct(said)
        return work

    def notes(self) -> list[str]:
        """What goes on, for the model."""
        return [
            f"You are still working on this in the background, since {work.since:%H:%M} "
            f"(id {work.id}): “{work.title}”. The user is told when it is done: don't do it "
            "again, or wait for it."
            for work in self._works
        ]

    def _find(self, work_id: str) -> Work | None:
        return next((work for work in self._works if work.id == work_id), None)
