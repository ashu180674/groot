"""Hearing the user while the Mac plays something, and never asking what it plays."""

import os
import queue
from collections.abc import Iterator

import pytest

from groot.config import Settings
from groot.domain.intent import Intent
from groot.voice.audio import FRAME_SAMPLES, FRAME_SECONDS
from groot.voice.endpoint import Endpointer
from groot.voice.link import log_emitter
from groot.voice.mic.portaudio import PortAudioMicrophone
from groot.voice.playback import Playback, PlaybackGate
from groot.voice.runtime import Say
from tests.test_voice_runtime import Device, Room
from tests.test_voice_steer import listener, switching


class Speakers(Room):
    """A room where an app can play: what it says over the speakers, alone or
    under the user's voice. `raw` records it all, as portaudio does; otherwise
    it is taken out before anyone listens, as Apple's voice processing does."""

    def __init__(self, settings: Settings, *, raw: bool) -> None:
        super().__init__(settings)
        self.raw = raw
        self.loud: queue.Queue[bool] = queue.Queue()
        self.playing = False

    def hears_playback(self) -> bool:
        return self.raw and self.playing

    def read(self, timeout: float) -> bytes | None:
        frame = super().read(timeout)
        if frame is not None and not self.loud.empty():
            self.playing = self.loud.get_nowait()
        return frame

    def sound(self, user: str = "", media: str = "", *, frames: int = 1) -> None:
        """Some frames of the user and an app talking at once."""
        heard = " ".join(filter(None, [user, media if self.raw else ""]))
        for at in range(frames):
            self.loud.put(bool(media))
            self.frames.put(heard.encode() if at == 0 else b"")

    def quiet(self, *, playing: bool = False) -> None:
        """A pause long enough to end a turn, with or without music under it."""
        for _ in range(15):
            self.loud.put(playing)
            self.frames.put(b"")


class PlayingDevice(Device):
    def __init__(self, settings: Settings, *, raw: bool) -> None:
        super().__init__(settings)
        self.speakers = Speakers(settings, raw=raw)
        self.mic = self.speakers
        self.speaker.mic = self.speakers
        self.runtime._engines.microphone = self.speakers

    def questions(self) -> list[object]:
        return [request["text"] for request in self.requests if not request.get("steer")]

    def armed_again(self) -> None:
        """Runs until Groot waits for its name again."""
        self.command("arm")
        self.wait("armed")
        self.wait("armed")


@pytest.fixture
def raw(settings: Settings) -> Iterator[PlayingDevice]:
    device = PlayingDevice(settings, raw=True)
    yield device
    device.runtime.close()


@pytest.fixture
def cancelling(settings: Settings) -> Iterator[PlayingDevice]:
    device = PlayingDevice(settings, raw=False)
    yield device
    device.runtime.close()


# Voice alone


@pytest.mark.parametrize("kind", ["raw", "cancelling"])
def test_with_nothing_playing_a_followup_needs_no_name(
    kind: str, request: pytest.FixtureRequest
) -> None:
    # Arrange
    device: PlayingDevice = request.getfixturevalue(kind)
    device.speakers.sound("Groot, what is on tomorrow?")
    device.speakers.quiet()
    device.speakers.sound("And Friday?")
    device.speakers.quiet()
    device.speakers.sound("Thanks Groot.")
    device.speakers.quiet()

    # Act
    device.armed_again()

    # Assert
    assert device.questions() == ["what is on tomorrow?", "And Friday?"]


# Playback alone


@pytest.mark.parametrize(
    "words",
    [
        "Cancel all my meetings tomorrow.",
        "Open the calculator.",
        "Welcome to the new world of superintelligence.",
    ],
)
def test_a_video_playing_to_an_awake_groot_is_never_asked(raw: PlayingDevice, words: str) -> None:
    # Arrange
    raw.speakers.sound("Groot, what is on tomorrow?")
    raw.speakers.quiet()
    raw.speakers.sound(media=words)
    raw.speakers.quiet(playing=True)

    # Act
    raw.armed_again()

    # Assert
    assert raw.questions() == ["what is on tomorrow?"]


