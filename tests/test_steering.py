"""Talking over a task: stop, pause, correct and queue while it runs."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer

from groot.agent.loop import AgentLoop, Outcome
from groot.agent.steering import Steering
from groot.config import Effort, Settings
from groot.core.events import UserMessage
from groot.core.handler import EventHandler
from groot.core.tasks import TaskBoard
from groot.llm.base import LLMSession, ModelTurn, TextSink, ToolOutcome, ToolSpec
from groot.servers.computer.helper import HelperReply
from groot.servers.computer.server import build_server as build_computer_server
from groot.servers.tasks.server import build_server as build_tasks_server
from groot.servers.tasks.store import TaskStore
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.request_log import RequestLog
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from groot.tools.registry import ServerSpec
from tests.conftest import IST, FakeHelper, ScriptedProvider, shipped_spec, text_turn, tool_turn

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 22, 10, 0, tzinfo=IST)
CLICK: tuple[str, dict[str, object]] = ("computer__click", {"x": 10, "y": 20})

# A turn, or a function run when the model is asked that returns one; it may
# wait, as a slow model does.
type Step = ModelTurn | Callable[[], Any]


class SlowSession(LLMSession):
    def __init__(self, provider: "SlowProvider") -> None:
        self._provider = provider

    def add_user_text(self, text: str, image: Any = None) -> None:
        self._provider.user_texts.append(text)

    def add_tool_outcomes(self, outcomes: Sequence[ToolOutcome]) -> None:
        self._provider.outcomes.extend(outcomes)

    async def complete(self, on_text: TextSink | None = None) -> ModelTurn:
        self._provider.started += 1
        step = self._provider.steps.pop(0)
        turn: ModelTurn = step if isinstance(step, ModelTurn) else await step()
        if on_text is not None and (self._provider.says_as_it_goes or not turn.tool_calls):
            on_text(turn.text)
        return turn


class SlowProvider(ScriptedProvider):
    """A model whose turns can wait, so the user can talk over it."""

    def __init__(self, settings: Settings, steps: list[Step]) -> None:
        super().__init__(settings, [])
        self.steps = steps
        self.started = 0  # model calls begun
        self.says_as_it_goes = False  # also streams what it says before a tool call
        self.sessions = 0  # conversations opened

    def open_session(
        self, *, system: str, tools: Sequence[ToolSpec], effort: Effort | None = None
    ) -> LLMSession:
        self.tools = list(tools)
        self.sessions += 1
        return SlowSession(self)


def forever() -> Callable[[], Any]:
    async def wait() -> ModelTurn:
        await asyncio.sleep(60)
        raise AssertionError("the call should have been cancelled")

    return wait


def after(event: asyncio.Event, turn: ModelTurn) -> Callable[[], Any]:
    async def wait() -> ModelTurn:
        await event.wait()
        return turn

    return wait


class TimedHelper(FakeHelper):
    """A helper that reports where its time went, as the real one does."""

    async def send(self, command: dict[str, Any]) -> HelperReply:
        reply = await super().send(command)
        return HelperReply(reply.note, reply.screen, {"act": 5, "settle": 30, "capture": 10})


@dataclass
class Rig:
    loop: AgentLoop
    provider: SlowProvider
    helper: FakeHelper
    handler: EventHandler
    store: TaskStore

    async def say(self, text: str, *, steer: bool = False, can_control: bool = True) -> Any:
        return await self.handler.handle(
            UserMessage(text=text, client="voice", can_control=can_control, steer=steer)
        )


@asynccontextmanager
async def rig(
    settings: Settings, steps: list[Step], extra: list[tuple[ServerSpec, MCPServer]] | None = None
) -> AsyncIterator[Rig]:
    # Steering needs an active model turn, even for an ordinary open command.
    settings = settings.model_copy(update={"instant_commands": False})
    helper = TimedHelper()
    store = TaskStore(None)
    provider = SlowProvider(settings, steps)
    servers = [
        (shipped_spec("computer"), build_computer_server(helper)),
        (
            shipped_spec("tasks"),
            build_tasks_server(store, tz=IST, retention=timedelta(days=7)),
        ),
        *(extra or []),
    ]
    async with ToolHub(servers) as hub:
        conn = connect(None)
        loop = AgentLoop(
            provider, hub, ActionStore(conn), writes=WriteLog(conn), max_rounds=4, control_rounds=10
        )
        handler = EventHandler(settings, loop, RequestLog(conn), {}, TaskBoard(hub))
        yield Rig(loop, provider, helper, handler, store)


async def soon() -> None:
    """Lets the run reach its next await."""
    for _ in range(20):
        await asyncio.sleep(0)


async def until(check: Callable[[], bool]) -> None:
    """Waits for the run to get somewhere, however slow the machine."""
    for _ in range(5000):
        if check():
            return
        await asyncio.sleep(0.001)
    raise AssertionError("the run never got there")


async def thinking(r: "Rig", calls: int = 1) -> None:
    """Waits until the model's `calls`-th turn is under way."""
    await until(lambda: r.provider.started >= calls)


