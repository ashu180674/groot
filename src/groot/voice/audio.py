"""The microphone and the speakers, through PortAudio (`sounddevice`), on a Mac
and on Linux alike. Everything is 16 kHz mono 16-bit PCM in 100 ms frames."""

import contextlib
import math
import threading
from abc import ABC, abstractmethod
from array import array
from collections.abc import Callable, Iterable
from types import ModuleType
from typing import Literal, Protocol

from groot.errors import VoiceError

SAMPLE_RATE = 16_000
FRAME_SAMPLES = 1_600
FRAME_SECONDS = FRAME_SAMPLES / SAMPLE_RATE
FRAME_BYTES = FRAME_SAMPLES * 2


def portaudio() -> ModuleType:
    try:
        import sounddevice
    except (ImportError, OSError) as exc:
        raise VoiceError("install PortAudio and run uv sync --extra voice") from exc
    return sounddevice


class Stream(Protocol):
    def start(self) -> None: ...
    def close(self) -> None: ...


class Streams:
    """What is open, of the microphone and the speakers. PortAudio lists the devices
    once, when it starts: a headset that has gone since is still tried, and one that
    has come is not found. Starting it again closes every stream, so that is done only
    when a device won't open and nothing else is."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open = 0

    def open[S: Stream](self, make: Callable[[ModuleType], S]) -> S:
        """The started stream `make` builds; raises VoiceError when there is none."""
        sounddevice = portaudio()
        with self._lock:
            try:
                stream = self._start(make, sounddevice)
            except (sounddevice.PortAudioError, ValueError) as exc:
                if self._open:
                    raise VoiceError(str(exc)) from exc
                stream = self._start_afresh(make, sounddevice)
            self._open += 1
        return stream

    def close(self, stream: Stream) -> None:
        with self._lock:
            self._open -= 1
            stream.close()

    def _start_afresh[S: Stream](
        self, make: Callable[[ModuleType], S], sounddevice: ModuleType
    ) -> S:
        # It isn't running if it could not start the last time.
        with contextlib.suppress(sounddevice.PortAudioError):
            sounddevice._terminate()
        try:
            sounddevice._initialize()
            return self._start(make, sounddevice)
        except (sounddevice.PortAudioError, ValueError) as exc:
            raise VoiceError(str(exc)) from exc

    def _start[S: Stream](self, make: Callable[[ModuleType], S], sounddevice: ModuleType) -> S:
        stream = make(sounddevice)
        try:
            stream.start()
        except sounddevice.PortAudioError:
            stream.close()
            raise
        return stream


STREAMS = Streams()


def loudness(frame: bytes) -> float:
    """Root-mean-square of a frame, scaled so speech fills most of 0 to 1."""
    samples = array("h", frame[: len(frame) - len(frame) % 2])
    if not samples:
        return 0.0
    mean = sum(sample * sample for sample in samples) / len(samples)
    return min(1.0, math.sqrt(mean) / 32768 * 8)


def device(setting: str) -> int | str | None:
    """A device setting: empty is the default device, a number its index, else its name."""
    setting = setting.strip()
    if not setting:
        return None
    return int(setting) if setting.isdigit() else setting


class FrameSource(ABC):
    """An open microphone."""

    @abstractmethod
    def read(self, timeout: float) -> bytes | None:
        """The next frame, or None if none came within `timeout` seconds."""

    @abstractmethod
    def close(self) -> None: ...


class AudioInput(ABC):
    @abstractmethod
    def open(self) -> FrameSource: ...


class AudioOutput(ABC):
    @abstractmethod
    def play(self, pcm: bytes, rate: int) -> None:
        """Plays mono 16-bit audio, returning when it has played or `stop` was called."""

    @abstractmethod
    def stop(self) -> None: ...


class Speakers(AudioOutput):
    """Plays in small pieces so `stop` takes effect within a tenth of a second."""

    def __init__(self, device_setting: str = "") -> None:
        self._device = device(device_setting)
        self._stopped = threading.Event()

    def play(self, pcm: bytes, rate: int) -> None:
        self._stopped.clear()
        self.play_chunks((pcm,), rate, self._stopped)

    def play_chunks(self, chunks: Iterable[bytes], rate: int, stopped: threading.Event) -> None:
        """Keep one output stream open for the duration of streamed speech."""
        if stopped.is_set():
            return
        piece = rate // 10 * 2
        try:
            stream = STREAMS.open(
                lambda sounddevice: sounddevice.RawOutputStream(
                    samplerate=rate, device=self._device, channels=1, dtype="int16"
                )
            )
        except VoiceError as exc:
            raise VoiceError(f"cannot open the speaker: {exc}") from exc
        try:
            for pcm in chunks:
                for start in range(0, len(pcm), piece):
                    if stopped.is_set():
                        stream.abort()
                        return
                    stream.write(pcm[start : start + piece])
            if stopped.is_set():
                stream.abort()
            else:
                stream.stop()
        finally:
            STREAMS.close(stream)

    def stop(self) -> None:
        self._stopped.set()


def _devices() -> list[tuple[int, str, list[str]]]:
    """Each audio device: its number, its name, and whether it records ("in") or plays ("out")."""
    sounddevice = portaudio()
    devices = []
    for index, info in enumerate(sounddevice.query_devices()):
        kinds = [
            kind
            for kind, channels in (("in", "max_input_channels"), ("out", "max_output_channels"))
            if info.get(channels, 0)
        ]
        devices.append((index, str(info["name"]), kinds))
    return devices


def list_devices() -> list[str]:
    """Every audio device, for `groot voice-devices`."""
    return [f"{index:>3}  {name}  ({'/'.join(kinds)})" for index, name, kinds in _devices()]


def device_names(kind: Literal["in", "out"]) -> list[str]:
    """The names of the microphones ("in") or speakers ("out"), for Settings' menus."""
    return [name for _, name, kinds in _devices() if kind in kinds]
