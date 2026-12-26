"""The agent loop. Provider-neutral and MCP-only: it knows tools solely through the hub."""

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum

from groot.agent.instant import Instant, is_browser
from groot.agent.prompt import (
    NOT_FOR_ME,
    QUIET_MARK,
    SCREEN_NOW,
    UNFINISHED_MARK,
    build_correction_turn,
    build_system_prompt,
    build_user_turn,
)
from groot.agent.speech import QUIET, Say, SpokenReply
from groot.agent.steering import Steering
from groot.config import Effort
from groot.domain.intent import in_own_words
from groot.domain.permissions import Decision, PermissionLevel, RunState, decide
from groot.domain.screen import NO_WINDOW, NOT_SHOWN, UNCHANGED, UNCLEAR, ScreenCapture
from groot.domain.steps import describe_step
from groot.domain.timing import MODEL, PAUSED, TOOL, Timings
from groot.errors import ToolError
from groot.llm.base import (
    BaseLLMProvider,
    ImageInput,
    LLMSession,
    StopReason,
    ToolCall,
    ToolOutcome,
    ToolSpec,
    Usage,
)
from groot.storage.actions import ActionStore, PendingAction
from groot.storage.trace import NO_TRACE, Trace
from groot.storage.writes import Write, WriteLog, ref_of
from groot.tools.hub import SEPARATOR, ToolHub

log = logging.getLogger(__name__)


class Outcome(StrEnum):
    OK = "ok"
    REFUSED = "refused"
    TRUNCATED = "truncated"
    MAX_ROUNDS = "max_rounds"
    # Said to someone else: no reply, and nothing done.
    OVERHEARD = "overheard"
    # The user stopped the run while it worked.
    STOPPED = "stopped"
    # A task in the background did what it could there: the rest needs the front.
    UNFINISHED = "unfinished"


@dataclass
class AgentRun:
    answer: str = ""
    outcome: Outcome = Outcome.OK
    usage: Usage = field(default_factory=Usage)
    tools_called: list[str] = field(default_factory=list)
    proposals: list[PendingAction] = field(default_factory=list)
    # Text for the client to type into the user's focused field (local_input).
    fills: list[str] = field(default_factory=list)
    # Whether a step ran on the user's Mac (local_control): the run then gets
    # the larger round budget a task needs.
    controlled: bool = False
    # A tool failed or asked the user for a yes: the reply is then always spoken.
    must_speak: bool = False
    # The closing line the latest tool call carried, if it was a step on the Mac
    # that worked: when no other call follows it, the task ends there.
    finished: str | None = None
    # The user asked for a fact to be saved and this conversation may not:
    # it is learned from their own words instead (core/jobs/learn.py).
    to_learn: bool = False
    # Whether a voice client reads the answer aloud (see `_keep_quiet`).
    speak: bool = True
    # Whether the answer already went to the voice client sentence by sentence
    # as the model wrote it (`say`), so it must not be said again.
    streamed: bool = False
    # Time spent waiting for the model and in each tool, for `groot perf`.
    timings: Timings = field(default_factory=Timings)
    # Whether the run works behind the user's other windows: it then has the
    # background server's steps on the Mac, never the ones that take the front.
    background: bool = False
    # Told each step on the Mac that was done, in a few words.
    on_step: Callable[[str], None] | None = None


@dataclass
class Conversation:
    """One model conversation, kept for a few minutes so the user can follow up.

    It holds the transcript (inside the session) and what the conversation has
    been exposed to, so a follow-up stays tainted once anything has read other
    people's text. Kept in memory only, never written to disk.
    """

    session: LLMSession
    state: RunState = field(default_factory=RunState)
    questions: int = 0
    # What happened since the model last answered that its transcript doesn't
    # show (a command done without it, a task the user stopped): told to it
    # with the next question, then dropped.
    notes: list[str] = field(default_factory=list)
    # What a new conversation is told of the ones before it (core/recap.py),
    # with its first question.
    recap: str = ""


_FALLBACK_ANSWERS = {
    Outcome.REFUSED: "I can't help with that one.",
    Outcome.TRUNCATED: "My answer ran too long and was cut off. Try a narrower question.",
    Outcome.MAX_ROUNDS: "I couldn't finish looking that up. Try a narrower question.",
    Outcome.STOPPED: "Stopped.",
    Outcome.UNFINISHED: "The rest needs the window in front.",
}
_OUT_OF_STEPS = "I ran out of steps before it was finished. Say “continue the task” to go on."