async def test_a_stop_cancels_the_model_call_at_once(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [tool_turn(CLICK), forever()]) as r:
        steering = Steering()
        running = asyncio.ensure_future(
            r.loop.run(
                "open it",
                r.loop.start(""),
                now=NOW,
                request_id="r1",
                can_control=True,
                steering=steering,
            )
        )
        await thinking(r, 2)
        started = time.monotonic()

        # Act
        steering.stop()
        run = await running

    # Assert
    assert time.monotonic() - started < 0.5
    assert run.outcome is Outcome.STOPPED
    assert run.answer == "Stopped."
    assert not run.speak
    # The helper ends the step under way and lets go of anything held.
    assert r.helper.commands[-1] == {"action": "interrupt", "observe": False}


async def test_a_correction_reaches_the_model_as_the_users_own_words(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [forever(), text_turn("Opened the second one.")]) as r:
        steering = Steering()
        running = asyncio.ensure_future(
            r.loop.run(
                "open the first link",
                r.loop.start(""),
                now=NOW,
                request_id="r1",
                can_control=True,
                steering=steering,
            )
        )
        await thinking(r)

        # Act
        steering.correct("no, the second one")
        run = await running

    # Assert
    assert run.outcome is Outcome.OK
    assert run.answer == "Opened the second one."
    assert (
        "While you were working, the user said:\n- no, the second one" in r.provider.user_texts[-1]
    )


async def test_a_step_planned_before_a_pause_is_not_run_and_the_model_looks_again(
    settings: Settings,
) -> None:
    # Arrange
    steering = Steering()

    async def pause_then_click() -> ModelTurn:
        steering.pause()
        asyncio.get_running_loop().call_later(0.05, steering.resume)
        return tool_turn(CLICK)

    async with rig(settings, [pause_then_click, text_turn("Done.")]) as r:
        # Act
        run = await r.loop.run(
            "click it",
            r.loop.start(""),
            now=NOW,
            request_id="r1",
            can_control=True,
            steering=steering,
        )

    # Assert
    assert run.answer == "Done."
    assert not any(c["action"] == "click" for c in r.helper.commands)
    assert "paused the task here and has now resumed" in r.provider.outcomes[0].content
    assert "paused" in run.timings.stages


async def test_independent_reads_in_one_turn_run_together(settings: Settings) -> None:
    # Arrange
    slow = MCPServer("slow")

    @slow.tool()
    async def look(n: int) -> str:
        await asyncio.sleep(0.2)
        return f"seen {n}"

    calls: list[tuple[str, dict[str, object]]] = [("slow__look", {"n": n}) for n in range(3)]
    extra = [(ServerSpec(name="slow", command="x"), slow)]
    async with rig(settings, [tool_turn(*calls), text_turn("All seen.")], extra) as r:
        started = time.monotonic()

        # Act
        run = await r.loop.run("look", r.loop.start(""), now=NOW, request_id="r1")

    # Assert
    assert time.monotonic() - started < 0.45
    assert [o.content for o in r.provider.outcomes] == ["seen 0", "seen 1", "seen 2"]
    assert run.answer == "All seen."


