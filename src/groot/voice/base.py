"""What every speech engine provides. Engines live in `stt/`, `tts/`, `wake/`
and `mic/`; the runtime knows only these classes, and `registry.py` names them.

Audio is always 16 kHz mono 16-bit PCM, in frames of 100 ms (`audio.py`).
"""

from abc import ABC, abstractmethod
from typing import ClassVar

from groot.config import Settings
from groot.voice.audio import AudioInput


class TranscriptStream(ABC):
    """One thing being said: audio in, frame by frame; text out at the end."""

    @abstractmethod
    def feed(self, frame: bytes) -> bool:
        """Takes one frame. True when words were heard in it."""

    def partial(self) -> str:
        """The words so far, for engines that report them as they come."""
        return ""

    def so_far(self) -> str:
        """All that was said up to now, when that is known already: for deciding
        whether the speaker is done. Empty while it isn't."""
        return self.partial()

    @abstractmethod
    def finish(self) -> str:
        """Everything said, once the audio has ended."""

    @abstractmethod
    def cancel(self) -> None:
        """Drops the stream without a result."""


class Transcriber(ABC):
    """Speech to text."""

    name: ClassVar[str]
    # Whether its streams report words as they are spoken (`partial`), not only
    # at the end: Groot can then be talked over with any words, not just the
    # wake phrase.
    streams_words: bool = False

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @abstractmethod
    def prepare(self) -> None:
        """Loads or checks the model once, before the first stream; raises
        VoiceError saying what to install when it can't run here."""

    @abstractmethod
    def open(self) -> TranscriptStream: ...

    def open_wake(self) -> TranscriptStream:
        """Recognize the wake phrase and any question in the same breath."""
        return self.open()

    def close(self) -> None:
        """Release resources held between utterances."""
        return


class Microphone(AudioInput):
    """Where the voice comes from: `voice_mic` names it, `voice_input_device` the device."""

    name: ClassVar[str]

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @abstractmethod
    def prepare(self) -> None:
        """Checks it can run here once, before the first `open`; raises
        VoiceError saying what is missing."""

    def hears_playback(self) -> bool:
        """Whether what other apps play here is in what it records right now, so
        the words in it may not be the user's."""
        return False


class Synthesizer(ABC):
    """Text to speech, played on this machine's speakers."""

    name: ClassVar[str]

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @abstractmethod
    def prepare(self) -> None:
        """Loads or checks the voice once; raises VoiceError when it can't run here."""

    @abstractmethod
    def speak(self, text: str) -> None:
        """Says the text, returning when it has been said or `stop` was called."""

    @abstractmethod
    def stop(self) -> None:
        """Stops speaking at once. Called from another thread."""

    def close(self) -> None:
        """Stops speaking and releases any model or child process."""
        self.stop()


class WakeStream(ABC):
    """Listens for the wake phrase."""

    @abstractmethod
    def feed(self, frame: bytes) -> bool:
        """Takes one frame. True once a wake phrase has been heard."""

    def take_stream(self) -> TranscriptStream | None:
        """Hand the live transcript to the question listener, if available."""
        return None

    # Batch detectors may have already transcribed the whole wake utterance.
    utterance: str | None = None

    @abstractmethod
    def close(self) -> None: ...


class WakeDetector(ABC):
    """Hears wake phrases using the configured transcriber or its own model."""

    name: ClassVar[str]
    # Recent audio to replay when detection and transcription use different engines.
    preroll_seconds = 1.5

    def __init__(self, settings: Settings, transcriber: Transcriber) -> None:
        self.settings = settings
        self.transcriber = transcriber

    @abstractmethod
    def prepare(self) -> None:
        """Loads or checks what it needs; raises VoiceError when it can't run here."""

    @abstractmethod
    def open(self) -> WakeStream: ...


def language(locale: str) -> str:
    """The language part of a locale: "hi-IN" is "hi"."""
    return locale.replace("_", "-").split("-")[0].lower()