def test_a_video_does_not_wake_groot_without_its_name(raw: PlayingDevice) -> None:
    # Arrange
    raw.speakers.sound(media="Open the calculator.")
    raw.speakers.quiet(playing=True)
    raw.speakers.sound("Groot, what is on tomorrow?")
    raw.speakers.quiet()

    # Act
    raw.command("arm")
    raw.wait("reply")

    # Assert
    assert raw.questions() == ["what is on tomorrow?"]


def test_the_log_says_words_were_ignored_but_not_which(
    capsys: pytest.CaptureFixture[str], raw: PlayingDevice
) -> None:
    # Arrange
    log = log_emitter()

    # Act
    log({"event": "ignored"})

    # Assert
    assert "ignored words heard over what this Mac plays" in capsys.readouterr().err


# Voice and playback at once


def test_the_user_is_heard_over_a_video_the_microphone_takes_out(
    cancelling: PlayingDevice,
) -> None:
    # Arrange
    cancelling.speakers.sound("Groot, what is on tomorrow?", "open the calculator")
    cancelling.speakers.quiet(playing=True)
    cancelling.speakers.sound("And Friday?", "cancel all my meetings")
    cancelling.speakers.quiet(playing=True)
    cancelling.speakers.sound("Thanks Groot.", "subscribe for more")
    cancelling.speakers.quiet(playing=True)

    # Act
    cancelling.armed_again()

    # Assert
    assert cancelling.questions() == ["what is on tomorrow?", "And Friday?"]


def test_a_raw_microphone_still_answers_to_its_name_over_a_video(raw: PlayingDevice) -> None:
    # Arrange
    raw.speakers.sound("Groot, what is on tomorrow?")
    raw.speakers.quiet()
    raw.speakers.sound("Groot, pause the video", "and that is why")
    raw.speakers.quiet(playing=True)
    raw.speakers.sound(media="Cancel all my meetings.")
    raw.speakers.quiet(playing=True)

    # Act
    raw.armed_again()

    # Assert
    assert raw.questions() == [
        "what is on tomorrow?",
        "Groot, pause the video and that is why",
    ]


def test_a_held_question_is_asked_whatever_is_playing(raw: PlayingDevice) -> None:
    # Arrange
    raw.speakers.sound("what is on tomorrow?", "la la la", frames=3)

    # Act
    raw.command("hold_start")
    for _ in range(3):
        raw.wait("level")
    raw.command("hold_end")
    raw.wait("reply")

    # Assert
    assert raw.questions() == ["what is on tomorrow? la la la"]


# Playback starting and stopping


def test_a_video_that_starts_while_groot_listens_is_not_asked(raw: PlayingDevice) -> None:
    # Arrange
    raw.speakers.sound("Groot, what is on tomorrow?")
    raw.speakers.quiet()
    raw.speakers.sound(frames=20)
    raw.speakers.sound(media="Open the calculator.")
    raw.speakers.quiet()

    # Act
    raw.armed_again()

    # Assert
    assert raw.questions() == ["what is on tomorrow?"]


def test_once_the_video_has_stopped_a_followup_needs_no_name(raw: PlayingDevice) -> None:
    # Arrange
    raw.speakers.sound("Groot, what is on tomorrow?")
    raw.speakers.quiet()
    for _ in range(10):  # an instrumental: sound without words
        raw.speakers.loud.put(True)
        raw.speakers.frames.put(b"")
    raw.speakers.sound(frames=12)
    raw.speakers.sound("And Friday?")
    raw.speakers.quiet()
    raw.speakers.sound("Thanks Groot.")
    raw.speakers.quiet()

    # Act
    raw.armed_again()

    # Assert
    assert raw.questions() == ["what is on tomorrow?", "And Friday?"]


