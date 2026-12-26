"""Notifier registry: a new channel is a new Notifier plus one branch here."""

from groot.config import Settings
from groot.errors import ConfigError
from groot.notify.base import MultiNotifier, Notifier, NullNotifier
from groot.notify.discord import DiscordNotifier
from groot.notify.linux import LinuxNotifier
from groot.notify.macos import MacNotifier
from groot.notify.speech import Reader
from groot.notify.telegram import TelegramNotifier

# Voices light enough for the service to load beside the voice runtime. On a Mac
# the ones that take gigabytes leave reminders to the system voice.
LIGHT_VOICES = frozenset({"kokoro", "piper", "espeak"})


def build_notifier(settings: Settings, *, require_all: bool = False) -> Notifier:
    if settings.notify_channel == "none":
        return NullNotifier()
    channels = [_channel(name, settings) for name in settings.notify_channel.split(",")]
    return channels[0] if len(channels) == 1 else MultiNotifier(channels, require_all=require_all)


def _channel(name: str, settings: Settings) -> Notifier:
    match name:
        case "macos":
            if settings.voice_tts in LIGHT_VOICES:
                return MacNotifier(reader=Reader(settings))
            # A voice name belongs to its engine: `say` knows only its own.
            return MacNotifier(
                voice=settings.voice_tts_voice if settings.voice_tts == "say" else ""
            )
        case "linux":
            return LinuxNotifier(Reader(settings))
        case "telegram":
            return TelegramNotifier(
                settings.telegram_bot_token.get_secret_value(), settings.telegram_chat_id
            )
        case "discord":
            return DiscordNotifier(settings.discord_webhook_url.get_secret_value())
        case _:
            raise ConfigError("Unknown notification channel")
