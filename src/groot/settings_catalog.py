"""Every setting, described for a person: `groot settings` and the Mac helper's
Settings window are both drawn from this, so a new setting in `config.py`
shows up in both without any other change.

Changing a setting validates the whole configuration with the new value first,
then rewrites that one line of `.env`.
"""

import asyncio
import os
import sys
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast, get_args, get_origin
from zoneinfo import available_timezones

from annotated_types import Ge, Le
from pydantic import SecretStr, ValidationError
from pydantic.fields import FieldInfo
from pydantic_settings import SettingsError

from groot import envfile
from groot.config import NOTIFY_CHANNELS, Settings
from groot.core.quiet import preview
from groot.errors import ConfigError, GrootError, NotifyError
from groot.notify.registry import build_notifier

if TYPE_CHECKING:
    from groot.llm.base import StructuredModel

Kind = Literal["bool", "int", "float", "text", "path", "choice", "multiselect", "secret"]


def _engine_choices() -> dict[str, Callable[[], list[str]]]:
    """Settings whose choices are a registry's names."""
    from groot.llm.registry import AGENTS, PROVIDERS, SAME
    from groot.voice.models import MLX_ENGINES, MLX_RECOGNIZERS, mlx_supported
    from groot.voice.registry import MICROPHONES, SYNTHESIZERS, TRANSCRIBERS, WAKE_DETECTORS

    return {
        "llm_provider": lambda: sorted(PROVIDERS),
        "tool_writer": lambda: [SAME, *sorted(AGENTS), *sorted(PROVIDERS)],
        "voice_stt": lambda: sorted(
            TRANSCRIBERS if mlx_supported() else TRANSCRIBERS.keys() - MLX_RECOGNIZERS.keys()
        ),
        "voice_tts": lambda: sorted(
            SYNTHESIZERS if mlx_supported() else SYNTHESIZERS.keys() - MLX_ENGINES
        ),
        "voice_wake": lambda: sorted(WAKE_DETECTORS),
        "voice_mic": lambda: sorted(MICROPHONES),
    }


# Choices that work on one kind of machine only: never offered on the other.
MAC_ONLY = {
    "voice_stt": {"apple"},
    "voice_tts": {"say"},
    "voice_wake": {"apple"},
    "voice_mic": {"apple"},
    "voice_chimes": {"system"},
    "notify_channel": {"macos"},
}
LINUX_ONLY = {"notify_channel": {"linux"}}


def _choices(name: str) -> list[str]:
    """What a setting can be on this machine; empty when it isn't a choice."""
    engines = _engine_choices()
    if name in engines:
        every = engines[name]()
    elif name == "notify_channel":
        every = list(NOTIFY_CHANNELS)
    else:
        annotation = Settings.model_fields[name].annotation
        every = [str(c) for c in get_args(annotation)] if get_origin(annotation) is Literal else []
    elsewhere = (LINUX_ONLY if sys.platform == "darwin" else MAC_ONLY).get(name, set())
    return [choice for choice in every if choice not in elsewhere]


# How long Settings waits on one provider or device list before going without it.
SUGGESTION_TIMEOUT = 8.0


def _writer(settings: Settings) -> "type[StructuredModel] | None":
    """Who writes Groot's tools; None when `.env` names nobody Groot knows, which this
    page is there to put right."""
    from groot.llm.registry import writer_class

    try:
        return writer_class(settings)
    except ConfigError:
        return None


def _suggestions(settings: Settings) -> dict[str, list[str]]:
    """Values worth offering for a free-text setting, known without asking anything.

    Unlike choices these are hints: any other value is still accepted.
    """
    from groot.llm.registry import PROVIDERS
    from groot.voice.models import (
        INDIC_PARLER_VOICES,
        KOKORO_SUGGESTED,
        MAYA_VOICES,
        PIPER_SUGGESTED,
        SVARA_VOICES,
        VEENA_VOICES,
        VOSK_MODELS,
        WHISPER_MODELS,
    )

    found = {
        provider.model_setting: list(provider.known_models)
        for provider in PROVIDERS.values()
        if provider.known_models
    }
    if (writer := _writer(settings)) is not None:
        names = dict.fromkeys((writer.strongest, *writer.known_models))
        found["tool_writer_model"] = [name for name in names if name]
    calendars = [c.strip() for c in settings.google_calendar_id.split(",") if c.strip()]
    found |= {
        "timezone": sorted(zone for zone in available_timezones() if "/" in zone),
        "voice_whisper_model": list(WHISPER_MODELS),
        "voice_vosk_model": sorted(set(VOSK_MODELS.values())),
        "holds_calendar_id": list(dict.fromkeys(["primary", *calendars])),
    }
    tts_voices: dict[str, tuple[str, ...]] = {
        "kokoro": KOKORO_SUGGESTED,
        "maya": MAYA_VOICES,
        "svara": SVARA_VOICES,
        "veena": VEENA_VOICES,
        "indic_parler": INDIC_PARLER_VOICES,
        "piper": PIPER_SUGGESTED,
    }
    if settings.voice_tts in tts_voices:
        found["voice_tts_voice"] = list(tts_voices[settings.voice_tts])
    return found


