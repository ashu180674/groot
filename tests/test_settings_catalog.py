import json
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import SecretStr

from groot.config import Settings
from groot.errors import ConfigError, LLMError, VoiceError
from groot.llm.anthropic import AnthropicProvider
from groot.llm.chatgpt import ChatGPTProvider
from groot.llm.openai import OpenAIProvider
from groot.llm.openai_compatible import OpenAICompatibleProvider
from groot.llm.registry import PROVIDERS
from groot.settings_catalog import catalog, change, live_suggestions
from groot.voice.registry import MICROPHONES, SYNTHESIZERS, TRANSCRIBERS, WAKE_DETECTORS


@pytest.fixture
def env(tmp_path: Path) -> Path:
    path = tmp_path / ".env"
    path.write_text("# my settings\nGROOT_TIMEZONE=UTC\nexport GROOT_VOICE_STT=apple  # engine\n")
    return path


def test_notification_checkboxes_round_trip_through_settings(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr("groot.settings_catalog.sys.platform", "darwin")
    with env.open("a") as file:
        file.write("GROOT_DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/1/token\n")

    # Act
    change(env, "notify_channel", "macos, discord,macos")
    data = catalog(Settings(_env_file=env), env)

    # Assert
    row = next(entry for entry in data["settings"] if entry["name"] == "notify_channel")
    assert row["kind"] == "multiselect"
    assert row["choices"] == ["macos", "telegram", "discord"]
    assert row["value"] == "macos,discord"
    assert row["default"] == "none"


@pytest.mark.parametrize(
    ("platform", "offered", "hidden"),
    [("darwin", "macos", "linux"), ("linux", "linux", "macos")],
)
def test_each_machine_is_offered_only_its_own_notification_channel(
    env: Path, monkeypatch: pytest.MonkeyPatch, platform: str, offered: str, hidden: str
) -> None:
    # Arrange
    monkeypatch.setattr("groot.settings_catalog.sys.platform", platform)

    # Act
    rows = {entry["name"]: entry for entry in catalog(Settings(_env_file=env), env)["settings"]}

    # Assert
    assert offered in rows["notify_channel"]["choices"]
    assert hidden not in rows["notify_channel"]["choices"]


def test_linux_is_never_offered_what_needs_a_mac(
    settings: Settings, env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr("groot.settings_catalog.sys.platform", "linux")
    monkeypatch.setattr("groot.voice.models.mlx_supported", lambda: False)

    # Act
    rows = {entry["name"]: entry for entry in catalog(settings, env)["settings"]}

    # Assert
    assert rows["voice_stt"]["choices"] == ["vosk", "whisper"]
    assert rows["voice_wake"]["choices"] == ["phrase", "vosk"]
    assert rows["voice_mic"]["choices"] == ["portaudio"]
    assert rows["voice_chimes"]["choices"] == ["tones", "off"]
    assert "say" not in rows["voice_tts"]["choices"]


@pytest.mark.parametrize(
    ("name", "value"),
    [("voice_tts", "say"), ("voice_chimes", "system"), ("notify_channel", "telegram,macos")],
)
def test_linux_refuses_a_choice_that_needs_a_mac(
    env: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    # Arrange
    monkeypatch.setattr("groot.settings_catalog.sys.platform", "linux")
    original = env.read_text()

    # Act
    with pytest.raises(ConfigError, match="must be one of"):
        change(env, name, value)

    # Assert
    assert env.read_text() == original


def test_clearing_the_last_notification_box_disables_delivery(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr("groot.settings_catalog.sys.platform", "darwin")
    change(env, "notify_channel", "macos")

    # Act
    change(env, "notify_channel", "none")
    settings = Settings(_env_file=env)

    # Assert
    assert settings.notify_channel == "none"


@pytest.mark.parametrize("value", ["none,macos", "macos,email", "macos,", "", "macos,discord"])
def test_invalid_or_unconfigured_channels_leave_settings_intact(env: Path, value: str) -> None:
    # Arrange
    original = env.read_text()

    # Act & Assert
    with pytest.raises(ConfigError):
        change(env, "notify_channel", value)

    # Assert
    assert env.read_text() == original


def test_catalog_describes_every_setting_without_exposing_secrets(
    settings: Settings, env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    settings.compat_api_key = SecretStr("private-value")
    monkeypatch.setattr("groot.voice.models.mlx_supported", lambda: True)
    monkeypatch.setattr("groot.settings_catalog.sys.platform", "darwin")

    # Act
    data = catalog(settings, env)
    rows = {entry["name"]: entry for entry in data["settings"]}

    # Assert
    assert rows.keys() == Settings.model_fields.keys()
    assert all(row["help"] and row["group"] != "Other" and row["scope"] for row in rows.values())
    assert rows["compat_api_key"]["value"] is True
    assert rows["google_client_secret"]["value"] is False
    assert "private-value" not in json.dumps(data)
    assert rows["voice_stt"]["choices"] == sorted(TRANSCRIBERS)
    assert "Whisper Large V3 Turbo" in rows["voice_stt"]["labels"]["mlx_whisper"]
    assert "large-v3-turbo" in rows["voice_whisper_model"]["suggestions"]
    assert rows["voice_tts"]["choices"] == sorted(SYNTHESIZERS)
    assert rows["voice_wake"]["choices"] == sorted(WAKE_DETECTORS)
    assert rows["voice_mic"]["choices"] == sorted(MICROPHONES)
    assert rows["voice_stt"]["in_env_file"]
    assert "chatgpt" in rows["llm_provider"]["choices"]


def test_catalog_says_whether_chatgpt_is_signed_in(settings: Settings, env: Path) -> None:
    # Arrange
    before = catalog(settings, env)["chatgpt_signed_in"]
    settings.chatgpt_auth_path.write_text("{}")

    # Act
    after = catalog(settings, env)["chatgpt_signed_in"]

    # Assert
    assert (before, after) == (False, True)


def test_voice_catalog_omits_mlx_engines_on_unsupported_machines(
    settings: Settings, env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr("groot.voice.models.mlx_supported", lambda: False)

    # Act
    rows = {entry["name"]: entry for entry in catalog(settings, env)["settings"]}

    # Assert
    assert {"maya", "svara", "veena"}.isdisjoint(rows["voice_tts"]["choices"])
    assert {"mlx_whisper", "vaani", "qwen3_asr"}.isdisjoint(rows["voice_stt"]["choices"])
    assert "indic_parler" in rows["voice_tts"]["choices"]


def test_free_text_settings_come_with_suggestions(settings: Settings, env: Path) -> None:
    # Arrange
    settings.google_calendar_id = "me@example.com, team@example.com"

    # Act
    rows = {entry["name"]: entry for entry in catalog(settings, env)["settings"]}

    # Assert
    assert rows["anthropic_model"]["suggestions"][0] == "claude-opus-5-5"
    assert rows["chatgpt_model"]["suggestions"][0] == "gpt-6.2-sol"
    assert "Asia/Kolkata" in rows["timezone"]["suggestions"]
    assert "base.en" in rows["voice_whisper_model"]["suggestions"]
    assert rows["holds_calendar_id"]["suggestions"] == [
        "primary",
        "me@example.com",
        "team@example.com",
    ]
    assert rows["compat_api_key"]["suggestions"] == []


@pytest.mark.anyio
async def test_live_suggestions_keep_what_answered_and_skip_what_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async def listed(cls: type, settings: Settings) -> list[str]:
        return ["claude-opus-5-5", "claude-sonnet-5-5"]

    async def plan(cls: type, settings: Settings) -> list[str]:
        return ["gpt-6.3-astra", "gpt-6.2-sol"]

    async def unreachable(cls: type, settings: Settings) -> list[str]:
        raise LLMError("Could not reach OpenAI.")

    async def none_listed(cls: type, settings: Settings) -> list[str]:
        return []

    def no_audio(kind: str) -> list[str]:
        raise VoiceError("install PortAudio")

    monkeypatch.setattr(AnthropicProvider, "list_models", classmethod(listed))
    monkeypatch.setattr(ChatGPTProvider, "list_models", classmethod(plan))
    monkeypatch.setattr(OpenAIProvider, "list_models", classmethod(unreachable))
    monkeypatch.setattr(OpenAICompatibleProvider, "list_models", classmethod(none_listed))
    monkeypatch.setattr("groot.voice.audio.device_names", no_audio)
    monkeypatch.setattr("groot.voice.tts.say.voices", lambda: ["Aman", "Lekha"])
    settings.voice_tts = "say"

    # Act
    found = await live_suggestions(settings)

    # Assert
    assert found["anthropic_model"] == ["claude-opus-5-5", "claude-sonnet-5-5"]
    assert found["chatgpt_model"] == ["gpt-6.3-astra", "gpt-6.2-sol"]
    assert found["voice_tts_voice"] == ["Aman", "Lekha"]
    assert "openai_model" not in found
    assert "compat_model" not in found
    assert "voice_input_device" not in found


def test_a_providers_own_settings_name_it(settings: Settings, env: Path) -> None:
    # Act
    rows = {entry["name"]: entry for entry in catalog(settings, env)["settings"]}

    # Assert
    assert rows["chatgpt_model"]["provider"] == "chatgpt"
    assert rows["anthropic_model"]["provider"] == "anthropic"
    assert rows["openai_model"]["provider"] == "openai"
    assert rows["compat_api_key"]["provider"] == "openai_compatible"
    assert rows["llm_provider"]["provider"] is None
    assert rows["effort"]["provider"] is None
    assert {row["provider"] for row in rows.values()} - {None} <= set(PROVIDERS)


def test_change_keeps_comments_order_and_owner_only_access(env: Path) -> None:
    # Act
    change(env, "voice_stt", "whisper")

    # Assert
    assert (
        env.read_text()
        == "# my settings\nGROOT_TIMEZONE=UTC\nexport GROOT_VOICE_STT=whisper  # engine\n"
    )
    assert env.stat().st_mode & 0o777 == 0o600


def test_secret_roundtrips_quotes_spaces_and_backslashes(env: Path) -> None:
    # Arrange
    value = """secret's "two" # words \\ end"""

    # Act
    change(env, "compat_api_key", value)

    # Assert
    assert Settings(_env_file=env).compat_api_key.get_secret_value() == value


def test_unset_removes_the_override(env: Path) -> None:
    # Act
    change(env, "voice_stt", None)

    # Assert
    assert env.read_text() == "# my settings\nGROOT_TIMEZONE=UTC\n"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("voice_pause_seconds", "0"),
        ("host", "0.0.0.0"),
        ("voice_stt", "cloud"),
        ("timezone", None),
        ("voice_wake_phrases", ""),
    ],
)
def test_failed_validation_never_replaces_the_live_file(
    env: Path, name: str, value: str | None
) -> None:
    # Arrange
    inode = env.stat().st_ino
    original = env.read_text()

    # Act
    with pytest.raises(ConfigError):
        change(env, name, value)

    # Assert
    assert env.read_text() == original
    assert env.stat().st_ino == inode
    assert list(env.parent.iterdir()) == [env]


@pytest.mark.parametrize(
    ("engine", "expected", "forbidden"),
    [
        ("maya", "Ahana", "af_heart"),
        ("svara", "English (Indian) (Female)", "Ahana"),
        ("veena", "kavya", "Ahana"),
        ("indic_parler", "Mary", "kavya"),
        ("kokoro", "af_heart", "Ahana"),
        ("piper", "en_US-lessac-medium", "Ahana"),
    ],
)
def test_voice_suggestions_only_include_the_selected_engine(
    settings: Settings, env: Path, engine: str, expected: str, forbidden: str
) -> None:
    # Arrange
    settings.voice_tts = engine

    # Act
    rows = {entry["name"]: entry for entry in catalog(settings, env)["settings"]}

    # Assert
    assert expected in rows["voice_tts_voice"]["suggestions"]
    assert forbidden not in rows["voice_tts_voice"]["suggestions"]


def test_voice_catalog_carries_sections_visibility_labels_and_download_note(
    settings: Settings, env: Path
) -> None:
    # Arrange
    settings.voice_tts = "maya"

    # Act
    rows = {entry["name"]: entry for entry in catalog(settings, env)["settings"]}

    # Assert
    assert rows["voice_tts"]["section"] == "Speaking"
    assert rows["voice_tts"]["labels"]["maya"].startswith("Maya 2 Native")
    assert "Downloads when voice restarts" in rows["voice_tts"]["note"]
    assert rows["voice_kokoro_model"]["when"] == {"voice_tts": ["kokoro"]}
    assert rows["voice_whisper_model"]["when"] == {"voice_stt": ["whisper"]}
    assert rows["voice_vosk_model"]["when"] == {"voice_stt": ["vosk"], "voice_wake": ["vosk"]}


def test_settings_say_what_they_take_and_what_a_change_restarts(
    settings: Settings, env: Path
) -> None:
    # Act
    rows = {entry["name"]: entry for entry in catalog(settings, env)["settings"]}

    # Assert
    assert rows["voice_awake_seconds"]["range"] == "5 to 300"
    assert rows["voice_pause_seconds"]["range"] == "0.5 to 5"
    assert rows["trace_retention_days"]["range"] == "1 or more"
    assert rows["quiet_hours"]["range"] == ""
    assert rows["quiet_hours"]["examples"] == ["23:00-07:00"]
    assert rows["quiet_hours"]["restarts"] == "Restarts Groot's service"
    assert rows["voice_awake_seconds"]["restarts"] == "Restarts voice"
    assert rows["service_url"]["restarts"] == "Restarts Groot's service and voice"


def test_every_number_has_a_range(settings: Settings, env: Path) -> None:
    # Act
    rows = catalog(settings, env)["settings"]

    # Assert
    assert [
        row["name"] for row in rows if row["kind"] in {"int", "float"} and not row["range"]
    ] == []


@pytest.mark.parametrize(
    ("name", "example"),
    [
        (name, example)
        for name, field in Settings.model_fields.items()
        if isinstance(field.json_schema_extra, dict)
        for example in cast(list[str], field.json_schema_extra["examples"])
    ],
)
def test_every_example_is_a_value_the_setting_takes(env: Path, name: str, example: str) -> None:
    # Arrange
    values: dict[str, Any] = {"timezone": "UTC", name: example}

    # Act
    settings = Settings(_env_file=None, **values)

    # Assert
    assert getattr(settings, name)


def test_the_catalog_previews_quiet_hours(settings: Settings, env: Path) -> None:
    # Arrange
    settings.scheduler_enabled = True
    settings.notify_channel = "macos"

    # Act
    found = catalog(settings, env)["quiet_hours"]

    # Assert
    assert "what still arrives" in found["summary"]
    assert found["notices"][0]["fate"] == "held"
