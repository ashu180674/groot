"""Findings and improvements on disk: one owner-only SQLite file, `improve.db`.

The service and the `groot improve` command share it, so every change of state
goes through one transaction that checks the move is allowed, and a running
improvement leaves a heartbeat: when that stops, whoever looks next marks it
interrupted. Migrations are append-only, as in storage/database.py.
"""

import json
import os
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from groot.domain.improvement import (
    NEXT,
    RESTARTABLE,
    RUNNING,
    Finding,
    FindingState,
    Improvement,
    Progress,
    State,
)
from groot.errors import GrootError

MIGRATIONS: tuple[str, ...] = (
    # 1: findings, improvements and their logs. Times are UTC, so text order is time order.
    """
    CREATE TABLE findings (
        id          TEXT PRIMARY KEY,
        kind        TEXT NOT NULL,
        title       TEXT NOT NULL,
        area        TEXT NOT NULL,
        severity    TEXT NOT NULL,
        occurrences INTEGER NOT NULL,
        first_seen  TEXT NOT NULL,
        last_seen   TEXT NOT NULL,
        advice      TEXT NOT NULL,
        evidence    TEXT NOT NULL,
        state       TEXT NOT NULL,
        settled_at  TEXT
    );
    CREATE TABLE improvements (
        id          TEXT PRIMARY KEY,
        finding_id  TEXT NOT NULL REFERENCES findings (id),
        title       TEXT NOT NULL,
        state       TEXT NOT NULL,
        brief       TEXT NOT NULL,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL,
        attempt     INTEGER NOT NULL DEFAULT 0,
        agent       TEXT NOT NULL DEFAULT '',
        base        TEXT NOT NULL DEFAULT '',
        commit_id   TEXT NOT NULL DEFAULT '',
        branch      TEXT NOT NULL DEFAULT '',
        error       TEXT NOT NULL DEFAULT '',
        report      TEXT NOT NULL DEFAULT '{}',
        pid         INTEGER,
        heartbeat   TEXT,
        stop_asked  INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE progress (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        improvement_id  TEXT NOT NULL REFERENCES improvements (id),
        at              TEXT NOT NULL,
        state           TEXT NOT NULL,
        message         TEXT NOT NULL
    );
    CREATE INDEX progress_of ON progress (improvement_id, id);
    """,
)
# A running improvement writes its heartbeat every couple of seconds.
LOST_AFTER = timedelta(seconds=60)
_FIELDS = frozenset({"attempt", "base", "branch", "error"})


class ImproveError(GrootError):
    """An improvement can't do that, or not now."""


