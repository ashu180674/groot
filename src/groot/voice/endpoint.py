"""When someone has finished saying one thing: words, then a pause.

Only the transcriber's "words heard" start a turn, not loudness, so a fan or a
hum never counts as speech. But recognizers report words late and in bursts
(Apple's about once a second while you talk), so once words have started the
pause is timed from the last frame that still sounds like a voice: louder
than the quietest the room has been. Sound that brings no new words for a
while (a television, music) still ends the turn.

The pause also follows what was said (`domain/intent.py`), once the recognizer
knows it: as the words come, or early in the pause (`stt/batch.py`). A plain
"stop" or a whole request ends sooner, "open the..." waits longer.

Time is measured in audio (seconds of frames fed), so it behaves the same on
a fast Mac and a busy Pi, and in tests.
"""

import math
from dataclasses import dataclass

from groot.domain.intent import SHORTEST_PAUSE

# Nobody says one thing for this long; it ends even if words keep coming.
LONGEST_SECONDS = 30.0
# Sound that brings no new words for this long beyond the pause ends the turn.
WORDLESS_SECONDS = 2.0
# How long after a word is said a recognizer may report it.
WORDS_LATE_SECONDS = 1.0
# A frame is voice when it is this many times louder than the quietest frame
# so far, and at least this loud (`audio.loudness`), so a silent room's hiss isn't.
VOICE_OVER_QUIET = 3.0
QUIETEST_VOICE = 0.04


def voiced(level: float, quietest: float) -> bool:
    """Whether a frame this loud sounds like a voice in a room whose quietest
    frame so far was `quietest`."""
    return level >= max(QUIETEST_VOICE, quietest * VOICE_OVER_QUIET)


@dataclass
class Endpointer:
    pause: float
    longest: float = LONGEST_SECONDS
    # How much of `pause` to wait after the words so far (`intent.pause_scale`).
    scale: float = 1.0
    _first: float | None = None
    _words: float = 0.0
    _voice: float = 0.0
    _quiet: float = math.inf
    _played: float = -math.inf

    def heard(self, at: float) -> None:
        """Words came in the frame at `at`."""
        if self._first is None:
            self._first = at
        self._words = at
        self._voice = max(self._voice, at)

    def sounded(self, at: float, level: float) -> None:
        """The frame at `at` had this loudness; a voice keeps a started turn going."""
        self._quiet = min(self._quiet, level)
        if voiced(level, self._quiet) and self._first is not None:
            self._voice = at

    def played(self, at: float) -> None:
        """The frame at `at` also holds what another app was playing."""
        self._played = at

    @property
    def over_playback(self) -> bool:
        """Whether another app was playing while the words were said, so they may
        be its words. Sound that ended before they began doesn't count."""
        return self._first is not None and self._played >= self._first - WORDS_LATE_SECONDS

    def adjust(self, scale: float) -> None:
        """Waits `scale` times the pause from now on: less once the words so far
        are plainly a whole request, more while they plainly trail off."""
        self.scale = scale

    @property
    def pause_used(self) -> float:
        return max(SHORTEST_PAUSE, self.pause * self.scale)

    @property
    def started(self) -> bool:
        return self._first is not None

    def finished(self, at: float) -> bool:
        """Has the speaker said something and paused (or gone on too long)?"""
        if self._first is None:
            return False
        return (
            at >= self._voice + self.pause_used - 1e-9
            or at >= self._words + self.pause_used + WORDLESS_SECONDS - 1e-9
            or at >= self._first + self.longest - 1e-9
        )
