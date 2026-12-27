"""Long tasks: a plan, findings that outlive the transcript, and going on to the end."""

import json
import stat
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from groot.agent.background import Front
from groot.agent.loop import AgentLoop, AgentRun, Conversation, Outcome
from groot.agent.plan import REMIND_EVERY, STUCK_AFTER
from groot.agent.routing import Scope
from groot.config import Settings
from groot.core.events import EventResult, UserMessage
from groot.core.handler import EventHandler
from groot.core.tasks import TaskBoard
from groot.domain.screen import ScreenCapture
from groot.llm.base import ModelTurn
from groot.servers.computer.server import build_server as build_computer_server
from groot.servers.tasks.server import build_server as build_tasks_server
from groot.servers.tasks.store import Status, TaskStore
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.request_log import RequestLog
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from tests.conftest import IST, FakeHelper, ScriptedProvider, shipped_spec, text_turn, tool_turn

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 26, 18, 0, tzinfo=IST)
LOOK = tool_turn(("tasks__list_tasks", {}))


@dataclass
class Rig:
    loop: AgentLoop
    provider: ScriptedProvider
    store: TaskStore
    task_id: str
    conversation: Conversation
    handler: EventHandler
    hub: ToolHub

    def plan(self, *parts: str) -> ModelTurn:
        return tool_turn(("tasks__plan_task", {"task_id": self.task_id, "parts": list(parts)}))

    def finish(self, part: int, found: str, *, blocked: bool = False) -> ModelTurn:
        arguments = {"task_id": self.task_id, "part": part, "found": found, "blocked": blocked}
        return tool_turn(("tasks__finish_part", arguments))

    async def run(self, *turns: ModelTurn, can_control: bool = False) -> AgentRun:
        self.provider.turns = list(turns)
        return await self.loop.run(
            "check my cloud project",
            self.conversation,
            now=NOW,
            request_id="r1",
            task_id=self.task_id,
            can_control=can_control,
        )

    async def ask(self, text: str) -> EventResult:
        return await self.handler.handle(UserMessage(text=text, client="cli"))


@asynccontextmanager
async def rig(
    settings: Settings,
    *,
    planned_rounds: int = 60,
    start_over_tokens: int = 100_000,
    helper: FakeHelper | None = None,
) -> AsyncIterator[Rig]:
    store = TaskStore(None)
    provider = ScriptedProvider(settings, [])
    servers = [
        (shipped_spec("computer"), build_computer_server(helper or FakeHelper())),
        (shipped_spec("tasks"), build_tasks_server(store, tz=IST, retention=timedelta(days=7))),
    ]
    async with ToolHub(servers) as hub:
        conn = connect(None)
        loop = AgentLoop(
            provider,
            hub,
            ActionStore(conn),
            writes=WriteLog(conn),
            max_rounds=4,
            planned_rounds=planned_rounds,
            start_over_tokens=start_over_tokens,
        )
        task = store.add("check my cloud project", Status.ACTIVE, NOW)
        handler = EventHandler(settings, loop, RequestLog(conn), {}, TaskBoard(hub))
        yield Rig(loop, provider, store, task.id, loop.start(""), handler, hub)


async def test_a_planned_task_gets_more_rounds_than_a_question(settings: Settings) -> None:
    # Arrange
    async with rig(settings) as r:
        turns = [r.plan("Buckets"), *[LOOK] * 6, r.finish(1, "2 buckets"), text_turn("2 buckets.")]

        # Act
        result = await r.run(*turns)

    # Assert
    assert (result.outcome, result.answer) == (Outcome.OK, "2 buckets.")


async def test_an_answer_with_parts_still_open_is_sent_back(settings: Settings) -> None:
    # Arrange
    async with rig(settings) as r:
        turns = [
            r.plan("Buckets", "Virtual machines"),
            r.finish(1, "no access to storage", blocked=True),
            text_turn("You have no access."),
            r.finish(2, "1 machine"),
            text_turn("Storage: no access. 1 machine."),
        ]

        # Act
        result = await r.run(*turns)

    # Assert
    assert result.answer == "Storage: no access. 1 machine."
    assert "2. Virtual machines" in r.provider.user_texts[-1]


async def test_a_model_that_insists_may_end_with_parts_open(settings: Settings) -> None:
    # Arrange
    async with rig(settings) as r:
        turns = [r.plan("Buckets"), text_turn("Can't."), text_turn("Really can't.")]

        # Act
        result = await r.run(*turns)

    # Assert
    assert result.answer == "Really can't."


