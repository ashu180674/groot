"""Tasks on the Mac behind the user's windows: started, followed, steered and picked up again."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from groot.agent.loop import AgentLoop
from groot.config import Settings
from groot.core import background
from groot.core.background import Line
from groot.core.events import EventResult, UserMessage
from groot.core.handler import BEHIND, EventHandler
from groot.core.tasks import TaskBoard
from groot.domain.permissions import PermissionLevel
from groot.domain.steps import describe_step
from groot.errors import LLMError
from groot.llm.base import ModelTurn
from groot.servers.background.server import build_server as build_background_server
from groot.servers.computer.helper import HelperReply, parse_reply
from groot.servers.computer.server import build_server as build_computer_server
from groot.servers.memory.server import build_server as build_memory_server
from groot.servers.tasks.server import build_server as build_tasks_server
from groot.servers.tasks.store import NoteKind, PartStatus, Status, TaskStore
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.request_log import RequestLog
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from tests.conftest import IST, FakeHelper, shipped_spec, text_turn, tool_turn
from tests.test_steering import SlowProvider, Step, after, forever, until

pytestmark = pytest.mark.anyio

PRESS: tuple[str, dict[str, object]] = (
    "background__press",
    {"app": "Google Chrome", "element": "Next"},
)
CLICK: tuple[str, dict[str, object]] = ("computer__click", {"x": 10, "y": 20, "element": "Next"})
ASKED = "in the background, press Next in Chrome until the last page"


class WindowHelper(FakeHelper):
    """The Mac helper for a window behind the others: it answers with its text."""

    async def send(self, command: dict[str, Any]) -> HelperReply:
        reply = await super().send(command)
        if command.get("background"):
            return HelperReply("Pressed “Next”.", window="Window: “Slides”\n[button] Next")
        return reply


class RefusingHelper(FakeHelper):
    """The Mac helper saying no to every step."""

    async def send(self, command: dict[str, Any]) -> HelperReply:
        raise ToolError("Groot doesn't control terminals.")


@dataclass
class Rig:
    provider: SlowProvider
    helper: FakeHelper
    handler: EventHandler
    store: TaskStore

    async def say(self, text: str, **fields: Any) -> EventResult:
        event = {"text": text, "client": "helper", "can_control": True} | fields
        return await self.handler.handle(UserMessage(**event))

    async def follow(self, started: EventResult) -> list[Line]:
        """What the helper hears of a task in the background, to its end."""
        assert started.background is not None
        lines = self.handler.follow(started.background.id)
        assert lines is not None
        return [line async for line in lines if line is not None]

    def task(self) -> tuple[str, str | None]:
        """The latest task's status, and the request it still keeps."""
        (task, *_) = self.store.recent(finished=1)
        return task.status.value, task.request


@asynccontextmanager
async def rig(
    settings: Settings,
    steps: list[Step],
    store: TaskStore | None = None,
    helper: FakeHelper | None = None,
    start_over_tokens: int = 100_000,
) -> AsyncIterator[Rig]:
    helper = helper or WindowHelper()
    store = store or TaskStore(None)
    provider = SlowProvider(settings, steps)
    servers = [
        (shipped_spec("computer"), build_computer_server(helper)),
        (shipped_spec("background"), build_background_server(helper)),
        (shipped_spec("memory"), build_memory_server(settings.profile_path)),
        (shipped_spec("tasks"), build_tasks_server(store, tz=IST, retention=timedelta(days=7))),
    ]
    async with ToolHub(servers) as hub:
        conn = connect(None)
        loop = AgentLoop(
            provider,
            hub,
            ActionStore(conn),
            writes=WriteLog(conn),
            max_rounds=2,
            control_rounds=3,
            background_rounds=5,
            start_over_tokens=start_over_tokens,
        )
        handler = EventHandler(settings, loop, RequestLog(conn), {}, TaskBoard(hub))
        yield Rig(provider, helper, handler, store)
        await handler.close()


def failing() -> Callable[[], Any]:
    async def fail() -> ModelTurn:
        raise LLMError("Could not reach the model.")

    return fail


def cut_off(store: TaskStore, *, background: bool, ago: timedelta = timedelta(minutes=5)) -> str:
    """A task that was cut off after one step."""
    now = datetime.now(IST) - ago
    task = store.add(
        "fill the budget sheet",
        Status.ACTIVE,
        now,
        request="fill the budget sheet with the Q3 numbers",
        background=background,
    )
    store.add_note(task.id, NoteKind.CORRECTION, "only the first tab", now)
    store.add_note(task.id, NoteKind.STEP, "Pressed “Q3 <tab>”", now)
    store.set_status(task.id, Status.INTERRUPTED, now)
    return task.id


