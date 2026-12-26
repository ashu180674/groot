"""Reading a reminder aloud in the voice that reads the answers (`voice_tts`),
for the channels on the machine Groot runs on."""

import asyncio

from groot.config import Settings
from groot.errors import NotifyError, VoiceError
from groot.voice.audio import SAMPLE_RATE, Speakers
from groot.voice.base import Synthesizer
from groot.voice.chimes import Cue, tone
from groot.voice.registry import build_synthesizer

SPEECH_TIMEOUT_SECONDS = 60


class Reader:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def chime(self) -> None:
        speakers = Speakers(self._settings.voice_output_device)
        try:
            await asyncio.to_thread(speakers.play, tone(Cue.ARMED), SAMPLE_RATE)
        except VoiceError as exc:
            raise NotifyError(f"the chime failed: {exc}") from exc

    async def read(self, text: str) -> None:
        synthesizer = build_synthesizer(self._settings)
        try:
            async with asyncio.timeout(SPEECH_TIMEOUT_SECONDS):
                await asyncio.to_thread(_say, synthesizer, text)
        except TimeoutError as exc:
            # The thread outlives the wait: this ends what it is saying.
            synthesizer.stop()
            raise NotifyError("speaking the reminder timed out") from exc
        except VoiceError as exc:
            raise NotifyError(f"speaking the reminder failed: {exc}") from exc


def _say(synthesizer: Synthesizer, text: str) -> None:
    try:
        synthesizer.prepare()
        synthesizer.speak(text)
    finally:
        synthesizer.close()
