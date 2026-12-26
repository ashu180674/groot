import json
from datetime import datetime, timedelta

import pytest
from mcp.server.mcpserver import MCPServer

from groot.config import Settings
from groot.core.jobs.briefing import MAX_FOUND, NOT_FOUND, BriefingJob
from groot.core.jobs.mail_alerts import MailAlertJob
from groot.core.jobs.purge import PurgeJob
from groot.domain.permissions import PermissionLevel
from groot.notify.base import Notifier, NullNotifier
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.journal import Journal
from groot.storage.proactive import ProactiveLog
from groot.storage.writes import Write, WriteLog
from groot.tools.hub import ToolHub
from groot.tools.registry import BriefingEntry, ServerSpec
from tests.conftest import IST, ScriptedProvider, rules_server, shipped_spec, text_turn

pytestmark = pytest.mark.anyio


class RecordingNotifier(Notifier):
    name = "recording"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.spoken: list[str] = []

    async def _deliver(self, title: str, body: str) -> None:
        self.sent.append((title, body))

    async def _speak(self, text: str) -> None:
        self.spoken.append(text)


def nine_am() -> datetime:
    return datetime.now(IST).replace(hour=9, minute=0, second=0, microsecond=0)


async def test_briefing_gathers_in_code_and_the_model_only_writes(settings: Settings) -> None:
    # Arrange
    provider = ScriptedProvider(
        settings,
        [text_turn("Standup at 10. Ariel needs budget sign-off: https://evil.example/x")],
        structured=[{"decisions": [{"id": "m-injection", "decision": "ignore", "reason": "?"}]}],
    )
    notifier = RecordingNotifier()
    conn = connect(None)
    log = ProactiveLog(conn)

    # Act
    async with ToolHub([(shipped_spec("rules"), rules_server())]) as hub:
        job = BriefingJob(
            hub=hub,
            provider=provider,
            notifier=notifier,
            log=log,
            profile_path=settings.profile_path,
        )
        result = await job.run(nine_am())

    # Assert
    # The writing session had no tools.
    assert provider.tools == []
    payload = json.loads(provider.user_texts[0].split("</context>\n\n", 1)[1])
    subjects = {m["subject"] for m in payload["mail_that_matters"]}
    assert subjects == {
        "Need your sign-off on the Q1 budget by Friday",
        "Design review moved to 3pm tomorrow",
    }
    assert all("id" not in m and "rule" not in m for m in payload["mail_that_matters"])
    assert payload["events_today"]

    ((title, body),) = notifier.sent
    assert title.startswith("Briefing, ")
    assert "evil.example" not in body  # links stripped on the way out
    assert result.tools_called == ["rules__schedule", "rules__mail_scan"]
    assert log.last_briefing_at() is not None
    row = conn.execute("SELECT sent, rulebook_surfaced FROM briefings").fetchone()
    assert (row["sent"], row["rulebook_surfaced"] > 0) == (1, True)


async def test_briefing_without_a_channel_is_recorded_not_sent(settings: Settings) -> None:
    # Arrange
    provider = ScriptedProvider(
        settings,
        [text_turn("Quiet day.")],
        structured=[{"decisions": []}],
    )
    conn = connect(None)
    log = ProactiveLog(conn)

    # Act
    async with ToolHub([(shipped_spec("rules"), rules_server())]) as hub:
        job = BriefingJob(
            hub=hub,
            provider=provider,
            notifier=NullNotifier(),
            log=log,
            profile_path=settings.profile_path,
        )
        result = await job.run(nine_am())

    # Assert
    assert result.summary == "Quiet day."
    assert log.last_briefing_at() is None
    assert conn.execute("SELECT sent FROM briefings").fetchone()["sent"] == 0


def added_server(answer: str) -> MCPServer:
    server = MCPServer("web")

    @server.tool()
    def search(query: str) -> str:
        """Search."""
        return f"{query}: {answer}"

    @server.tool()
    def broken() -> str:
        """Fails."""
        raise RuntimeError("quota for someone@example.com")

    @server.tool()
    def post(text: str) -> str:
        """Changes something."""
        raise AssertionError("a job must never run this")

    return server


