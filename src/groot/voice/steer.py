"""Listening while Groot works on a task, for what the user says to it.

In a conversation, the microphone stays open while a task on the Mac runs.
Each thing said is sorted by `domain/intent.py`: a stop, a pause, carrying on,
a correction ("no, the other one"), something for afterwards ("then open my
calendar") or anything said after the wake phrase goes to the task at once, as
a steer. In an armed conversation a new command ("open Slack") starts at once,
so Groot follows you as you change your mind: the task makes way for it, going on
in the background, or ending if it is on the Mac. The rest of a sentence the user
paused in ("... and assign it to me", said within a few seconds) is put back
together with the question and asked whole the same way. Everything else (filler,
someone else talking, a video) is background and is dropped on the device.
While the microphone also records what another app plays, any of it could be that
app's words: only a stop or something said after the wake phrase counts.

The microphone is shared: when the helper needs it to hear the answer to a
confirmation card, or to say something, this listener lets go of it until
that is over, so a reply to the card can never be taken for a steer.
"""

import threading
import time
from collections.abc import Callable
from typing import Any

from groot.domain.intent import Intent, addressed, classify, continues, pause_scale, steers
from groot.voice.audio import FRAME_SECONDS, FrameSource, loudness
from groot.voice.base import Microphone, Transcriber, TranscriptStream
from groot.voice.endpoint import Endpointer
from groot.voice.phrases import after_last_wake, after_wake, contains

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
        steer: Callable[[str, Intent, bool], None],
        emit: Callable[[dict[str, Any]], None],
        switch: Callable[[str, bool], None] | None = None,
        asked: str = "",
    ) -> None:
        """`switch` gets what to do instead, and whether the task may go on beside it."""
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
        if self._microphone.hears_playback():
            self._endpointer.played(self._at)
        # The buddy keeps showing it hears you while Groot works.
        self._emit({"event": "level", "level": level})
        self._endpointer.sounded(self._at, level)
        if stream.feed(frame):
            self._endpointer.heard(self._at)
        self._endpointer.adjust(pause_scale(stream.so_far()))
        if self._endpointer.finished(self._at):
            said = stream.finish()
            over_playback = self._endpointer.over_playback
            self._stream = self._transcriber.open()
            self._endpointer = Endpointer(self._pause)
            self.heard(said, over_playback=over_playback)

    def heard(self, said: str, *, over_playback: bool = False) -> None:
        """One thing said while the task runs: a steer, or background."""
        if over_playback and not contains(said, self._wake) and classify(said) is not Intent.STOP:
            return
        woken = contains(said, self._wake)
        text = after_wake(said, self._wake) if woken else said
        intent = classify(text)
        if woken and intent is Intent.REQUEST:
            # Said twice over ("Groot, stop! Groot, stop!"), the last call is the one.
            again = after_last_wake(said, self._wake)
            if steers(classify(again)):
                text, intent = again, classify(again)
        if not text.strip():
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
            self._tell(whole, "continue", woken)
            self._switch(whole, False)
            return
        if self._switch is not None and intent is Intent.REQUEST and (woken or addressed(text)):
            # A new command: do this now, with the task in hand out of the way.
            self.last = intent
            self._tell(text, "switch", woken)
            self._switch(text, True)
            return
        if not (woken or steers(intent)):
            return
        self.last = intent
        self._tell(text, intent.value, woken)
        self._steer(text, intent, woken)

    def _tell(self, text: str, intent: str, named: bool) -> None:
        """Lets the helper know at once: a yes it holds may no longer stand."""
        self._emit({"event": "steer", "text": text, "intent": intent, "overhearing": not named})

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