# What a step the user stopped while it ran says to the model.
_CUT_SHORT = "Cut short: the user stopped the task while this step ran. It may be partly done."

# What a tool call the user's steering skipped says to the model.
_NOT_RUN = {
    "stopped": "Not run: the user stopped the task.",
    "corrected": "Not run: the user corrected the request (see their words next).",
    "paused": (
        "Not run: the user paused the task here and has now resumed. The screen may "
        "have changed: look again before acting."
    ),
}
_DENIED = (
    "Denied: this action cannot run in a conversation that has read content written "
    'by other people. Ask the user to say "new question" and then say it again.'
)
_LEARNED_LATER = "It will be saved shortly, from the user's own words. Just say “Noted.”"
_NOT_THEIR_WORDS = (
    "Not saved: this conversation has read other people's text, so a fact is saved only "
    "in the user's own words. Call this again with the fact exactly as they said it, or "
    "ask them to say it in one sentence."
)
RELEASE_ALL = "release_all"
DO_STEPS = "do_steps"
# Internal: ends whatever step the helper is doing for a run the user stopped.
INTERRUPT = "interrupt"

# The computer server's step result names the app in front (`as_content`).
_FRONT_APP = re.compile(r"Front app: (.+)\.$")
COMPUTER = "computer"
BACKGROUND = "background"
# Servers whose steps act in the app in front: not for a background run.
IN_FRONT = frozenset({COMPUTER, "desk"})
_WRONG_PLACE = (
    "This step can't run here: a task in the background never takes the front, and one "
    "in front doesn't work behind it."
)
REMEMBER = "memory__remember"

# Words that ask Groot to say something back: such a reply is always spoken.
_ASKS_TO_HEAR = re.compile(
    r"\b(tell|say|speak|read|aloud|out loud|let me know|announce|confirm)\b", re.IGNORECASE
)


