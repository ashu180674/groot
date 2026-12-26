"""Usage aggregation, focused context and offline shortcuts."""

import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, replace
from datetime import datetime, timedelta

import pytest

from groot import cli
from groot.agent.loop import AgentLoop
from groot.agent.prompt import CONTROL_GUIDE, EXPAND, WORK_GUIDE
from groot.agent.routing import Scope, scope_for
from groot.config import Settings
from groot.core.context import relevant_profile
from groot.core.events import UserMessage
from groot.core.handler import EventHandler
from groot.domain.screen import UNCHANGED
from groot.domain.timing import MODEL, Timings
from groot.errors import ConfigError, LLMError
from groot.llm.base import ModelTurn, TextSink, Usage
from groot.servers.computer.server import build_server as computer
from groot.servers.memory.server import build_server as memory
from groot.storage.actions import ActionStore
from groot.storage.database import MIGRATIONS, connect, migrate
from groot.storage.request_log import RequestLog, RequestRecord
from groot.storage.tokens import token_report
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from tests.conftest import (
    IST,
    FakeHelper,
    ScriptedProvider,
    ScriptedSession,
    rules_server,
    shipped_spec,
    text_turn,
    tool_turn,
)

NOW = datetime(2026, 12, 26, 2, 45, tzinfo=IST)


def example() -> RequestRecord:
    times = Timings()
    times.add(MODEL, 32, count=2)
    return RequestRecord(
        "a",
        NOW,
        "voice",
        "user_message",
        "provider",
        "model",
        "ok",
        ["computer__click"],
        Usage(40, 20, 60, 10),
        32,
        timings=times,
        images=2,
        cold_input=32,
    )


@pytest.mark.parametrize("dashboard_first", [False, True], ids=["heads-up", "dashboard"])
def test_either_version_nine_keeps_its_records_on_upgrade(dashboard_first: bool) -> None:
    # Arrange
    conn = sqlite3.connect(":memory:")
    conn.executescript("".join(MIGRATIONS[:8]))
    if dashboard_first:
        conn.executescript(MIGRATIONS[9])
        conn.execute("INSERT INTO preparation VALUES ('today', 'test', 'model', 12, 0, 0, 1)")
    else:
        conn.executescript(MIGRATIONS[8])
        conn.execute("INSERT INTO told VALUES ('event', 'today', 1)")
    conn.execute("PRAGMA user_version = 9")

    # Act
    migrate(conn)

    # Assert
    assert conn.execute("PRAGMA user_version").fetchone() == (len(MIGRATIONS),)
    assert conn.execute("SELECT images, cold_input FROM request_log").fetchall() == []
    assert conn.execute("SELECT input_tokens FROM preparation").fetchall() == (
        [(12,)] if dashboard_first else []
    )
    assert conn.execute("SELECT key FROM told").fetchall() == (
        [] if dashboard_first else [("event",)]
    )


def test_daily_totals_separate_preparation_and_use_the_services_calendar() -> None:
    # Arrange
    conn = connect(None)
    log = RequestLog(conn)
    row = example()
    log.add(row)
    log.add(replace(row, id="b", created_at=NOW - timedelta(hours=3), client="timer"))
    log.add(replace(row, id="c", created_at=NOW - timedelta(days=2)))
    log.add(replace(row, id="d", created_at=NOW + timedelta(seconds=1)))
    log.prepared(NOW, "provider", "model", Usage(12))
    log.prepared(NOW, "provider", "model", None)

    # Act
    report = token_report(conn, NOW, 2)

    # Assert
    assert report.usage.total == 260
    assert report.questions == report.successful == report.timed == 1
    assert report.successful_tokens == 130
    assert (report.rounds, report.images, report.cold_input) == (2, 2, 32)
    assert [d.total for d in report.daily] == [130, 130]
    assert {d.name for d in report.activity} == {"Mac control", "Background jobs"}
    assert (report.preparation.requests, report.preparation.total, report.unreported) == (2, 12, 1)
    assert "computer__click" not in json.dumps(asdict(report))


def test_old_requests_do_not_skew_the_new_image_counter() -> None:
    # Arrange
    conn = connect(None)
    RequestLog(conn).add(example())
    conn.execute("UPDATE request_log SET images=NULL, cold_input=NULL")

    # Act
    report = token_report(conn, NOW, 1)

    # Assert
    assert report.usage.total == 130
    assert (report.measured, report.images) == (0, 0)


