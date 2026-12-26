"""Settings, read from GROOT_* environment variables and the repo's .env file."""

import sys
from collections.abc import Callable
from datetime import time
from functools import cached_property
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic.config import JsonDict
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

# Banners on the machine Groot runs on. Discord needs no selecting: it is told once connected.
NOTIFY_CHANNELS = ("macos", "linux")
# Channels Groot no longer has: an .env from before still names them.
_FORMER_CHANNELS = frozenset({"telegram", "discord"})

Effort = Literal["low", "medium", "high", "xhigh", "max"]


Scope = Literal["service", "client", "both"]


def setting(
    default: Any = ...,
    *,
    group: str,
    help: str,
    scope: Scope = "service",
    provider: str | None = None,
    section: str | None = None,
    when: dict[str, tuple[str, ...]] | None = None,
    examples: tuple[str, ...] = (),
    default_factory: Callable[[], Any] | None = None,
    **constraints: Any,
) -> Any:
    """A setting with what `groot settings` and the helper's Settings window show:
    its group, one line of help, and who reads it (the service, the clients on
    this machine, or both), so a change restarts the right program. A setting
    for one model provider names it, and Settings shows it only while that
    provider is chosen. `section` groups rows into cards on a page, and `when`
    shows a row only while another setting matches one of the listed values.
    `examples` show what to type where the default doesn't."""
    extra: JsonDict = {
        "group": group,
        "scope": scope,
        "provider": provider,
        "section": section,
        "when": {key: list(values) for key, values in when.items()} if when else None,
        "examples": list(examples),
    }
    if default_factory is not None:
        return Field(
            default_factory=default_factory,
            description=help,
            json_schema_extra=extra,
            **constraints,
        )
    return Field(default, description=help, json_schema_extra=extra, **constraints)


def _on_mac(mac: str, other: str) -> Callable[[], str]:
    """A default that differs on a Mac: Apple's engines there, open ones elsewhere."""
    return lambda: mac if sys.platform == "darwin" else other


