"""handle(event): the single entry point every client and trigger goes through.

User messages become tasks on the board (core/tasks.py). Tasks on the Mac run
one at a time, in a single lane: there is one pointer. While one runs, what
the user says to it steers it instead of starting another: stop, pause,
resume, a correction, or something to do once it is done ("then ..."), which
runs in the same conversation as soon as it finishes. A typed question that
arrives meanwhile waits its turn in the lane.

A task asked for "in the background" is answered at once and runs apart from
all this (core/background.py). A task that was cut off, by the user or by
anything else, can be picked up again from what the board kept of it.
"""

import asyncio
import contextlib
import logging
import sqlite3
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Coroutine, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from groot.agent import instant
from groot.agent.loop import AgentLoop, AgentRun, Conversation, Outcome
from groot.agent.prompt import build_pick_up
from groot.agent.speech import Say
from groot.agent.steering import Steering
from groot.config import Effort, Settings
from groot.core.background import BackgroundRun, BackgroundRuns, Line
from groot.core.conversations import Conversations, fresh_start
from groot.core.events import (
    BackgroundTask,
    ClientAction,
    Event,
    EventResult,
    JobName,
    Proposal,
    TimerEvent,
    UserMessage,
)
from groot.core.jobs.base import Job, JobResult
from groot.core.recap import recap_for
from groot.core.tasks import TaskBoard, Unfinished
from groot.domain.intent import (
    Intent,
    PickUp,
    background_word,
    classify,
    looks_at_screen,
    picks_up,
    wants_background,
    wants_front,
    without_background,
    without_queue_words,
)
from groot.domain.text import truncate
from groot.domain.timing import VOICE, Timings
from groot.errors import ConfigError, GrootError
from groot.memory.profile import load_profile
from groot.storage.journal import Journal
from groot.storage.request_log import (
    INSTANT_PROVIDER,
    OTHER,
    TIMER_CLIENT,
    RequestLog,
    RequestRecord,
)
from groot.storage.trace import CURRENT, NO_TRACE, Trace

# What steering answers at once, shown and never read aloud: the screen and
# the task's own reply say the rest.
_STEERED = {
    Intent.STOP: "Stopping.",
    Intent.END: "Okay, stopping.",
    Intent.PAUSE: "Paused. Say continue when you're ready.",
    Intent.RESUME: "Continuing.",
    Intent.CORRECTION: "Got it.",
    Intent.REQUEST: "Got it.",
}
# What a stop, a pause or a resume did to the task in the background.
_BEHIND_STEERED = {
    Intent.STOP: "Stopping",
    Intent.PAUSE: "Paused",
    Intent.RESUME: "Going on with",
}
TITLE_LIMIT = 80
# Instant commands worth remembering: a scroll or what was typed is not.
_KEPT_STEPS = frozenset({"open_app", "open_url"})


log = logging.getLogger(__name__)


@dataclass
class _Queued:
    """A request said while a run worked, to do once it is done. Queued at
    once; its task on the board is filled in when it has one."""

    request: str
    task_id: str | None = None


@dataclass
class _Active:
    """A run in progress, for what the user says while it works."""

    steering: Steering
    task_id: str | None
    can_control: bool
    # The request that started it: steers and queued requests are linked to it.
    request_id: str
    voice_turn: str | None
    # Said while it ran, to do once it is done: (task id, request).
    queued: list[_Queued] = field(default_factory=list)
    # Set for a task that runs in the background.
    behind: BackgroundRun | None = None


@dataclass
class _Trace:
    """What the request log needs to know about one event."""

    client: str
    event_type: str
    now: datetime
    screen: bool = False
    followup: bool = False
    # The user said "new question": nothing from before is brought back.
    fresh: bool = False
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    started: float = field(default_factory=time.monotonic)
    # The run a steer was said to, for the trace.
    parent: str | None = None
    # What the client measured before asking (voice: the pause, transcribing).
    timings: Timings = field(default_factory=Timings)


