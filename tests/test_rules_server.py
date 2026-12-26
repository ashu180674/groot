import json
from datetime import datetime, timedelta

import pytest
from mcp import Client

from groot.servers.rules.server import build_server
from groot.servers.rules.sources import FixtureCalendarSource
from tests.conftest import FIXTURE, IST

pytestmark = pytest.mark.anyio


def local(days: int, hour: int = 0, minute: int = 0) -> str:
    """A local ISO date-time `days` from today, as the model would send it."""
    day = datetime.now(IST).date() + timedelta(days=days)
    return datetime(day.year, day.month, day.day, hour, minute).isoformat()


async def call(tool: str, **arguments: str) -> tuple[bool, str]:
    server = build_server(tz=IST, calendar=FixtureCalendarSource(FIXTURE, IST))
    async with Client(server) as client:
        result = await client.call_tool(tool, arguments)
    text = "".join(getattr(block, "text", "") for block in result.content)
    return result.is_error, text


async def test_lists_the_calendar_tools() -> None:
    # Arrange
    server = build_server(tz=IST, calendar=FixtureCalendarSource(FIXTURE, IST))

    # Act
    async with Client(server) as client:
        names = sorted(t.name for t in (await client.list_tools()).tools)

    # Assert
    # calendar_watch is for the heads-up job: the registry keeps it from the model.
    assert names == ["calendar_watch", "find_events", "schedule"]


async def test_schedule_tomorrow_applies_rulebook() -> None:
    # Arrange
    start, end = local(1), local(2)

    # Act
    is_error, text = await call("schedule", start=start, end=end)

    # Assert
    assert not is_error
    payload = json.loads(text)
    titles = [e["title"] for e in payload["events"]]
    # The fixture's "tomorrow": design review and the late call; the declined
    # vendor pitch is hidden by the rulebook.
    assert titles == ["Design review: onboarding flow", "Call with US team"]
    assert payload["hidden_by_rules"] == {"declined_by_me": 1}
    assert "attacker" not in text


async def test_free_slot_question_sees_overlapping_events() -> None:
    # Arrange
    start, end = local(1, 15), local(1, 17)

    # Act
    _, text = await call("schedule", start=start, end=end)

    # Assert
    assert [e["title"] for e in json.loads(text)["events"]] == ["Design review: onboarding flow"]


async def test_find_events_by_person() -> None:
    # Arrange
    start, end = local(0, 12), local(30)

    # Act
    _, text = await call("find_events", query="ariel", start=start, end=end)

    # Assert
    titles = [e["title"] for e in json.loads(text)["events"]]
    assert titles == ["Design review: onboarding flow", "1:1 Ariel"]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"start": "tomorrow", "end": "later"}, "is not an ISO 8601"),
        ({"start": "2026-12-10T10:00:00", "end": "2026-12-10T09:00:00"}, "end must be after"),
        ({"start": "2026-01-01T00:00:00", "end": "2026-06-01T00:00:00"}, "at most 62 days"),
    ],
)
async def test_bad_ranges_are_reported_to_the_model(
    arguments: dict[str, str], message: str
) -> None:
    # Act
    is_error, text = await call("schedule", **arguments)

    # Assert
    assert is_error
    assert message in text