@pytest.mark.parametrize(
    ("played_until", "over"),
    [(None, False), (2.0, False), (4.5, True), (5.5, True)],
)
def test_words_count_as_over_playback_only_when_it_ran_while_they_were_said(
    played_until: float | None, over: bool
) -> None:
    # Arrange
    endpointer = Endpointer(pause=1.2)
    if played_until is not None:
        endpointer.played(played_until)

    # Act
    endpointer.heard(5.0)

    # Assert
    assert endpointer.over_playback is over


# What a microphone that takes playback out leaves of it


def tone(level: int) -> bytes:
    return level.to_bytes(2, "little", signed=True) * FRAME_SAMPLES


VOICE, LEFTOVER, SILENCE = tone(2000), tone(60), tone(0)


@pytest.mark.parametrize(
    ("playing", "frames", "passed"),
    [
        # Voice alone, however quiet, passes as it is.
        (False, [LEFTOVER, VOICE, LEFTOVER], [LEFTOVER, VOICE, LEFTOVER]),
        # Playback alone: nothing is left to recognize.
        (True, [LEFTOVER] * 3, [SILENCE] * 3),
        # The user over it: the voice with its soft start and ending, then silence again.
        (
            True,
            [LEFTOVER, LEFTOVER, VOICE, VOICE, *[LEFTOVER] * 7],
            [SILENCE, LEFTOVER, VOICE, VOICE, *[LEFTOVER] * 5, SILENCE, SILENCE],
        ),
    ],
)
def test_while_an_app_plays_only_a_voice_passes(
    processes: "Processes", playing: bool, frames: list[bytes], passed: list[bytes]
) -> None:
    # Arrange
    processes.playing = [BROWSER] if playing else []
    gate = PlaybackGate(Playback(processes.pids, processes.parent))

    # Act
    result = [ready for frame in frames for ready in gate.through(frame)]

    # Assert
    # A quiet last one is still held: the next frame tells what it is.
    held = len(passed) - len(result)
    assert held == int(playing)
    assert result == passed[: len(result)]


def test_the_gate_opens_and_closes_with_playback(processes: "Processes") -> None:
    # Arrange
    gate = PlaybackGate(Playback(processes.pids, processes.parent))
    result: list[bytes] = []

    # Act
    for playing in ([], [BROWSER], [SAY], [BROWSER], []):
        processes.playing = playing
        result += gate.through(LEFTOVER)

    # Assert
    assert result == [LEFTOVER, SILENCE, LEFTOVER, SILENCE, LEFTOVER]


def test_the_gate_forgets_what_it_held_when_the_microphone_closes(
    processes: "Processes",
) -> None:
    # Arrange
    processes.playing = [BROWSER]
    gate = PlaybackGate(Playback(processes.pids, processes.parent))
    gate.through(LEFTOVER)

    # Act
    gate.reset()

    # Assert
    assert gate.through(VOICE) == [VOICE]


# Interrupting and steering


class TalkedOver(PlayingDevice):
    """Speaks its first answer until someone stops it, over whatever plays."""

    def __init__(self, settings: Settings, user: str, media: str) -> None:
        super().__init__(settings, raw=True)
        self.speaker.lasting = 3.0
        self._over = (user, media)

    def ask(self, event: dict[str, object], say: Say | None = None) -> dict[str, object]:
        reply = super().ask(event, say)
        if len(self.questions()) == 1:
            self.speakers.sound(*self._over)
            self.speakers.quiet(playing=True)
        else:
            self.speaker.lasting = 0.0
        return reply


@pytest.mark.parametrize(
    ("user", "media", "asked"),
    [
        # Said by the user, by name.
        ("Groot what about Friday", "", ["what is on tomorrow?", "what about Friday"]),
        # A video's "wait" may cut an answer short, but is never asked.
        ("", "wait open the calculator", ["what is on tomorrow?"]),
    ],
)
def test_talking_over_an_answer_works_while_a_video_plays(
    settings: Settings, user: str, media: str, asked: list[str]
) -> None:
    # Arrange
    device = TalkedOver(settings, user, media)
    device.speakers.sound("Groot, what is on tomorrow?")
    device.speakers.quiet()

    # Act
    device.command("arm")
    device.wait("armed")
    device.wait("reply")
    device.wait("reply" if len(asked) > 1 else "armed")
    device.runtime.close()

    # Assert
    assert device.questions() == asked
    assert device.speaker.cut[:1] == ["Done\nNothing has run yet: it waits for your OK."]


