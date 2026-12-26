import argparse
import json
from pathlib import Path
from typing import Any

import httpx2
import pytest

from groot.api.auth import create_token
from groot.cli import cmd_background, cmd_client_settings
from groot.config import Settings


def printed(capsys: pytest.CaptureFixture[str], settings: Settings) -> dict[str, Any]:
    cmd_client_settings(settings, argparse.Namespace())
    data: dict[str, Any] = json.loads(capsys.readouterr().out)
    return data


def test_helper_starts_the_service_and_ocp_on_this_mac(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # Arrange
    settings = Settings(
        timezone="Asia/Kolkata",
        data_dir=tmp_path,
        llm_provider="openai_compatible",
        compat_base_url="http://127.0.0.1:3456/v1",
        voice_locale="hi-IN",
        _env_file=None,
    )

    # Act
    data = printed(capsys, settings)

    # Assert
    assert data == {
        "service_health_url": "http://127.0.0.1:8765/health",
        "start_service": True,
        "ocp_health_url": "http://127.0.0.1:3456/health",
        "log_dir": str(tmp_path / "logs"),
        "tmp_dir": str(tmp_path / "tmp"),
        "trace_path": str(tmp_path / "trace.db"),
        "helper_link_path": str(tmp_path / "helper.json"),
    }


def test_nothing_to_start_for_a_remote_service_or_another_provider(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # Arrange
    settings = Settings(
        timezone="Asia/Kolkata",
        data_dir=tmp_path,
        llm_provider="anthropic",
        service_url="https://groot-box.example.ts.net",
        _env_file=None,
    )

    # Act
    data = printed(capsys, settings)

    # Assert
    assert data["start_service"] is False
    assert data["ocp_health_url"] is None
    assert data["service_health_url"] == "https://groot-box.example.ts.net/health"


def test_a_followed_task_is_printed_as_lines_the_helper_reads(
    capsys: pytest.CaptureFixture[str], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    sent = b'{"started": true}\n\n{"step": "Pressed \\u201cNext\\u201d"}\n'
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, content=sent))
    monkeypatch.setattr(httpx2, "stream", httpx2.Client(transport=transport).stream)
    create_token(settings.api_token_path)

    # Act
    cmd_background(settings, argparse.Namespace(run_id="t1", stop=False))

    # Assert
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines == [{"started": True}, {"step": "Pressed “Next”"}]
