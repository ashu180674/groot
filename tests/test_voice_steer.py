"""Hearing what the user says to a running task, and nothing else."""

import threading
from typing import Any, cast

import pytest

from groot.domain.intent import Intent
from groot.voice import steer
from groot.voice.base import Microphone, Transcriber, TranscriptStream
from groot.voice.endpoint import Endpointer
from groot.voice.steer import SteerListener


def listener(
    steered: list[tuple[str, Intent]], told: list[dict[str, object]] | None = None
) -> SteerListener:
    return SteerListener(
        microphone=cast(Microphone, None),
        transcriber=cast(Transcriber, None),
        speech=threading.Lock(),
        yield_mic=threading.Event(),
        pause=1.2,
        wake=[["hey", "groot"], ["groot"]],
        steer=lambda text, intent, named: steered.append((text, intent)),
        emit=(told if told is not None else []).append,
    )


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("stop", [("stop", Intent.STOP)]),
        ("No, the other one.", [("No, the other one.", Intent.CORRECTION)]),
        ("then open my calendar", [("then open my calendar", Intent.QUEUE)]),
        ("Groot, also mute the tab", [("also mute the tab", Intent.REQUEST)]),
        ("Groot, close the Groot tab", [("close the Groot tab", Intent.REQUEST)]),
        ("Groot, stop! Groot, stop!", [("stop!", Intent.STOP)]),
        ("and then he said the meeting moved to Friday", []),
        ("did you see the game last night", []),
        ("mm okay", []),
    ],
)
def test_only_what_is_said_to_the_task_steers_it(
    said: str, expected: list[tuple[str, Intent]]
) -> None:
    # Arrange
    steered: list[tuple[str, Intent]] = []
    hearing = listener(steered)

    # Act
    hearing.heard(said)

    # Assert
    assert steered == expected


@pytest.mark.parametrize(
    ("said", "overhearing"),
    [("Groot, submit it", False), ("No, the other one.", True)],
)
def test_the_helper_is_told_what_was_said_to_the_task_and_whether_by_name(
    said: str, overhearing: bool
) -> None:
    # Arrange
    told: list[dict[str, object]] = []
    hearing = listener([], told)

    # Act
    hearing.heard(said)

    # Assert
    assert [(event["event"], event["overhearing"]) for event in told] == [("steer", overhearing)]


def test_a_confirmation_card_takes_the_microphone_from_the_listener() -> None:
    # Arrange
    speech = threading.Lock()
    yield_mic = threading.Event()
    yield_mic.set()
    opened: list[Any] = []

    class Mic:
        def open(self) -> None:
            opened.append(True)

    hearing = SteerListener(
        microphone=cast(Microphone, Mic()),
        transcriber=cast(Transcriber, None),
        speech=speech,
        yield_mic=yield_mic,
        pause=1.2,
        wake=[],
        steer=lambda text, intent, named: None,
        emit=lambda event: None,
    )

    # Act
    hearing.step()

    # Assert
    assert opened == []
    assert not speech.locked()


def test_a_stop_is_passed_on_sooner_once_its_words_are_known() -> None:
    # Arrange
    steered: list[tuple[str, Intent]] = []
    audio = [b"stop", *[b""] * 12]

    class Stream(TranscriptStream):
        said = ""

        def feed(self, frame: bytes) -> bool:
            self.said = self.said or frame.decode()
            return bool(frame)

        def so_far(self) -> str:
            return self.said

        def finish(self) -> str:
            return self.said

        def cancel(self) -> None:
            pass

    class Mic:
        def open(self) -> "Mic":
            return self

        def read(self, timeout: float) -> bytes:
            return audio.pop(0)

    class Recognizer:
        def open(self) -> Stream:
            return Stream()

    hearing = listener(steered)
    hearing._microphone = cast(Microphone, Mic())
    hearing._transcriber = cast(Transcriber, Recognizer())

    # Act
    while audio and not steered:
        hearing.step()

    # Assert
    assert steered == [("stop", Intent.STOP)]
    assert len(audio) >= 6  # after about 0.4 s of quiet, not the whole 1.2 s


