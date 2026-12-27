"""The microphone as the system hands it over, through PortAudio, on a Mac and
on Linux alike. Whatever the speakers play is heard too."""

import queue
from typing import Any

from groot.errors import VoiceError
from groot.voice.audio import FRAME_SAMPLES, SAMPLE_RATE, STREAMS, FrameSource, device, portaudio
from groot.voice.base import Microphone


class PortAudioMicrophone(Microphone):
    name = "portaudio"

    def prepare(self) -> None:
        portaudio()

    def open(self) -> FrameSource:
        return _MicStream(device(self.settings.voice_input_device))


class _MicStream(FrameSource):
    def __init__(self, chosen: int | str | None) -> None:
        self._frames: queue.Queue[bytes] = queue.Queue()

        def captured(data: Any, frames: int, time: Any, status: object) -> None:
            self._frames.put(bytes(data))

        try:
            self._stream = STREAMS.open(
                lambda sounddevice: sounddevice.RawInputStream(
                    samplerate=SAMPLE_RATE,
                    blocksize=FRAME_SAMPLES,
                    device=chosen,
                    channels=1,
                    dtype="int16",
                    callback=captured,
                )
            )
        except VoiceError as exc:
            raise VoiceError(f"cannot open the microphone: {exc}") from exc

    def read(self, timeout: float) -> bytes | None:
        try:
            return self._frames.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        self._stream.stop()
        STREAMS.close(self._stream)
