"""Tasks that run in the background, behind the user's other windows.

A task the user asked for "in the background" is answered at once and then
worked on here, apart from the conversation and from the lane that tasks in
front wait in. One runs at a time; the next waits for it.

The Mac helper follows each one over a connection of its own (`follow`). A run
starts only once it is followed, because until then the helper takes no
background step, and it is cut off when its follower goes away, because nothing
could be done any more. The follower hears when the run starts, each step, a
pause, and how it ended.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from groot.agent.steering import Steering
from groot.core.events import EventResult
from groot.errors import GrootError

# The helper follows a task as soon as it has the answer that started it.
FOLLOW_WITHIN_SECONDS = 30.0
# A quiet follower hears something this often, so each end notices when the
# other is gone.
HEARTBEAT_SECONDS = 15.0

type Line = dict[str, Any]
type Work = Callable[[], Awaitable[EventResult]]


@dataclass
class BackgroundRun:
    id: str
    title: str
    # Its task on the board, when there is one.
    task_id: str | None
    steering: Steering = field(default_factory=Steering)
    # Its follower went away: it was cut off, not stopped by the user.
    lost: bool = False
    lines: asyncio.Queue[Line | None] = field(default_factory=asyncio.Queue)
    followed: asyncio.Event = field(default_factory=asyncio.Event)

    def tell(self, line: Line) -> None:
        self.lines.put_nowait(line)

    def lose(self) -> None:
        if not self.steering.stopped:
            self.lost = True
            self.steering.stop()


class BackgroundRuns:
    def __init__(self) -> None:
        # Oldest first: the one running, then those waiting for it.
        self._runs: dict[str, BackgroundRun] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._lane = asyncio.Lock()

    @property
    def current(self) -> BackgroundRun | None:
        """The run a word about "the background task" is meant for."""
        return next(iter(self._runs.values()), None)

    def start(self, run: BackgroundRun, work: Work) -> None:
        """Does `work` once `run` is followed and the runs before it are done."""
        self._runs[run.id] = run
        task = asyncio.create_task(self._do(run, work))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def stop(self, run_id: str) -> bool:
        run = self._runs.get(run_id)
        if run is None:
            return False
        run.steering.stop()
        return True

    def follow(self, run_id: str) -> AsyncIterator[Line | None] | None:
        """What happens to a run until it ends, with a None now and then when
        nothing does. No iterator when there is no such run, or it is followed
        already."""
        run = self._runs.get(run_id)
        if run is None or run.followed.is_set():
            return None
        run.followed.set()
        return _lines(run)

    async def close(self) -> None:
        """The service is stopping: whatever runs is cut off."""
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _do(self, run: BackgroundRun, work: Work) -> None:
        try:
            try:
                await asyncio.wait_for(run.followed.wait(), FOLLOW_WITHIN_SECONDS)
            except TimeoutError:
                run.lose()
            async with self._lane:
                run.tell({"started": True})
                result = await work()
            run.tell({"result": result.model_dump(mode="json")})
        except GrootError as exc:
            run.tell({"error": str(exc)})
        finally:
            del self._runs[run.id]
            run.lines.put_nowait(None)


async def _lines(run: BackgroundRun) -> AsyncIterator[Line | None]:
    try:
        while True:
            try:
                line = await asyncio.wait_for(run.lines.get(), HEARTBEAT_SECONDS)
            except TimeoutError:
                yield None
                continue
            if line is None:
                return
            yield line
    finally:
        # Changes nothing for a run that has ended.
        run.lose()
