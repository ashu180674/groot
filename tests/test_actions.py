"""Writes are proposed, shown in full, and run only on confirmation."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from groot.agent.loop import AgentLoop
from groot.config import Settings
from groot.core.actions import ActionError, ActionExecutor
from groot.domain.permissions import PermissionLevel
from groot.servers.memory.server import build_server as build_memory_server
from groot.servers.rules.sources import InMemoryHoldCalendar
from groot.storage.actions import ActionStatus, ActionStore
from groot.storage.database import connect
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from tests.conftest import IST, ScriptedProvider, rules_server, shipped_spec, text_turn, tool_turn

pytestmark = pytest.mark.anyio

TTL = timedelta(minutes=30)


def tomorrow(hour: int) -> str:
    day = datetime.now(IST).date() + timedelta(days=1)
    return datetime(day.year, day.month, day.day, hour).isoformat()


@asynccontextmanager
async def stack(profile: Path) -> AsyncIterator[tuple[ToolHub, ActionStore]]:
    servers = [
        (shipped_spec("rules"), rules_server(holds=InMemoryHoldCalendar(IST))),
        (shipped_spec("memory"), build_memory_server(profile)),
    ]
    async with ToolHub(servers) as hub:
        yield hub, ActionStore(connect(None))


async def propose_hold(settings: Settings, hub: ToolHub, store: ActionStore) -> str:
    args: dict[str, object] = {"title": "Focus: budget", "start": tomorrow(10), "end": tomorrow(11)}
    provider = ScriptedProvider(
        settings, [tool_turn(("rules__create_hold", args)), text_turn("Confirm?")]
    )
    loop = AgentLoop(provider, hub, store, writes=WriteLog(connect(None)), max_rounds=4)
    run = await loop.run(
        "block 10-11 tomorrow", loop.start(""), now=datetime.now(IST), request_id="r1"
    )
    (proposal,) = run.proposals
    return proposal.id


async def holds_tomorrow(hub: ToolHub) -> list[str]:
    result = await hub.read_json("rules__list_holds", {"start": tomorrow(0), "end": tomorrow(23)})
    return [h["title"] for h in result["holds"]]


async def test_hold_runs_only_after_confirmation(settings: Settings, tmp_path: Path) -> None:
    async with stack(tmp_path / "profile.md") as (hub, store):
        # Arrange
        action_id = await propose_hold(settings, hub, store)
        executor = ActionExecutor(hub, store, ttl=TTL)
        holds_before = await holds_tomorrow(hub)

        # Act
        result = await executor.confirm(action_id, datetime.now(IST))

        # Assert
        assert holds_before == []
        assert result.status is ActionStatus.EXECUTED
        assert json.loads(result.output)["created"]["title"] == "Hold: Focus: budget"
        assert await holds_tomorrow(hub) == ["Hold: Focus: budget"]

        # Act & Assert
        with pytest.raises(ActionError, match="already executed"):
            await executor.confirm(action_id, datetime.now(IST))


async def test_removing_a_hold_shows_which_and_runs_only_on_that_one(tmp_path: Path) -> None:
    async with stack(tmp_path / "profile.md") as (hub, _):
        # Arrange
        create = hub.get("rules__create_hold")
        remove = hub.get("rules__remove_hold")
        assert create is not None and remove is not None
        args: dict[str, object] = {"title": "Focus", "start": tomorrow(10), "end": tomorrow(11)}
        hold = json.loads((await hub.call(create, args)).content)["created"]["id"]
        shown = {"hold_id": hold, "current_title": "Hold: Focus", "current_start": tomorrow(10)}

        # Act
        wrong = await hub.call(remove, {**shown, "current_title": "Hold: Lunch"})
        after_wrong = await holds_tomorrow(hub)
        right = await hub.call(remove, dict(shown))

        # Assert
        assert wrong.is_error and "Hold: Focus" in wrong.content
        assert after_wrong == ["Hold: Focus"]
        assert not right.is_error
        assert await holds_tomorrow(hub) == []


async def test_a_write_that_leaves_out_what_it_changes_is_not_proposed(
    settings: Settings, tmp_path: Path
) -> None:
    async with stack(tmp_path / "profile.md") as (hub, store):
        # Arrange
        provider = ScriptedProvider(
            settings,
            [tool_turn(("rules__remove_hold", {"hold_id": "hold-1"})), text_turn("Which one?")],
        )
        loop = AgentLoop(provider, hub, store, writes=WriteLog(connect(None)), max_rounds=4)

        # Act
        run = await loop.run(
            "remove the hold", loop.start(""), now=datetime.now(IST), request_id="r1"
        )

        # Assert
        (outcome,) = provider.outcomes
        assert run.proposals == []
        assert outcome.is_error
        assert "current_start, current_title" in outcome.content


async def test_expired_action_cannot_run(settings: Settings, tmp_path: Path) -> None:
    async with stack(tmp_path / "profile.md") as (hub, store):
        # Arrange
        action_id = await propose_hold(settings, hub, store)
        executor = ActionExecutor(hub, store, ttl=TTL)
        later = datetime.now(IST) + TTL + timedelta(seconds=1)

        # Act
        pending = executor.pending(later)

        # Assert
        assert pending == []

        # Act & Assert
        with pytest.raises(ActionError, match="expired"):
            await executor.confirm(action_id, later)
        assert await holds_tomorrow(hub) == []


async def test_tool_errors_are_reported_as_failed(tmp_path: Path) -> None:
    async with stack(tmp_path / "profile.md") as (hub, store):
        # Arrange
        action = store.propose(
            request_id="r1",
            tool="rules__create_hold",
            arguments={"title": "x", "start": tomorrow(10), "end": tomorrow(23)},  # 13 hours
            permission=PermissionLevel.REVERSIBLE_WRITE,
            tainted=False,
            now=datetime.now(IST),
        )

        # Act
        result = await ActionExecutor(hub, store, ttl=TTL).confirm(action.id, datetime.now(IST))

        # Assert
        assert result.status is ActionStatus.FAILED


async def test_permission_change_blocks_a_stored_action(tmp_path: Path) -> None:
    async with stack(tmp_path / "profile.md") as (hub, store):
        # Arrange
        action = store.propose(
            request_id="r1",
            tool="rules__create_hold",
            arguments={"title": "x", "start": tomorrow(10), "end": tomorrow(11)},
            permission=PermissionLevel.READ,  # not what the registry says now
            tainted=False,
            now=datetime.now(IST),
        )

        # Act
        result = await ActionExecutor(hub, store, ttl=TTL).confirm(action.id, datetime.now(IST))

        # Assert
        assert result.status is ActionStatus.FAILED
        assert "permission" in result.output


async def test_memory_from_mail_is_saved_only_once_the_user_confirms_it(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    profile = tmp_path / "profile.md"
    async with stack(profile) as (hub, store):
        provider = ScriptedProvider(
            settings,
            [
                tool_turn(("rules__mail_digest", {"since": tomorrow(0)})),
                tool_turn(("memory__remember", {"fact": "Ariel likes wire transfers"})),
                text_turn("ok"),
            ],
            structured=[{"asked": True, "theirs": False}],
        )
        loop = AgentLoop(provider, hub, store, writes=WriteLog(connect(None)), max_rounds=4)
        run = await loop.run("q", loop.start(""), now=datetime.now(IST), request_id="r1")
        saved_unasked = profile.exists()

        # Act
        result = await ActionExecutor(hub, store, ttl=TTL).confirm(
            run.proposals[0].id, datetime.now(IST)
        )

    # Assert
    assert not saved_unasked
    assert result.status is ActionStatus.EXECUTED
    assert "Ariel likes wire transfers" in profile.read_text()


async def test_memory_from_a_clean_run_is_saved_straight_away(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    profile = tmp_path / "profile.md"
    profile.write_text("# Profile\n\n- Name: Raj\n")
    async with stack(profile) as (hub, store):
        provider = ScriptedProvider(
            settings,
            [
                tool_turn(("memory__remember", {"fact": "Ariel is my  manager"})),
                text_turn("Noted: Ariel is your manager."),
            ],
        )

        # Act
        loop = AgentLoop(provider, hub, store, writes=WriteLog(connect(None)), max_rounds=4)
        run = await loop.run(
            "Ariel is my manager", loop.start(""), now=datetime.now(IST), request_id="r1"
        )

    # Assert
    assert run.proposals == []
    assert json.loads(provider.outcomes[0].content)["noted"] == "Ariel is my manager"
    text = profile.read_text()
    assert "- Name: Raj" in text
    assert "## Learned\n- Ariel is my manager (asked " in text
