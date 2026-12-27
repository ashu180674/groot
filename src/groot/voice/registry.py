"""Speech engine registry. A new engine is a file in stt/, tts/, wake/ or mic/ plus one
line here.

Every engine is open to every client: which one runs is a setting
(GROOT_VOICE_STT, GROOT_VOICE_TTS, GROOT_VOICE_WAKE,
GROOT_VOICE_MIC), never a client's choice.
"""

from groot.config import Settings
from groot.errors import ConfigError
from groot.voice.base import Microphone, Synthesizer, Transcriber, WakeDetector
from groot.voice.mic.apple import AppleMicrophone
from groot.voice.mic.portaudio import PortAudioMicrophone
from groot.voice.stt.apple import AppleDictationTranscriber, AppleTranscriber
from groot.voice.stt.mlx import MLXWhisperTranscriber, QwenTranscriber, VaaniTranscriber
from groot.voice.stt.vosk import VoskTranscriber
from groot.voice.stt.whisper import WhisperTranscriber
from groot.voice.tts.espeak import EspeakSynthesizer
from groot.voice.tts.indic_parler import IndicParlerSynthesizer
from groot.voice.tts.kokoro import KokoroSynthesizer
from groot.voice.tts.maya import MayaSynthesizer
from groot.voice.tts.piper import PiperSynthesizer
from groot.voice.tts.say import SaySynthesizer
from groot.voice.tts.svara import SvaraSynthesizer
from groot.voice.tts.veena import VeenaSynthesizer
from groot.voice.wake.phrase import AppleWake, PhraseWake
from groot.voice.wake.vosk import VoskWake

TRANSCRIBERS: dict[str, type[Transcriber]] = {
    AppleTranscriber.name: AppleTranscriber,
    AppleDictationTranscriber.name: AppleDictationTranscriber,
    VoskTranscriber.name: VoskTranscriber,
    WhisperTranscriber.name: WhisperTranscriber,
    MLXWhisperTranscriber.name: MLXWhisperTranscriber,
    VaaniTranscriber.name: VaaniTranscriber,
    QwenTranscriber.name: QwenTranscriber,
}
SYNTHESIZERS: dict[str, type[Synthesizer]] = {
    SaySynthesizer.name: SaySynthesizer,
    KokoroSynthesizer.name: KokoroSynthesizer,
    MayaSynthesizer.name: MayaSynthesizer,
    SvaraSynthesizer.name: SvaraSynthesizer,
    VeenaSynthesizer.name: VeenaSynthesizer,
    IndicParlerSynthesizer.name: IndicParlerSynthesizer,
    PiperSynthesizer.name: PiperSynthesizer,
    EspeakSynthesizer.name: EspeakSynthesizer,
}
WAKE_DETECTORS: dict[str, type[WakeDetector]] = {
    AppleWake.name: AppleWake,
    PhraseWake.name: PhraseWake,
    VoskWake.name: VoskWake,
}

MICROPHONES: dict[str, type[Microphone]] = {
    AppleMicrophone.name: AppleMicrophone,
    PortAudioMicrophone.name: PortAudioMicrophone,
}


def _pick[T](engines: dict[str, type[T]], chosen: str, what: str) -> type[T]:
    try:
        return engines[chosen]
    except KeyError:
        known = ", ".join(sorted(engines))
        raise ConfigError(f"unknown {what} {chosen!r}; known: {known}") from None


def build_transcriber(settings: Settings) -> Transcriber:
    return _pick(TRANSCRIBERS, settings.voice_stt, "speech to text engine")(settings)


def build_synthesizer(settings: Settings) -> Synthesizer:
    return _pick(SYNTHESIZERS, settings.voice_tts, "text to speech engine")(settings)


def build_wake(settings: Settings, transcriber: Transcriber) -> WakeDetector:
    return _pick(WAKE_DETECTORS, settings.voice_wake, "wake engine")(settings, transcriber)


def build_microphone(settings: Settings) -> Microphone:
    return _pick(MICROPHONES, settings.voice_mic, "microphone")(settings)
