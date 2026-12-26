"""Answers to what went on in the background, until a client has told the user.

The client that asked has its reply already, so it can't be sent this one. Instead a
client on the same device keeps asking for the next (`GET /finished`): the voice runtime,
which shows it through the Mac helper and says it when nobody is talking. A run only
leaves for the background while such a client listens (`listening`), so no answer is ever
left without a way to the user. Kept in memory only, like the conversation.
"""

import asyncio
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel

from groot.core.events import EventResult

# A client that asked for the next one this recently is only between two requests.
BETWEEN_SECONDS = 10.0


class FinishedWork(BaseModel):
    id: str
    # What was asked, cut short, and the client that asked it.
    question: str
    client: str
    result: EventResult


@dataclass(frozen=True)
class _Kept:
    # None: for whichever client asks first.
    device: str | None
    work: FinishedWork


class Finished:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._kept: list[_Kept] = []
        self._heard: dict[str, float] = {}
        self._waiting: dict[str, int] = {}
        self._changed = asyncio.Event()

    def listening(self, device: str | None) -> bool:
        """Whether a client on `device` is there to tell the user."""
        if device is None:
            return False
        heard = self._heard.get(device)
        return bool(self._waiting.get(device)) or (
            heard is not None and self._clock() - heard < BETWEEN_SECONDS
        )

    def put(self, result: EventResult, *, device: str | None, question: str, client: str) -> None:
        work = FinishedWork(id=uuid.uuid4().hex, question=question, client=client, result=result)
        self._kept.append(_Kept(device, work))
        self._changed.set()

    async def next(self, device: str, *, after: str | None, wait: float) -> FinishedWork | None:
        """The oldest answer for `device`, waiting up to `wait` seconds for one. `after` is
        the one it has told: until a client says so it is kept, and given again."""
        self._kept = [kept for kept in self._kept if kept.work.id != after]
        self._waiting[device] = self._waiting.get(device, 0) + 1
        try:
            async with asyncio.timeout(wait):
                while (found := self._for(device)) is None:
                    self._changed.clear()
                    await self._changed.wait()
                return found
        except TimeoutError:
            return None
        finally:
            self._waiting[device] -= 1
            self._heard[device] = self._clock()

    def _for(self, device: str) -> FinishedWork | None:
        return next((kept.work for kept in self._kept if kept.device in (None, device)), None)