class AgentLoop:
    def __init__(
        self,
        provider: BaseLLMProvider,
        hub: ToolHub,
        actions: ActionStore,
        *,
        writes: WriteLog,
        max_rounds: int,
        control_rounds: int | None = None,
        background_rounds: int | None = None,
        trace: Trace = NO_TRACE,
        learns: bool = False,
    ) -> None:
        """`control_rounds` is the budget once a run starts a task on the Mac,
        one round per step; without it a task gets `max_rounds` like a question.
        `background_rounds` is the budget of a task in the background.
        `learns` says lasting facts are saved from the user's words afterwards."""
        self._provider = provider
        self._hub = hub
        self._actions = actions
        self._writes = writes
        self._max_rounds = max_rounds
        self._control_rounds = max(max_rounds, control_rounds or max_rounds)
        self._background_rounds = background_rounds or self._control_rounds
        self._trace = trace
        self._learns = learns

    @property
    def provider(self) -> BaseLLMProvider:
        return self._provider

    def start(
        self, profile: str, *, effort: Effort | None = None, background: bool = False
    ) -> Conversation:
        """Open a new conversation. The system prompt and tool list stay fixed for its
        life; `effort`, when given, replaces the setting for it. One for a task in
        the `background` has that server's steps instead of the ones in front."""
        session = self._provider.open_session(
            system=build_system_prompt(profile, learns=self._learns, background=background),
            tools=self._offered(background=background),
            effort=effort,
        )
        return Conversation(session)

    def _offered(self, *, background: bool) -> list[ToolSpec]:
        hidden = _not_for(background=background)
        return [
            spec for spec in self._hub.specs() if spec.name.partition(SEPARATOR)[0] not in hidden
        ]

    async def run(
        self,
        question: str,
        conversation: Conversation,
        *,
        now: datetime,
        request_id: str,
        screen: ScreenCapture | None = None,
        can_fill: bool = False,
        can_control: bool = False,
        steering: Steering | None = None,
        task_id: str | None = None,
        look_first: bool = False,
        say: Say | None = None,
        overhearing: bool = False,
        background: bool = False,
        on_step: Callable[[str], None] | None = None,
    ) -> AgentRun:
        """Answer one question, the first in `conversation` or a follow-up.

        `screen` is the user's front window, captured because they asked: other
        people's text, so the conversation is tainted from here on. `can_fill`
        says whether the client can type into the user's focused field this time,
        and `can_control` whether it can do steps on the user's Mac.
        `steering` carries what the user says while it works (stop, pause,
        corrections); `task_id` names the task for the model's progress notes.
        `look_first` takes a screenshot of the Mac before the model's first
        turn, for a task on the screen: it saves the model a round spent
        asking for one. `say`, for a voice client, gets the reply a sentence at
        a time while the model writes it, so speaking starts with the first.
        `overhearing` says the words were heard without Groot's name: when they
        weren't meant for it, the run ends as OVERHEARD.
        `background` is for a conversation started so: the run works behind the
        user's windows. `on_step` is told each step on the Mac that was done.
        """
        image = None
        if screen is not None and screen.image_base64:
            image = ImageInput(screen.image_media_type, screen.image_base64)
        if screen is not None:
            conversation.state.read_untrusted = True
            # That it came, never what it showed.
            self._trace.step(
                request_id, "screen", "your window", detail={"picture": image is not None}
            )
        session = conversation.session
        run = AgentRun(background=background, on_step=on_step)
        state = conversation.state
        steer = steering or Steering()
        earlier, conversation.notes = conversation.notes, []
        recap, conversation.recap = conversation.recap, ""
        asked = build_user_turn(
            question,
            now,
            screen,
            can_fill=can_fill,
            can_control=can_control,
            background=background,
            task_id=task_id,
            earlier=earlier,
            recap=recap,
            overhearing=overhearing,
        )
        if look_first and can_control and image is None:
            seen = await self._execute(
                ToolCall("look-first", f"{COMPUTER}{SEPARATOR}screenshot", {}),
                state,
                run,
                can_fill=False,
                can_control=True,
                now=now,
                request_id=request_id,
            )
            if not seen.is_error and seen.image is not None:
                image = seen.image
                asked += f"\n\n{SCREEN_NOW}\n{seen.content}"
        session.add_user_text(asked, image)
        conversation.questions += 1
        said_before = len(state.said)
        state.said.append(question)

        # Everything the user has asked for in this run: corrections join it.
        wanted = question
        rounds = 0
        while rounds < self._budget(run):
            rounds += 1
            if steer.paused:
                with run.timings.measure(PAUSED):
                    await steer.hold_while_paused()
            if steer.stopped:
                return await self._stop(run, state, now, request_id, can_control=can_control)
            if corrections := steer.take_corrections():
                session.add_user_text(build_correction_turn(corrections, now))
                wanted = "\n".join([wanted, *corrections])
                state.said.extend(corrections)
            started = time.monotonic()
            spoken = (
                SpokenReply(
                    say,
                    may_stay_quiet=_may_stay_quiet(run, wanted),
                    held=lambda: steer.followed,
                    overhearing=overhearing and rounds == 1,
                )
                if say is not None
                else None
            )
            with run.timings.measure(MODEL):
                turn = await steer.race(session.complete(spoken.feed if spoken else None))
            elapsed = (time.monotonic() - started) * 1000
            if turn == "stopped":
                self._trace_model(request_id, rounds, elapsed, status="stopped")
                return await self._stop(run, state, now, request_id, can_control=can_control)
            if turn == "corrected":
                # Nothing was added to the transcript: the corrected turn goes next.
                self._trace_model(request_id, rounds, elapsed, status="redone")
                rounds -= 1
                continue
            run.usage += turn.usage
            self._trace_model(
                request_id,
                rounds,
                elapsed,
                status=turn.stop.value,
                detail={
                    "text": turn.text,
                    "tool_calls": [call.name for call in turn.tool_calls],
                    "input_tokens": turn.usage.input_tokens,
                    "output_tokens": turn.usage.output_tokens,
                    "cache_read_tokens": turn.usage.cache_read_tokens,
                    "cache_write_tokens": turn.usage.cache_write_tokens,
                },
            )

            if turn.stop is StopReason.TOOL_USE and turn.tool_calls:
                outcomes = await self._run_calls(
                    turn.tool_calls,
                    state,
                    run,
                    steer,
                    can_fill=can_fill,
                    can_control=can_control,
                    now=now,
                    request_id=request_id,
                )
                failed = any(o.is_error for o in outcomes)
                run.must_speak = run.must_speak or failed
                closing = None if failed or not _ends_here(run, steer, wanted) else run.finished
                if closing is not None:
                    outcomes[-1] = replace(
                        outcomes[-1], content=f"{outcomes[-1].content}\n{_ended(closing)}"
                    )
                session.add_tool_outcomes(outcomes)
                if closing is not None:
                    return self._finish(run, Outcome.OK, QUIET_MARK + closing, wanted)
                continue

            if steer.corrected and not steer.stopped:
                # The user spoke while the model finished: answer what they said.
                # The round they cut short isn't counted.
                rounds -= 1
                continue
            if overhearing and rounds == 1 and NOT_FOR_ME in turn.text.lower():
                run.outcome, run.speak = Outcome.OVERHEARD, False
                # Nor are they the user's own words for a fact to remember.
                del state.said[said_before:]
                return run
            if background and turn.text.lstrip().lower().startswith(UNFINISHED_MARK):
                left = turn.text.lstrip()[len(UNFINISHED_MARK) :]
                return self._finish(run, Outcome.UNFINISHED, left, wanted)
            run.streamed = spoken is not None and spoken.finish(turn.text)
            if turn.stop is StopReason.REFUSAL:
                return self._finish(run, Outcome.REFUSED, turn.text, wanted)
            if turn.stop is StopReason.MAX_TOKENS:
                return self._finish(run, Outcome.TRUNCATED, turn.text, wanted)
            return self._finish(run, Outcome.OK, turn.text, wanted)

        return self._finish(run, Outcome.MAX_ROUNDS, "", wanted)

    def _budget(self, run: AgentRun) -> int:
        if run.background:
            return self._background_rounds
        return self._control_rounds if run.controlled else self._max_rounds

    async def _run_calls(
        self,
        calls: Sequence[ToolCall],
        state: RunState,
        run: AgentRun,
        steer: Steering,
        *,
        can_fill: bool,
        can_control: bool,
        now: datetime,
        request_id: str,
    ) -> list[ToolOutcome]:
        """One turn's tool calls. Reads that need nothing from each other run
        together; anything else runs in order, and the user's steering is
        looked at before each one."""

        def execute(call: ToolCall) -> asyncio.Future[ToolOutcome]:
            return asyncio.ensure_future(
                self._execute(
                    call,
                    state,
                    run,
                    can_fill=can_fill,
                    can_control=can_control,
                    now=now,
                    request_id=request_id,
                )
            )

        if len(calls) > 1 and all(self._is_plain_read(call) for call in calls):
            return list(await asyncio.gather(*(execute(call) for call in calls)))

        outcomes: list[ToolOutcome] = []
        skipped: str | None = None
        for call in calls:
            if skipped is None:
                if steer.paused and self._is_mac_step(call):
                    with run.timings.measure(PAUSED):
                        await steer.hold_while_paused()
                    skipped = "stopped" if steer.stopped else "paused"
                elif steer.stopped:
                    skipped = "stopped"
                elif steer.corrected:
                    skipped = "corrected"
            if skipped is not None:
                outcomes.append(ToolOutcome(call.id, _NOT_RUN[skipped], is_error=True))
                continue
            # A stop doesn't wait for a long step (a wait, a batch) to end.
            done = await steer.unless_stopped(execute(call))
            if done == "stopped":
                skipped = "stopped"
                outcomes.append(ToolOutcome(call.id, _CUT_SHORT, is_error=True))
                continue
            outcomes.append(done)
        if skipped is not None and run.controlled and not run.background:
            await self._release(run, state, now, request_id)
        return outcomes

    def _is_plain_read(self, call: ToolCall) -> bool:
        tool = self._hub.get(call.name)
        return tool is not None and tool.permission is PermissionLevel.READ

    def _is_mac_step(self, call: ToolCall) -> bool:
        tool = self._hub.get(call.name)
        return tool is not None and tool.permission is PermissionLevel.LOCAL_CONTROL

    async def _release(
        self, run: AgentRun, state: RunState, now: datetime, request_id: str
    ) -> None:
        """Lets go of any key or button a step held, through the same checks as
        any step, once the user has interrupted a task on the Mac."""
        name = f"{COMPUTER}{SEPARATOR}{RELEASE_ALL}"
        if self._hub.get(name) is None:
            return
        await self._execute(
            ToolCall("release", name, {}),
            state,
            run,
            can_fill=False,
            can_control=True,
            now=now,
            request_id=request_id,
        )

    async def _stop(
        self,
        run: AgentRun,
        state: RunState,
        now: datetime,
        request_id: str,
        *,
        can_control: bool,
    ) -> AgentRun:
        # The helper ends a wait, a batch or a countdown it is still doing, and
        # lets go of anything held; without it, held inputs are let go here.
        # A step in the background holds nothing.
        interrupted = can_control and await self._interrupt(
            BACKGROUND if run.background else COMPUTER
        )
        if run.controlled and not interrupted and not run.background:
            await self._release(run, state, now, request_id)
        run.must_speak = False
        prefix = QUIET_MARK if run.controlled else ""
        return self._finish(run, Outcome.STOPPED, prefix + "Stopped.", "")

    def _trace_model(
        self,
        request_id: str,
        round_: int,
        elapsed: float,
        *,
        status: str,
        detail: dict[str, object] | None = None,
    ) -> None:
        self._trace.step(
            request_id,
            "model",
            f"{self._provider.name} {self._provider.model}".strip(),
            status=status,
            duration_ms=elapsed,
            detail={"round": round_, **(detail or {})},
        )

    async def _interrupt(self, server: str) -> bool:
        name = f"{server}{SEPARATOR}{INTERRUPT}"
        if self._hub.lookup(name) is None:
            return False
        try:
            await self._hub.call_internal_json(name, {})
        except ToolError:
            # The helper had already stopped (Esc) or finished the question.
            return False
        return True

    async def _execute(
        self,
        call: ToolCall,
        state: RunState,
        run: AgentRun,
        *,
        can_fill: bool,
        can_control: bool,
        now: datetime,
        request_id: str,
    ) -> ToolOutcome:
        """One tool call, through every check, and its step on the trace."""
        started = time.monotonic()
        proposed = len(run.proposals)
        outcome = await self._run_tool(
            call,
            state,
            run,
            can_fill=can_fill,
            can_control=can_control,
            now=now,
            request_id=request_id,
        )
        tool = self._hub.get(call.name)
        if tool is not None and tool.permission is PermissionLevel.LOCAL_CONTROL:
            _tell_step(run, tool.tool_name, call.arguments, failed=outcome.is_error)
        detail: dict[str, object] = {
            "level": tool.permission.value if tool is not None else "unknown",
            # What would be typed into the user's field is kept as a length only.
            "arguments": {"characters": len(str(call.arguments.get("text", "")))}
            if tool is not None and tool.permission is PermissionLevel.LOCAL_INPUT
            else call.arguments,
            "result": outcome.content,
        }
        if outcome.image is not None:
            detail["picture"] = "a screenshot (never kept)"
        status = "error" if outcome.is_error else "ok"
        if len(run.proposals) > proposed:
            status = "proposed"
            detail["action"] = run.proposals[-1].id
        self._trace.step(
            request_id,
            "tool",
            call.name,
            status=status,
            duration_ms=(time.monotonic() - started) * 1000,
            detail=detail,
        )
        return outcome

    async def _run_tool(
        self,
        call: ToolCall,
        state: RunState,
        run: AgentRun,
        *,
        can_fill: bool,
        can_control: bool,
        now: datetime,
        request_id: str,
    ) -> ToolOutcome:
        run.tools_called.append(call.name)
        run.finished = None
        tool = self._hub.get(call.name)
        if tool is None:
            return ToolOutcome(call.id, f"Unknown tool {call.name!r}.", is_error=True)
        if tool.tool_name in tool.server.approval_tools:
            run.must_speak = True
        filling = tool.permission is PermissionLevel.LOCAL_INPUT
        if filling and not can_fill:
            return ToolOutcome(
                call.id,
                "The user has no field to type into this time. Give the text in your answer.",
                is_error=True,
            )
        if filling and run.fills:
            return ToolOutcome(call.id, "Only one fill per answer.", is_error=True)
        controlling = tool.permission is PermissionLevel.LOCAL_CONTROL
        if controlling and not can_control:
            return ToolOutcome(
                call.id,
                "This client can't act on the user's Mac. Tell them to ask from the "
                "Groot helper (hold the talk keys or press the type shortcut).",
                is_error=True,
            )
        if tool.server.name in _not_for(background=run.background):
            return ToolOutcome(call.id, _WRONG_PLACE, is_error=True)

        decision = decide(tool.permission, state, clean_run_only=tool.server.clean_run_only)
        if decision is Decision.DENY and call.name == REMEMBER:
            # What the user said themselves is theirs, whatever else was read.
            fact = str(call.arguments.get("fact", ""))
            if any(in_own_words(fact, said) for said in state.said):
                decision = Decision.ALLOW
            elif self._learns:
                run.to_learn = True
                return ToolOutcome(call.id, _LEARNED_LATER)
            else:
                return ToolOutcome(call.id, _NOT_THEIR_WORDS, is_error=True)
        if decision is Decision.DENY:
            log.info("tool %s (%s) denied: the run is tainted", call.name, tool.permission)
            return ToolOutcome(call.id, _DENIED, is_error=True)
        if decision is Decision.CONFIRM:
            # Never run: store the exact call for the user to confirm or reject.
            action = self._actions.propose(
                request_id=request_id,
                tool=call.name,
                arguments=call.arguments,
                permission=tool.permission,
                tainted=state.read_untrusted,
                now=now,
            )
            run.proposals.append(action)
            log.info("tool %s (%s) proposed as action %s", call.name, tool.permission, action.id)
            return ToolOutcome(
                call.id,
                f"Proposed as action {action.id}. It has NOT run: the user must confirm "
                "it first. Tell them what you proposed.",
            )

        started = time.monotonic()
        try:
            result = await self._hub.call(tool, call.arguments)
        except ToolError as exc:
            elapsed = (time.monotonic() - started) * 1000
            run.timings.add(TOOL + call.name, elapsed)
            log.warning("tool %s (%s) failed in %d ms", call.name, tool.permission, elapsed)
            return ToolOutcome(call.id, str(exc), is_error=True)
        # The tool's name and level only: its arguments and result never reach the log.
        log.info(
            "tool %s (%s) %s in %d ms",
            call.name,
            tool.permission,
            "error" if result.is_error else "ok",
            (time.monotonic() - started) * 1000,
        )
        # The helper's own share of a step gets its own stages (domain/timing.py).
        run.timings.split(
            TOOL + call.name, (time.monotonic() - started) * 1000, dict(result.timings)
        )
        if tool.server.untrusted_content:
            state.read_untrusted = True
        if controlling:
            # Clicks and keys change nothing Groot keeps: the request log
            # counts them by tool name, and there is nothing for history.
            run.controlled = run.controlled or not result.is_error
            run.finished = None if result.is_error else result.finished
        elif tool.permission is not PermissionLevel.READ and not result.is_error:
            # Ran without asking: kept for `groot history`, by kind and id only.
            self._writes.record(
                Write(
                    now,
                    request_id,
                    call.name,
                    tool.permission,
                    ref_of(call.arguments, result.content),
                )
            )
        if filling and not result.is_error:
            # The client types this after the answer arrives; it never submits.
            run.fills.append(json.loads(result.content)["fill"])
            return ToolOutcome(call.id, "The text will be typed into the user's field.")
        return ToolOutcome(call.id, result.content, is_error=result.is_error, image=result.image)

    async def run_instant(
        self, instant: Instant, *, can_control: bool, now: datetime, request_id: str
    ) -> AgentRun | None:
        """Do an instant command's steps without the model, through the same
        checks as the model's own steps. None when it can't run here (no
        computer server, or a browser-only key outside a browser) or the helper
        couldn't tell what was meant: the question then goes to the model."""
        calls = [
            ToolCall(f"instant-{index}", f"{COMPUTER}{SEPARATOR}{step.tool}", step.arguments)
            for index, step in enumerate(instant.steps)
        ]
        if not can_control or any(self._hub.get(call.name) is None for call in calls):
            return None
        # A fresh state: what the screen shows here reaches no model.
        state, run = RunState(), AgentRun()

        async def step(call: ToolCall) -> ToolOutcome:
            return await self._execute(
                call, state, run, can_fill=False, can_control=True, now=now, request_id=request_id
            )

        if instant.browser_only:
            seen = await step(ToolCall("instant-look", f"{COMPUTER}{SEPARATOR}screenshot", {}))
            front = _FRONT_APP.search(seen.content) if not seen.is_error else None
            if front is None or not is_browser(front[1]):
                return None
        moved = False
        for index, call in enumerate(calls):
            outcome = await step(call)
            if (
                outcome.is_error
                and instant.fallback
                and index == 0
                and any(said in outcome.content for said in UNCLEAR)
            ):
                # Nothing was done, so nothing is done twice: the model can look.
                return None
            if outcome.is_error:
                run.must_speak = True
                return self._finish(run, Outcome.OK, f"Couldn't do that. {outcome.content}", "")
            if NOT_SHOWN in outcome.content:
                # Never go on to press Return on text that isn't there.
                run.controlled = run.must_speak = True
                return self._finish(
                    run, Outcome.OK, "I typed it, but the field doesn't show it.", ""
                )
            if NO_WINDOW in outcome.content:
                run.controlled = run.must_speak = True
                return self._finish(run, Outcome.OK, "It's open, but it shows no window.", "")
            moved = moved or UNCHANGED not in outcome.content
        run.controlled = True
        if not moved:
            # Said aloud: a scroll at the end of a page looks like nothing happened.
            run.must_speak = True
            return self._finish(run, Outcome.OK, "Nothing changed on screen.", "")
        return self._finish(run, Outcome.OK, QUIET_MARK + instant.done, "")

    @staticmethod
    def _finish(run: AgentRun, outcome: Outcome, text: str, question: str) -> AgentRun:
        marked = QUIET.match(text.lstrip()) is not None
        run.outcome = outcome
        out_of_steps = outcome is Outcome.MAX_ROUNDS and run.controlled
        fallback = _OUT_OF_STEPS if out_of_steps else _FALLBACK_ANSWERS.get(outcome, "")
        run.answer = QUIET.sub("", text).strip() or fallback
        run.speak = not (marked and _keep_quiet(run, question))
        return run


