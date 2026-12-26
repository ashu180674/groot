import asyncio
import queue
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from groot.config import Settings
from groot.domain.intent import COMPLETE, UNFINISHED
from groot.errors import GrootError, VoiceError
from groot.voice import runtime
from groot.voice.audio import FRAME_SECONDS, FrameSource
from groot.voice.barge import after_interrupt, talks_over
from groot.voice.base import Microphone, Synthesizer, Transcriber, TranscriptStream
from groot.voice.chimes import Chimes, Cue
from groot.voice.endpoint import Endpointer
from groot.voice.link import log_emitter, send, serve
from groot.voice.phrases import after_last_wake, after_wake, only_wake, phrases, with_wake
from groot.voice.registry import build_wake
from groot.voice.runtime import ClientAbilities, Engines, Say, VoiceRuntime
from groot.voice.stt.apple import AppleTranscriber
from groot.voice.wake.phrase import PhraseWake


class Room(Microphone, FrameSource):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.frames: queue.Queue[bytes] = queue.Queue()
        self.turns: list[list[str]] = []
        self.opened = False

    def prepare(self) -> None:
        pass

    def open(self) -> FrameSource:
        self.opened = True
        return self

    def close(self) -> None:
        self.opened = False

    def read(self, timeout: float) -> bytes | None:
        try:
            return self.frames.get(timeout=timeout)
        except queue.Empty:
            return None

    def say(self, text: str = "", silence: int = 15) -> None:
        if text:
            self.frames.put(text.encode())
        for _ in range(silence):
            self.frames.put(b"")

    def after_answer(self, *texts: str) -> None:
        """What is said once the next spoken answer has ended, not over it."""
        self.turns.append(list(texts))

    def answered(self) -> None:
        if self.turns:
            for text in self.turns.pop(0):
                self.say(text)


class Words(TranscriptStream):
    def __init__(self, streams_words: bool) -> None:
        self.streams_words = streams_words
        self.heard: list[str] = []

    def feed(self, frame: bytes) -> bool:
        if frame:
            self.heard.append(frame.decode())
        return bool(frame)

    def partial(self) -> str:
        return self.finish() if self.streams_words else ""

    def finish(self) -> str:
        return " ".join(self.heard)

    def cancel(self) -> None:
        self.heard.clear()


class WakeWords(Words):
    """Only the wake recognizer knows the name in this audio sample."""

    def feed(self, frame: bytes) -> bool:
        return super().feed(frame.replace(b"<name>", b"Groot"))


class Listener(Transcriber):
    streams_words = True

    def prepare(self) -> None:
        pass

    def open(self) -> TranscriptStream:
        return Words(self.streams_words)

    def open_wake(self) -> TranscriptStream:
        return WakeWords(self.streams_words)


class Speaker(Synthesizer):
    """Says each answer in `lasting` seconds, unless stopped first."""

    def __init__(self, settings: Settings, mic: Room) -> None:
        super().__init__(settings)
        self.mic = mic
        self.lasting = 0.0
        self.speech: list[tuple[str, bool]] = []
        self.cut: list[str] = []
        self._stopped = threading.Event()

    def prepare(self) -> None:
        pass

    def speak(self, text: str) -> None:
        self._stopped.clear()
        self.speech.append((text, self.mic.opened))
        if self._stopped.wait(self.lasting):
            self.cut.append(text)

    def stop(self) -> None:
        self._stopped.set()

    @property
    def text(self) -> str:
        """Everything said so far, in however many pieces it came."""
        return " ".join(text for text, _ in self.speech)

    def said(self, text: str) -> bool:
        """Waits up to two seconds for `text` to have been said."""
        deadline = time.monotonic() + 2
        while self.text != text and time.monotonic() < deadline:
            time.sleep(0.005)
        return self.text == text


class Device:
    def __init__(self, settings: Settings, *, desktop: bool = False) -> None:
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        self.mic = Room(settings)
        self.listener = Listener(settings)
        self.speaker = Speaker(settings, self.mic)
        self.requests: list[dict[str, object]] = []
        self.resets = 0
        # Each time the service was told a question is on its way, and whether
        # it had been asked anything by then.
        self.prepares: list[tuple[bool, int]] = []
        self.prepared = threading.Event()
        self.unreachable = False
        self.delay = threading.Event()
        self.delay.set()
        self.sent = threading.Event()
        self.reply: dict[str, Any] = {"answer": "Done", "proposals": [{"id": "p"}]}
        # Sentences the service streams before its result.
        self.streamed: list[str] = []
        # What ended in the background, as the service would hand it over.
        self.ended: queue.Queue[dict[str, Any]] = queue.Queue()
        self.runtime = VoiceRuntime(
            settings,
            Engines(
                self.listener, self.speaker, PhraseWake(settings, self.listener), self.mic, Chimes()
            ),
            self,
            self.emit,
            ClientAbilities(can_fill=desktop, can_control=desktop),
        )
        self.spoke = False

    def emit(self, event: dict[str, Any]) -> None:
        # The user answers back only once Groot has stopped speaking.
        if event.get("state") == "speaking":
            self.spoke = True
        elif event.get("state") == "listening" and self.spoke:
            self.spoke = False
            self.mic.answered()
        self.events.put(event)

    def ask(self, event: dict[str, object], say: Say | None = None) -> dict[str, Any]:
        self.requests.append(event)
        self.sent.set()
        for sentence in self.streamed:
            assert say is not None
            say(sentence)
        self.delay.wait(3)
        return self.reply

    def reset(self) -> None:
        self.resets += 1

    def prepare(self, *, in_session: bool) -> None:
        self.prepares.append((in_session, len(self.requests)))
        self.prepared.set()
        if self.unreachable:
            raise GrootError("the service is not running")

    def finished(self, after: str | None) -> dict[str, Any] | None:
        try:
            return self.ended.get(timeout=0.02)
        except queue.Empty:
            return None

    def finish(self, answer: str, *, client: str = "voice") -> None:
        """Work that was asked for from `client` ends in the background."""
        result = {"answer": answer, "proposals": [], "speak": True, "outcome": "ok"}
        self.ended.put({"id": answer, "question": "Q", "client": client, "result": result})

    def command(self, command: str, **fields: object) -> None:
        self.runtime.handle({"command": command, **fields})

    def wait(self, kind: str) -> dict[str, Any]:
        while True:
            event = self.events.get(timeout=3)
            if kind in (event.get("state"), event["event"]):
                return event


@pytest.fixture
def device(settings: Settings) -> Iterator[Device]:
    device = Device(settings)
    yield device
    device.delay.set()
    device.runtime.close()


class EarlyWords(Words):
    """A recognizer that knows the words only once the speaker has gone quiet."""

    def __init__(self) -> None:
        super().__init__(streams_words=False)
        self.quiet = False

    def feed(self, frame: bytes) -> bool:
        self.quiet = not frame
        return super().feed(frame)

    def so_far(self) -> str:
        return self.finish() if self.quiet else ""


