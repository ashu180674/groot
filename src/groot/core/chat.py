"""The user's private chat with Groot in a chat app, such as Discord.

What they write is a question like any typed one, and goes the same way: through
`handle(event)`, into the one conversation Groot has with them. Only the Mac is out of
reach, since they aren't there to watch. A new message never waits for the one before
it, whose work goes on in the background, and what Groot proposes is offered in the
chat, where a yes runs exactly what was shown.

The app itself is behind `Room`: this module knows none of them.
"""

import asyncio
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from groot.agent.loop import Outcome
from groot.core.actions import ActionError, ActionExecutor
from groot.core.events import EventResult, Proposal, UserMessage
from groot.core.finished import Finished
from groot.core.handler import EventHandler
from groot.domain.intent import Intent, classify
from groot.domain.permissions import PermissionLevel
from groot.errors import ChatError, GrootError
from groot.storage.actions import ActionStatus

log = logging.getLogger(__name__)

# How long to wait for finished work before asking again.
FINISHED_WAIT = 25.0

# What a yes means, by the tool's level.
_CONSEQUENCES = {
    PermissionLevel.PRIVATE_WRITE: "Changes only what Groot keeps for you. You can undo it.",
    PermissionLevel.REVERSIBLE_WRITE: "Changes something outside Groot. You can undo it.",
    PermissionLevel.IRREVERSIBLE_WRITE: "Changes something outside Groot. It can't be undone.",
    PermissionLevel.PHYSICAL: "Acts on something in the physical world.",
}


class Room(Protocol):
    """What Groot can do in the chat. Both raise ChatError when the app can't be reached."""

    async def say(self, text: str) -> None: ...

    async def offer(
        self, action_id: str, *, title: str, notes: Sequence[str], details: str
    ) -> None:
        """Shows a write in full, for the user to run or cancel."""


@dataclass(eq=False)
class _Turn:
    """A message being answered."""

    text: str
    work: asyncio.Task[EventResult]
    id: str


@dataclass(eq=False)
class Chat:
    handler: EventHandler
    actions: ActionExecutor
    finished: Finished
    room: Room
    tz: ZoneInfo
    # Who asks, for the request log.
    client: str
    # Seconds before an answer that couldn't be told is tried again.
    retry: float = 5.0
    # Where answers of work in the background come back to. They wait in memory only,
    # so a new id each time Groot starts will do.
    _device: str = field(default_factory=lambda: uuid.uuid4().hex)
    # The latest message, while it is being answered.
    _turn: _Turn | None = None

    async def heard(
        self, text: str, *, about: str | None = None, sent_at: datetime | None = None
    ) -> None:
        """Answers a message. `about` is the one of Groot's that it answers; `sent_at` is
        when it was written, if Groot was away then."""
        if (before := self._turn) is not None:
            if classify(text) in (Intent.STOP, Intent.END):
                await self._stop(before, text)
                return
            await self._steer(before, "stop", make_way=True)
        turn_id = uuid.uuid4().hex
        message = UserMessage(
            text=text,
            client=self.client,
            away=True,
            about=about,
            sent_at=sent_at.astimezone(self.tz) if sent_at else None,
            device=self._device,
            voice_turn=turn_id,
        )
        turn = _Turn(text, asyncio.create_task(self.handler.handle(message)), turn_id)
        self._turn = turn
        try:
            await asyncio.wait({turn.work})
        finally:
            # Not done yet: Groot is going away.
            turn.work.cancel()
            current = self._turn is turn
            if current:
                self._turn = None
        result = self._result(turn)
        try:
            # An answer that comes out of turn says what it belongs to.
            await self._say_result(result, None if current and sent_at is None else text)
        except ChatError as exc:
            log.warning("an answer could not be told yet: %s", exc)
            self.finished.put(result, device=self._device, question=text, client=self.client)

    async def decide(self, action_id: str, *, run: bool) -> str:
        """The user's yes or no to something offered. Returns how it went."""
        now = datetime.now(self.tz)
        try:
            if run:
                result = await self.actions.confirm(action_id, now)
            else:
                result = self.actions.reject(action_id, now)
        except ActionError as exc:
            return f"Nothing was done: {exc}."
        self.handler.decided(result, now)
        match result.status:
            case ActionStatus.EXECUTED:
                return f"Done.\n{result.output}"
            case ActionStatus.REJECTED:
                return "Okay, it won't run."
            case _:
                return f"That didn't work: {result.output}"

    async def waiting(self) -> int:
        """Offers everything that waits for a yes, wherever it was asked for."""
        pending = self.actions.pending(datetime.now(self.tz))
        for action in pending:
            await self._offer(Proposal.of(action))
        return len(pending)

    def forget(self) -> None:
        """The next message starts a new conversation."""
        self.handler.forget_conversation()

    async def tell_finished(self) -> None:
        """Tells the user of work that went on in the background, for as long as it runs.
        An answer that couldn't be told is kept, and tried again."""
        told: str | None = None
        while True:
            work = await self.finished.next(self._device, after=told, wait=FINISHED_WAIT)
            if work is None:
                continue
            try:
                await self._say_result(work.result, work.question)
            except ChatError as exc:
                log.warning("finished work could not be told yet: %s", exc)
                await asyncio.sleep(self.retry)
            else:
                told = work.id

    async def _stop(self, turn: _Turn, said: str) -> None:
        result = await self._steer(turn, said, make_way=False)
        if result.outcome == "ignored":
            # Its work hasn't begun yet, so there is nothing to steer.
            turn.work.cancel()

    async def _steer(self, turn: _Turn, said: str, *, make_way: bool) -> EventResult:
        return await self.handler.handle(
            UserMessage(
                text=said,
                client=self.client,
                steer=True,
                make_way=make_way,
                voice_turn=turn.id,
            )
        )

    def _result(self, turn: _Turn) -> EventResult:
        """How a message was answered, or in words why it wasn't."""
        if turn.work.cancelled():
            return EventResult(request_id=turn.id, answer="Stopped.", outcome=Outcome.STOPPED)
        try:
            return turn.work.result()
        except GrootError as exc:
            answer = f"I couldn't answer that: {exc}"
        except Exception:
            # A bug: for the log.
            log.exception("a message in the chat could not be answered")
            answer = "Something went wrong in Groot, so I couldn't answer that."
        return EventResult(request_id=turn.id, answer=answer, outcome="error")

    async def _say_result(self, result: EventResult, question: str | None) -> None:
        if result.answer:
            await self.room.say(_headed(result.answer, question))
        # Some may have been decided meanwhile, here or on the Mac.
        waiting = {action.id for action in self.actions.pending(datetime.now(self.tz))}
        for proposal in result.proposals:
            if proposal.id in waiting:
                await self._offer(proposal)

    async def _offer(self, proposal: Proposal) -> None:
        consequence = _CONSEQUENCES.get(PermissionLevel(proposal.permission))
        await self.room.offer(
            proposal.id,
            title=proposal.title,
            notes=[*([consequence] if consequence else []), *proposal.cautions],
            details=proposal.details,
        )


def _headed(answer: str, question: str | None) -> str:
    return answer if question is None else f"Re: “{question}”\n\n{answer}"
