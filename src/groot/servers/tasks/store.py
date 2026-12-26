"""Tasks on disk: one SQLite file, owned by the tasks server.

A task is one thing the user asked Groot to do: its title, where it stands
(queued, active, paused, in the background, done, failed, stopped by the user, or interrupted when
Groot went away or an error cut it off), the corrections the user made while it ran, the
steps it took, the progress notes the model left and, for a long one, its plan: the parts,
and what each turned up. A task that is not finished also keeps the whole request, redacted,
so it can be picked up again; it goes once the task is done or has failed for good. Context
notes belong to no task: facts about the work that later tasks can reuse. Kept apart from
the request log, which never holds what was asked, and dropped after the retention period.
Migrations are append-only, as in storage/database.py.
"""

import os
import secrets
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from groot.servers.process import is_elsewhere

MIGRATIONS: tuple[str, ...] = (
    # 1: tasks and their notes. Times are UTC, so text order is time order.
    """
    CREATE TABLE tasks (
        id          TEXT PRIMARY KEY,
        title       TEXT NOT NULL,
        status      TEXT NOT NULL,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    );
    CREATE TABLE notes (
        id          TEXT PRIMARY KEY,
        task_id     TEXT REFERENCES tasks (id) ON DELETE CASCADE,
        kind        TEXT NOT NULL,
        text        TEXT NOT NULL,
        created_at  TEXT NOT NULL
    );
    CREATE INDEX notes_task ON notes (task_id, created_at);
    """,
    # 2: the server process that opened a task, to tell when nobody is on it any more.
    "ALTER TABLE tasks ADD COLUMN owner INTEGER;",
    # 3: the plan of a long task: its parts, and what each one turned up.
    """
    CREATE TABLE parts (
        task_id     TEXT NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
        position    INTEGER NOT NULL,
        text        TEXT NOT NULL,
        status      TEXT NOT NULL,
        found       TEXT NOT NULL,
        PRIMARY KEY (task_id, position)
    );
    """,
    # 4: what an unfinished task needs to be picked up again.
    """
    ALTER TABLE tasks ADD COLUMN request TEXT;
    ALTER TABLE tasks ADD COLUMN background INTEGER NOT NULL DEFAULT 0;
    """,
)


class Status(StrEnum):
    QUEUED = "queued"
    ACTIVE = "active"
    PAUSED = "paused"
    # It goes on while the user does something else.
    BACKGROUND = "background"
    DONE = "done"
    FAILED = "failed"
    # The user stopped it.
    STOPPED = "stopped"
    # Groot went away while it was open, or an error or the step limit cut it off.
    INTERRUPTED = "interrupted"


OPEN = (Status.QUEUED, Status.ACTIVE, Status.PAUSED, Status.BACKGROUND)
# Can be picked up where it was left.
UNFINISHED = (Status.STOPPED, Status.INTERRUPTED)
# Over: what was asked is no longer needed.
FINISHED = (Status.DONE, Status.FAILED)
# An open task untouched this long has no run behind it any more (a pause
# itself ends after 10 minutes).
STALE_AFTER = timedelta(minutes=30)


class NoteKind(StrEnum):
    PROGRESS = "progress"
    # A step Groot did on the Mac, in a few words.
    STEP = "step"
    CORRECTION = "correction"
    CONTEXT = "context"


class PartStatus(StrEnum):
    TODO = "todo"
    DONE = "done"
    # Something was in the way: `found` says what.
    BLOCKED = "blocked"


@dataclass(frozen=True)
class Part:
    """One part of a long task's plan."""

    number: int
    text: str
    status: PartStatus = PartStatus.TODO
    found: str = ""


@dataclass(frozen=True)
class Note:
    id: str
    kind: NoteKind
    text: str
    created_at: datetime


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    status: Status
    created_at: datetime
    updated_at: datetime
    notes: list[Note] = field(default_factory=list)
    # The whole request, redacted, while the task may still be picked up.
    request: str | None = None
    background: bool = False

    plan: list[Part] = field(default_factory=list)

    @property
    def left(self) -> int:
        """How many parts of the plan are still to do."""
        return sum(part.status is PartStatus.TODO for part in self.plan)

    def texts(self, kind: NoteKind) -> list[str]:
        """Its notes of one kind, oldest first."""
        return [note.text for note in self.notes if note.kind is kind]


