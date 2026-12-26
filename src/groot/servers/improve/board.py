"""Shows an improvement on Groot's own task list, beside what the user asked for."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from groot.domain.text import truncate
from groot.servers.tasks.server import NOTE_LIMIT, TITLE_LIMIT
from groot.servers.tasks.store import NoteKind, Status, TaskStore


class TaskListBoard:
    def __init__(self, store: TaskStore) -> None:
        self._store = store

    def opened(self, title: str) -> str:
        return self._store.add(truncate(title, TITLE_LIMIT), Status.ACTIVE, _now()).id

    def noted(self, task: str, note: str) -> None:
        with _gone_is_fine():
            self._store.add_note(task, NoteKind.PROGRESS, truncate(note, NOTE_LIMIT), _now())

    def closed(self, task: str, status: str) -> None:
        self._store.set_status(task, Status(status), _now())


def open_board(path: Path) -> TaskListBoard:
    return TaskListBoard(TaskStore(path))


@contextmanager
def _gone_is_fine() -> Iterator[None]:
    """The list is bookkeeping: a task dropped from it never stops the work."""
    try:
        yield
    except KeyError:
        return


def _now() -> datetime:
    return datetime.now(UTC)