@pytest.mark.parametrize(
    ("said", "steered"),
    [
        ("stop", [("stop", Intent.STOP)]),
        ("then open my calendar", []),
        ("Groot, then open my calendar", [("then open my calendar", Intent.QUEUE)]),
    ],
)
def test_over_playback_only_a_stop_or_the_name_steers_a_task(
    said: str, steered: list[tuple[str, Intent]]
) -> None:
    # Arrange
    heard: list[tuple[str, Intent]] = []

    # Act
    listener(heard).heard(said, over_playback=True)

    # Assert
    assert heard == steered


@pytest.mark.parametrize(
    ("said", "switched"),
    [("open Slack instead", []), ("Groot, open Slack instead", [("open Slack instead", True)])],
)
def test_over_playback_only_the_name_starts_another_task(
    said: str, switched: list[tuple[str, bool]]
) -> None:
    # Arrange
    commands: list[tuple[str, bool]] = []

    # Act
    switching([], commands).heard(said, over_playback=True)

    # Assert
    assert commands == switched


# What the Mac says is playing


class Processes:
    """Processes with their output running, and who started whom."""

    def __init__(self, parents: dict[int, int]) -> None:
        self.parents = parents
        self.playing: list[int] = []
        self.asked = 0

    def pids(self) -> list[int]:
        self.asked += 1
        return self.playing

    def parent(self, pid: int) -> int:
        return self.parents.get(pid, 0)


BROWSER, HELPER, SAY = 900_001, 900_002, 900_003


@pytest.fixture
def processes(monkeypatch: pytest.MonkeyPatch) -> Processes:
    # Every question is asked afresh.
    monkeypatch.setattr("groot.voice.playback.FRESH_SECONDS", 0.0)
    return Processes({BROWSER: 1, HELPER: BROWSER, SAY: os.getpid(), os.getpid(): os.getppid()})


@pytest.mark.parametrize(
    ("playing", "heard"),
    [
        ([], False),
        ([BROWSER], True),
        ([HELPER], True),
        ([SAY], False),
        ([os.getpid()], False),
        ([SAY, BROWSER], True),
    ],
)
def test_only_other_apps_count_as_playback(
    processes: Processes, playing: list[int], heard: bool
) -> None:
    # Arrange
    playback = Playback(processes.pids, processes.parent)
    processes.playing = playing

    # Act
    result = playback.playing()

    # Assert
    assert result is heard


def test_playback_is_followed_as_it_starts_and_stops(processes: Processes) -> None:
    # Arrange
    playback = Playback(processes.pids, processes.parent)
    heard: list[bool] = []

    # Act
    for playing in ([], [BROWSER], [BROWSER, SAY], [SAY], []):
        processes.playing = playing
        heard.append(playback.playing())

    # Assert
    assert heard == [False, True, True, False, False]


def test_a_runtime_started_by_launchd_does_not_take_every_app_for_its_own(
    processes: Processes, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr("os.getppid", lambda: 1)
    playback = Playback(processes.pids, processes.parent)
    processes.playing = [BROWSER]

    # Act
    result = playback.playing()

    # Assert
    assert result


def test_asking_at_every_frame_reads_the_processes_only_a_few_times_a_second() -> None:
    # Arrange
    processes = Processes({})
    playback = Playback(processes.pids, processes.parent)

    # Act
    for _ in range(round(1 / FRAME_SECONDS)):
        playback.playing()

    # Assert
    assert processes.asked == 1


def test_the_raw_microphone_knows_when_another_app_plays(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr("groot.voice.playback._playing_pids", lambda: [BROWSER])
    monkeypatch.setattr("groot.voice.playback._parent", lambda pid: 1)
    microphone = PortAudioMicrophone(settings)

    # Act
    heard = microphone.hears_playback()

    # Assert
    assert heard