class TaskStore:
    def __init__(self, path: Path | None, *, owner: int | None = None) -> None:
        self._owner = os.getpid() if owner is None else owner
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            # Notes and plans hold what a task found: for the user's eyes only.
            path.touch(mode=0o600)
            path.chmod(0o600)
        self._conn = sqlite3.connect(path or ":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        (version,) = self._conn.execute("PRAGMA user_version").fetchone()
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            with self._conn:
                self._conn.executescript(script)
                self._conn.execute(f"PRAGMA user_version = {number}")

    def add(
        self,
        title: str,
        status: Status,
        now: datetime,
        *,
        request: str | None = None,
        background: bool = False,
    ) -> Task:
        task = Task(
            f"t{secrets.token_hex(3)}",
            title,
            status,
            now,
            now,
            request=request,
            background=background,
        )
        with self._conn:
            self._conn.execute(
                "INSERT INTO tasks (id, title, status, created_at, updated_at, owner, request,"
                " background) VALUES (?,?,?,?,?,?,?,?)",
                (
                    task.id,
                    title,
                    status.value,
                    _utc(now),
                    _utc(now),
                    self._owner,
                    request,
                    background,
                ),
            )
        return task

    def remove(self, task_id: str) -> bool:
        """Drops a task and its notes, as if it had never been opened."""
        with self._conn:
            cursor = self._conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return cursor.rowcount == 1

    def set_status(self, task_id: str, status: Status, now: datetime) -> bool:
        changed = self._update(task_id, "status", status.value, now)
        if status in FINISHED:
            with self._conn:
                self._conn.execute("UPDATE tasks SET request = NULL WHERE id = ?", (task_id,))
        return changed

    def set_background(self, task_id: str, background: bool, now: datetime) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE tasks SET background = ?, updated_at = ? WHERE id = ?",
                (background, _utc(now), task_id),
            )
        return cursor.rowcount == 1

    def unfinished(self, since: datetime) -> Task | None:
        """The latest task that was cut off after `since` and can be picked up."""
        marks = ",".join("?" * len(UNFINISHED))
        found = self._select(
            f"WHERE status IN ({marks}) AND request IS NOT NULL AND updated_at >= ?"
            " ORDER BY updated_at DESC LIMIT 1",
            *UNFINISHED,
            _utc(since),
        )
        return found[0] if found else None

    def set_title(self, task_id: str, title: str, now: datetime) -> bool:
        return self._update(task_id, "title", title, now)

    def add_note(self, task_id: str | None, kind: NoteKind, text: str, now: datetime) -> Note:
        note = Note(f"n{secrets.token_hex(3)}", kind, text, now)
        with self._conn:
            if task_id is not None:
                self._touch(task_id, now)
            self._conn.execute(
                "INSERT INTO notes (id, task_id, kind, text, created_at) VALUES (?,?,?,?,?)",
                (note.id, task_id, kind.value, text, _utc(now)),
            )
        return note

    def set_plan(self, task_id: str, parts: Sequence[str], now: datetime) -> None:
        """Replaces the parts still to do; what was finished stays, with what it found."""
        with self._conn:
            self._touch(task_id, now)
            self._conn.execute(
                "DELETE FROM parts WHERE task_id = ? AND status = ?",
                (task_id, PartStatus.TODO.value),
            )
            (last,) = self._conn.execute(
                "SELECT COALESCE(MAX(position), 0) FROM parts WHERE task_id = ?", (task_id,)
            ).fetchone()
            self._conn.executemany(
                "INSERT INTO parts (task_id, position, text, status, found) VALUES (?,?,?,?,'')",
                [
                    (task_id, position, text, PartStatus.TODO.value)
                    for position, text in enumerate(parts, start=last + 1)
                ],
            )

    def finish_part(
        self, task_id: str, number: int, status: PartStatus, found: str, now: datetime
    ) -> bool:
        with self._conn:
            self._touch(task_id, now)
            cursor = self._conn.execute(
                "UPDATE parts SET status = ?, found = ? WHERE task_id = ? AND position = ?",
                (status.value, found, task_id, number),
            )
        return cursor.rowcount == 1

    def remove_context(self, note_id: str) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM notes WHERE id = ? AND kind = ?", (note_id, NoteKind.CONTEXT.value)
            )
        return cursor.rowcount == 1

    def get(self, task_id: str) -> Task | None:
        tasks = self._select("WHERE id = ?", task_id)
        return tasks[0] if tasks else None

    def recent(self, *, finished: int) -> list[Task]:
        """Open tasks oldest first, then the latest `finished` ones, newest first."""
        marks = ",".join("?" * len(OPEN))
        opened = self._select(f"WHERE status IN ({marks}) ORDER BY created_at", *OPEN)
        closed = self._select(
            f"WHERE status NOT IN ({marks}) ORDER BY updated_at DESC LIMIT ?", *OPEN, str(finished)
        )
        return opened + closed

    def contexts(self) -> list[Note]:
        rows = self._conn.execute(
            "SELECT id, kind, text, created_at FROM notes WHERE task_id IS NULL ORDER BY created_at"
        )
        return [_note(r) for r in rows]

    def close_open(self, now: datetime, *, idle: timedelta = STALE_AFTER) -> list[Task]:
        """Tasks left open by a service that has gone were cut off, and so was
        any untouched for `idle`: returned as they were. The rest belong to the service
        that is running while a CLI command starts its own copy of this server."""
        marks = ",".join("?" * len(OPEN))
        rows = self._conn.execute(
            f"SELECT id, owner, updated_at FROM tasks WHERE status IN ({marks})", OPEN
        ).fetchall()
        left = [
            task
            for row in rows
            if row["updated_at"] < _utc(now - idle) or not is_elsewhere(row["owner"])
            if (task := self.get(row["id"])) is not None
        ]
        with self._conn:
            self._conn.executemany(
                "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
                [(Status.INTERRUPTED.value, _utc(now), task.id) for task in left],
            )
        return left

    def purge(self, before: datetime) -> None:
        """Drops finished tasks and context notes last touched before `before`."""
        marks = ",".join("?" * len(OPEN))
        with self._conn:
            self._conn.execute(
                f"DELETE FROM tasks WHERE updated_at < ? AND status NOT IN ({marks})",
                (_utc(before), *OPEN),
            )
            self._conn.execute(
                "DELETE FROM notes WHERE task_id IS NULL AND created_at < ?", (_utc(before),)
            )

    def forget_requests(self, before: datetime) -> None:
        """Drops the whole requests of tasks nobody picked up in time."""
        marks = ",".join("?" * len(OPEN))
        with self._conn:
            self._conn.execute(
                f"UPDATE tasks SET request = NULL WHERE updated_at < ? AND status NOT IN ({marks})",
                (_utc(before), *OPEN),
            )

    def _update(self, task_id: str, column: str, value: str, now: datetime) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                f"UPDATE tasks SET {column} = ?, updated_at = ? WHERE id = ?",
                (value, _utc(now), task_id),
            )
        return cursor.rowcount == 1

    def _touch(self, task_id: str, now: datetime) -> None:
        cursor = self._conn.execute(
            "UPDATE tasks SET updated_at = ? WHERE id = ?", (_utc(now), task_id)
        )
        if cursor.rowcount != 1:
            raise KeyError(task_id)

    def _select(self, where: str, *params: str) -> list[Task]:
        rows = self._conn.execute(
            "SELECT id, title, status, created_at, updated_at, request, background"
            f" FROM tasks {where}",
            params,
        ).fetchall()
        tasks = []
        for r in rows:
            notes = self._conn.execute(
                "SELECT id, kind, text, created_at FROM notes WHERE task_id = ?"
                " ORDER BY created_at, rowid",
                (r["id"],),
            )
            tasks.append(
                Task(
                    id=r["id"],
                    title=r["title"],
                    status=Status(r["status"]),
                    created_at=datetime.fromisoformat(r["created_at"]),
                    updated_at=datetime.fromisoformat(r["updated_at"]),
                    notes=[_note(n) for n in notes],
                    request=r["request"],
                    background=bool(r["background"]),
                    plan=self._plan(r["id"]),
                )
            )
        return tasks

    def _plan(self, task_id: str) -> list[Part]:
        rows = self._conn.execute(
            "SELECT position, text, status, found FROM parts WHERE task_id = ? ORDER BY position",
            (task_id,),
        )
        return [Part(r["position"], r["text"], PartStatus(r["status"]), r["found"]) for r in rows]


def _note(row: sqlite3.Row) -> Note:
    return Note(
        id=row["id"],
        kind=NoteKind(row["kind"]),
        text=row["text"],
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()