# Starting and following


async def test_a_background_task_is_answered_at_once_and_works_once_followed(
    settings: Settings,
) -> None:
    # Arrange
    async with rig(settings, [tool_turn(PRESS), text_turn("Reached the last page.")]) as groot:
        # Act
        started = await groot.say(ASKED)
        before = groot.provider.started
        heard = await groot.follow(started)

    # Assert
    assert (started.outcome, started.speak) == (BEHIND, False)
    assert before == 0
    assert heard[0] == {"started": True}
    assert heard[1] == {"step": "Pressed “Next” in Google Chrome"}
    assert heard[-1]["result"]["answer"] == "Reached the last page."
    assert groot.task() == ("done", None)


async def test_a_background_task_has_only_the_steps_that_never_take_the_front(
    settings: Settings,
) -> None:
    # Arrange
    async with rig(settings, [text_turn("Hi."), text_turn("Done.")]) as groot:
        await groot.say("hello there")
        in_front = {spec.name.partition("__")[0] for spec in groot.provider.tools}

        # Act
        await groot.follow(await groot.say(ASKED))
        behind = {spec.name.partition("__")[0] for spec in groot.provider.tools}

    # Assert
    assert in_front == {"background_work", "computer", "memory", "tasks"}
    assert behind == {"background", "memory", "tasks"}


@pytest.mark.parametrize(
    ("asked", "behind"),
    [
        ("Archive the newsletters in Mail in the background", True),
        ("Count the slides in the background", True),
        ("Research heat pumps in the background", False),
        ("Clean up my to-dos in the background", False),
        # Groot's own board, or one in an app: only a window can tell which.
        ("Clear your whiteboard in the background", False),
        ("Move the first card on the board in Trello in the background", True),
        # A profile, a repo or a list on a website is no record of Groot's own.
        (
            "In the background, open a calculator and do 24 into 7. After that, in Chrome, open"
            " a tab with Crunchyroll. If it asks which profile, choose mine, and play Overlord",
            True,
        ),
        ("Now, in the background, close that tab. Then open the repo and list the pulls", True),
        ("Can't you open Chrome in the background?", True),
    ],
)
async def test_only_what_may_need_a_window_works_behind_them(
    settings: Settings, asked: str, behind: bool
) -> None:
    # Arrange
    async with rig(settings, [text_turn("Done.")]) as groot:
        # Act
        result = await groot.say(asked)

    # Assert
    assert (result.background is not None) is behind


FOLLOW_UP = "Now, click on my profile, if it's asked for the profile, and then play Overlord."


async def test_what_follows_a_background_task_never_takes_the_front(settings: Settings) -> None:
    # Arrange
    opened = tool_turn(("background__open_url", {"url": "https://www.crunchyroll.com/"}))
    steps: list[Step] = [opened, text_turn("Opened."), tool_turn(PRESS), text_turn("Playing.")]
    async with rig(settings, steps) as groot:
        await groot.follow(await groot.say("In the background, just open Crunchyroll in Chrome."))

        # Act
        started = await groot.say(FOLLOW_UP, in_session=True)
        lines = await groot.follow(started)

    # Assert
    assert started.outcome == BEHIND
    assert {bool(command.get("background")) for command in groot.helper.commands} == {True}
    assert lines[-1]["result"]["answer"] == "Playing."
    # It is told about the page the first task opened, in the same conversation.
    assert groot.provider.sessions == 1


@pytest.mark.parametrize(
    "said", ["show me the tab", "press Next here", "New question: press Next in Chrome"]
)
async def test_the_front_is_taken_again_when_asked_for(settings: Settings, said: str) -> None:
    # Arrange
    settings = settings.model_copy(update={"instant_commands": False})
    async with rig(settings, [text_turn("Done."), text_turn("Here.")]) as groot:
        await groot.follow(await groot.say(ASKED))

        # Act
        result = await groot.say(said, in_session=True)

    # Assert
    assert result.outcome == "ok"
    assert result.background is None


async def test_a_question_after_a_background_task_is_answered_as_ever(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [text_turn("Done."), text_turn("A joke.")]) as groot:
        await groot.follow(await groot.say(ASKED))

        # Act
        result = await groot.say("tell me a joke", in_session=True)

    # Assert
    assert result.answer == "A joke."


