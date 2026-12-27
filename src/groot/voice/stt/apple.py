"""Apple's on-device recognizer, on a Mac, through the helper's own binary.

The runtime streams microphone audio into `Groot.app/Contents/MacOS/Groot
--listen <locale>`, which answers with JSON lines: `{"partial": ...}` as words
come and `{"text": ...}` once its input ends. The voice never leaves the Mac.
"""

import contextlib
import json
import subprocess
import sys
import threading
from collections import deque

from groot.config import REPO_ROOT
from groot.errors import VoiceError
from groot.voice.audio import FRAME_SECONDS
from groot.voice.base import Transcriber, TranscriptStream, language
from groot.voice.phrases import contains, phrases, tokens, with_wake, words

HELPER = REPO_ROOT / "clients" / "macos" / "build" / "Groot.app" / "Contents" / "MacOS" / "Groot"
FINISH_SECONDS = 15
# Keep at most one short wake utterance in memory for a second on-device pass.
REPLAY_SECONDS = 8


class AppleTranscriber(Transcriber):
    name = "apple"
    streams_words = True
    # What the helper is told besides the language.
    options: tuple[str, ...] = ()

    def prepare(self) -> None:
        if sys.platform != "darwin":
            raise VoiceError("apple speech needs macOS; set GROOT_VOICE_STT to whisper or vosk")
        if not HELPER.exists():
            raise VoiceError("apple speech needs the Mac helper: run clients/macos/build.sh")

    def open(self) -> TranscriptStream:
        return _AppleStream(self._command())

    def open_wake(self) -> TranscriptStream:
        # English dictation with name hints recognizes Groot earlier than
        # general transcription. Leave other locales and custom names alone.
        locale = self.settings.voice_locale
        wake = phrases(self.settings.voice_wake_phrases)
        args = self._command()
        if language(locale) == "en" and all(p in (["groot"], ["hey", "groot"]) for p in wake):
            args.append("--wake")
        return _AppleStream(args, wake=wake)

    def _command(self) -> list[str]:
        return [str(HELPER), "--listen", self.settings.voice_locale, *self.options]


class AppleDictationTranscriber(AppleTranscriber):
    """The recognizer behind the Mac's own dictation, which hears some names and
    accents better. The Dictation switch in System Settings can stay off."""

    name = "apple_dictation"
    options = ("--dictation",)


class _AppleStream(TranscriptStream):
    def __init__(self, args: list[str], *, wake: list[list[str]] | None = None) -> None:
        self._args = args
        self._wake = wake
        self._match = ""
        self._recent: deque[bytes] = deque(
            maxlen=round(REPLAY_SECONDS / FRAME_SECONDS) if "--wake" in args and wake else 0
        )
        try:
            self._process = subprocess.Popen(
                args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
        except OSError as exc:
            raise VoiceError(f"cannot start Apple speech: {exc.strerror}") from exc
        self._heard = threading.Event()
        self._partial = ""
        self._text: str | None = None
        self._error = ""
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self._process.stdout is not None
        for line in self._process.stdout:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "partial" in message:
                self._partial = str(message["partial"])
                # Apple can send and revise the name between two 100 ms frames.
                # Keep the match for the detector. Only final text can be a question.
                if self._wake and contains(self._partial, self._wake):
                    self._match = self._partial
                if self._partial.strip():
                    self._heard.set()
            elif "text" in message:
                self._text = str(message["text"])
            elif "error" in message:
                self._error = str(message["error"])

    def feed(self, frame: bytes) -> bool:
        assert self._process.stdin is not None
        self._recent.append(frame)
        try:
            self._process.stdin.write(frame)
            self._process.stdin.flush()
        except (BrokenPipeError, ValueError):
            raise VoiceError(self._error or "Apple speech stopped") from None
        heard = self._heard.is_set()
        self._heard.clear()
        return heard

    def partial(self) -> str:
        return self._match or self._partial

    def finish(self) -> str:
        assert self._process.stdin is not None
        with contextlib.suppress(BrokenPipeError):
            self._process.stdin.close()

        try:
            self._process.wait(FINISH_SECONDS)
        except subprocess.TimeoutExpired:
            self.cancel()
            raise VoiceError("Apple speech did not finish") from None
        self._reader.join()
        if self._text is None:
            raise VoiceError(self._error or "Apple speech gave no text")
        text = self._text.strip()
        if not self._recent or not self._wake or contains(text, self._wake):
            return text
        return self._wake_text(text, self._wake)

    def _wake_text(self, text: str, wake: list[list[str]]) -> str:
        # An exact "Groot" can turn into "bro" or "group" as Apple finalizes the
        # question. An opening "Hey Grove" is the name even when the words after
        # it were revised too. Never take the question itself from a tentative
        # transcript.
        similar = words(text)[:2] in (["hey", "grove"], ["hey", "groove"])
        if similar and words(self._match)[:2] == ["hey", "groot"]:
            name = tokens(text)[1][0]
            return text[: name.start()] + "Groot" + text[name.end() :]
        restored = with_wake(text, self._match, wake)
        return self._verify_name(text) if similar and restored == text else restored

    def _verify_name(self, original: str) -> str:
        """Dictation sometimes prefers grove or groove even with the name hint.
        At a slightly higher pitch it can distinguish the ending. Never accept
        a sound-alike or a partial from the retry as the wake boundary.
        """
        import numpy as np

        samples = np.frombuffer(b"".join(self._recent), dtype=np.int16)
        if not samples.size:
            return original
        faster = np.interp(np.arange(0, samples.size, 1.15), np.arange(samples.size), samples)
        retry = None
        try:
            retry = _AppleStream(self._args)
            retry.feed(faster.astype(np.int16).tobytes())
            verified = retry.finish()
        except VoiceError:
            if retry is not None:
                retry.cancel()
            return original
        return verified if words(verified)[:2] == ["hey", "groot"] else original

    def cancel(self) -> None:
        self._process.kill()
        self._process.wait()
        self._reader.join()
        if self._process.stdin is not None:
            with contextlib.suppress(BrokenPipeError):
                self._process.stdin.close()