def test_a_plainly_finished_command_ends_the_turn_sooner() -> None:
    # Arrange
    endpointer = Endpointer(pause=1.2)
    endpointer.heard(1.0)
    endpointer.adjust(0.35)

    # Act
    early = endpointer.finished(1.0 + 0.45)

    # Assert
    assert early


def test_an_unfinished_sentence_waits_longer() -> None:
    # Arrange
    endpointer = Endpointer(pause=1.2)
    endpointer.heard(1.0)
    endpointer.adjust(1.6)

    # Act
    waiting = endpointer.finished(1.0 + 1.3)

    # Assert
    assert not waiting


def test_the_pause_never_drops_below_the_floor() -> None:
    # Arrange
    endpointer = Endpointer(pause=0.5)
    endpointer.adjust(0.1)

    # Act
    used = endpointer.pause_used

    # Assert
    assert used == 0.3


def switching(steered: list[tuple[str, Intent]], switched: list[tuple[str, bool]]) -> SteerListener:
    return SteerListener(
        microphone=cast(Microphone, None),
        transcriber=cast(Transcriber, None),
        speech=threading.Lock(),
        yield_mic=threading.Event(),
        pause=1.2,
        wake=[["groot"]],
        steer=lambda text, intent, named: steered.append((text, intent)),
        emit=lambda event: None,
        switch=lambda text, make_way: switched.append((text, make_way)),
    )


def test_an_armed_conversation_switches_to_a_new_command() -> None:
    # Arrange
    steered: list[tuple[str, Intent]] = []
    switched: list[tuple[str, bool]] = []
    hearing = switching(steered, switched)

    # Act
    hearing.heard("open Slack instead")

    # Assert
    assert switched == [("open Slack instead", True)]
    assert steered == []


@pytest.mark.parametrize(
    ("said", "steer"),
    [
        ("stop", ("stop", Intent.STOP)),
        ("No, the other one.", ("No, the other one.", Intent.CORRECTION)),
        ("then open my calendar", ("then open my calendar", Intent.QUEUE)),
    ],
)
def test_steering_words_still_steer_when_switching_is_on(
    said: str, steer: tuple[str, Intent]
) -> None:
    # Arrange
    steered: list[tuple[str, Intent]] = []
    switched: list[tuple[str, bool]] = []
    hearing = switching(steered, switched)

    # Act
    hearing.heard(said)

    # Assert
    assert steered == [steer]
    assert switched == []


def test_talk_around_the_user_does_not_switch_the_task() -> None:
    # Arrange
    steered: list[tuple[str, Intent]] = []
    switched: list[tuple[str, bool]] = []
    hearing = switching(steered, switched)

    # Act
    hearing.heard("and then he said the meeting moved to Friday")

    # Assert
    assert switched == []
    assert steered == []


def continuing(switched: list[tuple[str, bool]], asked: str) -> SteerListener:
    return SteerListener(
        microphone=cast(Microphone, None),
        transcriber=cast(Transcriber, None),
        speech=threading.Lock(),
        yield_mic=threading.Event(),
        pause=1.2,
        wake=[["groot"]],
        steer=lambda text, intent, named: None,
        emit=lambda event: None,
        switch=lambda text, make_way: switched.append((text, make_way)),
        asked=asked,
    )


def test_the_rest_of_a_paused_sentence_is_asked_with_its_start() -> None:
    # Arrange
    switched: list[tuple[str, bool]] = []
    hearing = continuing(switched, "Open the Jira board.")

    # Act
    hearing.heard("and assign this ticket to me")

    # Assert
    # The first half isn't work of its own to go on with.
    assert switched == [("Open the Jira board and assign this ticket to me", False)]


def test_a_late_continuation_is_not_joined_to_the_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    switched: list[tuple[str, bool]] = []
    hearing = continuing(switched, "open the Jira board")
    monkeypatch.setattr(steer, "CONTINUE_SECONDS", -1.0)

    # Act
    hearing.heard("and assign this ticket to me")

    # Assert
    assert switched == []


def test_a_word_for_the_background_task_leaves_this_one_going() -> None:
    # Arrange
    steered: list[tuple[str, Intent]] = []
    switched: list[tuple[str, bool]] = []
    hearing = switching(steered, switched)

    # Act
    hearing.heard("stop the background task")

    # Assert
    assert steered == [("stop the background task", Intent.STOP)]
    assert switched == []