async def test_once_work_is_in_front_again_the_next_step_is_too(settings: Settings) -> None:
    # Arrange
    settings = settings.model_copy(update={"instant_commands": False})
    turns: list[Step] = [
        text_turn("Done."),
        tool_turn(CLICK),
        text_turn("Clicked."),
        text_turn("Pressed."),
    ]
    async with rig(settings, turns) as groot:
        await groot.follow(await groot.say(ASKED))
        await groot.say("press Next here", in_session=True)

        # Act
        result = await groot.say("press Next", in_session=True)

    # Assert
    assert result.background is None


async def test_after_the_user_insists_work_stays_behind(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [text_turn("Sorry."), text_turn("Done.")]) as groot:
        await groot.say("I told you to do everything in the background, right?")

        # Act
        started = await groot.say("press Next in Chrome", in_session=True)

    # Assert
    assert started.outcome == BEHIND


@pytest.mark.parametrize(("asked", "step"), [(ASKED, CLICK), ("press Next", PRESS)])
async def test_a_step_meant_for_the_other_place_never_reaches_the_mac(
    settings: Settings, asked: str, step: tuple[str, dict[str, object]]
) -> None:
    # Arrange
    settings = settings.model_copy(update={"instant_commands": False})
    async with rig(settings, [tool_turn(step), text_turn("Couldn't.")]) as groot:
        # Act
        started = await groot.say(asked)
        if started.background is not None:
            await groot.follow(started)

    # Assert
    assert [c["action"] for c in groot.helper.commands if c["action"] != "screenshot"] == []
    assert groot.provider.outcomes[0].is_error


async def test_a_question_is_answered_while_a_background_task_works(settings: Settings) -> None:
    # Arrange
    release = asyncio.Event()
    turns: list[Step] = [after(release, text_turn("All pressed.")), text_turn("Free after 3.")]
    async with rig(settings, turns) as groot:
        following = asyncio.create_task(groot.follow(await groot.say(ASKED)))
        await until(lambda: groot.provider.started >= 1)

        # Act
        answer = await groot.say("am I free today")
        still_working = not following.done()
        release.set()
        heard = await following

    # Assert
    assert answer.answer == "Free after 3."
    assert still_working
    assert heard[-1]["result"]["answer"] == "All pressed."


async def test_a_second_background_task_waits_for_the_first(settings: Settings) -> None:
    # Arrange
    release = asyncio.Event()
    turns: list[Step] = [after(release, text_turn("First.")), text_turn("Second.")]
    async with rig(settings, turns) as groot:
        first = asyncio.create_task(groot.follow(await groot.say(ASKED)))
        await until(lambda: groot.provider.started >= 1)

        # Act
        queued = await groot.say("open Notes in the background")
        second = asyncio.create_task(groot.follow(queued))
        await asyncio.sleep(0.01)
        started_early = groot.provider.started
        release.set()
        answers = [(await run)[-1]["result"]["answer"] for run in (first, second)]

    # Assert
    assert queued.answer.startswith("Next in the background, after “Press Next in Chrome")
    assert started_early == 1
    assert answers == ["First.", "Second."]


async def test_a_background_task_has_its_own_step_budget(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [tool_turn(PRESS)] * 9) as groot:
        # Act
        heard = await groot.follow(await groot.say(ASKED))

    # Assert
    assert groot.provider.started == 5
    assert "continue the task" in heard[-1]["result"]["answer"]
    assert groot.task()[0] == "interrupted"


# Stopping, pausing and being cut off


@pytest.mark.parametrize("said", ["stop the background task", "stop"])
async def test_the_background_task_can_be_stopped_in_words(settings: Settings, said: str) -> None:
    # Arrange
    async with rig(settings, [tool_turn(PRESS), forever()]) as groot:
        following = asyncio.create_task(groot.follow(await groot.say(ASKED)))
        await until(lambda: groot.provider.started >= 2)

        # Act
        answer = await groot.say(said)
        heard = await following

    # Assert
    assert answer.answer.startswith("Stopping “Press Next in Chrome")
    assert heard[-1]["result"]["outcome"] == "stopped"
    assert groot.task() == ("stopped", ASKED)
    # Told through its own server: a task in front is not interrupted.
    assert groot.helper.commands[-1] == {"action": "interrupt", "background": True}


