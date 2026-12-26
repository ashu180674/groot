"""Groot improving itself: what a finding and an improvement are, and the only
ways an improvement may move from one state to the next."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

FindingKind = Literal["bug", "slowdown", "slow", "suggestion"]
Severity = Literal["high", "review"]


class FindingState(StrEnum):
    OPEN = "open"
    # An improvement for it is queued, running or waiting for review.
    PLANNED = "planned"
    # An improvement for it was accepted.
    ADDRESSED = "addressed"
    DISMISSED = "dismissed"


class State(StrEnum):
    QUEUED = "queued"
    PREPARING = "preparing"
    DEVELOPING = "developing"
    CHECKING = "checking"
    # Developed and checked. Only the user moves it on from here.
    REVIEW = "review"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    FAILED = "failed"
    CANCELLED = "cancelled"
    # The process doing it went away.
    INTERRUPTED = "interrupted"


RUNNING = (State.PREPARING, State.DEVELOPING, State.CHECKING)
RESTARTABLE = (State.QUEUED, State.FAILED, State.CANCELLED, State.INTERRUPTED)
ENDED_BADLY = frozenset({State.FAILED, State.CANCELLED, State.INTERRUPTED})

NEXT: dict[State, frozenset[State]] = {
    State.QUEUED: frozenset({State.PREPARING, State.REJECTED, State.CANCELLED}),
    State.PREPARING: frozenset({State.DEVELOPING}) | ENDED_BADLY,
    State.DEVELOPING: frozenset({State.CHECKING}) | ENDED_BADLY,
    # Back to developing when a check failed and an attempt is left.
    State.CHECKING: frozenset({State.DEVELOPING, State.REVIEW}) | ENDED_BADLY,
    State.REVIEW: frozenset({State.ACCEPTED, State.REJECTED}),
    State.ACCEPTED: frozenset(),
    State.REJECTED: frozenset(),
    State.FAILED: frozenset({State.PREPARING, State.REJECTED}),
    State.CANCELLED: frozenset({State.PREPARING, State.REJECTED}),
    State.INTERRUPTED: frozenset({State.PREPARING, State.REJECTED}),
}


@dataclass(frozen=True)
class Finding:
    """Something Groot does badly, with the numbers that show it. Never what was
    asked or answered: a finding goes into the brief a coding agent is sent."""

    id: str
    kind: FindingKind
    title: str
    # The stage, tool or logger it is about ("model", "tool:computer__click").
    area: str
    severity: Severity
    occurrences: int
    first_seen: datetime
    last_seen: datetime
    advice: str
    evidence: list[dict[str, Any]] = field(default_factory=list)
    state: FindingState = FindingState.OPEN


@dataclass(frozen=True)
class Improvement:
    """A task Groot gave itself: one finding, worked on in a private copy of the code."""

    id: str
    finding_id: str
    title: str
    state: State
    brief: str
    created_at: datetime
    updated_at: datetime
    attempt: int = 0
    agent: str = ""
    # The commit it started from and, once checked, the commit under review.
    base: str = ""
    commit: str = ""
    branch: str = ""
    error: str = ""
    report: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Progress:
    """One line of an improvement's log."""

    at: datetime
    state: State
    message: str
