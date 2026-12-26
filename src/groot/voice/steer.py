"""Listening while Groot works on a task, for what the user says to it.

In a conversation, the microphone stays open while a task on the Mac runs.
Each thing said is sorted by `domain/intent.py`: a stop, a pause, carrying on,
a correction ("no, the other one"), something for afterwards ("then open my
calendar") or anything said after the wake phrase goes to the task at once, as
a steer. In an armed conversation a new command ("open Slack") replaces the
task: it is stopped at once and the new one starts, so Groot follows you as
you change your mind. The rest of a sentence the user paused in ("... and
assign it to me", said within a few seconds) is put back together with the
question and asked whole the same way. Everything else (filler, someone else talking, a
video) is background and is dropped on the device.

The microphone is shared: when the helper needs it to hear the answer to a
confirmation card, or to say something, this listener lets go of it until
that is over, so a reply to the card can never be taken for a steer.
"""

import threading
import time
from collections.abc import Callable
from typing import Any

from groot.domain.intent import (
    Intent,
    addressed,
    background_word,
    classify,
    continues,
    pause_scale,
    steers,
)
from groot.voice.audio import FRAME_SECONDS, FrameSource, loudness
from groot.voice.base import Microphone, Transcriber, TranscriptStream
from groot.voice.endpoint import Endpointer
from groot.voice.phrases import after_wake, contains

READ_TIMEOUT = 0.2


# How long after a question the rest of its sentence may still arrive.
CONTINUE_SECONDS = 4.0


class SteerListener:
    def __init__(
        self,
        *,
        microphone: Microphone,
        transcriber: Transcriber,
        speech: threading.Lock,
        yield_mic: threading.Event,
        pause: float,
        wake: list[list[str]],
        steer: Callable[[str, Intent], None],
        emit: Callable[[dict[str, Any]], None],
        switch: Callable[[str], None] | None = None,
        asked: str = "",
    ) -> None:
        self._microphone = microphone
        self._transcriber = transcriber
        self._speech = speech
        self._yield = yield_mic
        self._pause = pause
        self._wake = wake
        self._steer = steer
        self._emit = emit
        self._switch = switch
        # The question the task answers, and when it was asked: the rest of
        # its sentence may still come.
        self._asked = asked
        self._asked_at = time.monotonic()
        self._source: FrameSource | None = None
        self._stream: TranscriptStream | None = None
        self._endpointer = Endpointer(pause)
        self._at = 0.0
        # The last intent passed on, so the runtime can end the session after "that's all".
        self.last: Intent | None = None

    def step(self) -> None:
        """Hears at most one frame (about READ_TIMEOUT); passes on a finished steer."""
        if self._yield.is_set():
            self.close()
            self._yield.wait(READ_TIMEOUT)
            return
        if self._source is None and not self._open():
            threading.Event().wait(READ_TIMEOUT)
            return
        source, stream = self._source, self._stream
        if source is None or stream is None:
            return
        frame = source.read(READ_TIMEOUT)
        if frame is None:
            return
        self._at += FRAME_SECONDS
        level = loudness(frame)
        # The buddy keeps showing it hears you while Groot works.
        self._emit({"event": "level", "level": level})
        self._endpointer.sounded(self._at, level)
        if stream.feed(frame):
            self._endpointer.heard(self._at)
            if self._transcriber.streams_words:
                self._endpointer.adjust(pause_scale(stream.partial()))
        if self._endpointer.finished(self._at):
            said = stream.finish()
            self._stream = self._transcriber.open()
            self._endpointer = Endpointer(self._pause)
            self.heard(said)

    def heard(self, said: str) -> None:
        """One thing said while the task runs: a steer, or background."""
        woken = contains(said, self._wake)
        text = after_wake(said, self._wake) if woken else said
        intent = classify(text)
        if not text.strip():
            return
        if (word := background_word(text)) is not None:
            # Meant for the task in the background: this one goes on.
            self._emit({"event": "steer", "text": text, "intent": word.value})
            self._steer(text, word)
            return
        if (
            self._switch is not None
            and self._asked
            and intent is Intent.REQUEST
            and continues(text)
            and time.monotonic() - self._asked_at <= CONTINUE_SECONDS
        ):
            # The user paused mid-sentence: ask the whole sentence instead.
            whole = f"{self._asked.rstrip(' .')} {text}"
            self.last = intent
            self._emit({"event": "steer", "text": whole, "intent": "continue"})
            self._switch(whole)
            return
        if self._switch is not None and intent is Intent.REQUEST and (woken or addressed(text)):
            # A new command: drop the task in hand and do this instead.
            self.last = intent
            self._emit({"event": "steer", "text": text, "intent": "switch"})
            self._switch(text)
            return
        if not (woken or steers(intent)):
            return
        self.last = intent
        self._emit({"event": "steer", "text": text, "intent": intent.value})
        self._steer(text, intent)

    def close(self) -> None:
        if self._stream is not None:
            self._stream.cancel()
            self._stream = None
        if self._source is not None:
            self._source.close()
            self._source = None
            self._speech.release()

    def _open(self) -> bool:
        # Never wait for the microphone: whoever has it (the confirmation card,
        # a spoken prompt) comes first.
        if not self._speech.acquire(blocking=False):
            return False
        try:
            self._source = self._microphone.open()
        except BaseException:
            self._speech.release()
            raise
        self._stream = self._transcriber.open()
        self._endpointer = Endpointer(self._pause)
        self._at = 0.0
        return True