@pytest.mark.parametrize(
    ("said", "scale"),
    [("Groot, open my notes.", COMPLETE), ("Groot, open my", UNFINISHED), ("Groot, my cats", 1.0)],
)
def test_the_pause_follows_words_known_only_once_the_speaker_is_quiet(
    device: Device, settings: Settings, monkeypatch: pytest.MonkeyPatch, said: str, scale: float
) -> None:
    # Arrange
    settings.voice_wake = "apple"
    device.listener.streams_words = False
    monkeypatch.setattr(device.listener, "open", EarlyWords)
    monkeypatch.setattr(AppleTranscriber, "open_wake", lambda self: Words(True))
    device.runtime._engines.wake = build_wake(settings, device.listener)
    device.mic.say(said, silence=25)

    # Act
    device.command("arm")
    device.sent.wait(3)

    # Assert
    timings = device.requests[0]["timings"]
    assert isinstance(timings, dict)
    assert timings["pause"] == round(settings.voice_pause_seconds * scale * 1000)


def test_a_question_carries_how_long_hearing_it_took(device: Device, settings: Settings) -> None:
    # Arrange
    device.mic.say("Groot, what is on tomorrow?")

    # Act
    device.command("arm")
    device.sent.wait(3)

    # Assert
    timings = device.requests[0]["timings"]
    assert isinstance(timings, dict)
    assert timings["pause"] == round(settings.voice_pause_seconds * COMPLETE * 1000)
    assert timings["transcribe"] >= 0
    assert "helper" not in timings


@pytest.mark.parametrize("streams_words", [True, False])
@pytest.mark.parametrize("wake", ["Hey Groot", "Groot"])
def test_only_the_question_after_wake_and_awake_followups_leave_the_device(
    device: Device, streams_words: bool, wake: str
) -> None:
    # Arrange
    device.listener.streams_words = streams_words
    device.mic.say("unrelated speech")
    device.mic.say(f"{wake}, what is on tomorrow?")
    device.mic.after_answer("And Friday?")
    device.mic.after_answer("Thanks Groot.", "private background words")

    # Act
    device.command("arm")
    device.wait("armed")
    device.wait("armed")

    # Assert
    assert [request["text"] for request in device.requests] == [
        "what is on tomorrow?",
        "And Friday?",
    ]
    assert all(
        r["in_session"] and not r["can_fill"] and not r["can_control"] for r in device.requests
    )
    # The microphone stays open while an awake Groot speaks, so it can be talked over.
    assert device.speaker.speech == [("Done\nNothing has run yet: it waits for your OK.", True)] * 2
    assert device.resets == 1


def test_only_words_said_without_the_name_may_be_for_someone_else(device: Device) -> None:
    # Arrange
    device.mic.say("Hey Groot, what is on tomorrow?")
    device.mic.after_answer("And Friday?")
    device.mic.after_answer("Groot, and Saturday?")
    device.mic.after_answer("Thanks Groot.")

    # Act
    device.command("arm")
    device.wait("armed")
    device.wait("armed")

    # Assert
    assert [(r["text"], r["overhearing"]) for r in device.requests] == [
        ("what is on tomorrow?", False),
        ("And Friday?", True),
        ("Groot, and Saturday?", False),
    ]


OVERHEARD = {"answer": "", "outcome": "overheard", "speak": False}


def test_after_talk_meant_for_someone_else_groot_keeps_listening(device: Device) -> None:
    # Arrange
    device.reply = OVERHEARD
    device.mic.say("Hey Groot, hello")
    device.mic.say("kal milte hain bhai")
    device.mic.say("open the board")
    device.mic.say("Thanks Groot.")

    # Act
    device.command("arm")
    device.wait("armed")
    device.wait("armed")

    # Assert
    assert [r["text"] for r in device.requests] == [
        "hello",
        "kal milte hain bhai",
        "open the board",
    ]
    assert device.speaker.speech == []