async def test_the_helpers_own_time_gets_its_own_stages(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [tool_turn(CLICK), text_turn("Clicked.")]) as r:
        # Act
        run = await r.loop.run(
            "click", r.loop.start(""), now=NOW, request_id="r1", can_control=True
        )

    # Assert
    stages = run.timings.as_ms()
    assert stages["helper:settle"] == 30
    assert stages["helper:capture"] == 10
    assert stages["helper:act"] == 5
    assert "tool:computer__click" in stages


async def test_saying_stop_to_a_running_task_ends_it_quietly(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [tool_turn(CLICK), forever()]) as r:
        task = asyncio.ensure_future(r.say("open youtube"))
        await thinking(r, 2)

        # Act
        steer = await r.say("stop", steer=True)
        result = await task

    # Assert
    assert steer.outcome == "steered"
    assert not steer.speak
    assert result.outcome == "stopped"
    assert [t.status.value for t in r.store.recent(finished=5)] == ["stopped"]


async def test_background_speech_said_to_a_task_is_ignored(settings: Settings) -> None:
    # Arrange
    gate = asyncio.Event()
    async with rig(settings, [after(gate, text_turn("Done."))]) as r:
        task = asyncio.ensure_future(r.say("open notes"))
        await thinking(r)

        # Act
        steer = await r.say("um okay", steer=True)
        gate.set()
        result = await task

    # Assert
    assert steer.outcome == "ignored"
    assert result.answer == "Done."
    assert all("While you were working" not in t for t in r.provider.user_texts)


async def test_something_for_afterwards_runs_once_the_task_is_done(settings: Settings) -> None:
    # Arrange
    gate = asyncio.Event()
    steps: list[Step] = [after(gate, text_turn("Opened Notes.")), text_turn("Calendar open.")]
    async with rig(settings, steps) as r:
        task = asyncio.ensure_future(r.say("open notes"))
        await thinking(r)

        # Act
        queued = await r.say("then open my calendar", steer=True)
        await soon()
        gate.set()
        result = await task

    # Assert
    assert queued.outcome == "queued"
    assert queued.answer == "Next: open my calendar"
    assert result.answer == "Opened Notes.\nCalendar open."
    assert "open my calendar" in r.provider.user_texts[-1]
    titles = {t.title: t.status.value for t in r.store.recent(finished=5)}
    assert titles == {"open notes": "done", "open my calendar": "done"}


async def test_a_queued_task_slow_to_reach_the_board_is_still_closed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    gate = asyncio.Event()
    steps: list[Step] = [after(gate, text_turn("Opened Notes.")), text_turn("Calendar open.")]
    open_task = TaskBoard.open

    async def slowly(self: TaskBoard, title: str, *, queued: bool, **more: Any) -> str | None:
        if queued:
            await asyncio.sleep(0.1)
        return await open_task(self, title, queued=queued, **more)

    monkeypatch.setattr(TaskBoard, "open", slowly)
    async with rig(settings, steps) as r:
        task = asyncio.ensure_future(r.say("open notes"))
        await thinking(r)

        # Act
        await r.say("then open my calendar", steer=True)
        gate.set()
        await task
        await asyncio.sleep(0.15)

    # Assert
    titles = {t.title: t.status.value for t in r.store.recent(finished=5)}
    assert titles == {"open notes": "done", "open my calendar": "done"}


