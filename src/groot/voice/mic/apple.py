"""The Mac's microphone with Apple's voice processing, through the helper's own
binary (`Groot.app/Contents/MacOS/Groot --mic [device]`). What the Mac itself
plays, music from any app and Groot's own voice, is taken out before anything
listens, so it is neither heard as speech nor drowns out the person speaking.
The faint rest of it is silenced (`playback.py`). The voice never leaves the Mac.

Setting voice processing up takes a third of a second and starting it a
sixth, so one helper process stays ready while the runtime runs: opening the
microphone starts recording there and closing it stops it (`start` and `stop`
lines on its stdin). It sends 100 ms frames of PCM on stdout and ends when its
stdin closes, with the runtime.
"""

import contextlib
import queue
import subprocess
import sys
import threading
from collections import deque

from groot.config import Settings
from groot.errors import VoiceError
from groot.voice.audio import FRAME_BYTES, FrameSource, device
from groot.voice.base import Microphone
from groot.voice.playback import Playback, PlaybackGate
from groot.voice.stt.apple import HELPER

# How long a helper that has ended gets to say why.
ERROR_SECONDS = 1.0


class AppleMicrophone(Microphone):
    name = "apple"

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self._helper: _Helper | None = None

    def prepare(self) -> None:
        if sys.platform != "darwin":
            raise VoiceError("the apple microphone needs macOS; set GROOT_VOICE_MIC to portaudio")
        if not HELPER.exists():
            raise VoiceError("the apple microphone needs the helper: run clients/macos/build.sh")
        if isinstance(device(self.settings.voice_input_device), int):
            raise VoiceError(
                "with the apple microphone, choose the input device by its name "
                "(groot voice-devices), not its number"
            )
        # Ready before the first question, so it loses none of it.
        self._helper = _Helper(self._command())

    def _command(self) -> list[str]:
        chosen = device(self.settings.voice_input_device)
        return [str(HELPER), "--mic", *([chosen] if isinstance(chosen, str) else [])]

    def open(self) -> FrameSource:
        if self._helper is None or not self._helper.running():
            # A helper that stopped has said why through `read`; try a fresh one.
            if self._helper is not None:
                self._helper.end()
            self._helper = _Helper(self._command())
        self._helper.start()
        return self._helper


class _Helper(FrameSource):
    def __init__(self, command: list[str]) -> None:
        try:
            self._process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
        except OSError as exc:
            raise VoiceError(f"cannot start the Mac microphone: {exc.strerror}") from exc
        self._frames: queue.Queue[bytes] = queue.Queue()
        self._gate = PlaybackGate(Playback())
        self._ready: deque[bytes] = deque()
        self._error = ""
        self._readers = [
            threading.Thread(target=self._read_frames, daemon=True),
            threading.Thread(target=self._read_errors, daemon=True),
        ]
        for reader in self._readers:
            reader.start()

    def _read_frames(self) -> None:
        stdout = self._process.stdout
        assert stdout is not None
        for frame in iter(lambda: stdout.read(FRAME_BYTES), b""):
            self._frames.put(frame)

    def _read_errors(self) -> None:
        assert self._process.stderr is not None
        for line in self._process.stderr:
            self._error = line.decode(errors="replace").strip() or self._error

    def running(self) -> bool:
        return self._process.poll() is None

    def start(self) -> None:
        # Drop anything from before the last close.
        while not self._frames.empty():
            self._frames.get_nowait()
        self._ready.clear()
        self._gate.reset()
        self._send("start")

    def read(self, timeout: float) -> bytes | None:
        if self._ready:
            return self._ready.popleft()
        try:
            self._ready.extend(self._gate.through(self._frames.get(timeout=timeout)))
            return self._ready.popleft() if self._ready else None
        except queue.Empty:
            if self.running():
                return None
        self.end()
        raise VoiceError(self._error or "the Mac microphone stopped")

    def close(self) -> None:
        # A helper that has ended has stopped recording already.
        with contextlib.suppress(VoiceError):
            self._send("stop")

    def end(self) -> None:
        """Lets a helper that has stopped finish saying why, then closes its pipes."""
        assert self._process.stdin is not None
        with contextlib.suppress(OSError):
            self._process.stdin.close()
        self._process.wait()
        for reader in self._readers:
            reader.join(ERROR_SECONDS)
        for pipe in (self._process.stdout, self._process.stderr):
            if pipe is not None:
                pipe.close()

    def _send(self, command: str) -> None:
        assert self._process.stdin is not None
        try:
            self._process.stdin.write(f"{command}\n".encode())
            self._process.stdin.flush()
        except (BrokenPipeError, ValueError):
            raise VoiceError(self._error or "the Mac microphone stopped") from None