def _choice_labels() -> dict[str, dict[str, str]]:
    from groot.voice.models import MLX_STT_LABELS, TTS_LABELS

    return {
        "tool_writer": {
            "same": "The account that answers",
            "claude_code": "Claude Code",
            "codex": "Codex",
            "anthropic": "Anthropic API",
            "chatgpt": "ChatGPT plan",
            "openai": "OpenAI API",
            "openai_compatible": "Compatible server",
        },
        "notify_channel": {
            "macos": "macOS",
            "linux": "Linux",
            "telegram": "Telegram",
            "discord": "Discord",
        },
        "voice_tts": dict(TTS_LABELS),
        "voice_stt": {
            "apple": "Apple Speech (Mac)",
            **MLX_STT_LABELS,
            "whisper": "Whisper (CPU)",
            "vosk": "Vosk (Lightweight)",
        },
        "voice_wake": {
            "apple": "Apple Speech (Mac)",
            "phrase": "Phrase (Transcriber)",
            "vosk": "Vosk (Always-on light)",
        },
        "voice_mic": {
            "apple": "Apple (Echo-cancelling)",
            "portaudio": "PortAudio",
        },
        "voice_kokoro_model": {
            "fp32": "fp32 (Best quality, 326 MB)",
            "fp16": "fp16 (Balanced, 164 MB)",
            "int8": "int8 (Smallest/fastest, 114 MB)",
        },
    }


def _notes(settings: Settings) -> dict[str, str]:
    return _writer_note(settings) | _voice_note(settings)


def _writer_note(settings: Settings) -> dict[str, str]:
    """Which model writes Groot's tools now, or that the agent for it isn't here."""
    from groot.llm.agent_cli import find
    from groot.llm.registry import AGENTS, writer_model

    if _writer(settings) is None:
        return {}
    agent = AGENTS.get(settings.tool_writer)
    if agent is not None and find(agent.agent) is None:
        return {"tool_writer": f"{agent.label} isn't installed on this machine."}
    model = writer_model(settings)
    return {"tool_writer": f"Written with {model}." if model else "Choose a model for it below."}


def _voice_note(settings: Settings) -> dict[str, str]:
    from groot.voice.models import KOKORO_SIZES, TTS_APPROX_SIZE, tts_model_ready

    engine = settings.voice_tts
    if engine in ("say", "espeak"):
        return {}
    size = (
        KOKORO_SIZES[settings.voice_kokoro_model]
        if engine == "kokoro"
        else TTS_APPROX_SIZE.get(engine, "")
    )
    if tts_model_ready(settings, engine):
        return {"voice_tts": "Downloaded and ready."}
    if size:
        return {"voice_tts": f"Downloads when voice restarts ({size})."}
    return {}


async def live_suggestions(settings: Settings) -> dict[str, list[str]]:
    """Values that take asking to know: the models each provider lists, this
    Mac's voices, microphones and speakers. Whatever can't be had in time is left out."""
    from groot.llm.base import BaseLLMProvider
    from groot.llm.registry import PROVIDERS
    from groot.voice.audio import device_names
    from groot.voice.tts.say import voices

    asks: dict[str, Callable[[], Awaitable[list[str]]]] = {
        provider.model_setting: partial(provider.list_models, settings)
        for provider in PROVIDERS.values()
    }
    asks["voice_input_device"] = partial(asyncio.to_thread, device_names, "in")
    asks["voice_output_device"] = partial(asyncio.to_thread, device_names, "out")
    if settings.voice_tts == "say":
        asks["voice_tts_voice"] = partial(asyncio.to_thread, voices)

    async def ask(fetch: Callable[[], Awaitable[list[str]]]) -> list[str]:
        try:
            return await asyncio.wait_for(fetch(), SUGGESTION_TIMEOUT)
        except (GrootError, TimeoutError, OSError):
            return []

    names = list(asks)
    results = await asyncio.gather(*(ask(asks[name]) for name in names))
    found = {name: values for name, values in zip(names, results, strict=True) if values}
    writer = _writer(settings)
    if writer and issubclass(writer, BaseLLMProvider) and writer.model_setting in found:
        found["tool_writer_model"] = found[writer.model_setting]
    return found


def env_name(name: str) -> str:
    prefix = Settings.model_config.get("env_prefix", "")
    return f"{prefix}{name}".upper()


def env_file() -> Path:
    return Path(cast(str, Settings.model_config.get("env_file")))


