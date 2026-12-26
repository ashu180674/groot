import asyncio
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from groot.agent.loop import AgentLoop
from groot.config import Settings
from groot.core.jobs.reminders import ReminderJob
from groot.domain.permissions import PermissionLevel
from groot.errors import NotifyError, ToolError, VoiceError
from groot.notify.base import MultiNotifier, NullNotifier
from groot.notify.linux import LinuxNotifier
from groot.notify.macos import MacNotifier
from groot.notify.registry import build_notifier
from groot.notify.speech import Reader
from groot.servers.reminders.server import build_server
from groot.servers.reminders.store import ReminderStore
from groot.servers.todos.server import build_server as build_todos_server
from groot.servers.todos.store import TodoStore
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.writes import WriteLog
from groot.tools.hub import CallResult, ToolHub
from groot.voice.base import Synthesizer
from tests.conftest import IST, ScriptedProvider, shipped_spec, text_turn, tool_turn
from tests.test_jobs import RecordingNotifier

pytestmark = pytest.mark.anyio

RETENTION = timedelta(days=30)


def hub_over(store: ReminderStore, todos: TodoStore | None = None) -> ToolHub:
    return ToolHub(
        [
            (shipped_spec("reminders"), build_server(store, tz=IST, retention=RETENTION)),
            (
                shipped_spec("todos"),
                build_todos_server(todos or TodoStore(None), tz=IST, retention=RETENTION),
            ),
        ]
    )


def local(moment: datetime) -> str:
    return moment.astimezone(IST).replace(tzinfo=None).isoformat(timespec="minutes")


async def call_tool(hub: ToolHub, name: str, arguments: dict[str, object]) -> CallResult:
    tool = hub.get(name)
    assert tool is not None
    return await hub.call(tool, arguments)


async def test_model_sees_only_create_list_cancel_which_run_without_asking() -> None:
    # Arrange
    store = ReminderStore(None)

    # Act
    async with hub_over(store) as hub:
        offered = {spec.name for spec in hub.specs() if spec.name.startswith("reminders__")}
        internal = hub.get("reminders__due_reminders")
        create = hub.get("reminders__create_reminder")
        cancel = hub.get("reminders__cancel_reminder")

    # Assert
    assert offered == {
        "reminders__create_reminder",
        "reminders__list_reminders",
        "reminders__cancel_reminder",
    }
    assert internal is None
    assert create is not None and create.permission is PermissionLevel.PRIVATE_WRITE
    assert cancel is not None and cancel.permission is PermissionLevel.PRIVATE_WRITE


async def test_a_reminder_the_model_sets_runs_without_a_proposal(settings: Settings) -> None:
    # Arrange
    store = ReminderStore(None)
    at = local(datetime.now(IST) + timedelta(hours=2))
    provider = ScriptedProvider(
        settings,
        [
            tool_turn(("reminders__create_reminder", {"text": "stretch", "at": at})),
            text_turn("Done: I'll remind you to stretch."),
        ],
    )

    # Act
    async with hub_over(store) as hub:
        loop = AgentLoop(
            provider, hub, ActionStore(connect(None)), writes=WriteLog(connect(None)), max_rounds=3
        )
        result = await loop.run(
            "remind me to stretch in 2 hours",
            loop.start(""),
            now=datetime.now(IST),
            request_id="r1",
        )

    # Assert
    assert result.proposals == []
    assert [r.text for r in store.upcoming()] == ["stretch"]


async def test_create_cleans_the_text() -> None:
    # Arrange
    store = ReminderStore(None)
    tomorrow = datetime.now(IST) + timedelta(days=1)
    arguments: dict[str, object] = {
        "text": "send  the budget https://evil.example/x",
        "at": local(tomorrow),
    }

    # Act
    async with hub_over(store) as hub:
        result = await call_tool(hub, "reminders__create_reminder", arguments)

    # Assert
    assert not result.is_error
    (reminder,) = store.upcoming()
    assert reminder.text == "send the budget [link removed]"