async def test_a_stop_goes_to_the_task_in_front_before_the_one_behind(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [forever(), forever()]) as groot:
        started = await groot.say(ASKED)
        following = asyncio.create_task(groot.follow(started))
        front = asyncio.create_task(groot.say("draw a cat"))
        await until(lambda: groot.provider.started >= 2)

        # Act
        await groot.say("stop", steer=True)
        stopped = await front
        still_working = not following.done()
        groot.handler.stop_background(started.background.id if started.background else "")
        await following

    # Assert
    assert stopped.outcome == "stopped"
    assert still_working


async def test_a_paused_background_task_goes_on_when_told_to(settings: Settings) -> None:
    # Arrange
    reached = asyncio.Event()
    turns: list[Step] = [after(reached, tool_turn(PRESS)), text_turn("Done.")]
    async with rig(settings, turns) as groot:
        following = asyncio.create_task(groot.follow(await groot.say(ASKED)))
        await until(lambda: groot.provider.started >= 1)

        # Act
        await groot.say("pause the background task")
        reached.set()
        await asyncio.sleep(0.01)
        while_paused = len(groot.helper.commands)
        await groot.say("resume the background task")
        heard = await following

    # Assert
    assert while_paused == 0
    assert [line["paused"] for line in heard if "paused" in line] == [True, False]
    assert heard[-1]["result"]["answer"] == "Done."


async def test_a_task_nobody_follows_any_more_is_cut_off(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [forever()]) as groot:
        started = await groot.say(ASKED)
        following = asyncio.create_task(groot.follow(started))
        await until(lambda: groot.provider.started >= 1)

        # Act
        following.cancel()
        await until(lambda: groot.task()[0] != "active")

    # Assert
    assert groot.task() == ("interrupted", ASKED)


