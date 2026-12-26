"""The conversation the user can follow up on.

A question asked within `window` of the last answer continues that
conversation; anything later, or a question starting "new question", starts
fresh. A question asked in a conversation session (the helper's ⌥⇧/, which
keeps listening until it is pressed again) continues it however long the pause
was. There is one user, so there is one conversation, whichever client asks.
It lives in memory only: a restart forgets it. What was asked and answered stays
in the journal, which the next conversation starts from (`core/recap.py`).
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from groot.agent.loop import Conversation

# Ordinary follow-ups start fresh at this limit. Explicit sessions end on reset.
MAX_QUESTIONS = 10

_FRESH_START = re.compile(r"^\s*new (?:question|topic|conversation)\b[\s,.:;!?-]*", re.IGNORECASE)


def fresh_start(text: str) -> tuple[bool, str]:
    """Whether `text` asks to start fresh ("New question: ..."), and the question without it."""
    match = _FRESH_START.match(text)
    if match is None:
        return False, text
    return True, text[match.end() :]


@dataclass
class _Kept:
    conversation: Conversation
    last_answer: datetime


@dataclass(frozen=True)
class _Note:
    at: datetime
    text: str
    tainted: bool


# Notes kept for the next question: enough for a run of quick commands.
MAX_NOTES = 10


class Conversations:
    def __init__(self, window: timedelta) -> None:
        self._window = window
        self._kept: _Kept | None = None
        self._notes: list[_Note] = []

    def note(self, text: str, now: datetime, *, tainted: bool = False) -> None:
        """Something done that the model's transcript doesn't show ("open
        YouTube", done without the model): told to it with the next question.
        `tainted`: it may hold what other people wrote."""
        self._notes = [*self._notes, _Note(now, text, tainted)][-MAX_NOTES:]

    def take_notes(self, now: datetime, *, in_session: bool = False) -> tuple[list[str], bool]:
        """The notes for the next question, emptied, and whether any is tainted. Outside
        a session, only those as recent as a follow-up would be."""
        notes, self._notes = self._notes, []
        recent = [note for note in notes if in_session or now - note.at <= self._window]
        return [note.text for note in recent], any(note.tainted for note in recent)

    def take(self, now: datetime, *, in_session: bool = False) -> Conversation | None:
        """The conversation to continue, if one is still open.

        An explicit session continues across pauses and question counts.
        Taking it empties the slot, so a second question asked before the first
        is answered starts its own conversation instead of sharing a transcript.
        """
        conversation = self.current(now, in_session=in_session)
        self._kept = None
        return conversation

    def current(self, now: datetime, *, in_session: bool = False) -> Conversation | None:
        """The conversation a question asked now would continue, left in its slot."""
        kept = self._kept
        if kept is None:
            return None
        if not in_session and (
            now - kept.last_answer > self._window or kept.conversation.questions >= MAX_QUESTIONS
        ):
            return None
        return kept.conversation

    def keep(self, conversation: Conversation, now: datetime, *, in_session: bool = False) -> None:
        """Keep a conversation whose last question was answered, for follow-ups.

        A session keeps it even with follow-ups turned off: that is what it is for.
        """
        if in_session or self._window > timedelta(0):
            self._kept = _Kept(conversation, now)

    def replace(self, kept: Conversation, by: Conversation, now: datetime) -> bool:
        """Continue `by` instead of `kept`, if that is still the one kept."""
        if self._kept is None or self._kept.conversation is not kept:
            return False
        self._kept = _Kept(by, now)
        return True

    def forget(self) -> None:
        self._kept = None
        self._notes = []