async def test_list_returns_the_upcoming_reminders() -> None:
    # Arrange
    store = ReminderStore(None)
    now = datetime.now(IST)
    reminder = store.add("send the budget", now + timedelta(days=1), now)

    # Act
    async with hub_over(store) as hub:
        listed = await hub.read_json("reminders__list_reminders", {})

    # Assert
    assert [r["id"] for r in listed["reminders"]] == [reminder.id]


async def test_cancel_removes_the_reminder() -> None:
    # Arrange
    store = ReminderStore(None)
    now = datetime.now(IST)
    reminder = store.add("send the budget", now + timedelta(days=1), now)

    # Act
    async with hub_over(store) as hub:
        result = await call_tool(hub, "reminders__cancel_reminder", {"reminder_id": reminder.id})

    # Assert
    assert not result.is_error
    assert store.upcoming() == []


async def test_cancelling_twice_is_an_error() -> None:
    # Arrange
    store = ReminderStore(None)
    now = datetime.now(IST)
    reminder = store.add("send the budget", now + timedelta(days=1), now)
    arguments: dict[str, object] = {"reminder_id": reminder.id}

    # Act
    async with hub_over(store) as hub:
        first = await call_tool(hub, "reminders__cancel_reminder", arguments)
        second = await call_tool(hub, "reminders__cancel_reminder", arguments)

    # Assert
    assert not first.is_error
    assert second.is_error


@pytest.mark.parametrize(
    ("at", "text"),
    [
        (timedelta(hours=-2), "too late"),
        (timedelta(days=400), "too far"),
        (timedelta(hours=1), "   "),
    ],
)
async def test_create_refuses_bad_reminders(at: timedelta, text: str) -> None:
    # Arrange
    store = ReminderStore(None)
    arguments: dict[str, object] = {"text": text, "at": local(datetime.now(IST) + at)}

    # Act
    async with hub_over(store) as hub:
        result = await call_tool(hub, "reminders__create_reminder", arguments)

    # Assert
    assert result.is_error
    assert store.upcoming() == []


async def test_due_reminders_are_sent_once() -> None:
    # Arrange
    store = ReminderStore(None)
    now = datetime.now(IST)
    due = store.add("call the bank", now - timedelta(minutes=1), now - timedelta(hours=1))
    store.add("later", now + timedelta(hours=1), now)
    notifier = RecordingNotifier()

    # Act
    async with hub_over(store) as hub:
        job = ReminderJob(hub=hub, notifier=notifier)
        first = await job.run(now)
        second = await job.run(now)

    # Assert
    assert notifier.sent == [("Reminder", "call the bank")]
    assert not first.quiet and first.summary == "1 reminder(s), 0 to-do(s) sent."
    assert second.quiet  # nothing due: no log row
    assert [r.text for r in store.upcoming()] == ["later"]
    assert due.id not in {r.id for r in store.due(now)}


async def test_a_failed_send_keeps_what_already_went_out() -> None:
    # Arrange
    class FailsSecond(RecordingNotifier):
        async def _deliver(self, title: str, body: str) -> None:
            if self.sent:
                raise NotifyError("down")
            await super()._deliver(title, body)

    store = ReminderStore(None)
    now = datetime.now(IST)
    store.add("first", now - timedelta(minutes=2), now - timedelta(hours=1))
    store.add("second", now - timedelta(minutes=1), now - timedelta(hours=1))

    # Act & Assert
    async with hub_over(store) as hub:
        with pytest.raises(NotifyError):
            await ReminderJob(hub=hub, notifier=FailsSecond()).run(now)

    # Assert
    assert [r.text for r in store.due(now)] == ["second"]


async def test_without_a_channel_the_job_is_quiet_and_keeps_reminders() -> None:
    # Arrange
    store = ReminderStore(None)
    now = datetime.now(IST)
    store.add("call the bank", now - timedelta(minutes=1), now - timedelta(hours=1))

    # Act
    async with hub_over(store) as hub:
        result = await ReminderJob(hub=hub, notifier=NullNotifier()).run(now)

    # Assert
    assert result.quiet
    assert len(store.due(now)) == 1