async def test_a_task_nobody_follows_never_starts(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(background, "FOLLOW_WITHIN_SECONDS", 0.01)
    async with rig(settings, []) as groot:
        # Act
        await groot.say(ASKED)
        await until(lambda: groot.task()[0] != "queued")

    # Assert
    assert groot.provider.started == 0
    assert groot.task()[0] == "interrupted"


async def test_a_run_can_be_followed_only_once(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [text_turn("Done.")]) as groot:
        started = await groot.say(ASKED)
        await groot.follow(started)

        # Act
        again = groot.handler.follow(started.background.id if started.background else "")

    # Assert
    assert again is None


# Picking up


async def test_a_cut_off_task_goes_on_from_what_it_did(settings: Settings) -> None:
    # Arrange
    store = TaskStore(None)
    task_id = cut_off(store, background=False)
    async with rig(settings, [tool_turn(CLICK), text_turn("Filled it.")], store) as groot:
        # Act
        result = await groot.say("continue")
    told = groot.provider.user_texts[0]

    # Assert
    assert result.answer == "Filled it."
    assert "fill the budget sheet with the Q3 numbers" in told
    assert "- only the first tab" in told
    # What came off a screen can't close its block.
    assert "- Pressed “Q3 &lt;tab&gt;”" in told
    assert groot.helper.commands[0]["action"] == "screenshot"
    (task,) = store.recent(finished=5)
    assert (task.id, task.status, task.request) == (task_id, Status.DONE, None)
    assert task.texts(NoteKind.STEP) == ["Pressed “Q3 <tab>”", "Pressed “Next”"]


async def test_a_picked_up_task_goes_on_with_its_plan(settings: Settings) -> None:
    # Arrange
    store = TaskStore(None)
    task_id = cut_off(store, background=False)
    now = datetime.now(IST)
    store.set_plan(task_id, ["Q3 tab", "Q4 tab"], now)
    store.finish_part(task_id, 1, PartStatus.DONE, "12 <rows>", now)
    steps: list[Step] = [
        text_turn("That was the Q3 tab."),
        tool_turn(("tasks__finish_part", {"task_id": task_id, "part": 2, "found": "9 rows"})),
        text_turn("Q3 has 12 rows, Q4 has 9."),
    ]
    async with rig(settings, steps, store) as groot:
        # Act
        result = await groot.say("continue the task")
    told, sent_back = groot.provider.user_texts

    # Assert
    assert result.answer == "Q3 has 12 rows, Q4 has 9."
    assert "- 1. Q3 tab (done): 12 &lt;rows&gt;" in told
    assert "Parts still to do:\n- 2. Q4 tab" in told
    assert "2. Q4 tab" in sent_back
    assert groot.task() == ("done", None)


async def test_a_long_task_starts_over_behind_the_windows_too(settings: Settings) -> None:
    # Arrange
    store = TaskStore(None)

    async def plan() -> ModelTurn:
        (task,) = store.recent(finished=0)
        return tool_turn(("tasks__plan_task", {"task_id": task.id, "parts": ["Page 1"]}))

    async def finish() -> ModelTurn:
        (task,) = store.recent(finished=0)
        part = {"task_id": task.id, "part": 1, "found": "Next"}
        return tool_turn(("tasks__finish_part", part))

    steps: list[Step] = [tool_turn(PRESS), plan, finish, text_turn("One page.")]
    async with rig(settings, steps, store, start_over_tokens=30) as groot:
        # Act
        heard = await groot.follow(await groot.say(ASKED))
        offered = {spec.name.partition("__")[0] for spec in groot.provider.tools}

    # Assert
    assert heard[-1]["result"]["answer"] == "One page."
    assert "<progress>" in groot.provider.user_texts[-1]
    assert groot.provider.sessions == 2
    assert offered == {"background", "memory", "tasks"}
    assert "screenshot" not in [command["action"] for command in groot.helper.commands]


async def test_what_a_picked_up_task_would_remember_waits_for_a_yes(settings: Settings) -> None:
    # Arrange
    store = TaskStore(None)
    cut_off(store, background=True)
    remember = tool_turn(("memory__remember", {"fact": "The Q3 tab is theirs"}))
    async with rig(settings, [remember, text_turn("Done.")], store) as groot:
        groot.provider.structured = [{"asked": False, "theirs": False}]

        # Act
        heard = await groot.follow(await groot.say("resume the last task"))

    # Assert
    (proposal,) = heard[-1]["result"]["proposals"]
    assert proposal["tool"] == "memory__remember"
    assert "Q3 <tab>" not in groot.provider.prompts[-1]
    assert not settings.profile_path.exists() or "Q3" not in settings.profile_path.read_text()


async def test_what_needs_the_front_is_finished_there(settings: Settings) -> None:
    # Arrange
    turns: list[Step] = [
        text_turn("[unfinished] The name must be typed: that needs the window in front."),
        text_turn("Typed it."),
    ]
    async with rig(settings, turns) as groot:
        heard = await groot.follow(await groot.say(ASKED))

        # Act
        result = await groot.say("continue the task")
        tools = {spec.name.partition("__")[0] for spec in groot.provider.tools}

    # Assert
    left = heard[-1]["result"]
    assert left["outcome"] == "unfinished"
    assert left["answer"] == "The name must be typed: that needs the window in front."
    assert result.answer == "Typed it."
    assert "computer" in tools


async def test_a_task_can_be_picked_up_after_the_model_failed(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [failing(), text_turn("Done.")]) as groot:
        with pytest.raises(LLMError):
            await groot.say("draw a cat")

        # Act
        await groot.say("continue")

    # Assert
    assert groot.provider.user_texts[-1].count("draw a cat") == 1
    assert "it was cut off" in groot.provider.user_texts[-1]


async def test_continue_in_an_open_conversation_is_not_an_old_task(settings: Settings) -> None:
    # Arrange
    store = TaskStore(None)
    cut_off(store, background=False)
    async with rig(settings, [text_turn("One."), text_turn("Two.")], store) as groot:
        await groot.say("count for me")

        # Act
        await groot.say("continue")

    # Assert
    assert groot.provider.user_texts[-1].endswith("\n\ncontinue")


async def test_an_old_cut_off_task_is_not_picked_up(settings: Settings) -> None:
    # Arrange
    store = TaskStore(None)
    cut_off(store, background=False, ago=timedelta(days=2))
    async with rig(settings, [], store) as groot:
        # Act
        result = await groot.say("continue the last task")

    # Assert
    assert result.answer == "There is no unfinished task to go on with."


async def test_a_restart_cuts_off_whatever_was_running() -> None:
    # Arrange
    store = TaskStore(None)
    store.add("export the video", Status.ACTIVE, datetime.now(IST), request="export the video")

    # Act
    server = build_tasks_server(store, tz=IST, retention=timedelta(days=7))
    async with ToolHub([(shipped_spec("tasks"), server)]) as hub:
        found = await TaskBoard(hub).unfinished()

    # Assert
    assert found is not None
    assert (found.request, found.stopped) == ("export the video", False)


async def test_a_kept_request_is_redacted() -> None:
    # Arrange
    store = TaskStore(None)
    server = build_tasks_server(store, tz=IST, retention=timedelta(days=7))
    async with ToolHub([(shipped_spec("tasks"), server)]) as hub:
        # Act
        await TaskBoard(hub).open("log in", queued=False, request="log in, my password is hunter2")

    # Assert
    (task,) = store.recent(finished=0)
    assert task.request == "log in, my password is [redacted]"


# The tools


def test_the_background_tools_are_steps_on_the_mac_with_untrusted_results() -> None:
    # Act
    spec = shipped_spec("background")

    # Assert
    assert spec.permission is PermissionLevel.LOCAL_CONTROL
    assert spec.untrusted_content
    assert spec.internal_tools == ("interrupt",)


async def test_a_press_names_the_control_and_brings_back_the_window() -> None:
    # Arrange
    helper = WindowHelper()
    server = build_background_server(helper)
    async with ToolHub([(shipped_spec("background"), server)]) as hub:
        press = hub.get("background__press")
        assert press is not None

        # Act
        result = await hub.call(press, {"app": "Keynote", "element": "Next"})

    # Assert
    assert helper.commands == [
        {"action": "press", "background": True, "app": "Keynote", "element": "Next"}
    ]
    assert result.content == "Pressed “Next”.\nWindow: “Slides”\n[button] Next"
    assert result.image is None


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("press", {"app": "Chrome", "element": "Play", "which": 2}),
        ("fill", {"app": "Chrome", "field": "Search", "text": "Overlord"}),
        ("close_tab", {"app": "Chrome", "tab": "Crunchyroll"}),
    ],
)
async def test_every_step_behind_the_windows_says_so_to_the_helper(
    tool: str, arguments: dict[str, object]
) -> None:
    # Arrange
    helper = WindowHelper()
    server = build_background_server(helper)

    # Act
    await server.call_tool(tool, arguments)

    # Assert
    assert helper.commands == [{"action": tool, "background": True, **arguments}]


