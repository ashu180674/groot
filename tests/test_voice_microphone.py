import sys
from pathlib import Path

import pytest

from groot.config import Settings
from groot.errors import ConfigError, VoiceError
from groot.voice.audio import FRAME_BYTES
from groot.voice.mic import apple
from groot.voice.mic.apple import AppleMicrophone
from groot.voice.mic.portaudio import PortAudioMicrophone
from groot.voice.playback import Playback
from groot.voice.registry import build_microphone

FRAME = bytes([1, 0]) * (FRAME_BYTES // 2)

# Stands in for `Groot --mic [device]`: two frames each time it is started,
# and with a device it can't find, it says so once asked to start.
FAKE_HELPER = f"""#!{sys.executable}
import sys
for line in sys.stdin:
    if len(sys.argv) > 2:
        sys.stderr.write("No microphone named " + sys.argv[2] + ".\\n")
        sys.exit(1)
    if line.strip() == "start":
        sys.stdout.buffer.write({FRAME!r} * 2)
        sys.stdout.buffer.flush()
"""


@pytest.fixture
def helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "Groot"
    path.write_text(FAKE_HELPER)
    path.chmod(0o755)
    monkeypatch.setattr(apple, "HELPER", path)
    return path


def test_the_apple_microphone_hands_over_the_helpers_frames(
    settings: Settings, helper: Path
) -> None:
    # Arrange
    microphone = AppleMicrophone(settings)

    # Act
    source = microphone.open()
    frames = [source.read(5), source.read(5)]
    source.close()

    # Assert
    assert frames == [FRAME, FRAME]


def test_the_apple_microphone_opens_again_after_closing(settings: Settings, helper: Path) -> None:
    # Arrange
    microphone = AppleMicrophone(settings)
    first = microphone.open()
    first.read(5)
    first.close()

    # Act
    second = microphone.open()
    frames = [second.read(5), second.read(5)]

    # Assert
    assert frames == [FRAME, FRAME]


@pytest.mark.parametrize(("playing", "heard"), [(False, FRAME), (True, bytes(FRAME_BYTES))])
def test_the_apple_microphone_silences_what_is_left_of_playback(
    settings: Settings,
    helper: Path,
    monkeypatch: pytest.MonkeyPatch,
    playing: bool,
    heard: bytes,
) -> None:
    # Arrange
    monkeypatch.setattr(Playback, "playing", lambda self: playing)
    source = AppleMicrophone(settings).open()

    # Act
    # The first quiet frame is held until the next one tells what it is.
    frame = source.read(5) or source.read(5)

    # Assert
    assert frame == heard


def test_a_helper_that_cannot_record_says_why(settings: Settings, helper: Path) -> None:
    # Arrange
    settings.voice_input_device = "Studio Mic"
    source = AppleMicrophone(settings).open()

    # Act & Assert
    with pytest.raises(VoiceError, match="No microphone named Studio Mic"):
        while source.read(5) is None:
            pass


def test_the_apple_microphone_wants_the_input_devices_name(
    settings: Settings, helper: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(sys, "platform", "darwin")
    settings.voice_input_device = "2"

    # Act & Assert
    with pytest.raises(VoiceError, match="by its name"):
        AppleMicrophone(settings).prepare()


@pytest.mark.parametrize(
    ("chosen", "engine"), [("apple", AppleMicrophone), ("portaudio", PortAudioMicrophone)]
)
def test_the_microphone_is_the_one_the_settings_name(
    settings: Settings, chosen: str, engine: type
) -> None:
    # Arrange
    settings.voice_mic = chosen

    # Act
    microphone = build_microphone(settings)

    # Assert
    assert isinstance(microphone, engine)


def test_an_unknown_microphone_is_refused(settings: Settings) -> None:
    # Arrange
    settings.voice_mic = "cloud"

    # Act & Assert
    with pytest.raises(ConfigError, match="unknown microphone"):
        build_microphone(settings)
