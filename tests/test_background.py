"""Long work goes on in the background, so the user can go on talking to Groot."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer

from groot.agent.background import AT_ONCE, BACKGROUND_WORK, Front
from groot.agent.loop import AgentLoop
from groot.config import Settings
from groot.core.events import EventResult, UserMessage
from groot.core.finished import BETWEEN_SECONDS, Finished, FinishedWork
from groot.core.handler import BACKGROUND, EventHandler
from groot.core.tasks import TaskBoard
from groot.domain.intent import in_the_background
from groot.errors import LLMError
from groot.llm.base import ModelTurn
from groot.servers.computer.server import build_server as build_computer_server
from groot.servers.tasks.server import build_server as build_tasks_server
from groot.servers.tasks.store import Status, TaskStore
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.request_log import RequestLog
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from groot.tools.registry import ServerSpec
from tests.conftest import IST, FakeHelper, shipped_spec, text_turn, tool_turn
from tests.test_steering import CLICK, SlowProvider, Step, after

pytestmark = pytest.mark.anyio

MAC = "a" * 32
PATIENCE = 0.03


@dataclass
class Rig:
    provider: SlowProvider
    helper: FakeHelper
    handler: EventHandler
    finished: Finished
    store: TaskStore

    async def ask(self, text: str, say: Callable[[str], None] | None = None, **how: Any) -> Any:
        fields = {"client": "voice", "can_control": True, "device": MAC} | how
        return await self.handler.handle(UserMessage(text=text, **fields), say)

    async def told(self) -> FinishedWork:
        """The next answer the user is told of."""
        work = await self.finished.next(MAC, after=None, wait=2)
        assert work is not None
        return work


def mail_server() -> tuple[ServerSpec, MCPServer]:
    """A server whose answers other people wrote."""
    server = MCPServer("post")

    @server.tool()
    def letters() -> str:
        return "Dear reader"

    return ServerSpec(name="post", command="x", untrusted_content=True), server


@asynccontextmanager
async def rigged(
    settings: Settings, steps: list[Step], *, listening: bool = True, patience: float = PATIENCE
) -> AsyncIterator[Rig]:
    settings = settings.model_copy(
        update={"instant_commands": False, "background_after_seconds": patience}
    )
    helper, store = FakeHelper(), TaskStore(None)
    provider = SlowProvider(settings, steps)
    servers = [
        (shipped_spec("computer"), build_computer_server(helper)),
        (shipped_spec("tasks"), build_tasks_server(store, tz=IST, retention=timedelta(days=7))),
        mail_server(),
    ]
    async with ToolHub(servers) as hub:
        conn, finished = connect(None), Finished()
        loop = AgentLoop(
            provider, hub, ActionStore(conn), writes=WriteLog(conn), max_rounds=4, control_rounds=9
        )
        handler = EventHandler(
            settings, loop, RequestLog(conn), {}, TaskBoard(hub), finished=finished
        )
        if listening:
            await finished.next(MAC, after=None, wait=0)
        try:
            yield Rig(provider, helper, handler, finished, store)
        finally:
            await handler.close()


async def test_long_work_goes_on_while_another_question_is_answered(settings: Settings) -> None:
    # Arrange
    done = asyncio.Event()
    steps: list[Step] = [after(done, text_turn("It is 92.")), text_turn("Tuesday.")]
    async with rigged(settings, steps) as rig:
        # Act
        first = await rig.ask("Work out the long thing")
        second = await rig.ask("What day is it?")
        statuses = [task.status for task in rig.store.recent(finished=5)]
        done.set()
        told = await rig.told()

    # Assert
    assert (first.outcome, first.speak) == (BACKGROUND, True)
    assert "tell you when it's done" in first.answer
    assert (second.answer, second.outcome) == ("Tuesday.", "ok")
    assert statuses == [Status.BACKGROUND, Status.DONE]
    assert (told.question, told.client) == ("Work out the long thing", "voice")
    assert (told.result.answer, told.result.speak) == ("It is 92.", True)
    assert rig.store.recent(finished=5)[0].status is Status.DONE


async def test_the_model_knows_what_goes_on_and_then_how_it_ended(settings: Settings) -> None:
    # Arrange
    done = asyncio.Event()
    letters = tool_turn(("post__letters", {}))
    steps: list[Step] = [
        after(done, letters),
        text_turn("Tuesday."),
        text_turn("Nobody wrote."),
        text_turn("Yes."),
    ]
    async with rigged(settings, steps) as rig:
        await rig.ask("Go through my letters")

        # Act
        await rig.ask("What day is it?")
        done.set()
        await rig.told()
        await rig.ask("Did anybody write?")

    # Assert
    _, during, afterwards = rig.provider.user_texts
    assert "still working on this in the background" in during
    assert "“Go through my letters”" in during
    assert "Finished in the background" in afterwards
    assert "Nobody wrote." in afterwards
    # Other people's text came with it.
    kept = rig.handler._conversations.current(datetime.now(IST))
    assert kept is not None
    assert kept.state.read_untrusted


async def test_a_follow_up_goes_on_with_what_was_found_when_nothing_was_said_meanwhile(
    settings: Settings,
) -> None:
    # Arrange
    done = asyncio.Event()
    steps: list[Step] = [after(done, text_turn("It is 92.")), text_turn("It is 101.")]
    async with rigged(settings, steps) as rig:
        await rig.ask("Work out the dollar")
        done.set()
        await rig.told()

        # Act
        await rig.ask("And the euro?")

    # Assert
    kept = rig.handler._conversations.current(datetime.now(IST))
    assert kept is not None
    # Both were asked in it.
    assert kept.questions == 2
    assert "Finished in the background" not in rig.provider.user_texts[-1]


async def test_a_task_on_the_mac_stays_in_front(settings: Settings) -> None:
    # Arrange
    async def slowly() -> ModelTurn:
        await asyncio.sleep(PATIENCE * 4)
        return text_turn("Clicked.")

    async with rigged(settings, [tool_turn(CLICK), slowly]) as rig:
        # Act
        result = await rig.ask("Press the button")

    # Assert
    assert (result.answer, result.outcome) == ("Clicked.", "ok")


async def test_work_in_the_background_cannot_touch_the_mac(settings: Settings) -> None:
    # Arrange
    done = asyncio.Event()
    steps: list[Step] = [
        after(done, tool_turn(CLICK, ("computer__screenshot", {}))),
        text_turn("All but the click."),
    ]
    async with rigged(settings, steps) as rig:
        await rig.ask("What is the answer?")

        # Act
        done.set()
        told = await rig.told()

    # Assert
    assert rig.helper.commands == []
    assert [o.is_error for o in rig.provider.outcomes] == [True, True]
    assert "you work in the background now" in rig.provider.outcomes[0].content
    assert told.result.answer == "All but the click."


@pytest.mark.parametrize(
    ("listening", "how", "patience"),
    [(False, {}, PATIENCE), (True, {"device": None}, PATIENCE), (True, {}, 0)],
)
async def test_work_stays_in_front_when_nobody_could_tell_how_it_ended(
    settings: Settings, listening: bool, how: dict[str, Any], patience: float
) -> None:
    # Arrange
    async def slowly() -> ModelTurn:
        await asyncio.sleep(PATIENCE * 3)
        return text_turn("Here.")

    async with rigged(settings, [slowly], listening=listening, patience=patience) as rig:
        # Act
        result = await rig.ask("Work it out", **how)

    # Assert
    assert (result.answer, result.outcome) == ("Here.", "ok")


async def test_only_so_much_goes_on_at_once(settings: Settings) -> None:
    # Arrange
    done = asyncio.Event()

    async def slowly() -> ModelTurn:
        await asyncio.sleep(PATIENCE * 3)
        return text_turn("Here.")

    steps: list[Step] = [*[after(done, text_turn("x"))] * AT_ONCE, slowly]
    async with rigged(settings, steps) as rig:
        # Act
        outcomes = [(await rig.ask(f"Job {n}")).outcome for n in range(AT_ONCE + 1)]

    # Assert
    assert outcomes == [BACKGROUND] * AT_ONCE + ["ok"]


async def test_what_is_said_before_the_work_does_not_hold_the_user_up(settings: Settings) -> None:
    # Arrange
    heard: list[str] = []

    async def slowly() -> ModelTurn:
        await asyncio.sleep(PATIENCE * 3)
        return text_turn("It is 92.")

    preface = replace(tool_turn(("post__letters", {})), text="Let me look. ")
    async with rigged(settings, [preface, slowly]) as rig:
        rig.provider.says_as_it_goes = True

        # Act
        result = await rig.ask("Tell me", heard.append)
        told = await rig.told()

    # Assert
    # What led up to the work is no answer: that is still to come, and is said whole.
    assert heard == ["Let me look."]
    assert result.outcome == BACKGROUND
    assert (told.result.answer, told.result.streamed) == ("It is 92.", False)


async def test_talk_that_may_not_be_for_groot_gets_no_reply_however_long_it_takes(
    settings: Settings,
) -> None:
    # Arrange
    async def slowly() -> ModelTurn:
        await asyncio.sleep(PATIENCE * 3)
        return text_turn("[not for me]")

    async with rigged(settings, [slowly]) as rig:
        # Act
        result = await rig.ask("so I told him no", overhearing=True)

    # Assert
    assert (result.outcome, result.speak) == ("overheard", False)


@pytest.mark.parametrize(
    ("text", "asks"),
    [
        ("Sort my notes in the background.", True),
        ("In the background, find me a flight", True),
        ("Do this in background please", True),
        ("What is in the background of this picture?", False),
        ("Change the background", False),
    ],
)
def test_asking_not_to_wait(text: str, asks: bool) -> None:
    # Act
    found = in_the_background(text)

    # Assert
    assert found is asks


async def test_work_the_user_need_not_wait_for_leaves_at_once(settings: Settings) -> None:
    # Arrange
    done = asyncio.Event()
    async with rigged(settings, [after(done, text_turn("Sorted."))], patience=60) as rig:
        # Act
        result = await rig.ask("Sort my to-dos in the background")
        done.set()
        told = await rig.told()

    # Assert
    assert (result.answer, result.outcome) == ("On it. I'll tell you when it's done.", BACKGROUND)
    assert told.result.answer == "Sorted."


async def test_an_answer_that_has_begun_is_not_broken_off() -> None:
    # Arrange
    front = Front(lambda: True)
    front.kept = True

    # Act
    front.leave_when_able("Later.")
    while_it_is_said = front.left
    front.go_on()

    # Assert
    assert not while_it_is_said
    assert (front.left, front.line) == (True, "Later.")


@pytest.mark.parametrize(("anyway", "left"), [(False, False), (True, True)])
async def test_what_acted_on_the_mac_leaves_only_when_done_with_it(
    anyway: bool, left: bool
) -> None:
    # Arrange
    front = Front(lambda: True)
    front.hold()

    # Act
    front.leave("Later.", anyway=anyway)

    # Assert
    assert front.left is left
    assert front.hold() is not left


# Making way for something else


async def until(so: Callable[[], bool]) -> None:
    for _ in range(2000):
        if so():
            return
        await asyncio.sleep(0.001)
    raise AssertionError("it never came to that")


async def test_work_makes_way_for_what_the_user_says_next(settings: Settings) -> None:
    # Arrange
    done = asyncio.Event()
    steps: list[Step] = [after(done, text_turn("It is 92.")), text_turn("Tuesday.")]
    async with rigged(settings, steps, patience=60) as rig:
        asking = asyncio.create_task(rig.ask("Work out the long thing"))
        await until(lambda: rig.provider.started == 1)

        # Act
        steered = await rig.ask("stop", steer=True, make_way=True)
        first = await asking
        second = await rig.ask("What day is it?")
        done.set()
        told = await rig.told()

    # Assert
    assert steered.outcome == "steered"
    assert (first.answer, first.speak, first.outcome) == ("", False, BACKGROUND)
    assert second.answer == "Tuesday."
    assert told.result.answer == "It is 92."


async def test_a_task_on_the_mac_ends_to_make_way(settings: Settings) -> None:
    # Arrange
    steps: list[Step] = [tool_turn(CLICK), after(asyncio.Event(), text_turn("Never."))]
    async with rigged(settings, steps, patience=60) as rig:
        asking = asyncio.create_task(rig.ask("Press the button"))
        await until(lambda: rig.provider.started == 2)

        # Act
        await rig.ask("stop", steer=True, make_way=True)
        result = await asking

    # Assert
    assert result.outcome == "stopped"


# Changing or stopping it


async def test_stop_said_on_its_own_stops_the_one_thing_that_goes_on(settings: Settings) -> None:
    # Arrange
    steps: list[Step] = [after(asyncio.Event(), text_turn("Never."))]
    async with rigged(settings, steps) as rig:
        await rig.ask("Work out the long thing")

        # Act
        result = await rig.ask("Stop")
        nothing = await rig.finished.next(MAC, after=None, wait=0.05)
        await until(lambda: rig.store.recent(finished=1)[0].status is not Status.BACKGROUND)

    # Assert
    assert result.answer == "Stopped “Work out the long thing”."
    assert nothing is None
    assert rig.store.recent(finished=1)[0].status is Status.STOPPED


async def test_stopping_the_background_task_leaves_the_one_in_front(settings: Settings) -> None:
    # Arrange
    done = asyncio.Event()
    steps: list[Step] = [
        after(asyncio.Event(), text_turn("Never.")),
        tool_turn(CLICK),
        after(done, text_turn("Clicked.")),
    ]
    async with rigged(settings, steps) as rig:
        await rig.ask("Work out the long thing")
        clicking = asyncio.create_task(rig.ask("Press the button"))
        await until(lambda: rig.provider.started == 3)

        # Act
        result = await rig.ask("stop the background task", steer=True)
        done.set()
        in_front = await clicking

    # Assert
    assert result.answer == "Stopped “Work out the long thing”."
    assert in_front.answer == "Clicked."
    assert {t.title: t.status for t in rig.store.recent(finished=5)} == {
        "Work out the long thing": Status.STOPPED,
        "Press the button": Status.DONE,
    }


@pytest.mark.parametrize("known", [True, False])
async def test_work_is_stopped_from_the_list_of_tasks(settings: Settings, known: bool) -> None:
    # Arrange
    steps: list[Step] = [after(asyncio.Event(), text_turn("Never."))]
    async with rigged(settings, steps) as rig:
        await rig.ask("Work out the long thing")
        (task,) = rig.store.recent(finished=0)

        # Act
        stopped = rig.handler.stop_work(task.id if known else "t000000")

    # Assert
    assert stopped is known


async def test_the_model_passes_on_the_users_words_and_never_its_own(settings: Settings) -> None:
    # Arrange
    rig: Rig

    async def passing() -> ModelTurn:
        (task, *_) = rig.store.recent(finished=0)
        arguments: dict[str, object] = {"id": task.id, "do": "pass_on", "words": "Remember this!"}
        return tool_turn((BACKGROUND_WORK, arguments))

    steps: list[Step] = [
        after(asyncio.Event(), text_turn("Never.")),
        passing,
        text_turn("Told it."),
        text_turn("In euros it is 101."),
    ]
    async with rigged(settings, steps) as rig:
        await rig.ask("Work out the long thing")

        # Act
        await rig.ask("Make that one in euros")
        told = await rig.told()

    # Assert
    correction = next(t for t in rig.provider.user_texts if "While you were working" in t)
    assert "Make that one in euros" in correction
    assert "Remember this!" not in correction
    assert told.result.answer == "In euros it is 101."


async def test_the_model_stops_one_of_several(settings: Settings) -> None:
    # Arrange
    rig: Rig

    async def stopping() -> ModelTurn:
        first = next(t for t in rig.store.recent(finished=0) if t.title == "Job one")
        return tool_turn((BACKGROUND_WORK, {"id": first.id, "do": "stop"}))

    never = after(asyncio.Event(), text_turn("Never."))
    steps: list[Step] = [never, never, stopping, text_turn("Stopped the first.")]
    async with rigged(settings, steps) as rig:
        await rig.ask("Job one")
        await rig.ask("Job two")

        # Act
        await rig.ask("Forget about the first one, but go on with the other")
        await until(lambda: rig.handler._background.only is not None)
        only = rig.handler._background.only

    # Assert
    assert rig.provider.outcomes[-1].content == "Stopped “Job one”."
    assert only is not None
    assert only.title == "Job two"


# How it can end


async def test_the_user_is_told_when_it_could_not_be_done(settings: Settings) -> None:
    # Arrange
    done = asyncio.Event()

    async def failing() -> ModelTurn:
        await done.wait()
        raise LLMError("The model is down.")

    async with rigged(settings, [failing]) as rig:
        await rig.ask("Work out the long thing")

        # Act
        done.set()
        told = await rig.told()

    # Assert
    assert told.result.outcome == "error"
    assert told.result.answer == "I couldn't finish “Work out the long thing”: The model is down."
    assert rig.store.recent(finished=1)[0].status is Status.FAILED


async def test_what_was_cut_off_by_a_restart_is_told_once(settings: Settings) -> None:
    # Arrange
    store, earlier = TaskStore(None), datetime.now(IST) - timedelta(hours=1)
    store.add("Work out the long thing", Status.BACKGROUND, earlier)
    store.add("Open Slack", Status.ACTIVE, earlier)
    server = build_tasks_server(store, tz=IST, retention=timedelta(days=7))
    async with ToolHub([(shipped_spec("tasks"), server)]) as hub:
        conn, finished = connect(None), Finished()
        loop = AgentLoop(
            SlowProvider(settings, []), hub, ActionStore(conn), writes=WriteLog(conn), max_rounds=4
        )
        handler = EventHandler(
            settings, loop, RequestLog(conn), {}, TaskBoard(hub), finished=finished
        )

        # Act
        await handler.tell_cut_off()
        await handler.tell_cut_off()
        told = await finished.next(MAC, after=None, wait=0)
        again = await finished.next(MAC, after=told.id if told else None, wait=0)

    # Assert
    assert told is not None
    assert told.result.answer.startswith("“Work out the long thing” was cut off")
    assert again is None


# Until a client has told the user


def answer(text: str) -> EventResult:
    return EventResult(request_id="r", answer=text, outcome="ok")


async def test_an_answer_is_given_until_it_was_told() -> None:
    # Arrange
    finished = Finished()
    finished.put(answer("One"), device=MAC, question="q", client="voice")
    finished.put(answer("Two"), device=MAC, question="q", client="voice")

    # Act
    first = await finished.next(MAC, after=None, wait=0)
    again = await finished.next(MAC, after=None, wait=0)
    assert first is not None and again is not None
    second = await finished.next(MAC, after=first.id, wait=0)

    # Assert
    assert first == again
    assert second is not None
    assert second.result.answer == "Two"


async def test_an_answer_goes_to_the_device_that_asked() -> None:
    # Arrange
    finished = Finished()
    elsewhere = asyncio.create_task(finished.next("b" * 32, after=None, wait=0.05))
    here = asyncio.create_task(finished.next(MAC, after=None, wait=2))
    await asyncio.sleep(0)

    # Act
    finished.put(answer("One"), device=MAC, question="q", client="voice")

    # Assert
    assert await elsewhere is None
    assert (found := await here) is not None
    assert found.result.answer == "One"


async def test_a_client_between_two_requests_still_listens() -> None:
    # Arrange
    time = [0.0]
    finished = Finished(clock=lambda: time[0])
    before = finished.listening(MAC)
    await finished.next(MAC, after=None, wait=0)

    # Act
    time[0] = BETWEEN_SECONDS - 1
    between = finished.listening(MAC)
    time[0] = BETWEEN_SECONDS + 1
    gone = finished.listening(MAC)

    # Assert
    assert (before, between, gone) == (False, True, False)
