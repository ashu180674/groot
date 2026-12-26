"""The states of an improvement on disk: only the allowed moves, one at a time,
and nothing left looking as if it still ran."""

import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from groot.domain.improvement import NEXT, RUNNING, FindingState, State
from groot.servers.improve.analysis import report_problem
from groot.storage.improvements import LOST_AFTER, ImproveError, ImprovementStore

NOW = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> ImprovementStore:
    return ImprovementStore(tmp_path / "improve.db")


def queued(store: ImprovementStore, title: str = "It crashes") -> str:
    finding = report_problem(store, "bug", title, "", NOW)
    return store.plan(finding, "The brief", NOW).id


def test_the_file_is_the_owners_alone(store: ImprovementStore, tmp_path: Path) -> None:
    # Act
    mode = stat.S_IMODE((tmp_path / "improve.db").stat().st_mode)

    # Assert
    assert mode == 0o600


def test_every_state_but_the_last_ones_leads_somewhere() -> None:
    # Act
    ends = {state for state in State if not NEXT[state]}

    # Assert
    assert ends == {State.ACCEPTED, State.REJECTED}
    # Only the user's decision follows a review.
    assert NEXT[State.REVIEW] == ends


def test_an_improvement_moves_through_its_states_and_keeps_a_log(store: ImprovementStore) -> None:
    # Arrange
    ref = queued(store)

    # Act
    store.claim(ref, "claude", NOW)
    store.move(ref, State.DEVELOPING, "Attempt 1", NOW, attempt=1, base="abc")
    store.move(ref, State.CHECKING, "Checking", NOW)
    store.keep_report(ref, "def", {"summary": "Fixed"})
    item = store.move(ref, State.REVIEW, "Ready", NOW)

    # Assert
    assert (item.state, item.attempt, item.base, item.commit) == (State.REVIEW, 1, "abc", "def")
    assert item.report == {"summary": "Fixed"}
    assert [p.state for p in store.progress(ref)] == [
        State.QUEUED,
        State.PREPARING,
        State.DEVELOPING,
        State.CHECKING,
        State.REVIEW,
    ]


def test_a_move_that_is_not_allowed_changes_nothing(store: ImprovementStore) -> None:
    # Arrange
    ref = queued(store)

    # Act & Assert
    with pytest.raises(ImproveError, match="it can't become accepted"):
        store.move(ref, State.ACCEPTED, "Skip the review", NOW)
    assert store.get(ref).state is State.QUEUED
    assert len(store.progress(ref)) == 1


def test_a_finding_has_one_open_improvement_at_a_time(store: ImprovementStore) -> None:
    # Arrange
    ref = queued(store)
    finding = store.finding(store.get(ref).finding_id)

    # Act & Assert
    assert finding.state is FindingState.PLANNED
    with pytest.raises(ImproveError, match=f"already has {ref}"):
        store.plan(finding, "Again", NOW)
    store.move(ref, State.REJECTED, "No", NOW)
    assert store.finding(finding.id).state is FindingState.OPEN
    assert store.plan(finding, "Again", NOW).state is State.QUEUED


def test_only_one_improvement_runs_at_a_time(store: ImprovementStore, tmp_path: Path) -> None:
    # Arrange: the service and a command, each with the file open.
    first, second = queued(store, "One"), queued(store, "Two")
    other = ImprovementStore(tmp_path / "improve.db")
    store.claim(first, "claude", NOW)

    # Act & Assert
    with pytest.raises(ImproveError, match=f"{first} is running"):
        other.claim(second, "claude", NOW)


@pytest.mark.parametrize("state", RUNNING)
def test_work_whose_process_is_gone_is_marked_interrupted_and_can_be_redone(
    store: ImprovementStore, state: State
) -> None:
    # Arrange: a process that has ended.
    ref = queued(store)
    store.claim(ref, "claude", NOW)
    for step in RUNNING[1 : RUNNING.index(state) + 1]:
        store.move(ref, step, "Next", NOW)
    store._db.execute("UPDATE improvements SET pid=?", (_ended_pid(),))

    # Act
    lost = store.recover(NOW)

    # Assert
    assert lost == [ref]
    assert store.get(ref).state is State.INTERRUPTED
    assert store.claim(ref, "claude", NOW).state is State.PREPARING


def _ended_pid() -> int:
    pid = os.spawnlp(os.P_NOWAIT, "true", "true")
    os.waitpid(pid, 0)
    return pid


def test_silence_for_too_long_is_an_interruption_too(store: ImprovementStore) -> None:
    # Arrange: this very process, which is alive but no longer says so.
    ref = queued(store)
    store.claim(ref, "claude", NOW)

    # Act
    early = store.recover(NOW + LOST_AFTER)
    late = store.recover(NOW + LOST_AFTER + timedelta(seconds=1))

    # Assert
    assert (early, late) == ([], [ref])


def test_stopping_reaches_the_running_process_with_its_next_heartbeat(
    store: ImprovementStore,
) -> None:
    # Arrange
    ref = queued(store)
    store.claim(ref, "claude", NOW)
    before = store.beat(ref, NOW)

    # Act
    item = store.ask_to_stop(ref, NOW)

    # Assert
    assert item.state is State.PREPARING
    assert (before, store.beat(ref, NOW)) == (False, True)


def test_stopping_what_never_started_or_is_over(store: ImprovementStore) -> None:
    # Arrange
    ref = queued(store)

    # Act
    item = store.ask_to_stop(ref, NOW)

    # Assert
    assert item.state is State.CANCELLED
    with pytest.raises(ImproveError, match="nothing to cancel"):
        store.ask_to_stop(ref, NOW)


def test_an_unknown_id_says_where_to_look(store: ImprovementStore) -> None:
    # Act & Assert
    with pytest.raises(ImproveError, match="see `groot improve`"):
        store.get("i000000")
    with pytest.raises(ImproveError, match="see `groot improve`"):
        store.finding("f000000")