@dataclass(frozen=True)
class _Ready:
    """A conversation started before its first question, and what it was started with."""

    conversation: Conversation
    profile: str
    effort: Effort | None


class EventHandler:
    def __init__(
        self,
        settings: Settings,
        agent: AgentLoop,
        request_log: RequestLog,
        jobs: Mapping[JobName, Job],
        board: TaskBoard | None = None,
        trace: Trace = NO_TRACE,
        journal: Journal | None = None,
    ) -> None:
        self._settings = settings
        self._journal = journal
        self._board = board
        self._agent = agent
        self._log = request_log
        self._jobs = jobs
        self._trace = trace
        self._conversations = Conversations(timedelta(minutes=settings.conversation_minutes))
        # A new conversation got ready while the user was speaking.
        self._ready: _Ready | None = None
        self._latest_question: str | None = None
        # The last instant command that worked, and when, for "again".
        self._last_instant: instant.Instant | None = None
        self._last_instant_at = 0.0
        # Runs in progress, latest last: steering goes to the latest.
        self._active: list[_Active] = []
        # Tasks on the Mac take turns: there is one pointer.
        self._lane = asyncio.Lock()
        # Tasks in the background, which need no pointer, have their own.
        self._behind = BackgroundRuns()
        self._pending: set[asyncio.Future[None]] = set()

    async def handle(self, event: Event, say: Say | None = None) -> EventResult:
        """`say`, from a voice client, gets a spoken reply a sentence at a
        time while the model writes it (agent/speech.py)."""
        match event:
            case UserMessage():
                return await self._traced(event, say)
            case TimerEvent():
                return await self._on_timer(event)

    async def _traced(self, event: UserMessage, say: Say | None) -> EventResult:
        """A user message on the trace: what was said, everything done for it
        (recorded where it happens, under this request's id) and the reply."""
        trace = _Trace(
            event.client,
            event.type,
            datetime.now(self._settings.tz),
            screen=event.screen is not None,
        )
        self._trace.begin(
            trace.id,
            client=event.client,
            kind="steer" if event.steer else "question",
            text=event.text,
            defer_words=event.overhearing,
            details={
                "screen": event.screen is not None,
                "can_fill": event.can_fill,
                "can_control": event.can_control,
                "in_session": event.in_session,
                "new_conversation": event.new_conversation,
                "voice_ms": dict(event.timings),
            },
        )
        return await self._on_trace(trace, self._on_user_message(event, trace, say))

    async def _on_trace(self, trace: _Trace, work: Awaitable[EventResult]) -> EventResult:
        """`work`, with everything done for it and its outcome on the trace."""
        token = CURRENT.set(trace.id)
        try:
            result = await work
        except (Exception, asyncio.CancelledError) as exc:
            self._trace.end(
                trace.id,
                outcome="cancelled" if isinstance(exc, asyncio.CancelledError) else "error",
                latency_ms=(time.monotonic() - trace.started) * 1000,
                error=f"{type(exc).__name__}: {exc}",
                parent=trace.parent,
            )
            raise
        finally:
            CURRENT.reset(token)
        for action in result.client_actions:
            # What is typed into the user's field is kept as a length only.
            self._trace.step(
                trace.id, "fill", "typed into your field", detail={"characters": len(action.text)}
            )
        self._trace.end(
            trace.id,
            outcome=result.outcome,
            latency_ms=(time.monotonic() - trace.started) * 1000,
            answer=result.answer,
            parent=trace.parent,
        )
        return result

    def forget_conversation(self) -> None:
        """Make the next question start fresh."""
        self._latest_question = None
        self._conversations.forget()

    def follow(self, run_id: str) -> AsyncIterator[Line | None] | None:
        """What happens to a task in the background, for the helper that does
        its steps; None when there is none to follow."""
        return self._behind.follow(run_id)

    def stop_background(self, run_id: str) -> bool:
        return self._behind.stop(run_id)

    async def close(self) -> None:
        """The service is stopping: tasks in the background are cut off."""
        await self._behind.close()

    def prepare(self, *, in_session: bool) -> None:
        """The user has started speaking: get the model ready for the question,
        so its first turn starts sooner. Nothing they said is part of this, and
        their screen isn't looked at: that waits for the question."""
        if self._active:
            return
        conversation = self._conversations.current(
            datetime.now(self._settings.tz), in_session=in_session
        )
        if conversation is not None:
            conversation.session.prepare()
            return
        ready = self._start(in_session=in_session)
        if ready.conversation.session.prepare():
            self._ready = ready

    def _start(self, *, in_session: bool) -> _Ready:
        """A new conversation: the one got ready for this, if there is one."""
        # Read for every new conversation, so edits to profile.md apply at once.
        profile = load_profile(self._settings.profile_path)
        effort = self._settings.session_effort if in_session else None
        ready, self._ready = self._ready, None
        if ready is not None and (ready.profile, ready.effort) == (profile, effort):
            return ready
        return _Ready(self._agent.start(profile, effort=effort), profile, effort)

    async def _on_user_message(
        self, event: UserMessage, trace: _Trace, say: Say | None
    ) -> EventResult:
        for stage, ms in event.timings.items():
            trace.timings.add(VOICE + stage, ms)
        fresh, question = fresh_start(event.text)
        intent = classify(question)
        if (word := background_word(question)) is not None and self._behind.current is not None:
            return self._steer_behind(trace, self._behind.current, question, word)
        if event.steer and event.voice_turn is not None:
            for active in reversed(self._active):
                if active.voice_turn == event.voice_turn:
                    return self._steer(trace, active, question, intent)
            return EventResult(request_id=trace.id, answer="", outcome="ignored", speak=False)
        if self._active and event.steer:
            # To the task on the Mac (the one the voice listener hears over),
            # never a typed question that happens to be running too.
            target = next((a for a in reversed(self._active) if a.can_control), self._active[-1])
            return self._steer(trace, target, question, intent)
        if event.steer:
            # Said to a task that has already finished: the helper no longer
            # takes its steps, so it starts nothing; the user can ask again.
            if intent is Intent.END:
                self.forget_conversation()
            return EventResult(request_id=trace.id, answer="", outcome="ignored", speak=False)
        if fresh or event.new_conversation:
            self.forget_conversation()
        trace.fresh = fresh
        if not question.strip():
            return EventResult(request_id=trace.id, answer="Okay, new question.", outcome="ok")
        if intent is Intent.STOP and not self._active and self._behind.current is not None:
            # Nothing else is running that it could be meant for.
            return self._steer_behind(trace, self._behind.current, question, intent)
        if event.can_control:
            picked = await self._pick_up(trace, event, question, say)
            if picked is not None:
                return picked
            if wants_background(question):
                return await self._send_behind(trace, event, question)
        if event.can_control and self._settings.instant_commands and not self._lane.locked():
            done = await self._instant(trace, question, session=event.in_session)
            if done is not None:
                return done
        self._last_instant = None
        task_id = await self._open_task(
            question,
            queued=event.can_control and self._lane.locked(),
            can_pick_up=event.can_control,
        )
        if event.can_control:
            async with self._lane:
                return await self._run_task(trace, event, question, task_id, say)
        return await self._run_task(trace, event, question, task_id, say)

    def _steer(self, trace: _Trace, active: _Active, said: str, intent: Intent) -> EventResult:
        """What the user said to the run in progress: done at once, answered briefly."""
        steering = active.steering
        trace.parent = active.request_id
        self._trace.step(
            active.request_id,
            "steer",
            intent.value,
            detail={"said": said, "request": trace.id},
        )
        match intent:
            case Intent.FILLER:
                return EventResult(request_id=trace.id, answer="", outcome="ignored", speak=False)
            case Intent.STOP:
                steering.stop()
            case Intent.END:
                steering.stop()
                active.queued.clear()
                self.forget_conversation()
            case Intent.PAUSE:
                steering.pause()
                self._background(self._set_task(active.task_id, "paused"))
            case Intent.RESUME:
                steering.resume()
                self._background(self._set_task(active.task_id, "active"))
            case Intent.QUEUE:
                if steering.stopped:
                    return EventResult(
                        request_id=trace.id, answer="", outcome="ignored", speak=False
                    )
                request = without_queue_words(said)
                answer = f"Next: {truncate(request, TITLE_LIMIT)}"
                entry = _Queued(request)
                # Queued now, so a run finishing meanwhile still sees it.
                active.queued.append(entry)
                steering.followed = True
                self._background(self._track_queued(entry))
                return EventResult(
                    request_id=trace.id, answer=answer, outcome="queued", speak=False
                )
            case _:
                steering.correct(said)
                if active.task_id is not None and self._board is not None:
                    self._background(self._board.correct(active.task_id, said))
        return EventResult(
            request_id=trace.id, answer=_STEERED[intent], outcome="steered", speak=False
        )

    def _steer_behind(
        self, trace: _Trace, run: BackgroundRun, said: str, intent: Intent
    ) -> EventResult:
        """A stop, a pause or a resume meant for the task in the background."""
        trace.parent = run.id
        self._trace.step(run.id, "steer", intent.value, detail={"said": said, "request": trace.id})
        match intent:
            case Intent.STOP:
                run.steering.stop()
            case Intent.PAUSE:
                run.steering.pause()
                self._background(self._set_task(run.task_id, "paused"))
            case _:
                run.steering.resume()
                self._background(self._set_task(run.task_id, "active"))
        run.tell({"paused": run.steering.paused})
        return EventResult(
            request_id=trace.id,
            answer=f"{_BEHIND_STEERED[intent]} “{run.title}”.",
            outcome="steered",
            speak=False,
        )

    async def _send_behind(
        self,
        trace: _Trace,
        event: UserMessage,
        question: str,
        picked: Unfinished | None = None,
    ) -> EventResult:
        """Starts a task in the background and answers at once: the helper
        follows it from here (core/background.py)."""
        title = picked.title if picked else truncate(without_background(question), TITLE_LIMIT)
        if picked is not None:
            task_id: str | None = picked.id
        else:
            task_id = await self._open_task(
                question, title, queued=True, can_pick_up=True, background=True
            )
        ahead = self._behind.current
        run = BackgroundRun(uuid.uuid4().hex, title, task_id)
        self._behind.start(
            run, lambda: self._run_behind(run, event, question, picked, fresh=trace.fresh)
        )
        self._conversations.note(
            f"“{title}” was sent to the background, apart from this conversation. "
            "list_tasks says how far it is.",
            trace.now,
        )
        return EventResult(
            request_id=trace.id,
            answer="Working on it in the background."
            if ahead is None
            else f"Next in the background, after “{ahead.title}”.",
            outcome="background",
            speak=False,
            background=BackgroundTask(id=run.id, title=title),
        )

    async def _run_behind(
        self,
        run: BackgroundRun,
        event: UserMessage,
        question: str,
        picked: Unfinished | None,
        *,
        fresh: bool,
    ) -> EventResult:
        """A task in the background, once it is its turn: a request of its own
        on the trace and in the log, in a conversation of its own."""
        trace = _Trace(
            event.client, "background", datetime.now(self._settings.tz), fresh=fresh, id=run.id
        )
        self._trace.begin(
            trace.id,
            client=event.client,
            kind="background",
            text=question,
            details={"picked_up": picked is not None},
        )
        # Typing needs the user's own field in front, and "in the background"
        # is said to Groot: neither goes along.
        event = event.model_copy(update={"can_fill": False, "overhearing": False})
        return await self._on_trace(trace, self._do_behind(run, trace, event, question, picked))

    async def _do_behind(
        self,
        run: BackgroundRun,
        trace: _Trace,
        event: UserMessage,
        question: str,
        picked: Unfinished | None,
    ) -> EventResult:
        conversation = self._agent.start(load_profile(self._settings.profile_path), background=True)
        if not trace.fresh:
            self._look_back(trace, conversation, question)
        active = _Active(run.steering, run.task_id, True, trace.id, None, behind=run)
        if not run.steering.stopped:
            await self._set_task(run.task_id, "active")
        done = await self._ask(trace, event, question, conversation, active, picked=picked)
        self._keep_exchange(trace, question, done, tainted=conversation.state.read_untrusted)
        outcome = "interrupted" if run.lost else str(done.outcome)
        return self._result(trace, done, outcome)

    async def _pick_up(
        self, trace: _Trace, event: UserMessage, question: str, say: Say | None
    ) -> EventResult | None:
        """Goes on with a task that was cut off, when the user asks for that:
        in so many words, or with a bare "continue" that nothing else could be
        meant for. None when it is an ordinary question."""
        asked = picks_up(question)
        if asked is None:
            return None
        named = asked is PickUp.NAMED or wants_background(question) or wants_front(question)
        if not named:
            if self._active or self._conversations.current(trace.now, in_session=event.in_session):
                return None
            paused = self._behind.current
            if paused is not None and paused.steering.paused:
                return self._steer_behind(trace, paused, question, Intent.RESUME)
        task = None
        if self._board is not None:
            with contextlib.suppress(GrootError):
                task = await self._board.unfinished()
        if task is None:
            if not named:
                return None
            return EventResult(
                request_id=trace.id,
                answer="There is no unfinished task to go on with.",
                outcome="ok",
            )
        behind = wants_background(question) or (task.background and not wants_front(question))
        # Under its own id, so what it did before stays with it.
        await self._set_task(task.id, "queued", background=behind)
        if behind:
            return await self._send_behind(trace, event, task.request, task)
        async with self._lane:
            return await self._run_task(trace, event, task.request, task.id, say, picked=task)

    async def _track_queued(self, entry: _Queued) -> None:
        entry.task_id = await self._open_task(entry.request, queued=True, can_pick_up=True)

    async def _run_task(
        self,
        trace: _Trace,
        event: UserMessage,
        question: str,
        task_id: str | None,
        say: Say | None,
        *,
        picked: Unfinished | None = None,
    ) -> EventResult:
        """The question, then anything the user queued while it ran, in one conversation."""
        self._latest_question = trace.id
        conversation = self._conversations.take(trace.now, in_session=event.in_session)
        trace.followup = conversation is not None
        if conversation is None:
            conversation = self._start(in_session=event.in_session).conversation
            if not trace.fresh:
                self._look_back(trace, conversation, question)
        conversation.notes.extend(
            self._conversations.take_notes(trace.now, in_session=event.in_session)
        )
        self._trace.step(trace.id, "conversation", "follow-up" if trace.followup else "new")
        active = _Active(Steering(), task_id, event.can_control, trace.id, event.voice_turn)
        self._active.append(active)
        await self._set_task(task_id, "active")
        total = AgentRun()
        asked = question
        try:
            run = await self._ask(
                trace, event, question, conversation, active, say=say, picked=picked
            )
            self._keep_exchange(trace, question, run, tainted=conversation.state.read_untrusted)
            total = _combined(total, run)
            while run.outcome is Outcome.OK and active.queued and not active.steering.stopped:
                entry = active.queued.pop(0)
                task_id, asked = entry.task_id, entry.request
                self._trace.step(trace.id, "queued", "next request", detail={"text": asked})
                active.steering = Steering()
                active.task_id = task_id
                await self._set_task(task_id, "active")
                # Normally the replies wait for each other. If the queue arrived
                # after speech began, send only the new answer over that stream.
                run = await self._ask(trace, event, asked, conversation, active, queued=True)
                if total.streamed and say is not None:
                    if run.speak and run.answer:
                        say(run.answer)
                    run.streamed = True
                self._keep_exchange(trace, asked, run, tainted=conversation.state.read_untrusted)
                total = _combined(total, run)
        finally:
            self._active.remove(active)
            for entry in active.queued:
                await self._set_task(entry.task_id, "stopped")
        result = self._result(trace, total, total.outcome)
        if total.outcome is Outcome.STOPPED:
            # Kept, so the next request knows what came before: its transcript
            # is whole (a stopped model call adds nothing, a stopped step is
            # answered "Not run"), but the model must not take the task up again.
            conversation.notes.append(
                f"The user stopped you while you were doing “{truncate(asked, TITLE_LIMIT)}”. "
                "It may be half done. Don't go on with it unless they ask."
            )
        # A reset or newer question can arrive while the provider is answering.
        # A late reply must never replace the user's current conversation.
        if total.outcome in _GOES_ON and self._latest_question == trace.id:
            self._conversations.keep(
                conversation, datetime.now(self._settings.tz), in_session=event.in_session
            )
        return result

    def _result(self, trace: _Trace, run: AgentRun, outcome: str) -> EventResult:
        """What the client gets for a finished run, which this also logs."""
        return EventResult(
            request_id=trace.id,
            answer=run.answer,
            outcome=outcome,
            proposals=[Proposal.of(a) for a in run.proposals],
            client_actions=[ClientAction(kind="fill", text=text) for text in run.fills],
            speak=run.speak,
            streamed=run.streamed,
            timings=self._record(trace, run, outcome),
        )

    async def _ask(
        self,
        trace: _Trace,
        event: UserMessage,
        question: str,
        conversation: Conversation,
        active: _Active,
        *,
        queued: bool = False,
        say: Say | None = None,
        picked: Unfinished | None = None,
    ) -> AgentRun:
        """One request in the run. A queued one was said later: the screen
        captured and the field focused for the first one are not its own.
        `picked` is what is known of a task that goes on after it was cut off."""
        run = AgentRun()
        if picked is not None:
            _tell_done_before(conversation, picked)
        behind = active.behind

        def stepped(text: str) -> None:
            self._background(self._note_step(active.task_id, text))
            if behind is not None:
                behind.tell({"step": text})

        try:
            run = await self._agent.run(
                question,
                conversation,
                now=trace.now,
                request_id=trace.id,
                screen=None if queued else event.screen,
                can_fill=event.can_fill and not queued,
                can_control=event.can_control,
                steering=active.steering,
                task_id=active.task_id,
                look_first=event.can_control
                and behind is None
                and (picked is not None or looks_at_screen(question)),
                say=say,
                overhearing=event.overhearing and not queued,
                background=behind is not None,
                on_step=stepped,
            )
        except GrootError:
            # The transcript may be half-written: the conversation is dropped,
            # but a task on the Mac can be picked up from what the board kept.
            await self._set_task(active.task_id, "interrupted" if active.can_control else "failed")
            self._record(trace, run, "error")
            raise
        if run.outcome is Outcome.OVERHEARD:
            await self._drop_overheard_task(active.task_id)
        elif behind is not None and behind.lost:
            await self._set_task(active.task_id, "interrupted")
        else:
            await self._set_task(
                active.task_id,
                _TASK_STATUS.get(run.outcome, "failed"),
                # What is left needs the front: that is where it goes on.
                background=False if run.outcome is Outcome.UNFINISHED else None,
            )
        return run

    async def _drop_overheard_task(self, task_id: str | None) -> None:
        if self._board is None or task_id is None:
            return
        try:
            await self._board.drop(task_id)
        except GrootError as exc:
            log.warning("an overheard task could not be dropped (%s)", type(exc).__name__)

    def _look_back(self, trace: _Trace, conversation: Conversation, question: str) -> None:
        """Tells a new conversation what came before it, as far as `question` needs."""
        if self._journal is None:
            return
        try:
            recap = recap_for(self._journal, question, trace.now)
        except sqlite3.Error as exc:
            log.warning("the journal could not be read (%s)", type(exc).__name__)
            return
        conversation.recap = recap.text
        conversation.state.read_untrusted = conversation.state.read_untrusted or recap.tainted
        self._trace.step(
            trace.id,
            "recap",
            "earlier today",
            detail={"asked": recap.asked, "answered": recap.answered},
        )

    def _keep_exchange(self, trace: _Trace, question: str, run: AgentRun, *, tainted: bool) -> None:
        """Puts a finished exchange in the journal, once its answer is on its way."""
        journal = self._journal
        unfinished = run.outcome is Outcome.STOPPED and not run.tools_called
        if journal is None or unfinished or run.outcome is Outcome.OVERHEARD:
            return

        def write() -> None:
            try:
                journal.add(trace.now, question, run.answer, tainted=tainted, remember=run.to_learn)
            except sqlite3.Error as exc:
                log.warning("the journal could not be written (%s)", type(exc).__name__)
                return
            if run.to_learn and "learn" in self._jobs:
                self._background(self._learn_now())

        asyncio.get_running_loop().call_soon(write)

    async def _learn_now(self) -> None:
        """Saves what the user just asked to remember, without waiting for the timer."""
        # A failure is logged and tried again by the timer.
        with contextlib.suppress(GrootError):
            await self._on_timer(TimerEvent(job="learn"))

    async def _open_task(
        self,
        question: str,
        title: str | None = None,
        *,
        queued: bool,
        can_pick_up: bool = False,
        background: bool = False,
    ) -> str | None:
        """`can_pick_up` keeps the whole request until the task is done: for one
        on the Mac, which can be cut off half way."""
        if self._board is None:
            return None
        try:
            return await self._board.open(
                title or truncate(question, TITLE_LIMIT),
                queued=queued,
                request=question if can_pick_up else None,
                background=background,
            )
        except GrootError:
            # The board is bookkeeping: a request never fails for it.
            return None

    async def _set_task(
        self, task_id: str | None, status: str, *, background: bool | None = None
    ) -> None:
        if self._board is None or task_id is None:
            return
        with contextlib.suppress(GrootError):
            await self._board.set(task_id, status, background=background)

    async def _note_step(self, task_id: str | None, text: str) -> None:
        if self._board is None or task_id is None:
            return
        with contextlib.suppress(GrootError):
            await self._board.step(task_id, text)

    def _background(self, work: Coroutine[object, object, None]) -> None:
        """Bookkeeping that must not delay the answer to a steer."""
        task = asyncio.ensure_future(work)
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _instant(self, trace: _Trace, question: str, *, session: bool) -> EventResult | None:
        """Scrolling, tabs and the like, done without the model (agent/instant.py);
        in a conversation, opening and searching too. None when the question
        isn't one, or it can't run here."""
        command = (
            instant.match(question)
            or (instant.match_session(question) if session else None)
            or instant.repeat(
                question, self._last_instant, since=time.monotonic() - self._last_instant_at
            )
        )
        if command is None:
            return None
        run = await self._agent.run_instant(
            command, can_control=True, now=trace.now, request_id=trace.id
        )
        if run is None:
            return None
        worked = not run.must_speak
        self._last_instant = command if worked else None
        self._last_instant_at = time.monotonic()
        self._conversations.note(
            f"The user said “{question}”; Groot did it without you "
            f"({command.describe()}): {run.answer}",
            trace.now,
        )
        if worked and any(step.tool in _KEPT_STEPS for step in command.steps):
            self._keep_exchange(trace, question, run, tainted=False)
        timings = self._record(trace, run, "ok" if worked else "error", provider=INSTANT_PROVIDER)
        return EventResult(
            request_id=trace.id,
            answer=run.answer,
            outcome=run.outcome,
            speak=run.speak,
            timings=timings,
        )

    async def _on_timer(self, event: TimerEvent) -> EventResult:
        job = self._jobs.get(event.job)
        if job is None:
            raise ConfigError(f"no job registered for {event.job!r}")
        trace = _Trace(TIMER_CLIENT, f"timer:{event.job}", datetime.now(self._settings.tz))
        result = JobResult(summary="")
        try:
            result = await job.run(trace.now)
        except GrootError as exc:
            self._record(
                trace, AgentRun(usage=result.usage, tools_called=result.tools_called), "error"
            )
            self._trace_job(trace, event.job, "error", error=str(exc))
            raise
        if not result.quiet:
            self._record(
                trace, AgentRun(usage=result.usage, tools_called=result.tools_called), "ok"
            )
            self._trace_job(trace, event.job, "ok", answer=result.summary)
        return EventResult(request_id=trace.id, answer=result.summary, outcome="ok")

    def _trace_job(
        self,
        trace: _Trace,
        job: str,
        outcome: str,
        *,
        answer: str = "",
        error: str | None = None,
    ) -> None:
        """A timer job that did something (quiet checks are left out)."""
        self._trace.begin(trace.id, client=TIMER_CLIENT, kind="job", text=job)
        self._trace.end(
            trace.id,
            outcome=outcome,
            latency_ms=(time.monotonic() - trace.started) * 1000,
            answer=answer,
            error=error,
        )

    def _record(
        self, trace: _Trace, run: AgentRun, outcome: str, *, provider: str | None = None
    ) -> dict[str, int]:
        """Logs the request; returns where its time went, in milliseconds per stage."""
        latency = (time.monotonic() - trace.started) * 1000
        timings = Timings()
        timings.merge(trace.timings)
        timings.merge(run.timings)
        self._log.add(
            RequestRecord(
                id=trace.id,
                created_at=trace.now,
                client=trace.client,
                event_type=trace.event_type,
                provider=provider or self._agent.provider.name,
                model="" if provider else self._agent.provider.model,
                outcome=outcome,
                tools_called=run.tools_called,
                usage=run.usage,
                latency_ms=round(latency),
                screen=trace.screen,
                followup=trace.followup,
                timings=timings,
            )
        )
        # Ids, counts and times only, as in the request log: never what was said.
        log.info(
            "request %s %s %s %s in %d ms, %d tools, %d+%d tokens",
            trace.id[:8],
            trace.client,
            trace.event_type,
            outcome,
            latency,
            len(run.tools_called),
            run.usage.input_tokens,
            run.usage.output_tokens,
        )
        timings.add(OTHER, max(0.0, latency - run.timings.total_ms()))
        return timings.as_ms()