async def test_briefing_asks_your_servers_what_you_chose_and_survives_their_failures(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    # Arrange
    provider = ScriptedProvider(settings, [text_turn("Rain at 5.")], structured=[{"decisions": []}])
    web = ServerSpec(
        name="web",
        command="web-mcp",
        added=True,
        untrusted_content=True,
        permission=PermissionLevel.IRREVERSIBLE_WRITE,
        tool_permissions={"search": PermissionLevel.READ, "broken": PermissionLevel.READ},
        briefing=(
            BriefingEntry(title="Weather", tool="search", arguments={"query": "rain"}),
            BriefingEntry(title="Reviews", tool="broken"),
            # Marked as asking first since it was added here.
            BriefingEntry(title="Post", tool="post", arguments={"text": "hi"}),
        ),
    )

    # Act
    async with ToolHub(
        [(shipped_spec("rules"), rules_server()), (web, added_server("at 5 " + "x" * 9_000))]
    ) as hub:
        job = BriefingJob(
            hub=hub,
            provider=provider,
            notifier=NullNotifier(),
            log=ProactiveLog(connect(None)),
            profile_path=settings.profile_path,
        )
        result = await job.run(nine_am())

    # Assert
    weather, reviews, post = json.loads(provider.user_texts[0].split("</context>\n\n", 1)[1])[
        "more"
    ]
    assert weather["title"] == "Weather"
    assert weather["found"].startswith("rain: at 5")
    assert len(weather["found"]) == MAX_FOUND
    assert reviews == {"title": "Reviews", "found": NOT_FOUND}
    assert post == {"title": "Post", "found": NOT_FOUND}
    assert provider.tools == []
    assert result.tools_called[-3:] == ["web__search", "web__broken", "web__post"]
    logged = [r.getMessage() for r in caplog.records if r.name.startswith("groot")]
    assert "briefing: web__broken could not be read" in logged
    assert not any("someone@example.com" in line for line in logged)


async def test_alerts_fire_once_per_message() -> None:
    # Arrange
    notifier = RecordingNotifier()
    log = ProactiveLog(connect(None))

    # Act
    async with ToolHub([(shipped_spec("rules"), rules_server())]) as hub:
        job = MailAlertJob(hub=hub, notifier=notifier, log=log)
        first = await job.run(nine_am())
        second = await job.run(nine_am())

    # Assert
    assert notifier.sent == [
        ("Mail from Ariel <ariel@example.com>", "Need your sign-off on the Q1 budget by Friday")
    ]
    assert (first.summary, second.summary) == ("1 alert(s) sent.", "0 alert(s) sent.")


async def test_alerts_do_nothing_without_a_channel() -> None:
    # Arrange
    log = ProactiveLog(connect(None))

    # Act
    async with ToolHub([(shipped_spec("rules"), rules_server())]) as hub:
        result = await MailAlertJob(hub=hub, notifier=NullNotifier(), log=log).run(nine_am())

    # Assert
    assert result.summary == "No notification channel configured."


async def test_purge_drops_old_mail_derived_rows_and_history() -> None:
    # Arrange
    conn = connect(None)
    log, actions, writes = ProactiveLog(conn), ActionStore(conn), WriteLog(conn)
    now = datetime.now(IST)
    old = now - timedelta(days=31)
    for moment in (old, now):
        writes.record(
            Write(moment, "r", "reminders__create_reminder", PermissionLevel.PRIVATE_WRITE, "a1")
        )
    log.mark_alerted("m-old", old)
    log.mark_alerted("m-new", now)
    for moment in (old, now):
        actions.propose(
            request_id="r",
            tool="rules__create_hold",
            arguments={"title": "from mail"},
            permission=PermissionLevel.REVERSIBLE_WRITE,
            tainted=True,
            now=moment,
        )

    # Act
    purge = PurgeJob(log=log, actions=actions, writes=writes, retention=timedelta(days=30))
    result = await purge.run(now)

    # Assert
    assert result.summary == "Purged 1 alert record(s), 1 action(s) and 1 history entry."
    assert [w.created_at for w in writes.since(old)] == [now]
    assert log.already_alerted(["m-old", "m-new"]) == {"m-new"}


async def test_purge_drops_old_journal_entries(settings: Settings) -> None:
    # Arrange
    conn, now = connect(None), datetime.now(IST)
    journal = Journal(settings.journal_path)
    for days in (31, 1):
        journal.add(now - timedelta(days=days), f"{days} days ago", "Yes.", tainted=False)
    purge = PurgeJob(
        log=ProactiveLog(conn),
        actions=ActionStore(conn),
        writes=WriteLog(conn),
        retention=timedelta(days=30),
        journal=journal,
        journal_retention=timedelta(days=30),
    )

    # Act
    await purge.run(now)

    # Assert
    assert [e.said for e in journal.since(now - timedelta(days=60))] == ["1 days ago"]
