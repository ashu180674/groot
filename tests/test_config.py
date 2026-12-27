from pathlib import Path

import pytest
from pydantic import ValidationError

from groot.config import Settings
from groot.llm.registry import writer_model


def make(tmp_path: Path, timezone: str, host: str = "127.0.0.1") -> Settings:
    return Settings(data_dir=tmp_path, timezone=timezone, host=host, _env_file=None)


def test_rejects_unknown_timezone(tmp_path: Path) -> None:
    # Arrange
    timezone = "Mars/Olympus"

    # Act & Assert
    with pytest.raises(ValidationError, match="unknown IANA time zone"):
        make(tmp_path, timezone=timezone)


def test_rejects_non_loopback_host(tmp_path: Path) -> None:
    # Arrange
    host = "0.0.0.0"

    # Act & Assert
    with pytest.raises(ValidationError, match="loopback"):
        make(tmp_path, timezone="Asia/Kolkata", host=host)


def test_paths_live_under_data_dir(tmp_path: Path) -> None:
    # Act
    settings = make(tmp_path, timezone="Asia/Kolkata")

    # Assert
    assert settings.db_path.parent == tmp_path
    assert settings.api_token_path.parent == tmp_path
    assert settings.tz.key == "Asia/Kolkata"


def test_client_talks_to_this_machine_by_default(tmp_path: Path) -> None:
    # Act
    settings = make(tmp_path, timezone="Asia/Kolkata")

    # Assert
    assert settings.base_url == "http://127.0.0.1:8765"


def test_remote_service_url_loses_its_trailing_slash(tmp_path: Path) -> None:
    # Arrange
    remote = Settings(
        data_dir=tmp_path,
        timezone="Asia/Kolkata",
        service_url="https://box.tail1234.ts.net/",
        _env_file=None,
    )

    # Act
    base_url = remote.base_url

    # Assert
    assert base_url == "https://box.tail1234.ts.net"


def test_remote_service_must_be_https(tmp_path: Path) -> None:
    # Arrange
    service_url = "http://box.tail1234.ts.net"

    # Act & Assert
    with pytest.raises(ValidationError, match="https"):
        Settings(
            data_dir=tmp_path,
            timezone="Asia/Kolkata",
            service_url=service_url,
            _env_file=None,
        )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("you@example.com", ["you@example.com"]),
        (" you@example.com, work@example.com ,, ", ["you@example.com", "work@example.com"]),
    ],
)
def test_calendar_ids_are_comma_separated(tmp_path: Path, value: str, expected: list[str]) -> None:
    # Arrange
    settings = Settings(
        data_dir=tmp_path, timezone="Asia/Kolkata", google_calendar_id=value, _env_file=None
    )

    # Act
    ids = settings.google_calendar_ids

    # Assert
    assert ids == expected


@pytest.mark.parametrize(
    ("chosen", "kept"),
    [("macos,discord", "macos"), ("telegram,discord", "none"), ("linux", "linux")],
)
def test_an_env_file_that_names_a_channel_groot_no_longer_has_still_works(
    tmp_path: Path, chosen: str, kept: str
) -> None:
    # Act
    settings = Settings(timezone="UTC", data_dir=tmp_path, notify_channel=chosen, _env_file=None)

    # Assert
    assert settings.notify_channel == kept


@pytest.mark.parametrize(
    ("chosen", "token", "expected"),
    [("none", "", ()), ("macos", "", ("macos",)), ("macos", "token", ("macos", "discord"))],
)
def test_notifications_go_to_the_chosen_banners_and_to_a_connected_bot(
    tmp_path: Path, chosen: str, token: str, expected: tuple[str, ...]
) -> None:
    # Arrange
    settings = Settings(
        timezone="UTC",
        data_dir=tmp_path,
        notify_channel=chosen,
        discord_bot_token=token,
        _env_file=None,
    )

    # Act
    destinations = settings.notify_destinations

    # Assert
    assert destinations == expected


@pytest.mark.parametrize(
    ("platform", "engines"),
    [
        ("darwin", ("apple_dictation", "apple", "portaudio")),
        ("linux", ("whisper", "vosk", "portaudio")),
    ],
)
def test_voice_engines_default_to_what_the_machine_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, engines: tuple[str, str, str]
) -> None:
    # Arrange
    monkeypatch.setattr("groot.config.sys.platform", platform)

    # Act
    settings = make(tmp_path, timezone="UTC")

    # Assert
    assert (settings.voice_stt, settings.voice_wake, settings.voice_mic) == engines


def test_a_quick_model_answers_and_the_strongest_writes_tools_by_default(tmp_path: Path) -> None:
    # Act
    settings = make(tmp_path, timezone="UTC")

    # Assert
    assert (settings.llm_provider, settings.chatgpt_model) == ("chatgpt", "gpt-6.1-terra")
    assert (settings.chatgpt_fast_mode, settings.effort) == (True, "low")
    assert writer_model(settings) == "gpt-6.3-astra"