async def test_replies_wait_for_each_other_when_something_is_queued(settings: Settings) -> None:
    """Speaking the first would close the microphone the second is steered with."""
    # Arrange
    gate = asyncio.Event()
    said: list[str] = []
    steps: list[Step] = [after(gate, text_turn("Opened Notes.")), text_turn("Calendar open.")]
    async with rig(settings, steps) as r:
        event = UserMessage(text="open notes", client="voice", can_control=True)
        task = asyncio.ensure_future(r.handler.handle(event, say=said.append))
        await thinking(r)

        # Act
        await r.say("then open my calendar", steer=True)
        gate.set()
        result = await task

    # Assert
    assert said == []
    assert not result.streamed
    assert result.answer == "Opened Notes.\nCalendar open."


async def test_a_second_task_on_the_mac_waits_its_turn(settings: Settings) -> None:
    # Arrange
    gate = asyncio.Event()
    steps: list[Step] = [after(gate, text_turn("First.")), text_turn("Second.")]
    async with rig(settings, steps) as r:
        first = asyncio.ensure_future(r.say("open notes"))
        await thinking(r)
        second = asyncio.ensure_future(r.say("open mail and archive the newsletter"))
        await until(lambda: len(r.store.recent(finished=5)) == 2)
        statuses = {t.title: t.status.value for t in r.store.recent(finished=5)}

        # Act
        gate.set()
        answers = [(await first).answer, (await second).answer]

    # Assert
    assert statuses == {"open notes": "active", "open mail and archive the newsletter": "queued"}
    assert answers == ["First.", "Second."]


async def test_a_correction_is_recorded_with_its_task(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [forever(), text_turn("Made it blue.")]) as r:
        task = asyncio.ensure_future(r.say("make the title red"))
        await thinking(r)

        # Act
        await r.say("actually make it blue", steer=True)
        result = await task
        await soon()

    # Assert
    assert result.answer == "Made it blue."
    (recorded,) = r.store.recent(finished=5)
    assert [(n.kind.value, n.text) for n in recorded.notes] == [
        ("correction", "actually make it blue")
    ]


async def test_a_steer_that_arrives_after_its_task_ended_starts_nothing(
    settings: Settings,
) -> None:
    # Arrange
    async with rig(settings, [text_turn("Unused.")]) as r:
        # Act
        result = await r.say("also mute the tab", steer=True)

    # Assert
    assert result.outcome == "ignored"
    assert r.provider.steps == [text_turn("Unused.")]


async def test_a_stopped_task_is_remembered_by_the_next_request(settings: Settings) -> None:
    # Arrange
    steps: list[Step] = [tool_turn(CLICK), forever(), text_turn("Closed them.")]
    async with rig(settings, steps) as r:
        task = asyncio.ensure_future(r.say("open youtube"))
        await thinking(r, 2)
        await r.say("stop", steer=True)
        await task

        # Act
        result = await r.say("close the other tabs")

    # Assert
    assert result.answer == "Closed them."
    assert r.provider.sessions == 1
    assert "stopped you while you were doing “open youtube”" in r.provider.user_texts[-1]


class WaitingHelper(TimedHelper):
    """A helper whose wait step lasts until it is interrupted."""

    def __init__(self) -> None:
        super().__init__()
        self.interrupted = asyncio.Event()
        self.waiting = False

    async def send(self, command: dict[str, Any]) -> HelperReply:
        if command["action"] == "wait":
            self.waiting = True
            await self.interrupted.wait()
        if command["action"] == "interrupt":
            self.interrupted.set()
        return await super().send(command)


