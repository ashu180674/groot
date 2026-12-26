"""Early transcription: a batch recognizer starts on the pause, not after it."""

import threading
import time
from collections.abc import Callable, Sequence

import pytest

from groot.errors import VoiceError
from groot.voice.audio import FRAME_SAMPLES
from groot.voice.stt.batch import EARLY_QUIET_SECONDS, BatchStream


def frame(level: int) -> bytes:
    return level.to_bytes(2, "little", signed=True) * FRAME_SAMPLES


WORDS = frame(8000)
# Louder than the room but not words the detector is sure of: a quiet last word.
MURMUR = frame(400)
QUIET = frame(0)
# Frames of quiet (0.1 s each) that start an early run.
PAUSE = round(EARLY_QUIET_SECONDS / 0.1)


class Engine:
    """Records each transcription; the text says how many frames it heard."""

    def __init__(self) -> None:
        self.heard: list[int] = []
        self._lock = threading.Lock()

    def transcribe(self, pcm: bytes) -> str:
        with self._lock:
            self.heard.append(len(pcm) // len(QUIET))
        return f"{len(pcm) // len(QUIET)} frames"


def words_in_last(frames: Sequence[bytes]) -> bool:
    return frames[-1] == WORDS


def stream(engine: Engine, *, early: bool = True) -> BatchStream:
    return BatchStream(engine.transcribe, early=early, speech=words_in_last)


def say(target: BatchStream, *frames: bytes) -> None:
    for each in frames:
        target.feed(each)


def until(true: Callable[[], bool]) -> None:
    end = time.monotonic() + 2
    while not true() and time.monotonic() < end:
        time.sleep(0.005)


def test_quiet_after_words_starts_transcribing_before_the_end() -> None:
    # Arrange
    engine = Engine()
    talk = stream(engine)

    # Act
    say(talk, WORDS, WORDS, *[QUIET] * PAUSE)

    # Assert
    assert talk.started_early


def test_the_early_text_is_the_answer_when_only_quiet_follows() -> None:
    # Arrange
    engine = Engine()
    talk = stream(engine)
    say(talk, WORDS, WORDS, *[QUIET] * (PAUSE + 9))

    # Act
    text = talk.finish()

    # Assert
    assert text == f"{2 + PAUSE} frames"
    assert engine.heard == [2 + PAUSE]


@pytest.mark.parametrize("more", [WORDS, MURMUR])
def test_talking_again_drops_the_early_text(more: bytes) -> None:
    # Arrange
    engine = Engine()
    talk = stream(engine)
    say(talk, WORDS, *[QUIET] * PAUSE, more, QUIET)

    # Act
    text = talk.finish()

    # Assert
    assert text == f"{PAUSE + 3} frames"
    assert PAUSE + 3 in engine.heard


def test_a_new_pause_after_more_words_starts_again() -> None:
    # Arrange
    engine = Engine()
    talk = stream(engine)
    say(talk, WORDS, *[QUIET] * PAUSE, WORDS, *[QUIET] * PAUSE)

    # Act
    text = talk.finish()

    # Assert
    assert text == f"{2 * PAUSE + 2} frames"


def test_the_early_text_is_known_during_the_pause_and_gone_once_talking_goes_on() -> None:
    # Arrange
    engine = Engine()
    talk = stream(engine)
    say(talk, WORDS, WORDS)
    talking = talk.so_far()
    say(talk, *[QUIET] * PAUSE)
    until(lambda: talk.so_far() != "")
    pausing = talk.so_far()

    # Act
    say(talk, WORDS)

    # Assert
    assert (talking, pausing, talk.so_far()) == ("", f"{2 + PAUSE} frames", "")


def test_a_failed_early_run_tells_nothing_about_the_words() -> None:
    # Arrange
    failed = threading.Event()

    def fail(pcm: bytes) -> str:
        failed.set()
        raise VoiceError("no model")

    talk = BatchStream(fail, early=True, speech=words_in_last)

    # Act
    say(talk, WORDS, *[QUIET] * PAUSE)
    failed.wait(2)

    # Assert
    assert talk.so_far() == ""


def test_without_early_transcription_it_waits_for_the_end() -> None:
    # Arrange
    engine = Engine()
    talk = stream(engine, early=False)
    say(talk, WORDS, *[QUIET] * (PAUSE + 5))

    # Act
    text = talk.finish()

    # Assert
    assert engine.heard == [PAUSE + 6]
    assert text == f"{PAUSE + 6} frames"


def test_quiet_without_words_starts_nothing() -> None:
    # Arrange
    engine = Engine()
    talk = stream(engine)

    # Act
    say(talk, *[QUIET] * (PAUSE * 3))

    # Assert
    assert not talk.started_early