_TASK_STATUS = {
    Outcome.OK: "done",
    Outcome.STOPPED: "stopped",
    Outcome.UNFINISHED: "interrupted",
    Outcome.MAX_ROUNDS: "interrupted",
}
# A conversation whose last question ended so can be followed up on.
_GOES_ON = (Outcome.OK, Outcome.STOPPED, Outcome.OVERHEARD)


def _tell_done_before(conversation: Conversation, task: Unfinished) -> None:
    """Puts how far a cut-off task got before its request. Its steps and notes
    may repeat a screen, so the conversation is tainted as reading it would."""
    before = build_pick_up(
        stopped=task.stopped,
        updated=task.updated,
        corrections=task.corrections,
        progress=task.progress,
        steps=task.steps,
    )
    conversation.recap = "\n\n".join(part for part in (conversation.recap, before) if part)
    if task.steps or task.progress:
        conversation.state.read_untrusted = True


def _combined(total: AgentRun, run: AgentRun) -> AgentRun:
    """One reply for a request and the ones queued behind it."""
    if not total.tools_called and not total.answer and not total.timings.stages:
        return run
    timings = Timings()
    timings.merge(total.timings)
    timings.merge(run.timings)
    return AgentRun(
        answer="\n".join(a for a in (total.answer, run.answer) if a),
        outcome=run.outcome,
        usage=total.usage + run.usage,
        tools_called=total.tools_called + run.tools_called,
        proposals=total.proposals + run.proposals,
        fills=total.fills + run.fills,
        controlled=total.controlled or run.controlled,
        must_speak=total.must_speak or run.must_speak,
        speak=total.speak or run.speak,
        streamed=total.streamed and run.streamed,
        timings=timings,
    )
