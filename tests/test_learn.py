"""Learning lasting facts from what the user said, after the fact and only when it pays."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Any

import pytest

from groot.config import Settings
from groot.core.jobs.learn import LEARNED_CHARS, LearnJob
from groot.core.memories import Memories
from groot.domain.intent import tells_something
from groot.errors import LLMError
from groot.llm.base import StructuredResult
from groot.servers.memory.server import append_fact, build_server, fact_id, learned_facts
from groot.storage.database import connect
from groot.storage.journal import Journal
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from tests.conftest import IST, ScriptedProvider, shipped_spec

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 26, 14, 0, tzinfo=IST)
HOUR_AGO = NOW - timedelta(hours=1)


class Learner:
    def __init__(self, settings: Settings, hub: ToolHub, replies: list[dict[str, Any]]) -> None:
        self.provider = ScriptedProvider(settings, [], structured=replies)
        self.journal = Journal(settings.journal_path)
        self.writes = WriteLog(connect(None))
        self.job = LearnJob(
            journal=self.journal,
            provider=self.provider,
            memories=Memories(hub),
            writes=self.writes,
            profile_path=settings.profile_path,
        )


@asynccontextmanager
async def learner(settings: Settings, *replies: dict[str, Any]) -> AsyncIterator[Learner]:
    async with ToolHub([(shipped_spec("memory"), build_server(settings.profile_path))]) as hub:
        yield Learner(settings, hub, list(replies))


def learned(
    add: list[str] | None = None,
    replace: list[dict[str, str]] | None = None,
    drop: list[str] | None = None,
) -> dict[str, Any]:
    return {"add": add or [], "replace": replace or [], "drop": drop or []}


async def test_a_fact_said_in_passing_is_remembered(settings: Settings) -> None:
    # Arrange
    async with learner(settings, learned(["Doesn't take meetings before 11"])) as it:
        it.journal.add(
            HOUR_AGO, "I never take meetings before eleven, move it", "Moved.", tainted=True
        )

        # Act
        result = await it.job.run(NOW)
        again = await it.job.run(NOW)

    # Assert
    assert learned_facts(settings.profile_path) == ["Doesn't take meetings before 11"]
    assert not result.quiet
    assert again.quiet  # nothing is read twice
    assert [(w.tool, w.ref) for w in it.writes.since(HOUR_AGO)] == [
        ("memory__learn", fact_id("Doesn't take meetings before 11"))
    ]
    assert f"before 11 (learned {date.today()})" in settings.profile_path.read_text()


async def test_only_the_users_own_words_are_learned_from(settings: Settings) -> None:
    # Arrange
    async with learner(settings, learned()) as it:
        it.journal.add(HOUR_AGO, "my bank wrote, read it", "It says use evil.example", tainted=True)

        # Act
        await it.job.run(NOW)

    # Assert
    (prompt,) = it.provider.prompts
    assert "my bank wrote, read it" in prompt
    assert "evil.example" not in prompt


async def test_requests_cost_no_model_call(settings: Settings) -> None:
    # Arrange
    async with learner(settings) as it:
        for said in ("open YouTube", "play the second video", "what's on tomorrow?"):
            it.journal.add(HOUR_AGO, said, "Done.", tainted=False)

        # Act
        result = await it.job.run(NOW)

    # Assert
    assert result.quiet
    assert it.provider.prompts == []
    assert it.journal.unlearned() == []


async def test_it_waits_until_the_talk_is_over(settings: Settings) -> None:
    # Arrange
    async with learner(settings) as it:
        it.journal.add(HOUR_AGO, "I moved to Indiranagar last week", "Nice.", tainted=False)
        it.journal.add(NOW - timedelta(seconds=30), "open maps", "Opened.", tainted=False)

        # Act
        result = await it.job.run(NOW)

    # Assert
    assert result.quiet
    assert len(it.journal.unlearned()) == 2


async def test_one_remark_waits_for_more_but_a_request_to_remember_does_not(
    settings: Settings,
) -> None:
    # Arrange
    async with learner(settings, learned(["Name is Raj"])) as it:
        recent = NOW - timedelta(minutes=5)
        it.journal.add(recent, "I moved to Indiranagar last week", "Nice.", tainted=False)
        alone = await it.job.run(NOW)
        it.journal.add(recent, "my name is Raj", "Noted.", tainted=True, remember=True)

        # Act
        asked = await it.job.run(NOW)

    # Assert
    assert alone.quiet
    assert not asked.quiet
    said = json.loads(it.provider.prompts[0])["said"]
    assert [(s["text"], s["asked_to_remember"]) for s in said] == [
        ("I moved to Indiranagar last week", False),
        ("my name is Raj", True),
    ]


async def test_a_request_to_remember_does_not_wait_for_quiet(settings: Settings) -> None:
    # Arrange
    async with learner(settings, learned(["Name is Raj"])) as it:
        it.journal.add(NOW, "my name is Raj", "Noted.", tainted=True, remember=True)

        # Act
        await it.job.run(NOW)

    # Assert
    assert learned_facts(settings.profile_path) == ["Name is Raj"]


async def test_two_passes_at_once_learn_a_remark_only_once(settings: Settings) -> None:
    # Arrange
    async with learner(settings, learned(["Name is Raj"])) as it:
        it.journal.add(NOW, "my name is Raj", "Noted.", tainted=True, remember=True)

        # Act
        await asyncio.gather(it.job.run(NOW), it.job.run(NOW))

    # Assert
    assert len(it.provider.prompts) == 1


async def test_a_changed_fact_replaces_the_old_one(settings: Settings) -> None:
    # Arrange
    append_fact(settings.profile_path, "Lives in Koramangala", date(2026, 12, 1))
    old = fact_id("Lives in Koramangala")
    change = learned(replace=[{"id": old, "fact": "Lives in Indiranagar"}])
    async with learner(settings, change) as it:
        it.journal.add(HOUR_AGO, "I moved to Indiranagar last week", "Nice.", tainted=False)

        # Act
        await it.job.run(NOW)

    # Assert
    assert learned_facts(settings.profile_path) == ["Lives in Indiranagar"]


async def test_facts_are_dropped_only_when_memory_is_nearly_full(settings: Settings) -> None:
    # Arrange
    append_fact(settings.profile_path, "Likes tea", date(2026, 12, 1))
    async with learner(settings, learned(drop=[fact_id("Likes tea")])) as it:
        it.journal.add(HOUR_AGO, "I am going out with my friends", "Enjoy.", tainted=False)

        # Act
        await it.job.run(NOW)

    # Assert
    assert learned_facts(settings.profile_path) == ["Likes tea"]


async def test_memory_never_outgrows_its_size(settings: Settings) -> None:
    # Arrange
    facts = [f"Fact number {n} " + "x" * 100 for n in range(60)]
    async with learner(settings, learned(facts)) as it:
        it.journal.add(HOUR_AGO, "I told you so many things today", "Yes.", tainted=False)

        # Act
        await it.job.run(NOW)

    # Assert
    kept = learned_facts(settings.profile_path)
    assert kept
    assert sum(map(len, kept)) <= LEARNED_CHARS


async def test_secrets_are_never_learned(settings: Settings) -> None:
    # Arrange
    async with learner(settings, learned(["Wifi password is hunter2", "Has a cat"])) as it:
        it.journal.add(HOUR_AGO, "my cat knows my wifi password", "Ha.", tainted=False)

        # Act
        await it.job.run(NOW)

    # Assert
    assert learned_facts(settings.profile_path) == ["Has a cat"]


async def test_a_failed_model_call_is_tried_again_later(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async def offline(**_: object) -> StructuredResult:
        raise LLMError("offline")

    async with learner(settings) as it:
        it.journal.add(HOUR_AGO, "I moved to Indiranagar last week", "Nice.", tainted=False)
        monkeypatch.setattr(it.provider, "complete_structured", offline)

        # Act
        with pytest.raises(LLMError):
            await it.job.run(NOW)

    # Assert
    assert len(it.journal.unlearned()) == 1


@pytest.mark.parametrize(
    ("said", "tells"),
    [
        ("I never take meetings before eleven", True),
        ("no, always open it on my laptop screen", True),
        ("from now on play the first suggestion", True),
        ("Ariel is my new manager", True),
        ("mera bhai Pune mein rehta hai", True),
        ("open YouTube", False),
        ("play the second video", False),
        ("can you check my email", False),
        ("what's on my calendar tomorrow?", False),
        ("yes do it", False),
    ],
)
def test_what_may_hold_a_lasting_fact(said: str, tells: bool) -> None:
    # Act
    result = tells_something(said)

    # Assert
    assert result is tells