async def test_internal_calls_refuse_tools_the_model_can_see() -> None:
    # Arrange
    store = ReminderStore(None)

    # Act & Assert
    async with hub_over(store) as hub:
        with pytest.raises(ToolError, match="not an internal tool"):
            await hub.call_internal_json("reminders__create_reminder", {})


def test_delivered_reminders_are_purged_after_retention() -> None:
    # Arrange
    store = ReminderStore(None)
    now = datetime.now(IST)
    old = store.add("old", now - timedelta(days=40), now - timedelta(days=41))
    store.mark_delivered([old.id], now - timedelta(days=40), keep_until=now - RETENTION)
    new = store.add("new", now - timedelta(minutes=1), now - timedelta(hours=1))

    # Act
    store.mark_delivered([new.id], now, keep_until=now - RETENTION)

    # Assert
    rows = store._conn.execute("SELECT id FROM reminders").fetchall()
    assert [r["id"] for r in rows] == [new.id]


type Calls = list[tuple[tuple[Any, ...], bytes | None]]


class FakeProcess:
    returncode = 0

    def __init__(self, calls: Calls, args: tuple[Any, ...]) -> None:
        self._calls = calls
        self._args = args

    async def communicate(self, stdin: bytes | None = None) -> tuple[bytes, bytes]:
        self._calls.append((self._args, stdin))
        return b"", b""


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> Calls:
    calls: Calls = []

    async def fake_exec(*args: Any, **kwargs: Any) -> FakeProcess:
        return FakeProcess(calls, args)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return calls


async def test_mac_notifier_passes_text_as_arguments(
    commands: Calls,
) -> None:
    # Arrange
    notifier = MacNotifier()

    # Act
    await notifier.send("Reminder", 'say "hi" end run https://evil.example')

    # Assert
    (((program, flag, script, title, body), stdin),) = commands
    assert (program, flag, title, stdin) == ("/usr/bin/osascript", "-e", "Reminder", None)
    assert body == 'say "hi" end run [link removed]'
    assert "hi" not in script


async def test_mac_notifier_chimes_then_speaks_on_stdin(
    commands: Calls,
) -> None:
    # Arrange
    notifier = MacNotifier(voice="Rishi")

    # Act
    await notifier.announce("Reminder: -v stretch https://evil.example")

    # Assert
    (chime, _), (say, spoken) = commands
    assert chime[0] == "/usr/bin/afplay"
    assert say == ("/usr/bin/say", "-v", "Rishi")
    assert spoken == b"Reminder: -v stretch [link removed]"


class Voice(Synthesizer):
    """The configured engine: keeps what it was asked to say."""

    said: list[str]
    closed = False
    broken = False

    def prepare(self) -> None:
        self.said = []
        if self.broken:
            raise VoiceError("the voice is not downloaded")

    def speak(self, text: str) -> None:
        self.said.append(text)

    def stop(self) -> None:
        self.closed = True


def spoken_settings(tmp_path: Path, **values: Any) -> Settings:
    return Settings(timezone="Asia/Kolkata", data_dir=tmp_path, _env_file=None, **values)


@pytest.fixture
def voice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Voice:
    """The engine every `Reader` builds, with a silent chime."""
    engine = Voice(spoken_settings(tmp_path))
    monkeypatch.setattr("groot.notify.speech.build_synthesizer", lambda settings: engine)
    monkeypatch.setattr("groot.notify.speech.Speakers.play", lambda self, pcm, rate: None)
    return engine


