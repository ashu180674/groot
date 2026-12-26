"""One conversation's open connection to the ChatGPT plan.

A task on the Mac is many short model turns. Over plain requests each one
sends the whole conversation again, screenshots included; over the Responses
API's WebSocket the service remembers the conversation for as long as the
connection is open, so each turn sends only what is new. Nothing is stored on
OpenAI's side either way (`store: false`): what it remembers goes with the
connection.

The connection only ever saves time. Whatever goes wrong with it (refused,
closed, quiet, an error) ends it with ConnectionLost, and the caller sends the
whole transcript as a plain request instead.
"""

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

import openai
from openai.resources.responses.responses import AsyncResponsesConnection
from openai.types.responses import Response, ResponseInputItemParam
from openai.types.responses.responses_client_event_param import ResponseCreate
from websockets.exceptions import WebSocketException

from groot.errors import GrootError, LLMError
from groot.llm.base import TextSink
from groot.llm.openai import AnswerText

type Connect = Callable[[], Awaitable[AsyncResponsesConnection]]

# How long to wait for the connection to open, and for the service to start answering.
OPEN_SECONDS = 3.0
FIRST_EVENT_SECONDS = 6.0
# Between later events: a hard question can be thought about for minutes. A
# dead connection is noticed sooner, by the pings websockets sends.
NEXT_EVENT_SECONDS = 300.0
# Unused this long, it is closed; the next question opens another.
IDLE_SECONDS = 120.0
# The service ends a connection at 60 minutes: replaced before that.
LIFETIME_SECONDS = 55 * 60.0


class ConnectionLost(LLMError):
    """The open connection can't answer this turn; a plain request still can."""


def now() -> float:
    """Wall-clock time, which goes on while the Mac sleeps."""
    return time.time()


@dataclass
class _Open:
    socket: AsyncResponsesConnection
    opened: float
    used: float
    # The service's latest reply here, and how much of the transcript it and
    # everything before it cover. None: the service holds nothing yet.
    reply_id: str | None = None
    covered: int = 0


class KeptConnection:
    def __init__(self, connect: Connect) -> None:
        self._connect = connect
        self._open: _Open | None = None
        self._idle: asyncio.TimerHandle | None = None
        self._closing: set[asyncio.Future[None]] = set()

    @property
    def holds_conversation(self) -> bool:
        """Whether the service has the conversation so far, on a connection still good."""
        live = self._live()
        return live is not None and live.reply_id is not None

    async def respond(
        self,
        request: ResponseCreate,
        transcript: Sequence[ResponseInputItemParam],
        *,
        generate: bool = True,
        on_text: TextSink | None = None,
    ) -> Response:
        """The model's reply to `transcript`, sending what the service doesn't
        have yet. The caller adds the reply's output to the transcript. With
        `generate` off, the service only takes it in, ready for what follows.
        `on_text` gets the answer's text as it arrives."""
        live, finished = self._live(), False
        self._cancel_idle()
        try:
            if live is None:
                self.close()
                live = self._open = _Open(await self._connect(), now(), now())
            event = request.copy()
            event["input"] = list(transcript[live.covered :])
            if live.reply_id is not None:
                event["previous_response_id"] = live.reply_id
            if not generate:
                event["generate"] = False
            await live.socket.send(event)
            response = await _reply(live.socket, on_text)
            finished = True
        except (OSError, WebSocketException, openai.OpenAIError, GrootError) as exc:
            raise ConnectionLost(f"The connection to ChatGPT was lost: {exc}") from exc
        finally:
            if not finished:
                # Also when the user stopped the turn: its reply would still come.
                self.close()
        live.used = now()
        live.reply_id = response.id
        live.covered = len(transcript) + len(response.output)
        if response.status != "completed":
            self.forget()
        self._idle = asyncio.get_running_loop().call_later(IDLE_SECONDS, self.close)
        return response

    def forget(self) -> None:
        """What was sent has changed since: send all of it with the next turn."""
        if self._open is not None:
            self._open.reply_id, self._open.covered = None, 0

    def close(self) -> None:
        """Closes in the background: nothing waits for the goodbye."""
        self._cancel_idle()
        live, self._open = self._open, None
        if live is not None:
            closing = asyncio.ensure_future(_close(live.socket))
            self._closing.add(closing)
            closing.add_done_callback(self._closing.discard)

    def _live(self) -> _Open | None:
        live = self._open
        if live is None:
            return None
        fresh = now() - live.used < IDLE_SECONDS and now() - live.opened < LIFETIME_SECONDS
        return live if fresh else None

    def _cancel_idle(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None


async def _reply(socket: AsyncResponsesConnection, on_text: TextSink | None) -> Response:
    patience, answer = FIRST_EVENT_SECONDS, AnswerText(on_text)
    while True:
        async with asyncio.timeout(patience):
            event = await socket.recv()
        patience = NEXT_EVENT_SECONDS
        answer.feed(event)
        if event.type in ("response.completed", "response.incomplete"):
            return event.response
        if event.type == "response.failed":
            error = event.response.error
            raise ConnectionLost(error.message if error else "the reply failed")
        if event.type == "error":
            raise ConnectionLost(event.error.message)


async def _close(socket: AsyncResponsesConnection) -> None:
    with contextlib.suppress(OSError, WebSocketException):
        await socket.close()