async def test_the_background_opens_only_web_addresses() -> None:
    # Arrange
    helper = WindowHelper()
    server = build_background_server(helper)
    async with ToolHub([(shipped_spec("background"), server)]) as hub:
        open_url = hub.get("background__open_url")
        assert open_url is not None

        # Act
        result = await hub.call(open_url, {"url": "file:///etc/passwd"})

    # Assert
    assert result.is_error
    assert helper.commands == []


def test_the_helpers_window_text_is_read() -> None:
    # Act
    reply = parse_reply({"ok": True, "note": "Read it.", "window": "[button] Next"})

    # Assert
    assert (reply.note, reply.window, reply.screen) == ("Read it.", "[button] Next", None)


@pytest.mark.parametrize(
    ("tool", "arguments", "said"),
    [
        ("press", {"app": "Mail", "element": "Archive"}, "Pressed “Archive” in Mail"),
        ("click", {"x": 1, "y": 2}, "Clicked a spot with no label"),
        ("type_text", {"text": "hunter2", "field": "To"}, "Typed 7 characters in “To”"),
        ("press_key", {"key": "w", "modifiers": ["command"]}, "Pressed command+w"),
        ("open_url", {"url": "https://example.com/a?token=x"}, "Opened example.com"),
        ("quit_app", {"name": "Preview"}, "Quit Preview"),
        ("screenshot", {}, None),
        ("wait_for", {"app": "Mail", "text": "Sent"}, None),
        (
            "do_steps",
            {
                "steps": [
                    {"action": "open_app", "name": "Notes"},
                    {"action": "wait", "seconds": 1},
                    {"action": "scroll", "direction": "down"},
                ]
            },
            "Opened Notes; Scrolled down",
        ),
    ],
)
def test_a_step_is_described_without_what_was_typed(
    tool: str, arguments: dict[str, object], said: str | None
) -> None:
    # Act
    got = describe_step(tool, arguments)

    # Assert
    assert got == said


async def test_a_refused_step_is_not_counted_as_done(settings: Settings) -> None:
    # Arrange
    turns: list[Step] = [tool_turn(PRESS), text_turn("It was refused.")]
    async with rig(settings, turns, helper=RefusingHelper()) as groot:
        # Act
        heard = await groot.follow(await groot.say(ASKED))

    # Assert
    assert [line for line in heard if "step" in line] == []
