"""Events: every trigger enters Groot as one of these.

A new trigger (phone message, webhook) is a new model here plus a branch in
EventHandler.handle. Clients stay thin.
"""

import json
import textwrap
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from groot.domain.screen import ScreenCapture
from groot.domain.timing import VoiceStage
from groot.storage.actions import PendingAction


class UserMessage(BaseModel):
    type: Literal["user_message"] = "user_message"
    text: str = Field(min_length=1, max_length=4000)
    client: str = Field(default="unknown", pattern=r"^[a-z0-9_-]{1,32}$")
    # The front window, sent only when the user pressed the screen hotkey.
    screen: ScreenCapture | None = None
    # Whether the client can type into the user's focused field.
    can_fill: bool = False
    # Whether the client can do steps on the user's Mac while they watch.
    can_control: bool = False
    # Start fresh instead of following up on the last conversation.
    new_conversation: bool = False
    # Said in a conversation session: follows up however long the pause was.
    in_session: bool = False
    # Heard over an open microphone without Groot's name: it may be meant for
    # someone else, and then gets no reply.
    overhearing: bool = False
    # Said while a task was running, to that task: a stop, a pause, a
    # correction or something to do next. Never starts a task of its own.
    steer: bool = False
    # With `steer`: only because the user has something else to say. The task goes on
    # in the background if it can, and stops if it can't.
    make_way: bool = False
    # Where the user can be told of work that goes on in the background: the device
    # whose voice runtime asks for it (core/finished.py). Without it, none does.
    device: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    # Written in a chat app: the user doesn't see the Mac, or what is on its board.
    away: bool = False
    # The message from Groot this one answers, such as a notification.
    about: str | None = Field(default=None, max_length=4000)
    # When it was written, if Groot was away then and only gets it now.
    sent_at: datetime | None = None
    # A voice or chat turn and its steers share this id. A late stop must never
    # interrupt a different turn, even on the same device.
    voice_turn: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    # What the voice client spent before asking, in milliseconds: waiting for
    # the pause that ends a question, turning speech into text, and for the Mac
    # helper to take the question. Numbers only, for `groot perf`.
    timings: dict[VoiceStage, Annotated[int, Field(ge=0, le=600_000)]] = {}


JobName = Literal[
    "morning_briefing", "mail_alerts", "heads_up", "purge", "reminders", "learn", "made_tools"
]


class TimerEvent(BaseModel):
    """Fired by the scheduler, or on demand by `groot run-job`."""

    type: Literal["timer"] = "timer"
    job: JobName


type Event = Annotated[UserMessage | TimerEvent, Field(discriminator="type")]


AGENT_RUN = "workspace__start_run"


class Proposal(BaseModel):
    """A write the model proposed, shown in full so you can confirm it."""

    id: str
    tool: str
    permission: str
    arguments: dict[str, object]
    # Proposed after reading other people's text: worth a closer look.
    tainted: bool = False

    @classmethod
    def of(cls, action: PendingAction) -> "Proposal":
        return cls(
            id=action.id,
            tool=action.tool,
            permission=action.permission.value,
            arguments=action.arguments,
            tainted=action.tainted,
        )

    @property
    def title(self) -> str:
        """The tool in words: `rules__send_email` is "Send email"."""
        return self.tool.rpartition("__")[2].replace("_", " ").capitalize()

    @property
    def cautions(self) -> list[str]:
        """What to know before saying yes."""
        lines = []
        if self.tainted:
            lines.append(
                "Groot had read other people's text before this: check it is what you want."
            )
        if self.tool == AGENT_RUN:
            lines.append("Shares the brief and listed entries and files with the agent provider.")
            lines.append("Usage may cost money.")
        return lines

    @property
    def details(self) -> str:
        """Every argument, in full: this is exactly what runs."""
        if self.tool == AGENT_RUN:
            return json.dumps(self.arguments, indent=2, ensure_ascii=False, sort_keys=True)
        arguments = dict(self.arguments)
        script = arguments.pop("script", None) if self.tool.startswith("toolbox__") else None
        lines = [f"  {key}: {value}" for key, value in sorted(arguments.items())]
        if script is not None:
            lines.append(f"  script:\n{textwrap.indent(str(script), '    ')}")
        return "\n".join(lines)


class ClientAction(BaseModel):
    """Something the client does on the user's Mac after the answer arrives."""

    kind: Literal["fill"]
    text: str


class BackgroundTask(BaseModel):
    """A task that goes on in the background after the answer: the helper follows
    it (GET /background/{id}) and does its steps meanwhile."""

    id: str
    title: str


class EventResult(BaseModel):
    request_id: str
    answer: str
    outcome: str
    proposals: list[Proposal] = []
    client_actions: list[ClientAction] = []
    # Whether a voice client reads the answer aloud. False only when a task on
    # the Mac plainly worked and the screen already shows it; the answer is
    # still returned for the client to show.
    speak: bool = True
    # An emoji for the client to show beside Groot, now and then, for talk that
    # wasn't meant for it (outcome "overheard"). There is no answer then.
    reaction: str = ""
    # Whether the answer was already sent to the voice client a sentence at a
    # time (POST /events/stream), so it must not be said again.
    streamed: bool = False
    # Where the time went, in milliseconds per stage (see domain/timing.py).
    timings: dict[str, int] = {}
    # Set when the answer only says that a task goes on in the background.
    background: BackgroundTask | None = None