def _kind(field: FieldInfo, choices: list[str]) -> Kind:
    annotation = field.annotation
    if choices or get_origin(annotation) is Literal:
        return "choice"
    kinds: dict[object, Kind] = {
        bool: "bool",
        int: "int",
        float: "float",
        SecretStr: "secret",
        Path: "path",
    }
    return kinds.get(annotation, "text")


def _shown(value: object) -> object:
    """A value as the catalog shows it: secrets only as whether they are set."""
    if isinstance(value, SecretStr):
        return bool(value.get_secret_value())
    if isinstance(value, Path):
        return str(value)
    return value


def _range(field: FieldInfo) -> str:
    """The numbers a setting takes, in words; empty when any will do."""
    low = next((rule.ge for rule in field.metadata if isinstance(rule, Ge)), None)
    high = next((rule.le for rule in field.metadata if isinstance(rule, Le)), None)
    if low is not None and high is not None:
        return f"{low} to {high}"
    return "" if low is None else f"{low} or more"


# What a change restarts, by who reads the setting.
RESTARTS = {
    "service": "Restarts Groot's service",
    "client": "Restarts voice",
    "both": "Restarts Groot's service and voice",
}


def _restarts(name: str, scope: str) -> str:
    # Where the service runs decides whether this machine starts one.
    return RESTARTS["both" if name == "service_url" else scope]


def catalog(settings: Settings, path: Path) -> dict[str, Any]:
    suggested = _suggestions(settings)
    labels_by_name = _choice_labels()
    notes = _notes(settings)
    entries = []
    for name, field in Settings.model_fields.items():
        extra = field.json_schema_extra if isinstance(field.json_schema_extra, dict) else {}
        choices = _choices(name)
        scope = str(extra.get("scope", "service"))
        default = None if field.is_required() else field.get_default(call_default_factory=True)
        entries.append(
            {
                "name": name,
                "env": env_name(name),
                "group": extra.get("group", "Other"),
                "section": extra.get("section"),
                "when": extra.get("when"),
                "scope": scope,
                # A model provider's own setting: shown only while it is the provider.
                "provider": extra.get("provider"),
                "help": field.description or "",
                "note": notes.get(name, ""),
                "kind": "multiselect" if name == "notify_channel" else _kind(field, choices),
                "choices": choices,
                "labels": labels_by_name.get(name, {}),
                "suggestions": suggested.get(name, []),
                "range": _range(field),
                "examples": extra.get("examples", []),
                "restarts": _restarts(name, scope),
                "default": None if default is None else _shown(default),
                "value": _shown(getattr(settings, name)),
                "in_env_file": envfile.has(path, env_name(name)),
                # Set in the process environment, which wins over .env: not editable here.
                "from_environment": env_name(name) in os.environ,
            }
        )
    return {
        "env_file": str(path),
        "service_here": not settings.service_url,
        "chatgpt_signed_in": settings.chatgpt_auth_path.exists(),
        "quiet_hours": asdict(preview(settings)),
        "settings": entries,
    }


def change(path: Path, name: str, value: str | None) -> None:
    """Sets one setting in `.env` (None removes it, back to its default), after
    checking the whole configuration is still valid with it."""
    if name not in Settings.model_fields:
        raise ConfigError(f"no setting {name!r}; see `groot settings`")
    known = _choices(name)
    # Several notification channels can be named at once; `none` is not a box to tick.
    given = value.split(",") if value and name == "notify_channel" else [value]
    chosen = {part.strip() for part in given if part is not None} - {"none"}
    if known and not chosen.issubset(known):
        raise ConfigError(f"{name} must be one of: {', '.join(known)}")
    key = env_name(name)
    if key in os.environ:
        raise ConfigError(f"{key} is set in the environment, which overrides .env")

    def validate(candidate: Path) -> None:
        try:
            updated = Settings(_env_file=candidate)
        except ValidationError as exc:
            reasons = ", ".join(str(error["msg"]) for error in exc.errors())
            raise ConfigError(f"{name} not changed: {reasons}") from None
        except SettingsError:
            raise ConfigError(f"Cannot read the proposed setting {name}") from None
        if name in {
            "notify_channel",
            "telegram_bot_token",
            "telegram_chat_id",
            "discord_webhook_url",
        }:
            # Validate selected destinations before the helper restarts the service.
            try:
                build_notifier(updated)
            except NotifyError as exc:
                raise ConfigError(str(exc)) from None
        current = getattr(updated, name)
        if isinstance(current, SecretStr):
            current = current.get_secret_value()
        if value is not None and isinstance(current, str) and "$" in value and current != value:
            raise ConfigError(f"{name} would be changed by .env expansion or validation")

    try:
        envfile.change(path, key, value, validate)
        if name == "tool_writer":
            # A model belongs to who offers it: the next one starts with its strongest.
            envfile.change(path, env_name("tool_writer_model"), None, validate)
    except OSError as exc:
        raise ConfigError(f"Could not save {name}: {exc.strerror}") from None