async def test_a_question_back_to_the_user_is_not_held_up(settings: Settings) -> None:
    # Arrange
    async with rig(settings) as r:
        # Act
        result = await r.run(r.plan("Buckets"), text_turn("Which project?"))

    # Assert
    assert result.answer == "Which project?"


async def test_the_transcript_starts_over_from_what_was_written_down(settings: Settings) -> None:
    # Arrange
    async with rig(settings, start_over_tokens=30) as r:
        r.conversation.state.read_untrusted = True
        opened = len(r.provider.systems)
        long = tool_turn(("computer__click", {"x": 1, "y": 2}))
        turns = [
            r.plan("Buckets", "Machines"),
            long,
            r.finish(1, "bucket <b>"),
            r.finish(2, "none"),
            text_turn("Done."),
        ]

        # Act
        result = await r.run(*turns, can_control=True)

    # Assert
    restarted = r.provider.user_texts[2]
    assert result.answer == "Done."
    # After the plan and the first part; not once nothing is left to do.
    assert len(r.provider.systems) == opened + 2
    assert "check my cloud project" in restarted
    assert "bucket &lt;b&gt;" in restarted
    assert r.provider.user_images[2] is not None
    assert r.conversation.state.read_untrusted


async def test_starting_over_keeps_the_text_of_a_covered_window(settings: Settings) -> None:
    # Arrange
    helper = FakeHelper(note="The covered window shows the project list.")
    helper.screen = None
    async with rig(settings, start_over_tokens=30, helper=helper) as r:
        turns = [
            r.plan("Projects", "Machines"),
            tool_turn(("computer__click", {"x": 1, "y": 2})),
            r.finish(1, "Two projects"),
            r.finish(2, "none"),
            text_turn("Done."),
        ]

        # Act
        await r.run(*turns, can_control=True)

    # Assert
    assert "The covered window shows the project list." in r.provider.user_texts[2]
    assert r.provider.user_images[2] is None


async def test_starting_over_keeps_the_captured_screen_the_field_and_what_came_before(
    settings: Settings,
) -> None:
    # Arrange
    screen = ScreenCapture(app="Mail", title="Inbox", text="Dear Ariel", image_base64="aGk=")
    async with rig(settings, start_over_tokens=30) as r:
        r.conversation.recap = "<earlier>the piano arrived</earlier>"
        r.conversation.notes = ["the user stopped a task"]
        r.provider.turns = [
            r.plan("Buckets", "Machines"),
            r.finish(1, "2 buckets"),
            r.finish(2, "none"),
            text_turn("Done."),
        ]

        # Act
        await r.loop.run(
            "check my cloud project",
            r.conversation,
            now=NOW,
            request_id="r1",
            task_id=r.task_id,
            screen=screen,
            can_fill=True,
        )

    # Assert
    first, *restarted = r.provider.user_texts
    assert restarted
    for text in restarted:
        assert text.startswith(first)
    assert "Dear Ariel" in first and "you may fill it" in first and "the piano arrived" in first
    assert all(image is not None for image in r.provider.user_images)


@pytest.mark.parametrize(("scope", "told"), [(Scope.ALL, True), (Scope.PERSONAL, False)])
async def test_a_plan_is_suggested_only_to_a_model_that_can_make_one(
    settings: Settings, scope: Scope, told: bool
) -> None:
    # Arrange
    async with rig(settings) as r:
        r.conversation.scope = scope

        # Act
        await r.run(LOOK, LOOK, LOOK, text_turn("Done."))

    # Assert
    assert any("tasks__plan_task" in outcome.content for outcome in r.provider.outcomes) is told


async def test_a_listing_leaves_out_what_plans_turned_up_but_one_task_has_it(
    settings: Settings,
) -> None:
    # Arrange
    async with rig(settings) as r:
        await r.run(r.plan("Buckets"), r.finish(1, "2 buckets"), text_turn("Done."))
        hub = r.hub

        # Act
        every = await hub.read_json("tasks__list_tasks", {})
        one = await hub.read_json("tasks__list_tasks", {"task_id": r.task_id})
        board = await TaskBoard(hub).listing()

    # Assert
    assert every["tasks"][0]["plan"] == [{"part": 1, "text": "Buckets", "status": "done"}]
    assert one["tasks"][0]["plan"][0]["found"] == "2 buckets"
    assert board["tasks"][0]["plan"][0]["found"] == "2 buckets"