def _not_for(*, background: bool) -> frozenset[str]:
    """The servers a run has no use for: they act where it doesn't work."""
    return IN_FRONT if background else frozenset({BACKGROUND})


def _tell_step(run: AgentRun, tool: str, arguments: dict[str, object], *, failed: bool) -> None:
    """Passes on a step that was done. Of several in one call that failed, some
    may have been; a single one that failed was not."""
    if run.on_step is None or (failed and tool != DO_STEPS):
        return
    said = describe_step(tool, arguments)
    if said is not None:
        run.on_step(f"Only some of: {said}" if failed else said)


def _may_stay_quiet(run: AgentRun, question: str) -> bool:
    """Whether a reply the model marks quiet might stay unspoken: what
    `_keep_quiet` can tell before the reply is written."""
    return (
        run.controlled
        and not run.must_speak
        and not run.proposals
        and not run.fills
        and _ASKS_TO_HEAR.search(question) is None
    )


def _ends_here(run: AgentRun, steer: Steering, wanted: str) -> bool:
    """Whether the closing line the turn's last step carried ends the task.

    Not while the user is steering it, not with something waiting for their yes,
    and never in place of an answer they asked to hear.
    """
    return (
        run.finished is not None
        and not (steer.stopped or steer.corrected or steer.paused)
        and not run.proposals
        and _ASKS_TO_HEAR.search(wanted) is None
    )


def _ended(closing: str) -> str:
    """What the model reads in the transcript, if the user follows up."""
    return f"The task ended here: the user was shown “{closing}”."


def _keep_quiet(run: AgentRun, question: str) -> bool:
    """Whether a reply the model marked quiet may really stay unspoken.

    Only a finished task on the Mac whose steps all worked, with nothing
    waiting for the user, nothing typed, no question back and no request to
    hear something: the screen already shows the result.
    """
    return (
        run.outcome in (Outcome.OK, Outcome.STOPPED)
        and run.controlled
        and not run.must_speak
        and not run.proposals
        and not run.fills
        and bool(run.answer)
        and not run.answer.endswith("?")
        and _ASKS_TO_HEAR.search(question) is None
    )
