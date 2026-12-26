"""Whether this Mac is playing something other than Groot's own voice: music, a
video, someone on a call. A microphone that records the speakers as they are
(`mic/portaudio.py`) needs to know, so a video's words aren't taken for the
user's. One that takes them out (`mic/apple.py`) leaves a trace too faint to
hear, but recognizers turn quiet sound up and still read words in it:
`PlaybackGate` silences it before anything listens.

Core Audio lists the processes that use sound and says which of them have
their output running. That is all this reads: which processes, never what they
play, so macOS asks for no permission. An app that keeps its output open
without a sound counts as playing.
"""

import ctypes
import os
import sys
import time
from collections.abc import Callable

from groot.voice.audio import FRAME_SECONDS, loudness
from groot.voice.endpoint import QUIETEST_VOICE

# How long an answer holds, so asking at every 100 ms frame costs nothing.
FRESH_SECONDS = 0.25
# How long after a voice quieter frames still pass: soft endings, short gaps.
VOICE_TAIL_SECONDS = 0.5

_SYSTEM_OBJECT = 1
_PROC_PIDT_SHORTBSDINFO = 13


class Playback:
    """`playing_pids` are the processes with their output running now; `parent`
    is a process's parent."""

    def __init__(
        self,
        playing_pids: Callable[[], list[int]] | None = None,
        parent: Callable[[int], int] | None = None,
    ) -> None:
        self._playing_pids = playing_pids or _playing_pids
        self._parent = parent or _parent
        # The voice runtime and the Mac helper that started it: their children
        # (`say`, `afplay`) are Groot too.
        self._groot = {os.getpid(), os.getppid()} - {1}
        self._playing = False
        self._asked = -FRESH_SECONDS

    def playing(self) -> bool:
        now = time.monotonic()
        if now - self._asked >= FRESH_SECONDS:
            self._asked = now
            self._playing = any(not self._is_groot(pid) for pid in self._playing_pids())
        return self._playing

    def _is_groot(self, pid: int) -> bool:
        while pid > 1:
            if pid in self._groot:
                return True
            pid = self._parent(pid)
        return False


class PlaybackGate:
    """For a microphone that takes out what the Mac plays. While another app
    plays, a frame quieter than a voice is what is left of that app: it becomes
    silence. The frame just before a voice stays as it is, since words can
    start softly; so a quiet frame is held back until the next one tells. With
    nothing playing every frame passes as it is."""

    def __init__(self, playback: Playback) -> None:
        self._playback = playback
        self._tail = 0
        self._held: bytes | None = None

    def reset(self) -> None:
        """Forgets what came before the microphone was closed."""
        self._tail = 0
        self._held = None

    def through(self, frame: bytes) -> list[bytes]:
        """The frames ready to be heard now: none while the first quiet one is held."""
        held, self._held = self._held, None
        before = [] if held is None else [held]
        silence = [bytes(len(quiet)) for quiet in before]
        if not self._playback.playing():
            return [*silence, frame]
        if loudness(frame) >= QUIETEST_VOICE:
            self._tail = round(VOICE_TAIL_SECONDS / FRAME_SECONDS)
            return [*before, frame]
        if self._tail:
            self._tail -= 1
            return [frame]
        self._held = frame
        return silence


class _Address(ctypes.Structure):
    _fields_ = (
        ("selector", ctypes.c_uint32),
        ("scope", ctypes.c_uint32),
        ("element", ctypes.c_uint32),
    )


class _ProcessInfo(ctypes.Structure):
    """`proc_bsdshortinfo` in <sys/proc_info.h>."""

    _fields_ = (
        ("pid", ctypes.c_uint32),
        ("parent", ctypes.c_uint32),
        ("rest", ctypes.c_uint8 * 56),
    )


def _address(selector: bytes) -> _Address:
    return _Address(int.from_bytes(selector), int.from_bytes(b"glob"), 0)


def _playing_pids() -> list[int]:
    """Nothing off a Mac, or on a macOS too old to say."""
    if sys.platform != "darwin":
        return []
    audio = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
    listing = _address(b"prs#")
    size = ctypes.c_uint32()
    if audio.AudioObjectGetPropertyDataSize(
        _SYSTEM_OBJECT, ctypes.byref(listing), 0, None, ctypes.byref(size)
    ):
        return []
    processes = (ctypes.c_uint32 * (size.value // 4))()
    if audio.AudioObjectGetPropertyData(
        _SYSTEM_OBJECT, ctypes.byref(listing), 0, None, ctypes.byref(size), processes
    ):
        return []

    def number(process: int, selector: bytes) -> int:
        address, value = _address(selector), ctypes.c_uint32()
        length = ctypes.c_uint32(ctypes.sizeof(value))
        # A process that has just gone reads as 0.
        audio.AudioObjectGetPropertyData(
            process, ctypes.byref(address), 0, None, ctypes.byref(length), ctypes.byref(value)
        )
        return value.value

    listed = processes[: size.value // 4]
    return [number(process, b"ppid") for process in listed if number(process, b"piro")]


def _parent(pid: int) -> int:
    """0 for a process that has gone."""
    info = _ProcessInfo()
    size = ctypes.sizeof(info)
    ctypes.CDLL(None).proc_pidinfo(
        pid, _PROC_PIDT_SHORTBSDINFO, ctypes.c_uint64(0), ctypes.byref(info), size
    )
    return int(info.parent)