class ImprovementStore:
    def __init__(self, path: Path | None) -> None:
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(mode=0o600, exist_ok=True)
        self._db = sqlite3.connect(
            path or ":memory:", check_same_thread=False, isolation_level=None, timeout=10
        )
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        with self._change():
            (version,) = self._db.execute("PRAGMA user_version").fetchone()
            for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
                for statement in script.split(";\n"):
                    self._db.execute(statement)
                self._db.execute(f"PRAGMA user_version = {number}")

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _change(self) -> Iterator[None]:
        """One write at a time across processes: read, decide and write as one."""
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    # Findings

    def saw(self, finding: Finding) -> Finding:
        """Records what a scan found. One seen before keeps its first date and
        its state, unless it was settled as fixed and has happened since."""
        with self._change():
            row = self._db.execute("SELECT * FROM findings WHERE id=?", (finding.id,)).fetchone()
            state, settled = FindingState.OPEN, None
            first = finding.first_seen
            if row is not None:
                state, settled = FindingState(row["state"]), row["settled_at"]
                first = min(first, datetime.fromisoformat(row["first_seen"]))
                if (
                    state is FindingState.ADDRESSED
                    and settled is not None
                    and finding.last_seen > datetime.fromisoformat(settled)
                ):
                    state, settled = FindingState.OPEN, None
            self._db.execute(
                """INSERT INTO findings VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT (id) DO UPDATE SET severity=excluded.severity,
                occurrences=excluded.occurrences, first_seen=excluded.first_seen,
                last_seen=excluded.last_seen, advice=excluded.advice,
                evidence=excluded.evidence, state=excluded.state,
                settled_at=excluded.settled_at""",
                (
                    finding.id,
                    finding.kind,
                    finding.title,
                    finding.area,
                    finding.severity,
                    finding.occurrences,
                    _utc(first),
                    _utc(finding.last_seen),
                    finding.advice,
                    json.dumps(finding.evidence),
                    state.value,
                    settled,
                ),
            )
        return self.finding(finding.id)

    def finding(self, finding_id: str) -> Finding:
        row = self._db.execute("SELECT * FROM findings WHERE id=?", (finding_id,)).fetchone()
        if row is None:
            raise ImproveError(f"no finding {finding_id!r}; see `groot improve`")
        return _finding(row)

    def findings(self) -> list[Finding]:
        """Most pressing first: by severity, then what fails before what is slow,
        then how often it was seen."""
        rows = self._db.execute(
            """SELECT * FROM findings ORDER BY severity='high' DESC,
            CASE kind WHEN 'bug' THEN 0 WHEN 'slowdown' THEN 1 WHEN 'slow' THEN 2 ELSE 3 END,
            occurrences DESC, id"""
        )
        return [_finding(row) for row in rows]

    def settle(self, finding_id: str, state: FindingState, now: datetime) -> None:
        with self._change():
            self._settle(finding_id, state, now)

    def _settle(self, finding_id: str, state: FindingState, now: datetime) -> None:
        self._db.execute(
            "UPDATE findings SET state=?, settled_at=? WHERE id=?",
            (state.value, _utc(now), finding_id),
        )

    # Improvements

    def plan(self, finding: Finding, brief: str, now: datetime) -> Improvement:
        """A new task for a finding: one at a time for each."""
        with self._change():
            open_states = [s.value for s in State if NEXT[s]]
            marks = ",".join("?" * len(open_states))
            row = self._db.execute(
                f"SELECT id FROM improvements WHERE finding_id=? AND state IN ({marks})",
                (finding.id, *open_states),
            ).fetchone()
            if row is not None:
                raise ImproveError(
                    f"{finding.id} already has {row['id']}: start it again or reject it first"
                )
            ref = f"i{secrets.token_hex(3)}"
            self._db.execute(
                "INSERT INTO improvements (id,finding_id,title,state,brief,created_at,updated_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (ref, finding.id, finding.title, State.QUEUED, brief, _utc(now), _utc(now)),
            )
            self._note(ref, State.QUEUED, f"Task created from finding {finding.id}", now)
            self._settle(finding.id, FindingState.PLANNED, now)
        return self.get(ref)

    def get(self, ref: str) -> Improvement:
        row = self._db.execute("SELECT * FROM improvements WHERE id=?", (ref,)).fetchone()
        if row is None:
            raise ImproveError(f"no improvement {ref!r}; see `groot improve`")
        return _improvement(row)

    def improvements(self) -> list[Improvement]:
        """Newest first."""
        rows = self._db.execute("SELECT * FROM improvements ORDER BY created_at DESC, rowid DESC")
        return [_improvement(row) for row in rows]

    def claim(self, ref: str, agent: str, now: datetime) -> Improvement:
        """Takes the improvement on for this process: only one runs at a time."""
        self.recover(now)
        with self._change():
            marks = ",".join("?" * len(RUNNING))
            busy = self._db.execute(
                f"SELECT id FROM improvements WHERE state IN ({marks})", RUNNING
            ).fetchone()
            if busy is not None:
                raise ImproveError(f"{busy['id']} is running; wait for it or cancel it first")
            state = self.get(ref).state
            if state not in RESTARTABLE:
                raise ImproveError(f"{ref} is {state.value}: it can't be started")
            self._db.execute(
                "UPDATE improvements SET pid=?, heartbeat=?, stop_asked=0, attempt=0, agent=?,"
                " error='', commit_id='', branch='', report='{}' WHERE id=?",
                (os.getpid(), _utc(now), agent, ref),
            )
            self._move(ref, State.PREPARING, "Making a private copy of the code", now)
        return self.get(ref)

    def move(
        self, ref: str, state: State, message: str, now: datetime, **changes: Any
    ) -> Improvement:
        if unknown := set(changes) - _FIELDS:
            raise ValueError(f"not fields of an improvement: {unknown}")
        with self._change():
            self._move(ref, state, message, now)
            for name, value in changes.items():
                self._db.execute(f"UPDATE improvements SET {name}=? WHERE id=?", (value, ref))
            if state in (State.ACCEPTED, State.REJECTED):
                settled = FindingState.ADDRESSED if state is State.ACCEPTED else FindingState.OPEN
                self._settle(self.get(ref).finding_id, settled, now)
        return self.get(ref)

    def keep_report(self, ref: str, commit: str, report: dict[str, Any]) -> None:
        """What the change under check is and how its checks went, so far."""
        with self._change():
            self._db.execute(
                "UPDATE improvements SET commit_id=?, report=? WHERE id=?",
                (commit, json.dumps(report), ref),
            )

    def _move(self, ref: str, state: State, message: str, now: datetime) -> None:
        current = self.get(ref).state
        if state not in NEXT[current]:
            raise ImproveError(f"{ref} is {current.value}: it can't become {state.value}")
        self._db.execute(
            "UPDATE improvements SET state=?, updated_at=? WHERE id=?", (state, _utc(now), ref)
        )
        self._note(ref, state, message, now)

    def note(self, ref: str, message: str, now: datetime) -> None:
        with self._change():
            self._note(ref, self.get(ref).state, message, now)

    def _note(self, ref: str, state: State, message: str, now: datetime) -> None:
        self._db.execute(
            "INSERT INTO progress (improvement_id, at, state, message) VALUES (?,?,?,?)",
            (ref, _utc(now), state.value, message),
        )

    def progress(self, ref: str) -> list[Progress]:
        rows = self._db.execute(
            "SELECT at, state, message FROM progress WHERE improvement_id=? ORDER BY id", (ref,)
        )
        return [
            Progress(datetime.fromisoformat(r["at"]), State(r["state"]), r["message"]) for r in rows
        ]

    # Running, stopping and coming back

    def beat(self, ref: str, now: datetime) -> bool:
        """Says it is still running. True when the user asked for it to stop."""
        self._db.execute("UPDATE improvements SET heartbeat=? WHERE id=?", (_utc(now), ref))
        (asked,) = self._db.execute(
            "SELECT stop_asked FROM improvements WHERE id=?", (ref,)
        ).fetchone()
        return bool(asked)

    def ask_to_stop(self, ref: str, now: datetime) -> Improvement:
        self.recover(now)
        state = self.get(ref).state
        if state is State.QUEUED:
            return self.move(ref, State.CANCELLED, "Cancelled before it started", now)
        if state not in RUNNING:
            raise ImproveError(f"{ref} is {state.value}: there is nothing to cancel")
        self._db.execute("UPDATE improvements SET stop_asked=1 WHERE id=?", (ref,))
        return self.get(ref)

    def recover(self, now: datetime) -> list[str]:
        """Marks what a process that is gone left running as interrupted."""
        lost = []
        with self._change():
            marks = ",".join("?" * len(RUNNING))
            for row in self._db.execute(
                f"SELECT id, pid, heartbeat FROM improvements WHERE state IN ({marks})", RUNNING
            ).fetchall():
                silent = now - datetime.fromisoformat(row["heartbeat"]) > LOST_AFTER
                if silent or not _alive(row["pid"]):
                    self._move(
                        row["id"],
                        State.INTERRUPTED,
                        "The process working on it went away. Start it again to redo it.",
                        now,
                    )
                    lost.append(row["id"])
        return lost


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _finding(row: sqlite3.Row) -> Finding:
    return Finding(
        id=row["id"],
        kind=row["kind"],
        title=row["title"],
        area=row["area"],
        severity=row["severity"],
        occurrences=row["occurrences"],
        first_seen=datetime.fromisoformat(row["first_seen"]),
        last_seen=datetime.fromisoformat(row["last_seen"]),
        advice=row["advice"],
        evidence=json.loads(row["evidence"]),
        state=FindingState(row["state"]),
    )


def _improvement(row: sqlite3.Row) -> Improvement:
    return Improvement(
        id=row["id"],
        finding_id=row["finding_id"],
        title=row["title"],
        state=State(row["state"]),
        brief=row["brief"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        attempt=row["attempt"],
        agent=row["agent"],
        base=row["base"],
        commit=row["commit_id"],
        branch=row["branch"],
        error=row["error"],
        report=json.loads(row["report"]),
    )


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()