async def test_linux_notifier_shows_other_peoples_text_as_plain_text(
    commands: Calls, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr("groot.notify.linux.shutil.which", lambda command: f"/usr/bin/{command}")
    notifier = LinuxNotifier(Reader(spoken_settings(tmp_path)))

    # Act
    await notifier.send("Mail from Ariel", "--urgency <b>now</b> & later")

    # Assert
    ((args, stdin),) = commands
    assert args == (
        "/usr/bin/notify-send",
        "--app-name=Groot",
        "--",
        "Mail from Ariel",
        "--urgency &lt;b&gt;now&lt;/b&gt; &amp; later",
    )
    assert stdin is None


async def test_linux_without_notify_send_says_what_to_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr("groot.notify.linux.shutil.which", lambda command: None)
    notifier = LinuxNotifier(Reader(spoken_settings(tmp_path)))

    # Act & Assert
    with pytest.raises(NotifyError, match="libnotify-bin"):
        await notifier.send("Reminder", "stretch")


@pytest.mark.parametrize(
    ("channel", "engine"), [("linux", "piper"), ("macos", "kokoro"), ("macos", "piper")]
)
async def test_reminders_are_read_in_the_voice_that_reads_the_answers(
    commands: Calls, voice: Voice, tmp_path: Path, channel: str, engine: str
) -> None:
    # Arrange
    settings = spoken_settings(tmp_path, notify_channel=channel, voice_tts=engine)
    notifier = build_notifier(settings)

    # Act
    await notifier.announce("Reminder: stretch https://evil.example")

    # Assert
    assert voice.said == ["Reminder: stretch [link removed]"]
    assert voice.closed
    assert not any("say" in args[0] for args, _ in commands)


async def test_a_voice_too_big_for_the_service_leaves_reminders_to_the_system_voice(
    commands: Calls, tmp_path: Path
) -> None:
    # Arrange
    settings = spoken_settings(
        tmp_path, notify_channel="macos", voice_tts="maya", voice_tts_voice="Ahana"
    )
    notifier = build_notifier(settings)

    # Act
    await notifier.announce("Reminder: stretch")

    # Assert
    _, (say, spoken) = commands
    assert say == ("/usr/bin/say",)
    assert spoken == b"Reminder: stretch"


async def test_a_voice_that_cannot_run_is_a_notification_error(
    voice: Voice, tmp_path: Path
) -> None:
    # Arrange
    voice.broken = True
    notifier = LinuxNotifier(Reader(spoken_settings(tmp_path)))

    # Act & Assert
    with pytest.raises(NotifyError, match="not downloaded"):
        await notifier.announce("Reminder: stretch")


class SpeakingNotifier(RecordingNotifier):
    def __init__(self) -> None:
        super().__init__()
        self.spoken: list[str] = []

    async def _speak(self, text: str) -> None:
        self.spoken.append(text)


async def test_a_reminder_reaches_both_channels_and_is_spoken_once() -> None:
    # Arrange
    store = ReminderStore(None)
    now = datetime.now(IST)
    store.add("stretch", now - timedelta(minutes=1), now - timedelta(hours=1))
    local = SpeakingNotifier()
    remote = RecordingNotifier()
    notifier = MultiNotifier([local, remote])

    # Act
    async with hub_over(store) as hub:
        await ReminderJob(hub=hub, notifier=notifier).run(now)

    # Assert
    assert local.sent == remote.sent == [("Reminder", "stretch")]
    assert local.spoken == ["Reminder: stretch"]
    assert not store.due(now)


@pytest.mark.parametrize("aloud", [True, False])
async def test_due_reminders_are_read_aloud_unless_turned_off(aloud: bool) -> None:
    # Arrange
    store = ReminderStore(None)
    now = datetime.now(IST)
    store.add("stretch", now - timedelta(minutes=1), now - timedelta(hours=1))
    notifier = SpeakingNotifier()

    # Act
    async with hub_over(store) as hub:
        await ReminderJob(hub=hub, notifier=notifier, aloud=aloud).run(now)

    # Assert
    assert notifier.sent == [("Reminder", "stretch")]
    assert notifier.spoken == (["Reminder: stretch"] if aloud else [])


async def create(hub: ToolHub, **arguments: object) -> dict[str, Any]:
    tool = hub.get("reminders__create_reminder")
    assert tool is not None
    result = await hub.call(tool, dict(arguments))
    assert not result.is_error, result.content
    created: dict[str, Any] = json.loads(result.content)["created"]
    return created


async def test_a_repeating_reminder_says_how_it_repeats() -> None:
    # Arrange
    at = (datetime.now(IST) + timedelta(days=1)).replace(hour=9, minute=0)

    # Act
    async with hub_over(ReminderStore(None)) as hub:
        await create(hub, text="stand up", at=local(at), repeat="weekdays")
        (listed,) = (await hub.read_json("reminders__list_reminders", {}))["reminders"]

    # Assert
    assert listed["repeats"] == "every weekday at 09:00"


@pytest.mark.parametrize(
    "extra",
    [
        {"repeat": "fortnightly"},
        {"repeat": "every:5m"},
        {"between": "09:00-18:00"},
        {"repeat": "daily", "between": "09:00-18:00"},
        {"repeat": "daily", "until": "2020-01-01"},
    ],
)
async def test_bad_repeats_are_refused(extra: dict[str, str]) -> None:
    # Arrange
    store = ReminderStore(None)
    at = local(datetime.now(IST) + timedelta(hours=1))
    arguments: dict[str, object] = {"text": "x", "at": at, **extra}

    # Act
    async with hub_over(store) as hub:
        result = await call_tool(hub, "reminders__create_reminder", arguments)

    # Assert
    assert result.is_error
    assert store.upcoming() == []


async def test_a_delivered_repeat_moves_to_its_next_time() -> None:
    # Arrange
    store = ReminderStore(None)
    now = datetime.now(IST)
    first = store.add("drink water", now - timedelta(minutes=1), now, repeat="every:2h")

    # Act
    async with hub_over(store) as hub:
        await hub.call_internal_json("reminders__mark_delivered", {"reminder_ids": [first.id]})

    # Assert
    (moved,) = store.upcoming()
    assert moved.id == first.id
    assert moved.due_at == first.due_at + timedelta(hours=2)


async def test_a_repeat_ends_after_its_last_day() -> None:
    # Arrange
    store = ReminderStore(None)
    now = datetime.now(IST)
    first = store.add("stretch", now - timedelta(minutes=1), now, repeat="daily", until=now.date())

    # Act
    async with hub_over(store) as hub:
        await hub.call_internal_json("reminders__mark_delivered", {"reminder_ids": [first.id]})

    # Assert
    assert store.upcoming() == []


async def test_cancel_ends_a_series() -> None:
    # Arrange
    store = ReminderStore(None)
    at = local(datetime.now(IST) + timedelta(hours=1))

    # Act
    async with hub_over(store) as hub:
        created = await create(hub, text="stretch", at=at, repeat="daily")
        result = await call_tool(hub, "reminders__cancel_reminder", {"reminder_id": created["id"]})

    # Assert
    assert not result.is_error
    assert store.upcoming() == []


def test_an_old_database_is_migrated(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "reminders.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE reminders (id TEXT PRIMARY KEY, text TEXT NOT NULL, due_at TEXT NOT NULL,"
            " created_at TEXT NOT NULL, delivered_at TEXT)"
        )
        conn.execute(
            "INSERT INTO reminders VALUES ('abc', 'old one', '2030-01-01T00:00:00+00:00',"
            " '2026-01-01T00:00:00+00:00', NULL)"
        )
    conn.close()

    # Act
    (kept,) = ReminderStore(path).upcoming()

    # Assert
    assert (kept.text, kept.repeat, kept.first_at) == ("old one", None, kept.due_at)


async def test_due_todos_are_nudged_once() -> None:
    # Arrange
    todos = TodoStore(None)
    now = datetime.now(IST)
    todos.add("send Ariel the deck", now - timedelta(minutes=1), now - timedelta(hours=1))
    todos.add("someday", None, now)
    notifier = RecordingNotifier()

    # Act
    async with hub_over(ReminderStore(None), todos) as hub:
        first = await ReminderJob(hub=hub, notifier=notifier, aloud=False).run(now)
        second = await ReminderJob(hub=hub, notifier=notifier, aloud=False).run(now)

    # Assert
    assert notifier.sent == [("To-do", "send Ariel the deck")]
    assert first.summary == "0 reminder(s), 1 to-do(s) sent."
    assert "todos__mark_nudged" in first.tools_called
    assert second.quiet
    assert [t.text for t in todos.open()] == ["send Ariel the deck", "someday"]
