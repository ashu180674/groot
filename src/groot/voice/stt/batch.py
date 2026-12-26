"""Frame buffering, speech detection and early transcription for local batch recognizers.

A batch recognizer (Whisper, the MLX ones) hears nothing until the audio ends,
and the audio ends only after a pause (`voice_pause_seconds`) or when you let
go of the key. With early transcription on, once words have been followed by
EARLY_QUIET_SECONDS of quiet, what was said so far is transcribed at once, in
the background, while that pause runs out. If the recording then ends with
nothing but quiet after that point, the early text is the answer and is
usually ready already. Any sound louder than the room (a quiet last word
counts, not just one the speech detector is sure of) drops it, and the whole
recording is transcribed at the end as before. The same engine reads the same
audio, so the text is the same either way.

The early text also says how much longer to wait (`so_far`): not long after
"open notes", longer after "open the".
"""

from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING

from groot.errors import VoiceError
from groot.voice.audio import FRAME_SAMPLES, FRAME_SECONDS, SAMPLE_RATE, loudness
from groot.voice.base import TranscriptStream
from groot.voice.endpoint import voiced

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt

# Speech detection looks at the last half second each time a frame comes in.
VAD_WINDOW = SAMPLE_RATE // 2
# Quiet after words for this long starts an early transcription: shorter than
# any pause that ends a question, longer than the gap between two words.
EARLY_QUIET_SECONDS = 0.3

# One at a time: the engines read one request at a time anyway.
_early_runs = ThreadPoolExecutor(max_workers=1, thread_name_prefix="groot-early-stt")


def pcm_samples(pcm: bytes) -> "npt.NDArray[np.float32]":
    import numpy as np

    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) * np.float32(1 / 32768)


def silero_speech(frames: Sequence[bytes]) -> bool:
    """Whether Silero (bundled with faster-whisper) hears speech ending in the last frame."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    window = pcm_samples(b"".join(frames[-(VAD_WINDOW // FRAME_SAMPLES) :]))
    options = VadOptions(min_speech_duration_ms=100, min_silence_duration_ms=0, speech_pad_ms=0)
    speech = get_speech_timestamps(window, options)
    return any(span["end"] > len(window) - FRAME_SAMPLES for span in speech)


class BatchStream(TranscriptStream):
    """Use Silero to detect speech, then send one complete utterance to a local model,
    early when the speaker has gone quiet (see the module docstring)."""

    def __init__(
        self,
        transcribe: Callable[[bytes], str],
        *,
        early: bool = False,
        speech: Callable[[Sequence[bytes]], bool] = silero_speech,
    ) -> None:
        self._transcribe = transcribe
        self._early_enabled = early
        self._speech = speech
        self._audio: list[bytes] = []
        self._heard = False
        # Frames since the last one with words or any sound louder than the room.
        self._still = 0
        self._quietest = float("inf")
        self._early: Future[str] | None = None

    def feed(self, frame: bytes) -> bool:
        self._audio.append(frame)
        level = loudness(frame)
        self._quietest = min(self._quietest, level)
        words = self._speech(self._audio)
        if words or voiced(level, self._quietest):
            # Still talking, or a sound that may be a quiet last word: an early
            # text would miss it.
            self._heard = self._heard or words
            self._still = 0
            self._early = None
            return words
        self._still += 1
        if (
            self._early is None
            and self._early_enabled
            and self._heard
            and self._still * FRAME_SECONDS >= EARLY_QUIET_SECONDS - 1e-9
        ):
            self._early = _early_runs.submit(self._transcribe, b"".join(self._audio))
        return False

    @property
    def started_early(self) -> bool:
        """Whether an early transcription is standing (for tests and timing)."""
        return self._early is not None

    def so_far(self) -> str:
        """The early text, once it is there and nothing was said since."""
        early = self._early
        if early is None or not early.done() or early.exception() is not None:
            return ""
        return early.result()

    def finish(self) -> str:
        early, self._early = self._early, None
        if not self._audio:
            return ""
        pcm = b"".join(self._audio)
        self._audio.clear()
        if early is not None:
            try:
                return early.result()
            except VoiceError:
                pass  # transcribe again below, where the error reaches the caller
        return self._transcribe(pcm)

    def cancel(self) -> None:
        self._early = None
        self._audio.clear()