def test_when_only_others_talk_for_long_groot_waits_for_its_name(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(runtime, "ASIDE_SECONDS", 0.1)
    device.reply = OVERHEARD
    device.mic.say("Hey Groot, hello")
    device.mic.say("kal milte hain bhai")
    device.mic.say("haan theek hai")

    # Act
    device.command("arm")
    device.wait("armed")
    device.wait("armed")

    # Assert
    assert [r["text"] for r in device.requests] == ["hello", "kal milte hain bhai"]
    assert device.resets == 1  # the conversation goes on once it is called again


def test_talk_with_groot_starts_the_time_for_others_again(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(runtime, "ASIDE_SECONDS", 0.1)
    device.mic.say("Hey Groot, hello")
    device.mic.after_answer("And Friday?")
    device.mic.after_answer("And Saturday?")
    device.mic.after_answer("Thanks Groot.")

    # Act
    device.command("arm")
    device.wait("armed")
    device.wait("armed")

    # Assert
    assert [r["text"] for r in device.requests] == ["hello", "And Friday?", "And Saturday?"]


@pytest.mark.parametrize("wake", ["Hey Groot", "Groot"])
def test_wake_alone_listens_for_the_next_question(device: Device, wake: str) -> None:
    # Arrange
    device.mic.say(wake)
    device.mic.say("What's next?")

    # Act
    device.command("arm")
    device.wait("reply")

    # Assert
    assert [request["text"] for request in device.requests] == ["What's next?"]


def test_what_is_said_while_the_name_is_worked_out_is_not_lost(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    opened: list[bool] = []
    open_mic = device.mic.open

    def reopen() -> FrameSource:
        # A microphone opened again has nothing of what was said meanwhile.
        if opened:
            while not device.mic.frames.empty():
                device.mic.frames.get_nowait()
        opened.append(True)
        return open_mic()

    monkeypatch.setattr(device.mic, "open", reopen)
    device.mic.say("Groot")
    device.mic.say("open YouTube")

    # Act
    device.command("arm")
    device.wait("reply")

    # Assert
    assert [request["text"] for request in device.requests] == ["open YouTube"]


def test_the_name_alone_said_to_an_awake_groot_is_not_a_question(device: Device) -> None:
    # Arrange
    device.mic.say("Groot, what's next?")
    device.mic.after_answer("Hey Groot, Groot.", "Open YouTube.")

    # Act
    device.command("arm")
    device.wait("reply")
    device.wait("reply")

    # Assert
    assert [request["text"] for request in device.requests] == ["what's next?", "Open YouTube."]
    assert device.requests[1]["overhearing"] is False


@pytest.mark.parametrize("said", ["Stop listening.", "Stop listening to me now."])
def test_groot_sleeps_when_told_to_stop_listening(device: Device, said: str) -> None:
    # Arrange
    device.mic.say("Groot, what's next?")
    device.mic.after_answer(said)

    # Act
    device.command("arm")
    device.wait("reply")
    device.wait("armed")

    # Assert
    assert [request["text"] for request in device.requests] == ["what's next?"]


class DelayedWords(Words):
    """A streaming recognizer that reports each word two frames late."""

    def partial(self) -> str:
        return " ".join(self.heard[:-2]).strip()

    def feed(self, frame: bytes) -> bool:
        self.heard.append(frame.decode())
        return bool(self.partial())


class DelayedListener(Listener):
    def open_wake(self) -> TranscriptStream:
        return DelayedWords(True)


def test_wake_in_progress_survives_the_silence_timeout(settings: Settings) -> None:
    # Arrange
    wake = PhraseWake(settings, DelayedListener(settings)).open()
    frames = [b""] * 79 + [b"Groot", b"", b"", b""]

    # Act
    woke = any(wake.feed(frame) for frame in frames)

    # Assert
    assert woke


def test_arm_chime_means_the_microphone_is_open(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    ready = threading.Event()
    captured = []

    def play(cue: Cue) -> None:
        if cue == Cue.ARMED:
            captured.append(device.mic.opened)
            ready.set()

    monkeypatch.setattr(device.runtime._engines.chimes, "play", play)

    # Act
    device.command("arm")
    ready.wait(1)

    # Assert
    assert captured == [True]


@pytest.mark.parametrize("failure", ["stall", "error"])
def test_armed_listener_recovers_without_resetting_the_conversation(
    device: Device, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    # Arrange
    original = device.mic.open
    opens = 0

    def reopen() -> FrameSource:
        nonlocal opens
        opens += 1
        if opens == 1:
            if failure == "error":
                raise VoiceError("device disconnected")
            return Room(device.mic.settings)
        return original()

    monkeypatch.setattr(device.mic, "open", reopen)
    monkeypatch.setattr(runtime, "READ_TIMEOUT", 0.01)
    monkeypatch.setattr(runtime, "FRAME_TIMEOUT", 0.05)
    device.mic.say("Hey Groot, what time is it?")

    # Act
    device.command("arm")
    answered = device.sent.wait(2)

    # Assert
    assert answered
    assert device.runtime.armed
    assert device.resets == 1
    assert [request["text"] for request in device.requests] == ["what time is it?"]


@pytest.fixture
def disconnected_mic(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> tuple[threading.Event, list[int]]:
    failed = threading.Event()
    attempts: list[int] = []

    def disconnected() -> FrameSource:
        attempts.append(1)
        failed.set()
        raise VoiceError("device disconnected")

    monkeypatch.setattr(device.mic, "open", disconnected)
    return failed, attempts


def test_disarming_cancels_wake_recovery(
    device: Device, disconnected_mic: tuple[threading.Event, list[int]]
) -> None:
    # Arrange
    failed, attempts = disconnected_mic
    device.command("arm")
    failed.wait(1)

    # Act
    device.command("disarm")

    # Assert
    assert attempts == [1]
    assert not device.runtime.armed
    assert device.runtime.state == "idle"
    assert not device.speaker.speech


def test_persistent_audio_failure_disarms_with_one_error(
    device: Device,
    monkeypatch: pytest.MonkeyPatch,
    disconnected_mic: tuple[threading.Event, list[int]],
) -> None:
    # Arrange
    _, attempts = disconnected_mic
    monkeypatch.setattr(runtime, "WAKE_RETRY_DELAYS", (0, 0))

    # Act
    device.command("arm")
    device.wait("idle")

    # Assert
    assert len(attempts) == 3
    assert not device.runtime.armed
    assert device.speaker.speech == [("device disconnected", False)]


def test_wake_recognizer_keeps_the_question_in_the_same_breath(device: Device) -> None:
    # Arrange
    device.mic.say("private background words <name>, what time", silence=0)
    device.mic.say("is it?")

    # Act
    device.command("arm")
    device.wait("reply")

    # Assert
    assert [request["text"] for request in device.requests] == ["what time is it?"]


class AppleWords(Words):
    def feed(self, frame: bytes) -> bool:
        return super().feed(frame.replace(b"Bengaluru", b"the city"))


@pytest.mark.parametrize("partial", [True, False])
def test_apple_can_wake_a_batch_recognizer_without_answering_the_question_itself(
    device: Device, settings: Settings, monkeypatch: pytest.MonkeyPatch, partial: bool
) -> None:
    # Arrange
    settings.voice_wake = "apple"
    device.listener.streams_words = False
    monkeypatch.setattr(AppleTranscriber, "open_wake", lambda self: AppleWords(partial))
    monkeypatch.setattr(AppleTranscriber, "open", lambda self: Words(True))
    device.runtime._engines.wake = build_wake(settings, device.listener)
    device.mic.say("unrelated speech")
    device.mic.say("Hey Groot, what time is it in Bengaluru?", silence=25)

    # Act
    device.command("arm")
    device.wait("reply")

    # Assert
    assert [request["text"] for request in device.requests] == ["what time is it in Bengaluru?"]


@pytest.mark.parametrize("partial", [True, False])
def test_missing_name_uses_only_the_question_verified_by_apple(
    device: Device, settings: Settings, monkeypatch: pytest.MonkeyPatch, partial: bool
) -> None:
    # Arrange
    settings.voice_wake = "apple"
    device.listener.streams_words = False
    monkeypatch.setattr(AppleTranscriber, "open_wake", lambda self: WakeWords(partial))
    monkeypatch.setattr(AppleTranscriber, "open", lambda self: Words(True))
    device.runtime._engines.wake = build_wake(settings, device.listener)
    device.mic.say("private words before the wake phrase")
    device.mic.say("Hey <name>", silence=0)
    device.mic.say("what time is it?", silence=25)

    # Act
    device.command("arm")
    device.wait("reply")

    # Assert
    assert [request["text"] for request in device.requests] == ["what time is it?"]


def test_unrelated_speech_over_an_answer_does_not_stop_it(device: Device) -> None:
    # Arrange
    device.reply = {"answer": "You have three meetings tomorrow.", "proposals": []}
    device.speaker.lasting = 1
    device.mic.say("Hey Groot, what is on tomorrow?")
    device.mic.say("You have", silence=0)
    device.mic.say("actually what about Friday instead", silence=0)
    device.mic.say("three meetings tomorrow", silence=0)
    device.mic.after_answer("Thanks Groot.")

    # Act
    device.command("arm")
    device.wait("armed")
    device.wait("armed")

    # Assert
    assert device.speaker.cut == []
    assert [request["text"] for request in device.requests] == ["what is on tomorrow?"]


def test_saying_wait_over_an_answer_stops_it_and_asks_what_follows(device: Device) -> None:
    # Arrange
    device.reply = {"answer": "You have three meetings tomorrow.", "proposals": []}
    device.speaker.lasting = 3
    device.mic.say("Hey Groot, what is on tomorrow?")
    device.mic.say("You have", silence=0)
    device.mic.say("wait", silence=0)
    device.mic.say("three meetings", silence=0)
    device.mic.say("what about Friday")

    # Act
    device.command("arm")
    device.wait("reply")
    device.wait("reply")

    # Assert
    assert device.speaker.cut == ["You have three meetings tomorrow."]
    assert [request["text"] for request in device.requests] == [
        "what is on tomorrow?",
        "what about Friday",
    ]


def test_saying_stop_over_an_answer_stops_it_and_waits_for_the_next_question(
    device: Device,
) -> None:
    # Arrange
    device.reply = {"answer": "You have three meetings tomorrow.", "proposals": []}
    device.speaker.lasting = 3
    device.mic.say("Hey Groot, what is on tomorrow?")
    device.mic.say("You have", silence=0)
    device.mic.say("stop", silence=0)
    device.mic.say("three meetings")
    device.mic.after_answer("And Friday?")

    # Act
    device.command("arm")
    device.wait("reply")
    device.wait("reply")

    # Assert
    assert device.speaker.cut == ["You have three meetings tomorrow."]
    assert [request["text"] for request in device.requests] == [
        "what is on tomorrow?",
        "And Friday?",
    ]


def test_groot_hearing_its_own_answer_does_not_stop_it(device: Device) -> None:
    # Arrange
    device.reply = {"answer": "You have three meetings tomorrow.", "proposals": []}
    device.speaker.lasting = 1
    device.mic.say("Hey Groot, what is on tomorrow?")
    device.mic.say("You have three", silence=0)
    device.mic.say("Kwali meetings", silence=0)
    device.mic.say("tomorrow", silence=0)
    device.mic.after_answer("Thanks Groot.")

    # Act
    device.command("arm")
    device.wait("armed")
    device.wait("armed")

    # Assert
    assert device.speaker.cut == []
    assert [request["text"] for request in device.requests] == ["what is on tomorrow?"]


def test_without_words_as_they_come_the_wake_phrase_talks_over_an_answer(
    device: Device,
) -> None:
    # Arrange
    device.listener.streams_words = False
    device.reply = {"answer": "You have three meetings tomorrow.", "proposals": []}
    device.speaker.lasting = 3
    device.mic.say("Hey Groot, what is on tomorrow?")
    device.mic.say("Hey Groot, and Friday?")

    # Act
    device.command("arm")
    device.wait("reply")
    device.wait("reply")

    # Assert
    assert device.speaker.cut == ["You have three meetings tomorrow."]
    assert [request["text"] for request in device.requests] == [
        "what is on tomorrow?",
        "and Friday?",
    ]


def test_silence_requires_wake_again_and_disarming_closes_the_mic(device: Device) -> None:
    # Arrange
    device.mic.say("hey groot")
    device.mic.say(silence=205)
    device.mic.say("ignored")
    device.mic.say("Hey Groot, hello")
    device.command("arm")
    device.wait("armed")
    device.wait("armed")
    device.wait("reply")

    # Act
    device.command("toggle")

    # Assert
    assert [request["text"] for request in device.requests] == ["hello"]
    assert not device.mic.opened
    assert not device.runtime.armed
    assert device.runtime.state == "idle"
    assert device.resets == 2


def test_disarming_as_the_reply_arrives_stops_nothing(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    emit = device.runtime._emit
    replied, go_on = threading.Event(), threading.Event()

    def emit_slowly(event: dict[str, Any]) -> None:
        emit(event)
        if event["event"] == "reply":
            replied.set()
            go_on.wait(2)

    monkeypatch.setattr(device.runtime, "_emit", emit_slowly)
    device.mic.say("Hey Groot, hello")
    device.command("arm")
    replied.wait(3)

    # Act
    device.command("disarm")
    go_on.set()
    time.sleep(0.05)

    # Assert
    assert [request["text"] for request in device.requests] == ["hello"]


def test_short_hold_is_discarded(device: Device) -> None:
    # Arrange
    device.mic.say("not a question")
    device.command("hold_start")
    device.wait("level")

    # Act
    device.command("hold_cancel")
    device.wait("idle")

    # Assert
    assert not device.requests
    assert not device.mic.opened


def test_talk_asks_one_question_that_a_pause_ends(device: Device) -> None:
    # Arrange
    device.mic.say("what's on tomorrow")

    # Act
    device.command("talk")
    device.wait("speaking")
    device.wait("idle")

    # Assert
    (request,) = device.requests
    assert request["text"] == "what's on tomorrow"
    assert request["in_session"] is False
    assert device.prepares == [(False, 0)]
    assert not device.runtime.armed
    assert not device.mic.opened


def test_talk_closes_the_microphone_when_nothing_is_said(device: Device) -> None:
    # Arrange
    device.mic.say(silence=250)

    # Act
    device.command("talk")
    device.wait("idle")

    # Assert
    assert not device.requests
    assert not device.speaker.speech
    assert not device.mic.opened


def test_talk_never_interrupts_an_armed_conversation(device: Device) -> None:
    # Arrange
    device.command("arm")
    device.wait("armed")

    # Act
    with pytest.raises(VoiceError, match="armed"):
        device.command("talk")

    # Assert
    assert device.runtime.armed


def test_screen_hold_waits_for_the_helper_and_drops_the_capture(settings: Settings) -> None:
    # Arrange
    device = Device(settings, desktop=True)
    screen = settings.data_dir / "tmp" / "screen-test.json"
    screen.parent.mkdir()
    screen.write_text('{"app":"Editor","text":"from screen"}')
    device.mic.say("what is here?")
    device.command("hold_start")
    device.wait("level")

    # Act
    device.command("hold_end", screen=str(screen))
    heard = device.wait("heard")
    device.command("proceed", turn=heard["turn"], can_fill=False)
    device.wait("idle")
    device.runtime.close()

    # Assert
    assert not screen.exists()
    assert device.requests[0]["can_control"]
    assert not device.requests[0]["can_fill"]
    assert not device.requests[0]["in_session"]
    assert device.requests[0]["screen"] == {
        "app": "Editor",
        "text": "from screen",
        "title": "",
        "image_base64": None,
        "image_media_type": "image/jpeg",
    }


def hold_and_ask(device: Device, question: str) -> list[dict[str, Any]]:
    """Asks one held question and returns every event until the runtime is idle again."""
    device.mic.say(question)
    device.command("hold_start")
    device.wait("level")
    device.command("hold_end")
    events: list[dict[str, Any]] = []
    while not events or events[-1].get("state") != "idle":
        events.append(device.events.get(timeout=3))
    return events


def test_the_service_gets_ready_while_a_held_question_is_spoken(device: Device) -> None:
    # Arrange
    device.mic.say("open spotify")
    device.command("hold_start")
    device.wait("level")

    # Act
    ready = device.prepared.wait(3)
    device.command("hold_end")
    device.wait("reply")

    # Assert
    assert ready
    assert device.prepares == [(False, 0)]


def test_the_service_gets_ready_once_for_each_thing_said_in_a_conversation(
    device: Device,
) -> None:
    # Arrange
    device.mic.say("Hey Groot, what is on tomorrow?")
    device.mic.after_answer("And Friday?")

    # Act
    device.command("arm")
    device.wait("reply")
    device.wait("reply")

    # Assert
    assert device.prepares == [(True, 0), (True, 1)]


def test_a_service_that_cannot_get_ready_costs_nothing(device: Device) -> None:
    # Arrange
    device.unreachable = True

    # Act
    events = hold_and_ask(device, "open spotify")

    # Assert
    assert [request["text"] for request in device.requests] == ["open spotify"]
    assert all(event["event"] != "error" for event in events)


def test_a_quiet_reply_is_shown_but_never_starts_speaking(device: Device) -> None:
    # Arrange
    device.reply = {"answer": "Opened Spotify.", "proposals": [], "speak": False}

    # Act
    events = hold_and_ask(device, "open spotify")

    # Assert
    assert {"event": "reply", "reply": device.reply} in events
    assert "speaking" not in [e.get("state") for e in events]
    assert device.speaker.speech == []


def test_with_the_voice_off_a_reply_is_shown_whole_and_not_spoken(device: Device) -> None:
    # Arrange
    device.streamed = ["No, design review 3 to 4.", "Free after."]
    device.reply = {"answer": "No, design review 3 to 4. Free after.", "streamed": True}
    device.command("voice_output", on=False)

    # Act
    events = hold_and_ask(device, "am I free at 3?")

    # Assert
    assert {"event": "reply", "reply": device.reply} in events
    assert "speaking" not in [e.get("state") for e in events]
    assert device.speaker.speech == []
    # Leaving before the reply had ended would have stopped it.
    assert [request["text"] for request in device.requests] == ["am I free at 3?"]


def test_turning_the_voice_back_on_speaks_the_next_reply(device: Device) -> None:
    # Arrange
    device.reply = {"answer": "Yes."}
    device.command("voice_output", on=False)
    device.command("voice_output", on=True)

    # Act
    hold_and_ask(device, "am I free at 3?")

    # Assert
    assert device.speaker.text == "Yes."


def test_turning_the_voice_off_ends_what_is_being_said_but_not_the_run(device: Device) -> None:
    # Arrange
    device.speaker.lasting = 3
    device.streamed = ["A long story."]
    device.reply = {"answer": "A long story. The end.", "streamed": True}
    device.delay.clear()
    device.mic.say("tell me a story")
    device.command("hold_start")
    device.wait("level")
    device.command("hold_end")
    started = device.speaker.said("A long story.")

    # Act
    device.command("voice_output", on=False)
    device.delay.set()
    reply = device.wait("reply")
    device.wait("idle")

    # Assert
    assert started
    assert device.speaker.cut == ["A long story."]
    assert device.speaker.text == "A long story."
    assert reply["reply"] == device.reply
    assert len(device.requests) == 1


def test_with_the_voice_off_an_unheard_question_is_told_in_writing(device: Device) -> None:
    # Arrange
    device.command("voice_output", on=False)

    # Act
    events = hold_and_ask(device, "")

    # Assert
    assert {"event": "notice", "message": "I didn't catch that."} in events
    assert device.speaker.speech == []


def test_with_the_voice_off_a_card_still_listens_for_its_answer(device: Device) -> None:
    # Arrange
    device.command("voice_output", on=False)

    # Act
    device.command("say", id="card", text="Should I send it?")
    event = device.wait("said")

    # Assert
    assert event["id"] == "card"
    assert device.speaker.speech == []


def test_with_the_voice_off_a_conversation_goes_on(device: Device) -> None:
    # Arrange
    device.reply = {"answer": "Which one?"}
    device.command("voice_output", on=False)
    device.command("arm")
    device.wait("armed")

    # Act
    device.mic.say("hey groot open my notes")
    device.wait("reply")
    device.wait("listening")
    device.mic.say("the first one")
    device.wait("reply")

    # Assert
    assert [request["text"] for request in device.requests] == ["open my notes", "the first one"]
    assert device.speaker.speech == []


def test_with_the_voice_off_finished_work_is_only_shown(device: Device) -> None:
    # Arrange
    device.runtime.ready()
    device.command("voice_output", on=False)

    # Act
    device.finish("It is 92.")
    shown = device.wait("finished")
    device.command("voice_output", on=True)
    device.finish("It is 93.")

    # Assert
    assert shown["reply"]["answer"] == "It is 92."
    assert device.speaker.said("About “Q”: It is 93.")


def test_a_reply_meant_to_be_heard_is_spoken(device: Device) -> None:
    # Arrange
    device.reply = {"answer": "No, design review 3 to 4.", "proposals": [], "speak": True}

    # Act
    events = hold_and_ask(device, "am I free at 3?")

    # Assert
    assert "speaking" in [e.get("state") for e in events]
    assert device.speaker.speech == [("No, design review 3 to 4.", False)]


def test_a_streamed_reply_starts_speaking_before_the_result_comes(device: Device) -> None:
    # Arrange
    device.streamed = ["No, design review 3 to 4.", "Free after."]
    device.reply = {"answer": "No, design review 3 to 4. Free after.", "streamed": True}
    device.delay.clear()
    device.mic.say("am I free at 3?")
    device.command("hold_start")
    device.wait("level")

    # Act
    device.command("hold_end")
    before = device.speaker.said("No, design review 3 to 4. Free after.")
    device.delay.set()
    device.wait("idle")

    # Assert
    assert before
    # Nothing is said again once the result is there.
    assert device.speaker.text == "No, design review 3 to 4. Free after."


def test_a_streamed_reply_ends_with_the_word_on_a_proposal(device: Device) -> None:
    # Arrange
    device.streamed = ["Drafted it."]
    device.reply = {"answer": "Drafted it.", "streamed": True, "proposals": [{"id": "p"}]}

    # Act
    hold_and_ask(device, "email Asha")

    # Assert
    said = " ".join(text for text, _ in device.speaker.speech)
    assert said == "Drafted it. Nothing has run yet: it waits for your OK."


def test_stop_suppresses_a_late_reply(device: Device) -> None:
    # Arrange
    device.delay.clear()
    device.mic.say("a question")
    device.command("hold_start")
    device.wait("level")
    device.command("hold_end")
    device.sent.wait(2)

    # Act
    device.command("stop")
    device.wait("stopped")
    device.delay.set()
    device.wait("idle")

    # Assert
    assert not device.speaker.speech


@pytest.mark.parametrize(
    ("said", "addressed"),
    [
        ("yes", True),
        ("change Friday to Monday", True),
        ("Ariel is away", True),
        ("Groot, that is the wrong person", True),
        ("the game was great last night", False),
    ],
)
def test_a_reply_goes_only_to_the_requesting_card_and_says_if_it_answers_it(
    device: Device, said: str, addressed: bool
) -> None:
    # Arrange
    device.command("say", id="card", text="Should I send 'See you Friday' to Ariel?")
    device.wait("said")
    device.mic.say(said)

    # Act
    device.command("hear_one", id="card")
    event = device.wait("heard_one")

    # Assert
    assert event == {"event": "heard_one", "text": said, "id": "card", "addressed": addressed}
    assert not device.requests


def test_the_helper_is_told_when_words_may_not_be_for_groot(settings: Settings) -> None:
    # Arrange
    device = Device(settings)
    device.reply = {"answer": "Done"}
    device.mic.say("Groot, what is on tomorrow?")
    device.mic.after_answer("send it")

    # Act
    device.command("arm")
    heard = [device.wait("heard") for _ in range(2)]
    device.runtime.close()

    # Assert
    assert [(e["text"], e["overhearing"]) for e in heard] == [
        ("what is on tomorrow?", False),
        ("send it", True),
    ]


def test_auto_arm_waits_for_runtime_readiness(settings: Settings) -> None:
    # Arrange
    settings.voice_arm_at_start = True
    device = Device(settings)

    # Act
    device.runtime.ready()
    ready = device.wait("ready")
    armed = device.wait("armed")
    device.runtime.close()

    # Assert
    assert not ready["armed"]
    assert armed["armed"]


@pytest.mark.parametrize(
    ("said", "question"),
    [
        ("Hey, Groot! What's next?", "What's next?"),
        ("Groot, hello", "hello"),
        ("hey groot", ""),
        ("unrelated words hey groot, update", "update"),
    ],
)
def test_wake_words_are_stripped(said: str, question: str) -> None:
    # Act
    result = after_wake(said, phrases("hey groot"))

    # Assert
    assert result == question


@pytest.mark.parametrize(
    ("said", "question"),
    [
        ("Hey Groot, open the Groot repo.", "open the Groot repo."),
        ("Groot, what bugs does Groot have?", "what bugs does Groot have?"),
        ("Hey Groot, Groot, what is happening?", "what is happening?"),
        ("Hey Groot, Groot, Groot.", ""),
        # Talk before the name was meant for someone else: it stays on the device.
        ("He likes Groot. Hey Groot, what's next?", "what's next?"),
        ("private words, hey Groot, open the Groot repo", "open the Groot repo"),
    ],
)
def test_a_question_that_mentions_groot_is_kept_whole(said: str, question: str) -> None:
    # Act
    result = after_wake(said, phrases("hey groot, groot"))

    # Assert
    assert result == question


@pytest.mark.parametrize(
    ("final", "partial", "whole"),
    [
        # The name was heard, then revised before any of the question came.
        ("Hey bro, what is on?", "Hey Groot", "Hey Groot, what is on?"),
        ("Group open YouTube", "Groot", "Groot open YouTube"),
        ("Grow check my email", "Groot check my e-", "Groot check my email"),
        # The name was dropped: no word of the question goes with it.
        ("Play music", "Groot", "Groot Play music"),
        ("Hey, what is on?", "Hey Groot", "Hey, Groot what is on?"),
        # Nothing to restore, or no telling where the name was.
        ("Groot open YouTube", "Groot open", "Groot open YouTube"),
        ("Hey bro, unrelated words", "Hey Groot, what time is it?", "Hey bro, unrelated words"),
        ("Someone else talking", "private Groot", "Someone else talking"),
        ("Group open YouTube", "", "Group open YouTube"),
    ],
)
def test_a_name_heard_and_then_revised_still_opens_the_question(
    final: str, partial: str, whole: str
) -> None:
    # Act
    result = with_wake(final, partial, phrases("hey groot, groot"))

    # Assert
    assert result == whole


@pytest.mark.parametrize(
    ("said", "alone"),
    [("Hey Groot.", True), ("Hey Groot, Groot, Groot.", True), ("Groot, hi", False), ("", False)],
)
def test_the_name_alone_is_told_from_a_question(said: str, alone: bool) -> None:
    # Act
    result = only_wake(said, phrases("hey groot, groot"))

    # Assert
    assert result is alone


def test_the_last_call_is_what_follows_the_last_name() -> None:
    # Act
    result = after_last_wake("Groot, stop! Groot, stop!", phrases("groot"))

    # Assert
    assert result == "stop!"


def test_endpointer_limits_uninterrupted_speech_to_thirty_seconds() -> None:
    # Arrange
    end = Endpointer(1.2)
    for second in range(31):
        end.heard(second)

    # Act
    finished = end.finished(30)

    # Assert
    assert finished


def speech(end: Endpointer, start: float, stop: float, level: float) -> None:
    """Frames of sound at one loudness, from `start` up to and including `stop`."""
    at = start
    while at <= stop + 1e-9:
        end.sounded(at, level)
        at += FRAME_SECONDS


def test_voice_between_late_bursts_of_words_keeps_the_turn_going() -> None:
    # Arrange
    end = Endpointer(1.2)
    speech(end, 0.0, 0.4, 0.01)
    speech(end, 0.5, 1.0, 0.5)
    end.heard(1.0)
    speech(end, 1.1, 2.3, 0.5)

    # Act
    finished = end.finished(2.3)

    # Assert
    assert not finished


def test_a_real_pause_after_speech_ends_the_turn() -> None:
    # Arrange
    end = Endpointer(1.2)
    speech(end, 0.0, 0.4, 0.01)
    speech(end, 0.5, 1.5, 0.5)
    end.heard(1.0)
    speech(end, 1.6, 2.7, 0.01)

    # Act
    finished = end.finished(2.7)

    # Assert
    assert finished


def test_sound_without_new_words_cannot_hold_a_turn_open() -> None:
    # Arrange
    end = Endpointer(1.2)
    speech(end, 0.0, 0.4, 0.01)
    speech(end, 0.5, 1.0, 0.5)
    end.heard(1.0)
    speech(end, 1.1, 4.2, 0.5)

    # Act
    finished = end.finished(4.2)

    # Assert
    assert finished


def test_a_steady_hum_is_not_voice() -> None:
    # Arrange
    end = Endpointer(1.2)
    speech(end, 0.0, 0.9, 0.06)
    speech(end, 1.0, 1.0, 0.5)
    end.heard(1.0)
    speech(end, 1.1, 2.2, 0.06)

    # Act
    finished = end.finished(2.2)

    # Assert
    assert finished


def test_sound_alone_never_starts_a_turn() -> None:
    # Arrange
    end = Endpointer(1.2)
    speech(end, 0.0, 3.0, 0.5)

    # Act
    started = end.started

    # Assert
    assert not started


@pytest.mark.parametrize(
    ("heard", "interrupts"),
    [
        ("You have three meetings", False),
        ("You have three Kwali meetings tomor", False),
        ("You have three meetings actually what about Friday instead", False),
        ("You have wait three", True),
        ("You have hold on three", True),
        ("You have hey Groot three", True),
        ("You have Groot, three", True),
        ("You have three stop", False),
    ],
)
def test_only_a_stop_phrase_or_the_wake_phrase_talks_over_groot(
    heard: str, interrupts: bool, settings: Settings
) -> None:
    # Arrange
    stops = phrases(settings.voice_interrupt_phrases) + phrases(settings.voice_wake_phrases)

    # Act
    result = talks_over(heard, "You have three meetings tomorrow.", stops)

    # Assert
    assert result is interrupts


@pytest.mark.parametrize(
    ("heard", "interrupts"),
    [
        ("Please wait for the", False),
        ("Please wait for the bus wait and", True),
    ],
)
def test_a_stop_phrase_groot_says_itself_needs_saying_once_more(
    heard: str, interrupts: bool
) -> None:
    # Act
    result = talks_over(heard, "Please wait for the bus.", phrases("wait"))

    # Assert
    assert result is interrupts


@pytest.mark.parametrize(
    ("question", "asked"),
    [
        ("You have wait three meetings what about Friday?", "what about Friday?"),
        ("meetings stop three meetings", ""),
        ("tomorrow Groot, and Friday?", "and Friday?"),
        ("meetings hey Groot three and Friday", "and Friday"),
        ("meetings thanks Groot three", "thanks Groot"),
        ("You have three meetings", ""),
    ],
)
def test_what_was_asked_over_groot_starts_after_the_stop_phrase(
    question: str, asked: str, settings: Settings
) -> None:
    # Arrange
    stops = phrases(settings.voice_interrupt_phrases) + phrases(settings.voice_wake_phrases)
    sleeps = phrases(settings.voice_sleep_phrases)

    # Act
    result = after_interrupt(question, "You have three meetings tomorrow.", stops, sleeps)

    # Assert
    assert result == asked


def test_a_stop_phrase_in_groots_own_answer_is_not_where_the_question_starts(
    settings: Settings,
) -> None:
    # Arrange
    stops = phrases(settings.voice_interrupt_phrases) + phrases(settings.voice_wake_phrases)
    heard = "wait for the buzz Groot, and Friday?"

    # Act
    result = after_interrupt(heard, "Please wait for the bus.", stops, [])

    # Assert
    assert result == "and Friday?"


def test_journal_never_includes_spoken_text_or_error_details(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Arrange
    emit = log_emitter()

    # Act
    for kind in ("heard", "reply", "error", "level"):
        emit({"event": kind, "text": "private", "message": "private"})

    # Assert
    assert "private" not in capsys.readouterr().err


@pytest.mark.anyio
async def test_socket_is_private_and_cannot_inject_helper_commands(device: Device) -> None:
    # Arrange
    with TemporaryDirectory(dir="/tmp") as folder:
        path = Path(folder) / "voice.sock"
        server = asyncio.create_task(serve(device.runtime, path, stdio=False))
        await asyncio.to_thread(device.wait, "ready")

        # Act
        try:
            status = await asyncio.to_thread(send, path, {"command": "status"})
            mode = await asyncio.to_thread(path.stat)
            with pytest.raises(VoiceError, match="voice-ctl"):
                await asyncio.to_thread(send, path, {"command": "hold_end", "screen": "other"})
        finally:
            server.cancel()
            await asyncio.gather(server, return_exceptions=True)

        # Assert
        assert mode.st_mode & 0o777 == 0o600
        assert status == {"armed": False, "state": "idle"}


@pytest.mark.anyio
async def test_a_keyboard_shortcut_can_ask_over_the_socket(device: Device) -> None:
    # Arrange
    with TemporaryDirectory(dir="/tmp") as folder:
        path = Path(folder) / "voice.sock"
        server = asyncio.create_task(serve(device.runtime, path, stdio=False))
        await asyncio.to_thread(device.wait, "ready")

        # Act
        try:
            reply = await asyncio.to_thread(send, path, {"command": "talk"})
            # Only now: said before, it may be heard out before the socket has answered.
            device.mic.say("what's on tomorrow")
            await asyncio.to_thread(device.wait, "reply")
        finally:
            server.cancel()
            await asyncio.gather(server, return_exceptions=True)

    # Assert
    assert reply == {"state": "listening", "armed": False}
    assert [request["text"] for request in device.requests] == ["what's on tomorrow"]


class Switching(Device):
    """A Mac that holds the first task until it is stopped."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings, desktop=True)
        self.reply = {"answer": "Done"}
        self.stopped = threading.Event()

    def emit(self, event: dict[str, Any]) -> None:
        if event["event"] == "heard":
            self.command("proceed", turn=event["turn"], can_fill=False)
        super().emit(event)

    def ask(self, event: dict[str, object], say: Say | None = None) -> dict[str, Any]:
        self.requests.append(event)
        if event.get("steer"):
            self.stopped.set()
            return {"answer": "", "outcome": "stopped"}
        asked = [r for r in self.requests if not r.get("steer")]
        if len(asked) == 1:
            if say is not None:
                for sentence in self.streamed:
                    say(sentence)
            self.stopped.wait(3)
            return {"answer": "[quiet]Stopped."}
        self.sent.set()
        return self.reply


def test_a_new_command_replaces_the_running_task_at_once(settings: Settings) -> None:
    # Arrange
    device = Switching(settings)
    device.mic.say("Groot, open my calendar")
    device.mic.say("open Slack instead", silence=30)

    # Act
    device.command("arm")
    switched = device.sent.wait(5)
    device.runtime.close()

    # Assert
    assert switched
    # Closing the runtime may stop the new question too: only what came first counts.
    assert [(r["text"], bool(r.get("steer"))) for r in device.requests[:3]] == [
        ("open my calendar", False),
        ("stop", True),
        ("open Slack instead", False),
    ]
    assert not [text for text, _ in device.speaker.speech if "Stopped" in text]


def test_the_running_task_only_makes_way_for_a_new_command(settings: Settings) -> None:
    # Arrange
    device = Switching(settings)
    device.mic.say("Groot, what is on tomorrow?")
    device.mic.say("open Slack", silence=30)

    # Act
    device.command("arm")
    device.sent.wait(5)
    device.runtime.close()

    # Assert
    steer = device.requests[1]
    assert (steer["steer"], steer["make_way"]) == (True, True)


def test_an_armed_task_runs_without_the_thinking_chime(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    cues: list[Cue] = []
    monkeypatch.setattr(device.runtime._engines.chimes, "play", cues.append)
    device.mic.say("Groot, what is on tomorrow?")

    # Act
    device.command("arm")
    device.wait("working")

    # Assert
    assert Cue.HEARD not in cues


def steered(device: Device) -> dict[str, object]:
    """What was said to the question that was being worked on."""
    for _ in range(300):
        if found := [r for r in device.requests if r.get("steer")]:
            return found[0]
        time.sleep(0.01)
    raise AssertionError("the service was told nothing")


def held_question(device: Device) -> None:
    """A held question the service is still working on."""
    device.delay.clear()
    device.command("hold_start")
    device.mic.say("what is on tomorrow?", silence=0)
    device.wait("level")
    device.command("hold_end")
    device.sent.wait(3)


def test_holding_to_talk_again_lets_the_last_question_go_on(device: Device) -> None:
    # Arrange
    held_question(device)

    # Act
    device.command("hold_start")

    # Assert
    assert steered(device)["make_way"] is True


def test_a_typed_question_lets_the_spoken_one_go_on(device: Device) -> None:
    # Arrange
    held_question(device)

    # Act
    device.command("pause")

    # Assert
    assert steered(device)["make_way"] is True


@pytest.mark.parametrize("asked_again", [False, True])
def test_esc_ends_the_work_for_good(device: Device, asked_again: bool) -> None:
    # Arrange
    held_question(device)
    if asked_again:
        # The question before this one made way. Esc is for this one.
        device.command("hold_start")
        steered(device)
        device.requests.clear()
        device.sent.clear()
        held_question(device)

    # Act
    device.command("stop")

    # Assert
    assert steered(device)["make_way"] is False


# What went on in the background


def test_finished_work_is_shown_and_said_when_nobody_is_talking(device: Device) -> None:
    # Arrange
    device.runtime.ready()

    # Act
    device.finish("It is 92.")
    shown = device.wait("finished")

    # Assert
    assert shown["reply"]["answer"] == "It is 92."
    assert device.speaker.said("About “Q”: It is 92.")
    assert device.wait("idle")


def test_the_answer_to_a_typed_question_is_shown_and_not_said(device: Device) -> None:
    # Arrange
    device.runtime.ready()

    # Act
    device.finish("Typed.", client="helper")
    device.wait("finished")
    device.finish("Spoken.")

    # Assert
    assert device.speaker.said("About “Q”: Spoken.")


def test_finished_work_is_never_said_over_the_user(device: Device) -> None:
    # Arrange
    device.runtime.ready()
    device.command("hold_start")
    device.mic.say("what is on tomorrow?", silence=0)
    device.wait("level")

    # Act
    device.finish("It is 92.")
    device.wait("finished")
    time.sleep(0.3)
    while_talking = device.speaker.text
    device.command("hold_end")

    # Assert
    assert while_talking == ""
    waiting = "Done\nNothing has run yet: it waits for your OK."
    assert device.speaker.said(f"{waiting} About “Q”: It is 92.")


def test_an_armed_groot_says_it_and_then_listens_for_a_reply(device: Device) -> None:
    # Arrange
    device.reply = {"answer": "Tuesday."}
    device.runtime.ready()
    device.command("arm")
    device.wait("armed")
    device.mic.after_answer("And the euro?")

    # Act
    device.finish("It is 92.")

    # Assert
    assert device.speaker.said("About “Q”: It is 92. Tuesday.")
    (asked,) = device.requests
    # Said out of the blue, so what follows may be to someone else.
    assert (asked["text"], asked["overhearing"]) == ("And the euro?", True)


def test_it_is_said_between_two_questions_of_a_conversation(device: Device) -> None:
    # Arrange
    device.reply = {"answer": "Tuesday."}
    device.runtime.ready()
    device.mic.say("Groot, what day is it?")
    device.command("arm")
    device.wait("speaking")
    device.wait("listening")

    # Act
    device.finish("It is 92.")

    # Assert
    assert device.speaker.said("Tuesday. About “Q”: It is 92.")


def test_it_waits_while_a_typed_question_is_answered(device: Device) -> None:
    # Arrange
    device.runtime.ready()
    device.command("pause")

    # Act
    device.finish("It is 92.")
    device.wait("finished")
    time.sleep(0.3)
    meanwhile = device.speaker.text
    device.command("resume")

    # Assert
    assert meanwhile == ""
    assert device.speaker.said("About “Q”: It is 92.")


def test_it_keeps_asking_while_the_service_is_away(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(runtime, "RETRY_SECONDS", 0.01)
    answers = iter([GrootError("not running"), GrootError("not running")])
    ask = device.finished

    def finished(after: str | None) -> dict[str, Any] | None:
        if (failure := next(answers, None)) is not None:
            raise failure
        return ask(after)

    monkeypatch.setattr(device, "finished", finished)

    # Act
    device.runtime.ready()
    device.finish("It is 92.")

    # Assert
    assert device.speaker.said("About “Q”: It is 92.")


def test_esc_stops_the_run_on_the_service_too(device: Device) -> None:
    # Arrange
    device.delay.clear()
    device.mic.say("Groot, what is on tomorrow?")
    device.command("arm")
    device.sent.wait(3)

    # Act
    device.command("stop")
    device.wait("stopped")
    for _ in range(300):
        if len(device.requests) >= 2:
            break
        time.sleep(0.01)

    # Assert
    assert [(r["text"], bool(r.get("steer"))) for r in device.requests] == [
        ("what is on tomorrow?", False),
        ("stop", True),
    ]


@pytest.mark.parametrize("armed", [True, False])
def test_esc_during_streaming_stops_the_service(settings: Settings, armed: bool) -> None:
    # Arrange
    device = Switching(settings)
    device.streamed = ["First sentence."]
    device.mic.say("Groot, what is on tomorrow?")
    device.command("arm" if armed else "hold_start")
    if not armed:
        device.wait("level")
        device.command("hold_end")
    device.wait("speaking")

    # Act
    device.command("stop")
    stopped = device.stopped.wait(1)
    device.runtime.close()

    # Assert
    assert stopped
    assert [r["text"] for r in device.requests[1:]] == ["stop"]
    assert device.requests[0]["voice_turn"] == device.requests[1]["voice_turn"]


def test_arming_before_the_service_is_up_is_not_an_error(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    def down() -> None:
        raise GrootError("the service is not running")

    monkeypatch.setattr(device, "reset", down)
    device.mic.say("Groot, what is on tomorrow?")

    # Act
    device.command("arm")
    device.sent.wait(3)

    # Assert
    assert device.requests[0]["new_conversation"] is True
    assert "error" not in [event["event"] for event in device.events.queue]
