from datetime import time
from pathlib import Path
from typing import Any

import pytest

from groot.config import Settings
from groot.core.jobs.base import within
from groot.core.quiet import preview


def make(tmp_path: Path, **values: Any) -> Settings:
    chosen = {"scheduler_enabled": True, "notify_channel": "macos", **values}
    return Settings(timezone="Asia/Kolkata", data_dir=tmp_path, _env_file=None, **chosen)


def fates(settings: Settings) -> dict[str, str]:
    return {notice.name: notice.fate for notice in preview(settings).notices}


def test_only_what_has_no_set_time_waits_for_quiet_hours_to_end(tmp_path: Path) -> None:
    # Arrange
    settings = make(tmp_path, briefing_time="07:30", quiet_hours="22:00-08:00")

    # Act
    found = fates(settings)

    # Assert
    assert found == {
        "Heads-ups": "held",
        "“Tell me when” tools": "held",
        "Tools set for a time": "arrives",
        "Reminders": "arrives",
        "To-do nudges": "arrives",
        "Background run results": "arrives",
        "Mail alerts": "arrives",
        "Morning briefing": "arrives",
    }


def test_a_briefing_after_quiet_hours_is_not_an_exception(tmp_path: Path) -> None:
    # Arrange
    settings = make(tmp_path, briefing_time="09:00", quiet_hours="22:00-08:00")

    # Act
    found = fates(settings)

    # Assert
    assert found["Morning briefing"] == "outside"


def test_what_is_turned_off_is_shown_as_off(tmp_path: Path) -> None:
    # Arrange
    settings = make(
        tmp_path, briefing_time="", alert_interval_minutes=0, heads_ups_per_day=0, make_tools=False
    )

    # Act
    found = fates(settings)

    # Assert
    assert [name for name, fate in found.items() if fate != "off"] == [
        "Reminders",
        "To-do nudges",
        "Background run results",
    ]


def test_reminders_say_when_they_are_also_read_aloud(tmp_path: Path) -> None:
    # Arrange
    aloud = make(tmp_path, reminders_aloud=True)
    silent = make(tmp_path, reminders_aloud=False)
    remote = make(
        tmp_path, notify_channel="telegram", telegram_bot_token="1:a", telegram_chat_id="1"
    )

    # Act
    details = [
        next(n.detail for n in preview(s).notices if n.name == "Reminders")
        for s in (aloud, silent, remote)
    ]

    # Assert
    assert ["aloud" in detail for detail in details] == [True, False, False]


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"scheduler_enabled": False}, "Scheduler"),
        ({"notify_channel": "none"}, "channel"),
        ({"quiet_hours": ""}, "No quiet hours"),
    ],
)
def test_says_why_there_is_nothing_to_preview(
    tmp_path: Path, values: dict[str, Any], reason: str
) -> None:
    # Arrange
    settings = make(tmp_path, **values)

    # Act
    found = preview(settings)

    # Assert
    assert reason in found.summary
    assert found.notices == ()


@pytest.mark.parametrize(
    ("moment", "quiet"),
    [(time(23, 0), True), (time(7, 59), True), (time(8, 0), False), (time(12, 0), False)],
)
def test_quiet_hours_run_past_midnight(moment: time, quiet: bool) -> None:
    # Act
    found = within(moment, time(22, 0), time(8, 0))

    # Assert
    assert found is quiet