async def test_a_stop_does_not_wait_for_a_long_step_to_end(settings: Settings) -> None:
    # Arrange
    helper = WaitingHelper()
    provider = SlowProvider(settings, [tool_turn(("computer__wait", {"seconds": 60}))])
    async with ToolHub([(shipped_spec("computer"), build_computer_server(helper))]) as hub:
        conn = connect(None)
        loop = AgentLoop(provider, hub, ActionStore(conn), writes=WriteLog(conn), max_rounds=4)
        steering = Steering()
        running = asyncio.ensure_future(
            loop.run(
                "wait a minute then click",
                loop.start(""),
                now=NOW,
                request_id="r1",
                can_control=True,
                steering=steering,
            )
        )
        await until(lambda: helper.waiting)
        started = time.monotonic()

        # Act
        steering.stop()
        run = await running

    # Assert
    assert time.monotonic() - started < 0.5
    assert run.outcome is Outcome.STOPPED
    assert helper.interrupted.is_set()


async def test_a_steer_goes_to_the_task_on_the_mac_not_a_typed_question(
    settings: Settings,
) -> None:
    # Arrange
    steps: list[Step] = [tool_turn(CLICK), forever(), forever()]
    async with rig(settings, steps) as r:
        mac = asyncio.ensure_future(r.say("open youtube"))
        await thinking(r, 2)
        typed = asyncio.ensure_future(r.say("what is the weather", can_control=False))
        await thinking(r, 3)

        # Act
        await r.say("stop", steer=True)
        stopped = await mac
        typed.cancel()

    # Assert
    assert stopped.outcome == "stopped"
    assert not typed.done() or typed.cancelled()


async def test_a_typed_question_that_sounds_like_a_correction_is_asked(
    settings: Settings,
) -> None:
    # Arrange
    gate = asyncio.Event()
    steps: list[Step] = [after(gate, text_turn("Opened Notes.")), text_turn("Nothing on today.")]
    async with rig(settings, steps) as r:
        mac = asyncio.ensure_future(r.say("open notes"))
        await thinking(r)

        # Act
        typed = asyncio.ensure_future(
            r.say("Actually, what's on my calendar today?", can_control=False)
        )
        await thinking(r, 2)
        gate.set()
        results = [await mac, await typed]

    # Assert
    assert [result.outcome for result in results] == ["ok", "ok"]
    assert "what's on my calendar" in r.provider.user_texts[-1]


async def test_a_stop_before_a_queued_request_cancels_it_too(settings: Settings) -> None:
    # Arrange
    steps: list[Step] = [forever(), text_turn("Calendar open.")]
    async with rig(settings, steps) as r:
        task = asyncio.ensure_future(r.say("open notes"))
        await thinking(r)
        await r.say("then open my calendar", steer=True)

        # Act
        await r.say("stop", steer=True)
        result = await task

    # Assert
    assert result.outcome == "stopped"
    assert all("open my calendar" not in text for text in r.provider.user_texts)


async def test_a_correction_during_the_last_step_keeps_the_task_going(settings: Settings) -> None:
    # Arrange
    steering = Steering()

    class Corrected(FakeHelper):
        async def send(self, command: dict[str, Any]) -> HelperReply:
            steering.correct("no, the other one")
            return await super().send(command)

    done = ("computer__click", {"x": 10, "y": 20, "done": "Playing it."})
    provider = ScriptedProvider(settings, [tool_turn(done), text_turn("[quiet] Playing that.")])

    # Act
    async with ToolHub([(shipped_spec("computer"), build_computer_server(Corrected()))]) as hub:
        conn = connect(None)
        loop = AgentLoop(provider, hub, ActionStore(conn), writes=WriteLog(conn), max_rounds=4)
        result = await loop.run(
            "play it", loop.start(""), now=NOW, request_id="r", can_control=True, steering=steering
        )

    # Assert
    assert result.answer == "Playing that."
    assert "no, the other one" in provider.user_texts[-1]


async def test_words_not_meant_for_groot_leave_no_task(settings: Settings) -> None:
    # Arrange
    async with rig(settings, [text_turn("[not for me]")]) as r:
        event = UserMessage(
            text="kal milte hain bhai",
            client="voice",
            can_control=True,
            in_session=True,
            overhearing=True,
        )

        # Act
        result = await r.handler.handle(event)

        # Assert
        assert result.outcome == "overheard"
        assert r.store.recent(finished=10) == []


