import argparse
import json
import logging
from itertools import islice
from pathlib import Path
from typing import Any

import httpx2
import pytest

from groot import client
from groot.api.auth import create_token
from groot.cli import (
    _parser,
    _worth_logging,
    cmd_ask,
    cmd_background,
    cmd_board,
    cmd_client_settings,
    cmd_confirm,
    cmd_reminders,
    cmd_tasks,
    cmd_tools,
)
from groot.config import Settings
from groot.errors import GrootError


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


RATE_TOOL = {
    "id": "a1b2c3d4",
    "name": "exchange_rate",
    "purpose": "Looks up a rate.",
    "script": "async def main():\n    return 1",
    "on": True,
    "sites": ["api.example.com"],
    "folders": [],
    "uses": [],
    "runs": 2,
    "last_run": "2026-12-26T09:14:00+05:30",
    "last_error": "",
    "timers": [
        {"id": "t1", "title": "Rupee", "next": "", "repeats": "every day at 09:00", "paused": False}
    ],
}


class Service:
    """Stands in for the running service and keeps what was asked of it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, reminders: object = None) -> None:
        self.asked: list[tuple[str, str, object]] = []
        self._reminders = reminders
        monkeypatch.setattr(client, "request", self._request)

    def _request(
        self, _: Settings, method: str, path: str, payload: object = None, **__: object
    ) -> Any:
        if (method, path) == ("GET", "/tools"):
            gone = {"id": "e5f6a7b8", "name": "dice", "purpose": "Rolls a die."}
            return {"tools": [RATE_TOOL], "deleted": [gone], "why_not": ""}
        if (method, path) == ("GET", "/reminders"):
            return self._reminders
        self.asked.append((method, path, payload))
        return {"status": "executed", "output": "first\nsecond"}


def test_tools_lists_what_each_may_read(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    Service(monkeypatch)

    # Act
    cmd_tools(settings, _parser().parse_args(["tools"]))

    # Assert
    shown = capsys.readouterr().out
    assert "[a1b2c3d4] exchange_rate: Looks up a rate." in shown
    assert "may read: api.example.com" in shown
    assert "timer [t1] Rupee: every day at 09:00" in shown
    assert "dice (deleted)" in shown


def test_a_question_that_may_go_on_alone_says_where_to_tell_the_answer(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    events: list[dict[str, object]] = []

    def ask(_: Settings, event: dict[str, object]) -> dict[str, Any]:
        events.append(event)
        return {"answer": "On it.", "proposals": []}

    monkeypatch.setattr(client, "ask", ask)

    # Act
    for words in (["Hi", "--background"], ["Hi", "--background"], ["Hi"]):
        cmd_ask(settings, _parser().parse_args(["ask", *words]))

    # Assert
    here, again, waiting = events
    assert here["device"] == again["device"] == client.device_id(settings)
    assert "device" not in waiting


def test_a_damaged_device_id_is_said_to_be_so(settings: Settings) -> None:
    # Arrange
    (settings.data_dir / "device-id").write_text("&after=x")

    # Act & Assert
    with pytest.raises(GrootError, match="damaged"):
        client.device_id(settings)


def test_finished_work_is_asked_for_by_this_device_after_the_last_told(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    service = Service(monkeypatch)

    # Act
    client.next_finished(settings, None)
    client.next_finished(settings, "f1")

    # Assert
    device = client.device_id(settings)
    assert [path for _, path, _ in service.asked] == [
        f"/finished?device={device}&wait=25",
        f"/finished?device={device}&wait=25&after=f1",
    ]


@pytest.mark.parametrize("side", ["service", "client"])
@pytest.mark.parametrize(
    ("path", "status", "logged"),
    [
        ("/finished?device=0f&wait=25", 200, False),
        ("/finished?device=0f&wait=25", 500, True),
        ("/board?after=a-1&wait=25", 200, False),
        ("/events", 200, True),
    ],
)
def test_asking_for_finished_work_is_logged_only_when_it_fails(
    side: str, path: str, status: int, logged: bool
) -> None:
    # Arrange: what uvicorn logs of a request, and what httpx2 does.
    url = httpx2.URL("http://127.0.0.1:8765" + path)
    args: dict[str, tuple[object, ...]] = {
        "service": ("127.0.0.1:50000", "GET", path, "1.1", status),
        "client": ("GET", url, "HTTP/1.1", status, "OK"),
    }
    request = logging.LogRecord(side, logging.INFO, "", 0, "", args[side], None)

    # Act
    kept = _worth_logging(request)

    # Assert
    assert kept is logged


def test_a_task_in_the_background_is_stopped(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    service = Service(monkeypatch)

    # Act
    cmd_tasks(settings, _parser().parse_args(["tasks", "stop", "t1a2b3"]))

    # Assert
    assert service.asked == [("POST", "/tasks/t1a2b3/stop", None)]
    assert capsys.readouterr().out == "Stopped.\n"


def test_reminders_are_listed_with_when_they_repeat(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    once = {"id": "r1", "text": "Call the bank", "at": "Fri 09 Jan 2026 17:00"}
    often = {
        "id": "r2",
        "text": "Stretch",
        "at": "Mon 05 Jan 2026 11:00",
        "repeats": "every weekday at 11:00",
        "until": "2026-01-30",
    }
    Service(monkeypatch, [once, often])

    # Act
    cmd_reminders(settings, _parser().parse_args(["reminders"]))

    # Assert
    assert capsys.readouterr().out.splitlines() == [
        "[r1] Call the bank  (Fri 09 Jan 2026 17:00)",
        "[r2] Stretch  (Mon 05 Jan 2026 11:00, then every weekday at 11:00 until 2026-01-30)",
    ]


def test_a_reminder_is_cancelled(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    service = Service(monkeypatch)

    # Act
    cmd_reminders(settings, _parser().parse_args(["reminders", "cancel", "r1"]))

    # Assert
    assert service.asked == [("DELETE", "/reminders/r1", None)]
    assert capsys.readouterr().out == "Cancelled.\n"


@pytest.mark.parametrize(
    ("words", "asked"),
    [
        (["off", "exchange_rate"], ("POST", "/tools/a1b2c3d4/off", None)),
        (["on", "a1b2c3d4"], ("POST", "/tools/a1b2c3d4/on", None)),
        (["back", "exchange_rate"], ("POST", "/tools/a1b2c3d4/back", None)),
        (["delete", "exchange_rate"], ("DELETE", "/tools/a1b2c3d4", None)),
        (["restore", "dice"], ("POST", "/tools/e5f6a7b8/restore", None)),
        (["cancel-timer", "t1"], ("DELETE", "/timers/t1", None)),
        (
            ["remove-access", "exchange_rate", "api.example.com"],
            ("DELETE", "/tools/a1b2c3d4/access", {"access": "api.example.com"}),
        ),
    ],
)
def test_tools_changes_one(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    words: list[str],
    asked: tuple[str, str, object],
) -> None:
    # Arrange
    service = Service(monkeypatch)

    # Act
    cmd_tools(settings, _parser().parse_args(["tools", *words]))

    # Assert
    assert service.asked == [asked]


def test_tools_knows_only_those_that_are_there(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    Service(monkeypatch)
    args = _parser().parse_args(["tools", "off", "nope"])

    # Act & Assert
    with pytest.raises(GrootError, match="no made tool 'nope'"):
        cmd_tools(settings, args)


def test_confirm_for_the_helper_keeps_every_line_of_the_result(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    service = Service(monkeypatch)

    # Act
    cmd_confirm(settings, _parser().parse_args(["confirm", "p1", "--json"]))

    # Assert
    assert json.loads(capsys.readouterr().out)["output"] == "first\nsecond"
    assert service.asked == [("POST", "/actions/p1/confirm", None)]


BOARD = {
    "revision": "a-1",
    "cards": [
        {
            "id": "c1",
            "title": "Stock",
            "kept": True,
            "source": "shop: stock",
            "read_at": "2026-12-26T09:14:00+05:30",
            "problem": "closed today",
            "blocks": [{"kind": "stats", "items": [{"label": "Tea", "value": "5"}]}],
        }
    ],
}


def test_the_board_is_printed_for_a_terminal(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    monkeypatch.setattr(client, "request", lambda *_: BOARD)

    # Act
    cmd_board(settings, _parser().parse_args(["board"]))

    # Assert
    assert capsys.readouterr().out.splitlines() == [
        "[c1] Stock (kept)",
        "    live from shop: stock, Sat 09:14",
        "    couldn't read it: closed today",
        "    Tea: 5",
        "",
    ]


@pytest.mark.parametrize(
    ("words", "asked"),
    [
        (["clear"], ("DELETE", "/board", None)),
        (["remove", "c1"], ("DELETE", "/board/cards/c1", None)),
        (["let-go", "c1"], ("POST", "/board/cards/c1/let-go", None)),
        (["refresh"], ("POST", "/board/refresh", None)),
        (["refresh", "c1"], ("POST", "/board/cards/c1/refresh", None)),
    ],
)
def test_a_card_is_changed_from_the_command_line(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    words: list[str],
    asked: tuple[str, str, object],
) -> None:
    # Arrange
    service = Service(monkeypatch)

    # Act
    cmd_board(settings, _parser().parse_args(["board", *words]))

    # Assert
    assert service.asked == [asked]


def test_watching_the_board_goes_on_when_the_service_restarts(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    answers: list[dict[str, Any] | GrootError | None] = [BOARD, None, GrootError("gone"), BOARD]
    paths: list[str] = []

    def request(_: Settings, __: str, path: str, **___: object) -> dict[str, Any] | None:
        paths.append(path)
        answer = answers.pop(0)
        if isinstance(answer, GrootError):
            raise answer
        return answer

    monkeypatch.setattr(client, "request", request)
    monkeypatch.setattr(client, "AWAY_SECONDS", 0)

    # Act
    seen = list(islice(client.board_changes(settings), 4))

    # Assert
    assert seen == [BOARD, None, None, BOARD]
    assert paths == ["/board", *["/board?after=a-1&wait=25"] * 3]
