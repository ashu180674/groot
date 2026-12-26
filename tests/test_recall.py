"""The recall server: looking further back than a conversation starts with."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from groot.domain.permissions import PermissionLevel
from groot.servers.recall.server import FOUND, build_server
from groot.storage.journal import Journal
from groot.tools.hub import ToolHub
from tests.conftest import IST, shipped_spec

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 26, 14, 0, tzinfo=IST)


@pytest.fixture
def journal(tmp_path: Path) -> Journal:
    journal = Journal(tmp_path / "journal.db")
    journal.add(NOW - timedelta(days=3), "compare locks", "The U200 fits.", tainted=False)
    journal.add(NOW - timedelta(hours=2), "buy the domain", "Bought it.", tainted=True)
    return journal


async def search(journal: Journal, **arguments: object) -> dict[str, Any]:
    async with ToolHub([(shipped_spec("recall"), build_server(journal, tz=IST))]) as hub:
        result = await hub.call_user_json("recall__search", dict(arguments))
    return result


async def test_it_finds_by_words(journal: Journal) -> None:
    # Act
    result = await search(journal, words="which lock")

    # Assert
    assert result == {
        "found": [
            {
                "when": "Wed 23 Dec 2026 14:00",
                "asked": "compare locks",
                "answered": "The U200 fits.",
            }
        ]
    }


async def test_it_lists_a_day(journal: Journal) -> None:
    # Act
    result = await search(journal, day="2026-12-26")

    # Assert
    assert [e["asked"] for e in result["found"]] == ["buy the domain"]


async def test_it_searches_within_a_day(journal: Journal) -> None:
    # Act
    result = await search(journal, words="lock", day="2026-12-26")

    # Assert
    assert result["found"] == []
    assert "another day" in result["note"]


@pytest.mark.parametrize(
    ("kept", "asked"), [("add a rule set", "ruleset"), ("add a ruleset", "the rule set")]
)
async def test_it_finds_words_written_together_or_apart(
    journal: Journal, kept: str, asked: str
) -> None:
    # Arrange
    journal.add(NOW, kept, "Added.", tainted=False)

    # Act
    result = await search(journal, words=asked)

    # Assert
    assert [e["asked"] for e in result["found"]] == [kept]


async def test_it_returns_only_so_much(journal: Journal) -> None:
    # Arrange
    for minute in range(50):
        journal.add(NOW + timedelta(minutes=minute), f"q{minute}", "a", tainted=False)

    # Act
    result = await search(journal, day="2026-12-26")

    # Assert
    assert len(result["found"]) == FOUND
    assert result["found"][-1]["asked"] == "q49"


async def test_what_it_returns_counts_as_other_peoples_text(journal: Journal) -> None:
    # Arrange
    spec = shipped_spec("recall")

    # Act
    async with ToolHub([(spec, build_server(journal, tz=IST))]) as hub:
        tool = hub.get("recall__search")

    # Assert
    assert spec.untrusted_content
    assert tool is not None and tool.permission is PermissionLevel.READ
    assert "answered" not in json.dumps(tool.spec.input_schema)