async def test_an_emoji_for_other_peoples_talk_is_shown_only_now_and_then(
    settings: Settings,
) -> None:
    # Arrange
    funny = text_turn("[not for me] 😄")
    async with rig(settings, [funny, funny]) as r:
        event = UserMessage(
            text="he walked into the glass door",
            client="voice",
            in_session=True,
            overhearing=True,
        )

        # Act
        first = await r.handler.handle(event)
        second = await r.handler.handle(event)

    # Assert
    assert [(x.outcome, x.answer, x.reaction) for x in (first, second)] == [
        ("overheard", "", "😄"),
        ("overheard", "", ""),
    ]


@pytest.mark.parametrize(
    ("said", "overhearing", "looked"),
    [
        ("we saw this in the first video", True, False),
        ("close this window", True, True),
        ("we saw this in the first video", False, True),
    ],
)
async def test_the_screen_is_not_looked_at_for_talk_that_may_be_someone_elses(
    settings: Settings, said: str, overhearing: bool, looked: bool
) -> None:
    # Arrange
    async with rig(settings, [text_turn("[not for me]")]) as r:
        event = UserMessage(
            text=said, client="voice", can_control=True, in_session=True, overhearing=overhearing
        )

        # Act
        await r.handler.handle(event)

    # Assert
    assert ("screenshot" in [c["action"] for c in r.helper.commands]) is looked


@pytest.mark.parametrize("overhearing", [True, False])
async def test_the_model_is_told_when_a_correction_came_without_its_name(
    settings: Settings, overhearing: bool
) -> None:
    # Arrange
    async with rig(settings, [forever(), text_turn("Done.")]) as r:
        task = asyncio.ensure_future(r.say("make the title red"))
        await thinking(r)
        said = UserMessage(
            text="no, he already left", client="voice", steer=True, overhearing=overhearing
        )

        # Act
        await r.handler.handle(said)
        await task

    # Assert
    told = r.provider.user_texts[-1]
    assert "no, he already left" in told
    assert ("Nobody said your name" in told) is overhearing


async def test_a_late_queue_only_speaks_the_remaining_answer(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    from groot.client import spoken_reply

    began, resume = asyncio.Event(), asyncio.Event()
    said: list[str] = []

    async def complete(self: SlowSession, on_text: TextSink | None = None) -> ModelTurn:
        if on_text is None:
            return text_turn("Calendar open.")
        on_text("Opened Notes. ")
        began.set()
        await resume.wait()
        on_text("It is empty.")
        return text_turn("Opened Notes. It is empty.")

    monkeypatch.setattr(SlowSession, "complete", complete)
    async with rig(settings, []) as r:
        event = UserMessage(text="open notes", client="voice", can_control=True)
        task = asyncio.create_task(r.handler.handle(event, say=said.append))
        await asyncio.wait_for(began.wait(), 2)

        # Act
        await r.say("then open my calendar", steer=True)
        resume.set()
        result = await task
        remaining = spoken_reply(result.model_dump())

    # Assert
    assert result.answer == "Opened Notes. It is empty.\nCalendar open."
    assert " ".join([*said, remaining or ""]).strip() == "Opened Notes. It is empty. Calendar open."


async def test_a_late_voice_stop_cannot_cancel_the_next_question(settings: Settings) -> None:
    # Arrange
    gate = asyncio.Event()
    async with rig(settings, [after(gate, text_turn("New answer."))]) as r:
        current = UserMessage(text="And Friday?", client="voice", voice_turn="a" * 32)
        stale = UserMessage(text="stop", client="voice", steer=True, voice_turn="b" * 32)
        task = asyncio.create_task(r.handler.handle(current))
        await thinking(r)

        # Act
        stopped = await r.handler.handle(stale)
        gate.set()
        result = await task

    # Assert
    assert stopped.outcome == "ignored"
    assert result.answer == "New answer."