async def test_starting_over_in_the_background_leaves_the_mac_alone(settings: Settings) -> None:
    # Arrange
    front = Front(lambda: True)
    front.leave("Later.")
    async with rig(settings, start_over_tokens=30) as r:
        r.provider.turns = [
            r.plan("Buckets", "Machines"),
            r.finish(1, "2 buckets"),
            r.finish(2, "none"),
            text_turn("Done."),
        ]

        # Act
        result = await r.loop.run(
            "check my cloud project",
            r.conversation,
            now=NOW,
            request_id="r1",
            task_id=r.task_id,
            can_control=True,
            progress=AgentRun(controlled=True),
            front=front,
        )

    # Assert
    assert result.answer == "Done."
    assert len(r.provider.user_texts) > 1
    assert not any(r.provider.user_images)


async def test_the_model_is_reminded_to_write_down_what_it_sees(settings: Settings) -> None:
    # Arrange
    async with rig(settings) as r:
        turns = [r.plan("Buckets"), *[LOOK] * REMIND_EVERY, r.finish(1, "2"), text_turn("2.")]

        # Act
        await r.run(*turns)

    # Assert
    reminded = [
        i for i, o in enumerate(r.provider.outcomes) if "nothing has been noted" in o.content
    ]
    assert reminded == [REMIND_EVERY]


async def test_a_planned_task_that_gets_nowhere_ends(settings: Settings) -> None:
    # Arrange
    async with rig(settings, planned_rounds=200) as r:
        # Act
        result = await r.run(r.plan("Buckets"), *[LOOK] * (STUCK_AFTER + 5))

    # Assert
    assert result.outcome is Outcome.MAX_ROUNDS
    assert "1 part is still open" in result.answer
    assert len(r.provider.turns) == 5


async def test_a_question_about_to_run_out_is_told_it_can_plan(settings: Settings) -> None:
    # Arrange
    async with rig(settings) as r:
        # Act
        await r.run(LOOK, LOOK, text_turn("Fine."))

    # Assert
    assert "tasks__plan_task" not in r.provider.outcomes[0].content
    assert "2 turns are left" in r.provider.outcomes[1].content


async def test_a_task_out_of_steps_is_carried_on_in_the_same_conversation(
    settings: Settings,
) -> None:
    # Arrange
    async with rig(settings, planned_rounds=4) as r:
        r.provider.turns = [r.plan("Buckets"), LOOK, LOOK, LOOK]
        first = await r.ask("check my cloud project")
        r.provider.turns = [r.finish(1, "2 buckets"), text_turn("2 buckets.")]

        # Act
        second = await r.ask("carry on")

    # Assert
    assert first.outcome == Outcome.MAX_ROUNDS
    assert second.answer == "2 buckets."
    # One from the rig, one for both questions.
    assert len(r.provider.systems) == 2


async def test_a_task_left_open_shows_as_unfinished_and_is_done_once_its_plan_is(
    settings: Settings,
) -> None:
    # Arrange
    async with rig(settings) as r:
        r.store.set_plan(r.task_id, ["Buckets"], NOW)
        r.store.set_status(r.task_id, Status.INTERRUPTED, NOW)

        # Act
        await r.run(r.finish(1, "2"), text_turn("2."))

    # Assert
    task = r.store.get(r.task_id)
    assert task is not None
    assert task.status is Status.DONE


async def test_a_new_plan_keeps_what_was_finished(settings: Settings) -> None:
    # Arrange
    async with rig(settings) as r:
        turns = [
            r.plan("Buckets", "Machines"),
            r.finish(1, "2 buckets"),
            r.plan("Databases"),
            r.finish(2, "none"),
            text_turn("Done."),
        ]

        # Act
        await r.run(*turns)

    # Assert
    task = r.store.get(r.task_id)
    assert task is not None
    assert [(p.text, p.found) for p in task.plan] == [
        ("Buckets", "2 buckets"),
        ("Databases", "none"),
    ]


async def test_findings_keep_addresses_but_never_keys(settings: Settings) -> None:
    # Arrange
    async with rig(settings) as r:
        found = "runs as bot@app.example.com, password: hunter2"

        # Act
        await r.run(r.plan("Accounts"), r.finish(1, found), text_turn("Done."))

    # Assert
    task = r.store.get(r.task_id)
    assert task is not None
    assert "bot@app.example.com" in task.plan[0].found
    assert "hunter2" not in task.plan[0].found


async def test_a_part_that_is_not_in_the_plan_is_refused(settings: Settings) -> None:
    # Arrange
    async with rig(settings) as r:
        # Act
        await r.run(r.plan("Buckets"), r.finish(7, "x"), text_turn("Which part?"))

    # Assert
    assert r.provider.outcomes[1].is_error
    assert "no part 7" in r.provider.outcomes[1].content
    assert json.loads(r.provider.outcomes[0].content)["left"] == 1


def test_the_task_file_is_only_the_users(tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "tasks.db"

    # Act
    TaskStore(path)

    # Assert
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
