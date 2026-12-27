import io
import json
import subprocess
import threading
from collections.abc import Iterator

import pytest

from groot.config import Settings
from groot.voice.audio import FRAME_BYTES
from groot.voice.registry import build_transcriber, build_wake
from groot.voice.stt import apple
from groot.voice.wake.phrase import PhraseWake


class Recognition:
    """Apple may send several revisions between two microphone frames."""

    def __init__(self, *partials: str, final: str) -> None:
        self.stdin = io.BytesIO()
        self.sent = threading.Event()
        self.stdout = self._lines(partials, final)

    def _lines(self, partials: tuple[str, ...], final: str) -> Iterator[bytes]:
        for text in partials:
            yield json.dumps({"partial": text}).encode()
        self.sent.set()
        yield json.dumps({"text": final}).encode()

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def kill(self) -> None:
        pass


def recognizer(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, *results: Recognition
) -> apple.AppleTranscriber:
    responses = iter(results)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: next(responses))
    return apple.AppleTranscriber(settings)


def test_a_wake_match_survives_a_revision_between_audio_frames(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    result = Recognition("Hey Groot", "Hey bro", final="Hey bro")
    listener = recognizer(settings, monkeypatch, result)
    wake = PhraseWake(settings, listener).open()
    result.sent.wait(1)

    # Act
    woke = wake.feed(bytes(FRAME_BYTES))
    wake.close()

    # Assert
    assert woke


@pytest.mark.parametrize(
    ("partial", "final", "expected"),
    [
        ("Hey Groot, what time is it?", "Hey bro, what time is it?", "Hey Groot, what time is it?"),
        ("Hey Groot bro what time", "Hey Grove, what time is it?", "Hey Groot, what time is it?"),
        ("Hey Groot, what time is it?", "Hey bro, unrelated words", "Hey bro, unrelated words"),
        ("Hey Groot", "Hey bro, what is on my calendar?", "Hey Groot, what is on my calendar?"),
        ("Groot", "Group open YouTube", "Groot open YouTube"),
        ("Hey Groot, what time is it?", "Hey, what time is it?", "Hey, Groot what time is it?"),
        ("Hey Groot, what time is it?", "Hey, what time was it?", "Hey, what time was it?"),
        ("Hey Groot", "Hey", "Hey"),
    ],
)
def test_a_revised_name_preserves_the_final_question_at_a_verified_boundary(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, partial: str, final: str, expected: str
) -> None:
    # Arrange
    result = Recognition("Hey Groot", partial, final=final)
    listener = recognizer(settings, monkeypatch, result)
    stream = listener.open_wake()
    stream.feed(bytes(FRAME_BYTES))

    # Act
    heard = stream.finish()

    # Assert
    assert heard == expected


@pytest.mark.parametrize(
    ("verified", "expected"),
    [
        ("Hey Groot, what time is it?", "Hey Groot, what time is it?"),
        ("Hey group, other words", "Hey groove, private speech"),
    ],
)
def test_a_sound_alike_requires_an_exact_second_recognition(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, verified: str, expected: str
) -> None:
    # Arrange
    first = Recognition(final="Hey groove, private speech")
    second = Recognition(final=verified)
    listener = recognizer(settings, monkeypatch, first, second)
    stream = listener.open_wake()
    stream.feed(bytes(FRAME_BYTES))

    # Act
    heard = stream.finish()

    # Assert
    assert second.sent.is_set()
    assert heard == expected


@pytest.mark.parametrize("phrase", ["hey groot", "hey robot"])
def test_wake_recognition_respects_the_configured_phrase(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, phrase: str
) -> None:
    # Arrange
    settings.voice_wake_phrases = phrase
    result = Recognition("Groot", "Hey group", final="Hey group")
    listener = recognizer(settings, monkeypatch, result)
    wake = PhraseWake(settings, listener).open()
    result.sent.wait(1)

    # Act
    woke = wake.feed(bytes(FRAME_BYTES))
    wake.close()

    # Assert
    assert not woke


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """What the Mac helper is started with, after its own path."""
    started: list[list[str]] = []

    def start(args: list[str], **kwargs: object) -> Recognition:
        started.append(args[1:])
        return Recognition(final="")

    monkeypatch.setattr(subprocess, "Popen", start)
    return started


@pytest.mark.parametrize(
    ("engine", "expected"),
    [
        ("apple", ["--listen", "en-IN"]),
        ("apple_dictation", ["--listen", "en-IN", "--dictation"]),
    ],
)
def test_a_question_goes_to_the_chosen_apple_recognizer(
    settings: Settings, commands: list[list[str]], engine: str, expected: list[str]
) -> None:
    # Arrange
    settings.voice_stt = engine

    # Act
    build_transcriber(settings).open()

    # Assert
    assert commands == [expected]


def test_apple_wake_keeps_the_dictation_recognizer(
    settings: Settings, commands: list[list[str]]
) -> None:
    # Arrange
    settings.voice_stt = "apple_dictation"
    settings.voice_wake = "apple"
    settings.voice_wake_phrases = "hey robot"

    # Act
    build_wake(settings, build_transcriber(settings)).open()

    # Assert
    assert commands == [["--listen", "en-IN", "--dictation"]]