def _clock_window(text: str) -> tuple[time, time]:
    begin, _, end = text.partition("-")
    try:
        window = time.fromisoformat(begin.strip()), time.fromisoformat(end.strip())
    except ValueError:
        raise ValueError(f"use two local times, HH:MM-HH:MM, not {text!r}") from None
    if window[0] == window[1]:
        raise ValueError("HH:MM-HH:MM needs two different times")
    return window


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GROOT_",
        env_file=REPO_ROOT / ".env",
        extra="ignore",
    )

    timezone: str = setting(
        group="General",
        help="Your IANA time zone, e.g. Asia/Kolkata. Dates like 'Thursday' are read in it.",
        scope="both",
    )

    host: str = setting(
        "127.0.0.1",
        group="Advanced",
        section="Connection",
        help="Loopback address the service binds to.",
        scope="both",
    )
    port: int = setting(
        8765,
        group="Advanced",
        section="Connection",
        help="Port the service listens on.",
        scope="both",
        ge=1,
        le=65535,
    )
    # Client side only: where `groot ask` and the other client commands send
    # requests. Empty means this machine. Set it on the laptop once the service
    # runs on the always-on box, to its `tailscale serve` HTTPS address.
    service_url: str = setting(
        "",
        group="Advanced",
        section="Connection",
        help="The service on another machine (its https address). Empty: this one.",
        examples=("https://groot.example.ts.net",),
        scope="client",
    )

    llm_provider: str = setting(
        "anthropic", group="Model", help="Which model provider answers questions."
    )
    anthropic_model: str = setting(
        "claude-opus-5-5", group="Model", help="Anthropic model.", provider="anthropic"
    )
    openai_model: str = setting(
        "",
        group="Model",
        help="OpenAI model, to use or compare OpenAI models.",
        provider="openai",
    )
    chatgpt_model: str = setting(
        "gpt-6.2-sol",
        group="Model",
        help="Model for your ChatGPT plan after groot chatgpt-login.",
        provider="chatgpt",
    )
    chatgpt_keep_connection: bool = setting(
        True,
        group="Model",
        help="Keep a connection open during a conversation, so each step answers sooner.",
        provider="chatgpt",
    )
    chatgpt_fast_mode: bool = setting(
        False,
        group="Model",
        help="Answer your questions sooner. Uses up your plan's allowance faster.",
        provider="chatgpt",
    )
    # Any OpenAI-compatible Chat Completions server, such as OCP on your Claude
    # subscription (docs/ocp.md). Plain http only to this machine.
    compat_base_url: str = setting(
        "http://127.0.0.1:3456/v1",
        group="Model",
        help="OpenAI-compatible server (OCP): https, or http to this machine.",
        scope="both",
        provider="openai_compatible",
    )
    compat_model: str = setting(
        "claude-opus-5-5",
        group="Model",
        help="Model name on the compatible server.",
        provider="openai_compatible",
    )
    compat_api_key: SecretStr = setting(
        SecretStr(""),
        group="Model",
        help="Key for the compatible server, if it needs one.",
        provider="openai_compatible",
    )
    # The longest request body the server takes, in characters. OCP refuses
    # anything over its CLAUDE_MAX_BODY_SIZE (5,242,880 by default) with a 413;
    # Groot clears old screenshots and tool results to stay under this.
    compat_max_request_chars: int = setting(
        5_000_000,
        group="Advanced",
        section="Model limits",
        help="Longest request the compatible server takes, in characters.",
        provider="openai_compatible",
        ge=100_000,
    )
    effort: Effort = setting("medium", group="Model", help="How hard the model thinks.")
    # An armed conversation acts as you speak: a quicker model round matters more there.
    session_effort: Effort = setting(
        "low",
        group="Model",
        help="How hard the model thinks in an armed conversation (⌥⇧/), where speed matters most.",
    )
    max_tool_rounds: int = setting(
        8,
        group="Advanced",
        section="Model limits",
        help="Tool calls a question may take before Groot gives up.",
        ge=1,
    )
    # Rounds a task on the Mac may take (one step each), once it has started.
    control_max_steps: int = setting(
        40, group="Advanced", section="Model limits", help="Steps a task on the Mac may take.", ge=1
    )
    # Rounds a long task may take once the model has planned it (agent/plan.py).
    planned_max_steps: int = setting(
        200,
        group="Advanced",
        section="Model limits",
        help="Steps a long task may take once Groot has made a plan for it.",
        ge=1,
    )
    # "Scroll down", "next tab", "go back": done at once, without the model.
    instant_commands: bool = setting(
        True,
        group="General",
        help="Scroll, switch tabs, go back and move a window at once, without the model.",
    )
    smart_context: bool = setting(
        True,
        group="Model",
        help="A smaller prompt for clear calendar and workspace questions.",
    )
    context_token_budget: int = setting(
        0,
        group="Advanced",
        section="Model limits",
        ge=0,
        help="Compact context between questions above this token count. Zero turns it off.",
    )
    local_text_model: str = setting(
        "",
        group="Model",
        help="Local model for short text edits. Leave blank to use the main model.",
    )
    local_text_port: int = setting(
        11434,
        ge=1,
        le=65535,
        group="Advanced",
        section="Connection",
        help="Local Chat Completions port on 127.0.0.1 for text edits.",
    )
    # Work that isn't on the Mac by then goes on by itself (agent/background.py). Nearly
    # every answer is there sooner, and every task on the Mac has begun.
    background_after_seconds: int = setting(
        10,
        group="General",
        help="Work that takes longer goes on in the background, and you hear when it is done. "
        "0: only work known to be long, such as making a tool.",
        ge=0,
        le=600,
    )
    conversation_minutes: int = setting(
        5,
        group="General",
        help="A question this many minutes after an answer follows up on it. 0: never.",
        ge=0,
    )

    data_dir: Path = setting(
        Path.home() / ".groot",
        group="Advanced",
        section="Files and tools",
        help="Groot's data: token, profile, rulebook, databases, logs, voice models.",
        scope="both",
    )
    agent_root: str = setting(
        "",
        group="Advanced",
        section="Files and tools",
        help="Absolute folder for files shared with confirmed agent runs. Empty disables files.",
        examples=("/Users/you/Documents/Groot",),
    )
    # Groot improving itself (servers/improve): the checkout it copies and works from.
    improve_repo: Path = setting(
        REPO_ROOT,
        group="Advanced",
        help="The git checkout of Groot that `groot improve` copies. It is only read.",
    )
    improve_agent_minutes: int = setting(
        20,
        group="Advanced",
        help="Minutes a coding agent may take for one attempt at an improvement.",
        ge=1,
        le=120,
    )
    servers_file: Path = setting(
        REPO_ROOT / "config" / "servers.toml",
        group="Advanced",
        section="Files and tools",
        help="The tool server registry.",
    )
    code_mode: bool = setting(
        True,
        group="Advanced",
        section="Files and tools",
        help="Reach the tools of MCP servers you add from sandboxed code, so many of them "
        "don't slow Groot down.",
    )
    # Small tools Groot writes for itself (servers/toolbox/, agent/made.py).
    make_tools: bool = setting(
        True,
        group="Made by Groot",
        help="Let Groot write small tools for what it can't do yet, and use them again.",
    )
    # A tool is written once and used for months: worth a stronger model than the one
    # that answers in a second (llm/registry.py, `build_writer`).
    tool_writer: str = setting(
        "same",
        group="Made by Groot",
        help="Who writes them. Claude Code and Codex use their own sign-in on this machine.",
    )
    tool_writer_model: str = setting(
        "",
        group="Made by Groot",
        help="The model that writes them. Empty: the strongest one Groot knows there.",
    )
    tool_writer_effort: Effort = setting(
        "high",
        group="Made by Groot",
        help="How hard it thinks while writing. Only making a tool gets slower.",
    )
    # The journal (storage/journal.py): each question and its answer in two short,
    # redacted lines, so a new conversation knows what came before it.
    journal_days: int = setting(
        30,
        group="Privacy",
        help="Days Groot remembers what you asked and what it answered. 0: not at all.",
        ge=0,
    )
    learn_from_talk: bool = setting(
        True,
        group="Privacy",
        help="Learn lasting facts about you from what you say, without being told to.",
    )

    # The conversation trace (storage/trace.py): questions, replies and each
    # step, redacted, for the Logs window. Owner-only, written off the answer's path.
    trace_enabled: bool = setting(
        True,
        group="Privacy",
        help="Keep a redacted timeline of questions, replies and steps for Logs.",
    )
    trace_retention_days: int = setting(
        7, group="Privacy", help="Days the conversation timeline is kept.", ge=1
    )

    # "fixture" serves config/fixtures/*.json so everything runs before Google is set up.
    google_source: Literal["google", "fixture"] = setting(
        "fixture",
        group="Google",
        help="'fixture' answers from sample data; 'google' after `groot google-login`.",
    )
    fixtures_dir: Path = setting(
        REPO_ROOT / "config" / "fixtures",
        group="Advanced",
        section="Files and tools",
        help="Sample calendar and mail.",
    )

    # Holds on the assistant's own calendar. Needs the calendar.events
    # scope, so turning it on means signing in again.
    holds_enabled: bool = setting(
        False, group="Holds", help="Propose holds on the assistant's calendar (sign in again)."
    )
    holds_calendar_id: str = setting("primary", group="Holds", help="Calendar holds go on.")
    action_ttl_minutes: int = setting(
        30, group="Holds", help="Minutes a proposed write waits for your OK.", ge=1
    )

    # Timers, briefings and alerts. Turn on for the always-on box.
    scheduler_enabled: bool = setting(
        False, group="Schedule", help="Run briefings, alerts, reminders and the purge."
    )
    briefing_time: str = setting(
        "07:30",
        group="Schedule",
        help="Morning briefing, local HH:MM. Empty: no briefing.",
        examples=("06:45", "18:30"),
    )
    alert_interval_minutes: int = setting(
        10, group="Schedule", help="Minutes between mail alert checks. 0: no alerts.", ge=0
    )
    retention_days: int = setting(
        30, group="Privacy", help="Days mail-derived records are kept.", ge=1
    )
    task_retention_days: int = setting(
        7, group="Privacy", help="Days finished tasks and their notes are kept.", ge=1
    )
    # With the macos channel, a due reminder also chimes and is read aloud.
    reminders_aloud: bool = setting(
        True, group="Notifications", help="With the macos channel, read due reminders aloud."
    )
    # Deadlines coming up, meetings that clash and things that failed (core/jobs/heads_up.py).
    heads_ups_per_day: int = setting(
        3,
        group="Notifications",
        help="Heads-ups a day about deadlines, clashes and problems, each said once. 0: none.",
        ge=0,
        le=20,
    )
    quiet_hours: str = setting(
        "22:00-08:00",
        group="Notifications",
        help="No heads-ups or “tell me when” between these local times. Empty: any time. "
        "Everything else still arrives.",
        examples=("23:00-07:00",),
    )

    # Voice: the runtime (`groot voice`) every client uses: the Mac helper,
    # a Raspberry Pi and an Ubuntu machine. Each engine is chosen here; any engine that runs on a
    # machine can be used there (docs/voice.md).
    voice_locale: str = setting(
        "en-IN",
        group="Voice",
        section="Speaking",
        help="The language you speak.",
        examples=("en-US", "hi-IN"),
        scope="client",
    )
    voice_stt: str = setting(
        group="Voice",
        section="Listening",
        help="Recognize questions locally. MLX uses the Apple Silicon GPU. "
        "Models download when first selected.",
        scope="client",
        default_factory=_on_mac("apple", "whisper"),
    )
    voice_tts: str = setting(
        group="Voice",
        section="Speaking",
        help="Text to speech engine. Heavy models download only when selected and stop "
        "completely when you switch.",
        scope="both",
        default_factory=_on_mac("say", "piper"),
    )
    voice_tts_voice: str = setting(
        "",
        group="Voice",
        section="Speaking",
        help="Voice for the selected speech engine. Empty uses its default for your language.",
        scope="both",
    )
    voice_wake: str = setting(
        group="Voice",
        section="Listening",
        help="Use the question recognizer, Apple Speech on Mac, or a lightweight Vosk listener.",
        scope="client",
        default_factory=_on_mac("phrase", "vosk"),
    )
    voice_wake_phrases: str = setting(
        "hey groot, groot",
        group="Voice",
        section="Conversation",
        help="What wakes Groot while armed, comma separated.",
        examples=("hey groot, okay groot",),
        scope="client",
    )
    voice_sleep_phrases: str = setting(
        "that's all, thanks groot, thank you groot, go to sleep, stop listening, "
        "stop listening now, stop listening to me, stop listening to me now",
        group="Voice",
        section="Conversation",
        help="What puts Groot back to sleep, comma separated.",
        scope="client",
    )
    voice_interrupt_phrases: str = setting(
        "stop, wait, hold on, hang on, groot",
        group="Voice",
        section="Conversation",
        help="What stops Groot mid-answer to listen, comma separated. The wake phrase does "
        "too; other speech and noise never do.",
        scope="client",
    )
    voice_awake_seconds: int = setting(
        20,
        group="Voice",
        section="Conversation",
        help="Seconds of silence before an awake Groot sleeps again.",
        scope="client",
        ge=5,
        le=300,
    )
    voice_pause_seconds: float = setting(
        1.2,
        group="Voice",
        section="Conversation",
        help="A pause this long ends what you are saying.",
        scope="client",
        ge=0.5,
        le=5,
    )
    voice_early_transcription: bool = setting(
        True,
        group="Voice",
        section="Listening",
        help="Start recognizing during the pause at the end of a question, so the "
        "answer comes sooner. For recognizers that run on this Mac and hear the "
        "whole question at once (Whisper, MLX).",
        scope="client",
    )
    voice_arm_at_start: bool = setting(
        False,
        group="Voice",
        section="Conversation",
        help="Listen for wake phrases as soon as the voice runtime starts (a Pi, say).",
        scope="client",
    )
    voice_chimes: Literal["system", "tones", "off"] = setting(
        group="Voice",
        section="Audio",
        help="Listening sounds: system (macOS sounds), tones, or off.",
        scope="client",
        default_factory=_on_mac("system", "tones"),
    )
    voice_whisper_model: str = setting(
        "base",
        group="Voice",
        section="Listening",
        when={"voice_stt": ("whisper",)},
        help="CPU Whisper model. Try small, large-v3-turbo or large-v3. "
        "Models ending in .en are English only.",
        scope="client",
    )
    voice_kokoro_model: Literal["fp32", "fp16", "int8"] = setting(
        group="Voice",
        section="Speaking",
        when={"voice_tts": ("kokoro",)},
        help="Kokoro's precision: fp32 sounds best (326 MB), int8 is smallest and fastest "
        "on a Pi (114 MB).",
        scope="client",
        default_factory=_on_mac("fp32", "int8"),
    )
    voice_vosk_model: str = setting(
        "",
        group="Voice",
        section="Listening",
        when={"voice_stt": ("vosk",), "voice_wake": ("vosk",)},
        help="Vosk model folder name in the models directory. Empty: the small one for your "
        "language.",
        scope="client",
    )
    voice_mic: str = setting(
        group="Voice",
        section="Audio",
        help="Microphone: apple (Mac; takes out what the Mac plays, so music doesn't drown "
        "you out or get heard as a question) or portaudio.",
        scope="client",
        default_factory=_on_mac("apple", "portaudio"),
    )
    voice_input_device: str = setting(
        "",
        group="Voice",
        section="Audio",
        help="Input device, by name (`groot voice-devices`); by number only with the portaudio "
        "microphone. Empty: the default.",
        scope="client",
    )
    voice_output_device: str = setting(
        "",
        group="Voice",
        section="Audio",
        help="Speaker, by name or number (`groot voice-devices`). Empty: the default.",
        scope="both",
    )

    notify_channel: str = setting(
        "none",
        group="Notifications",
        help="Banners here for briefings, mail alerts, reminders and to-do nudges. "
        "Discord gets them all too once you connect it.",
    )
    discord_bot_token: SecretStr = setting(
        SecretStr(""),
        group="Chat Apps",
        help="The token of a bot you make at discord.com/developers (docs/discord.md). Groot "
        "answers only whoever made it, in direct messages, and sends them every notification.",
    )

    # The calendars to read, comma separated: your own address once it is
    # shared with the assistant's account, any other calendar shared with it or
    # subscribed in it, or "primary" for the assistant account's own.
    google_calendar_id: str = setting(
        "primary",
        group="Google",
        help="The calendars to read, comma separated: usually your own address.",
        examples=("you@example.com, team@example.com",),
    )
    calendar_writes_enabled: bool = setting(
        False,
        group="Google",
        help="Propose new, moved and cancelled events on your calendars (sign in again).",
    )
    mail_send_enabled: bool = setting(
        False,
        group="Google",
        help="Propose email sent from the assistant account (sign in again).",
    )
    google_client_id: str = setting("", group="Google", help="Google sign-in app client id.")
    google_client_secret: SecretStr = setting(
        SecretStr(""), group="Google", help="Google sign-in app client secret."
    )
    google_redirect_port: int = setting(
        8766,
        group="Advanced",
        section="Connection",
        help="Local port for the Google sign-in redirect.",
        scope="client",
        ge=1,
        le=65535,
    )

    @field_validator("notify_channel")
    @classmethod
    def _channels(cls, value: str) -> str:
        if value.strip() == "none":
            return "none"
        names = {part.strip() for part in value.split(",")} - _FORMER_CHANNELS
        if not names:
            return "none"
        if not names.issubset(NOTIFY_CHANNELS):
            raise ValueError(
                f"choose comma-separated channels from {', '.join(NOTIFY_CHANNELS)} "
                "or use none by itself"
            )
        return ",".join(name for name in NOTIFY_CHANNELS if name in names)

    @field_validator("voice_vosk_model", "voice_tts_voice")
    @classmethod
    def _model_name(cls, value: str) -> str:
        if value in {".", ".."} or "/" in value or "\\" in value:
            raise ValueError("provide a voice or model name without a directory")
        return value

    @field_validator("voice_wake_phrases")
    @classmethod
    def _has_wake_phrase(cls, value: str) -> str:
        if not any(char.isalnum() for char in value):
            raise ValueError("provide at least one wake phrase")
        return value

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown IANA time zone: {value!r}") from exc
        return value

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        # The service must never be reachable from the network. Remote access
        # (the always-on box) goes through `tailscale serve`, which proxies to loopback.
        if value not in LOOPBACK_HOSTS:
            raise ValueError(f"host must be a loopback address, got {value!r}")
        return value

    @field_validator("compat_base_url")
    @classmethod
    def _https_or_loopback(cls, value: str) -> str:
        # Prompts carry calendar and mail: never in clear over a network.
        url = urlsplit(value)
        if url.scheme == "https" or (url.scheme == "http" and url.hostname in LOOPBACK_HOSTS):
            return value.rstrip("/")
        raise ValueError(f"compat_base_url must be https, or http to this machine; got {value!r}")

    @field_validator("service_url")
    @classmethod
    def _https_or_local(cls, value: str) -> str:
        # The bearer token travels with every request: never in clear over a network.
        if value and not value.startswith("https://"):
            raise ValueError(f"service_url must be an https:// address, got {value!r}")
        return value.rstrip("/")

    @field_validator("briefing_time")
    @classmethod
    def _clock_time(cls, value: str) -> str:
        if value:
            time.fromisoformat(value)
        return value

    @field_validator("quiet_hours")
    @classmethod
    def _daily_window(cls, value: str) -> str:
        if value.strip():
            _clock_window(value)
        return value.strip()

    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def quiet_window(self) -> tuple[time, time] | None:
        return _clock_window(self.quiet_hours) if self.quiet_hours else None

    @property
    def notify_destinations(self) -> tuple[str, ...]:
        """Where notifications go: the banners chosen, and Discord once it is connected."""
        banners = () if self.notify_channel == "none" else tuple(self.notify_channel.split(","))
        return (*banners, "discord") if self.discord_bot_token.get_secret_value() else banners

    @property
    def google_calendar_ids(self) -> list[str]:
        return [part.strip() for part in self.google_calendar_id.split(",") if part.strip()]

    @property
    def db_path(self) -> Path:
        return self.data_dir / "groot.db"

    @property
    def discord_seen_path(self) -> Path:
        """The id of the last Discord message heard, to find those written since."""
        return self.data_dir / "discord-seen"

    @property
    def trace_db_path(self) -> Path:
        return self.data_dir / "trace.db"

    @property
    def journal_path(self) -> Path:
        return self.data_dir / "journal.db"

    @property
    def learns(self) -> bool:
        """Whether facts are learned from what the user says: it reads the journal."""
        return self.learn_from_talk and self.journal_days > 0

    @property
    def profile_path(self) -> Path:
        return self.data_dir / "profile.md"

    @property
    def api_token_path(self) -> Path:
        return self.data_dir / "api-token"

    @property
    def google_token_path(self) -> Path:
        return self.data_dir / "google-token.json"

    @property
    def google_files_token_path(self) -> Path:
        """The sign-in for Drive, Docs and Sheets, apart from calendar and mail."""
        return self.data_dir / "google-files-token.json"

    @property
    def chatgpt_auth_path(self) -> Path:
        """The ChatGPT sign-in: tokens read by the ChatGPT adapter alone."""
        return self.data_dir / "chatgpt-auth.json"

    @property
    def mcp_auth_dir(self) -> Path:
        """Browser sign-ins to MCP servers you added: one owner-only file each."""
        return self.data_dir / "mcp-auth"

    @property
    def added_servers_path(self) -> Path:
        """The MCP servers you added, and which servers you turned off (owner-only)."""
        return self.data_dir / "servers.toml"

    @property
    def sandbox_path(self) -> Path:
        """What starts the interpreter code mode runs in (tools/sandbox.py)."""
        return self.data_dir / "sandbox"

    @property
    def rulebook_path(self) -> Path:
        return self.data_dir / "rulebook.toml"

    @property
    def reminders_path(self) -> Path:
        return self.data_dir / "reminders.db"

    @property
    def todos_path(self) -> Path:
        return self.data_dir / "todos.db"

    @property
    def tasks_path(self) -> Path:
        return self.data_dir / "tasks.db"

    @property
    def improve_path(self) -> Path:
        return self.data_dir / "improve.db"

    @property
    def workspace_path(self) -> Path:
        return self.data_dir / "workspace.db"

    @property
    def workspace_files(self) -> Path:
        """Groot's copies of the files the user added to a workspace (owner-only)."""
        return self.data_dir / "workspace-files"

    @property
    def toolbox_path(self) -> Path:
        """The tools Groot made for itself (owner-only)."""
        return self.data_dir / "toolbox.db"

    @property
    def board_path(self) -> Path:
        """What Groot drew on its whiteboard (servers/whiteboard)."""
        return self.data_dir / "board.db"

    @property
    def mail_labels_path(self) -> Path:
        return self.data_dir / "mail-labels.jsonl"

    @property
    def helper_link_path(self) -> Path:
        """Where the macOS helper writes the port and token for doing steps on the Mac."""
        return self.data_dir / "helper.json"

    @property
    def voice_models_dir(self) -> Path:
        """Downloaded speech models (`groot voice-setup`)."""
        return self.data_dir / "models"

    @property
    def voice_socket_path(self) -> Path:
        """Where the voice runtime takes commands from `groot voice-ctl`."""
        return self.data_dir / "voice.sock"

    @property
    def base_url(self) -> str:
        host = "[::1]" if self.host == "::1" else self.host
        return self.service_url or f"http://{host}:{self.port}"