def test_empty_dashboard_has_a_zero_for_each_day(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    args = cli._parser().parse_args(["tokens", "--days", "7", "--json"])

    # Act
    cli.cmd_tokens(settings, args)
    result = json.loads(capsys.readouterr().out)

    # Assert
    assert len(result["daily"]) == 7
    assert result["questions"] == 0
    assert result["models"] == []


def test_counts_of_a_service_elsewhere_are_not_shown_as_none(settings: Settings) -> None:
    # Arrange
    remote = settings.model_copy(update={"service_url": "https://groot-box.example.ts.net"})
    args = cli._parser().parse_args(["tokens"])

    # Act & Assert
    with pytest.raises(ConfigError, match="another machine"):
        cli.cmd_tokens(remote, args)


@pytest.mark.parametrize(
    ("question", "scope"),
    [
        ("What's on my calendar?", Scope.PERSONAL),
        ("Research the repository", Scope.WORK),
        ("Open YouTube and play a video", Scope.ALL),
        ("Open my calendar and click tomorrow", Scope.ALL),
        ("Reply to this email saying yes", Scope.ALL),
        ("Delete this email", Scope.ALL),
        ("Archive this email", Scope.ALL),
        ("What's happening?", Scope.ALL),
    ],
)
def test_only_clear_questions_get_a_narrow_tool_set(question: str, scope: Scope) -> None:
    # Act
    result = scope_for(question, can_control=True)

    # Assert
    assert result == scope


@pytest.mark.parametrize(
    "question",
    [
        "Add a meeting on my calendar in Chrome",
        "Message the agent in Slack",
        "Find the repo on github and star it",
        "Check the schedule on example.com",
    ],
)
def test_a_request_naming_an_app_or_site_gets_every_tool(
    monkeypatch: pytest.MonkeyPatch, question: str
) -> None:
    # Arrange
    apps = {"chrome": "Google Chrome", "slack": "Slack"}
    monkeypatch.setattr("groot.agent.routing.installed_app", apps.get)

    # Act
    result = scope_for(question, can_control=True)

    # Assert
    assert result == Scope.ALL


def test_a_calendar_question_naming_the_calendar_app_stays_narrow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setattr("groot.agent.routing.installed_app", {"calendar": "Calendar"}.get)

    # Act
    result = scope_for("What's in the calendar on Friday?", can_control=True)

    # Assert
    assert result == Scope.PERSONAL


@pytest.mark.parametrize(
    ("question", "previous", "scope"),
    [
        ("Who's in the second one?", Scope.PERSONAL, Scope.PERSONAL),
        ("And my reminders?", Scope.PERSONAL, Scope.PERSONAL),
        ("Research the repository", Scope.PERSONAL, Scope.ALL),
        ("Play the second one", Scope.PERSONAL, Scope.ALL),
        ("What's on my calendar?", Scope.ALL, Scope.ALL),
        ("Make it full screen", Scope.ALL, Scope.ALL),
    ],
)
def test_a_follow_up_keeps_its_tools_and_only_ever_widens(
    question: str, previous: Scope, scope: Scope
) -> None:
    # Act
    result = scope_for(question, can_control=True, previous=previous)

    # Assert
    assert result == scope


def test_focus_keeps_written_sections_preferences_and_relevant_facts() -> None:
    # Arrange
    profile = (
        "# Intro\n- Hello\n## Learned\n- Prefers Celsius\n- Has a team standup daily\n"
        "- Studies pottery\n- Plays tennis\n## More\n- Written by hand"
    )

    # Act
    focused = relevant_profile(profile, Scope.PERSONAL)

    # Assert
    assert "Prefers Celsius" in focused
    assert "team standup" in focused
    assert "pottery" not in focused
    assert "tennis" not in focused
    assert "Written by hand" in focused


@asynccontextmanager
async def service(
    settings: Settings,
    turns: list[ModelTurn],
    *,
    local: ScriptedProvider | None = None,
    helper: FakeHelper | None = None,
) -> AsyncIterator[tuple[EventHandler, ScriptedProvider, sqlite3.Connection]]:
    provider = ScriptedProvider(settings, turns)
    conn = connect(None)
    async with ToolHub(
        [
            (shipped_spec("computer"), computer(helper or FakeHelper())),
            (shipped_spec("rules"), rules_server()),
            (shipped_spec("memory"), memory(settings.profile_path)),
        ]
    ) as hub:
        loop = AgentLoop(provider, hub, ActionStore(conn), writes=WriteLog(conn), max_rounds=5)
        yield EventHandler(settings, loop, RequestLog(conn), {}, local=local), provider, conn


@pytest.mark.anyio
async def test_a_typed_personal_question_skips_mac_schemas(settings: Settings) -> None:
    async with service(settings, [text_turn("No events.")]) as (handler, provider, _):
        # Act
        await handler.handle(UserMessage(text="What's on my calendar?", can_control=True))

    # Assert
    assert provider.prepared == []
    assert len(provider.systems) == 1
    assert CONTROL_GUIDE not in provider.systems[0]
    assert WORK_GUIDE not in provider.systems[0]
    assert "rules__schedule" in {tool.name for tool in provider.tools}
    assert not any(t.mac_step or t.name == "rules__mail_scan" for t in provider.tools)


@pytest.mark.anyio
async def test_a_question_said_aloud_keeps_its_head_start(settings: Settings) -> None:
    async with service(settings, [text_turn("No events.")]) as (handler, provider, _):
        # Arrange
        handler.prepare(in_session=False)

        # Act
        await handler.handle(UserMessage(text="What's on my calendar?", can_control=True))

    # Assert
    assert len(provider.prepared) == 1
    assert len(provider.systems) == 1
    assert CONTROL_GUIDE in provider.systems[0]


@pytest.mark.anyio
async def test_mac_commands_in_a_row_stay_in_one_session(settings: Settings) -> None:
    # Arrange
    questions = [
        "Click the second video",
        "Play the second one",
        "Make it full screen",
        "Scroll to the comments section",
        "What's on my calendar?",
    ]
    turns = [text_turn("Done.") for _ in questions]
    async with service(settings, turns) as (handler, provider, _):
        # Act
        for question in questions:
            await handler.handle(UserMessage(text=question, can_control=True))

    # Assert
    assert len(provider.systems) == 1
    assert CONTROL_GUIDE in provider.systems[0]


@pytest.mark.anyio
async def test_the_prompt_stays_the_same_whatever_the_question(settings: Settings) -> None:
    # Arrange
    settings = settings.model_copy(update={"conversation_minutes": 0})
    settings.profile_path.write_text("## Learned\n- Prefers short answers\n- Studies pottery\n")
    turns = [text_turn("None."), text_turn("None.")]
    async with service(settings, turns) as (handler, provider, _):
        # Act
        await handler.handle(UserMessage(text="Any pottery meetings on my calendar?"))
        await handler.handle(UserMessage(text="What's on my calendar tomorrow?"))

    # Assert
    assert len(provider.systems) == 2
    assert provider.systems[0] == provider.systems[1]


@pytest.mark.anyio
async def test_missing_capability_expands_once_and_counts_both_turns(settings: Settings) -> None:
    # Arrange
    spoken: list[str] = []
    turns = [text_turn(EXPAND + "\n"), text_turn("Done.")]
    async with service(settings, turns) as (handler, provider, conn):
        provider.streams = True

        # Act
        await handler.handle(
            UserMessage(text="Show my reminders", can_control=True), say=spoken.append
        )
        report = token_report(conn, datetime.now(IST), 1)

    # Assert
    assert len(provider.systems) == 2
    assert CONTROL_GUIDE in provider.systems[-1]
    assert spoken == ["Done."]
    assert report.usage.total == 30
    assert report.cold_input == 20


@pytest.mark.anyio
async def test_more_tools_can_be_asked_for_after_acting(settings: Settings) -> None:
    # Arrange
    window: dict[str, object] = {
        "start": NOW.isoformat(),
        "end": (NOW + timedelta(days=1)).isoformat(),
    }
    turns = [tool_turn(("rules__schedule", window)), text_turn(EXPAND), text_turn("Done.")]
    async with service(settings, turns) as (handler, provider, _):
        # Act
        reply = await handler.handle(UserMessage(text="Show my reminders"))

    # Assert
    assert reply.answer == "Done."
    assert len(provider.systems) == 2
    assert "Already done for this request: rules__schedule." in provider.user_texts[-1]


@pytest.mark.anyio
async def test_a_long_mac_conversation_stays_whole_by_default(settings: Settings) -> None:
    # Arrange
    heavy = replace(text_turn("Done."), usage=Usage(input_tokens=40_000, output_tokens=5))
    async with service(settings, [heavy, heavy, heavy]) as (handler, provider, _):
        # Act
        for question in ("Click the second video", "Play the second one", "Make it full screen"):
            await handler.handle(UserMessage(text=question, can_control=True))

    # Assert
    assert settings.context_token_budget == 0
    assert len(provider.systems) == 1


@pytest.mark.anyio
async def test_over_the_budget_the_next_session_is_got_ready_while_speaking(
    settings: Settings,
) -> None:
    # Arrange
    settings = settings.model_copy(update={"context_token_budget": 10})
    turns = [text_turn("Opened."), text_turn("Playing.")]
    async with service(settings, turns) as (handler, provider, _):
        await handler.handle(UserMessage(text="Click the second video", can_control=True))
        handler.prepare(in_session=False)

        # Act
        await handler.handle(UserMessage(text="Play the second one", can_control=True))

    # Assert
    assert len(provider.prepared) == 1
    assert len(provider.systems) == 2


@pytest.mark.anyio
async def test_budget_preserves_previous_reply_and_taint(settings: Settings) -> None:
    # Arrange
    settings = settings.model_copy(update={"context_token_budget": 10})
    turns = [
        tool_turn(("computer__screenshot", {})),
        text_turn("Hello <there>."),
        tool_turn(("memory__remember", {"fact": "test"})),
        text_turn("Proposed."),
    ]
    async with service(settings, turns) as (handler, provider, _):
        provider.structured.append({"asked": False, "theirs": False})
        await handler.handle(UserMessage(text="look here", can_control=True))

        # Act
        reply = await handler.handle(UserMessage(text="and now?"))

    # Assert
    assert json.loads(provider.prompts[-1])["said_earlier"] == ["look here"]
    assert "Hello &lt;there&gt;" in provider.user_texts[-1]
    assert [proposal.tool for proposal in reply.proposals] == ["memory__remember"]
    assert not settings.profile_path.exists()


@pytest.mark.parametrize("question", ["pause the video", "click this"])
@pytest.mark.anyio
async def test_a_step_on_the_screen_starts_with_a_screenshot(
    settings: Settings, question: str
) -> None:
    # Arrange
    helper = FakeHelper()
    async with service(settings, [text_turn("Done.")], helper=helper) as (handler, provider, _):
        # Act
        await handler.handle(UserMessage(text=question, can_control=True))

    # Assert
    assert helper.commands == [{"action": "screenshot"}]
    assert provider.user_images[0] is not None
    assert "computer__do_steps" in {t.name for t in provider.tools}


@pytest.mark.anyio
async def test_unchanged_step_does_not_repeat_an_identical_picture(settings: Settings) -> None:
    # Arrange
    turns = [tool_turn(("computer__click", {"x": 1, "y": 2})), text_turn("No change.")]
    async with service(settings, turns, helper=FakeHelper(note=UNCHANGED)) as (
        handler,
        provider,
        conn,
    ):
        # Act
        await handler.handle(UserMessage(text="click the second link", can_control=True))
        report = token_report(conn, datetime.now(IST), 1)

    # Assert
    assert provider.user_images[0] is not None
    assert provider.outcomes[0].image is None
    assert report.images == 1


@pytest.mark.anyio
async def test_a_failed_later_round_keeps_prior_usage(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    complete = ScriptedSession.complete
    turns = [tool_turn(("computer__screenshot", {}))]

    async def fail_second(session: ScriptedSession, on_text: TextSink | None = None) -> ModelTurn:
        if not turns:
            raise LLMError("Unavailable")
        return await complete(session, on_text)

    monkeypatch.setattr(ScriptedSession, "complete", fail_second)
    async with service(settings, turns) as (handler, _, conn):
        with suppress(LLMError):
            await handler.handle(UserMessage(text="hi", can_control=True))

        # Act
        report = token_report(conn, datetime.now(IST), 1)

    # Assert
    assert report.usage.total == 32
    assert report.successful == 0


@pytest.mark.anyio
async def test_local_edit_has_no_tools_or_profile(settings: Settings) -> None:
    # Arrange
    settings.profile_path.write_text("Private preference")
    local = ScriptedProvider(settings, [text_turn("Fixed.")])
    async with service(settings, [], local=local) as (handler, main, conn):
        # Act
        result = await handler.handle(UserMessage(text="Fix grammar: I has lunch"))
        report = token_report(conn, datetime.now(IST), 1)

    # Assert
    assert result.answer == "Fixed."
    assert local.tools == []
    assert main.systems == []
    assert "Private preference" not in local.systems[0]
    assert report.models[0].name.startswith("local / ")


@pytest.mark.anyio
async def test_a_local_editor_cannot_run_tools_or_retry_on_the_main_model(
    settings: Settings,
) -> None:
    # Arrange
    local = ScriptedProvider(settings, [tool_turn(("computer__screenshot", {}))])
    async with service(settings, [], local=local) as (handler, _, _):
        # Act & Assert
        with pytest.raises(LLMError, match="local editor"):
            await handler.handle(UserMessage(text="Rewrite: test", can_control=True))


@pytest.mark.anyio
@pytest.mark.parametrize(
    "question", ["what time is it?", "what's today's date?", "open YouTube and search for lofi"]
)
async def test_direct_commands_can_skip_the_model(settings: Settings, question: str) -> None:
    async with service(settings, []) as (handler, provider, conn):
        # Act
        result = await handler.handle(UserMessage(text=question, can_control=True))
        report = token_report(conn, datetime.now(IST), 1)

    # Assert
    assert result.answer
    assert provider.systems == []
    assert report.instant == report.instant_ok == 1
    assert report.usage.total == 0
