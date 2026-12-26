"""The tools Groot made and their timers, on disk: one owner-only SQLite file.

Migrations are append-only, as in storage/database.py: PRAGMA user_version
records how many have run. What a tool returned is never kept here: only that
it ran, whether it failed, and a digest that tells one result from the next.
"""

import json
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from groot.domain.made import Scalar, ToolPlan

MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE tools (
        id          TEXT PRIMARY KEY,
        name        TEXT NOT NULL,
        plan        TEXT NOT NULL,     -- domain/made.py's ToolPlan, as JSON
        previous    TEXT,              -- the plan before the last change
        is_on       INTEGER NOT NULL DEFAULT 1,
        created_at  TEXT NOT NULL,
        changed_at  TEXT,
        runs        INTEGER NOT NULL DEFAULT 0,
        last_run_at TEXT,
        last_error  TEXT NOT NULL DEFAULT '',
        deleted_at  TEXT
    );
    CREATE UNIQUE INDEX tools_name ON tools (name) WHERE deleted_at IS NULL;
    CREATE TABLE timers (
        id            TEXT PRIMARY KEY,
        tool_id       TEXT NOT NULL REFERENCES tools (id) ON DELETE CASCADE,
        title         TEXT NOT NULL,
        arguments     TEXT NOT NULL,
        tell          TEXT NOT NULL,
        wording       TEXT NOT NULL DEFAULT '',
        once          INTEGER NOT NULL DEFAULT 0,
        due_at        TEXT NOT NULL,   -- UTC, so text order is time order
        first_at      TEXT NOT NULL,
        repeat        TEXT,
        between_hours TEXT,
        until         TEXT,
        seen          TEXT NOT NULL DEFAULT '',  -- a digest of the last result
        told_on       TEXT NOT NULL DEFAULT '',  -- the local day `told` counts
        told          INTEGER NOT NULL DEFAULT 0,
        failures      INTEGER NOT NULL DEFAULT 0,
        paused        INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX timers_due ON timers (due_at) WHERE paused = 0;
    """,
)


@dataclass(frozen=True)
class MadeTool:
    id: str
    plan: ToolPlan
    previous: ToolPlan | None
    on: bool
    created_at: datetime
    changed_at: datetime | None
    runs: int
    last_run_at: datetime | None
    last_error: str
    deleted_at: datetime | None = None


@dataclass(frozen=True)
class Timer:
    id: str
    tool_id: str
    title: str
    arguments: dict[str, Scalar]
    tell: str
    wording: str
    once: bool
    due_at: datetime
    first_at: datetime
    repeat: str | None = None
    between: str | None = None
    until: date | None = None
    seen: str = ""
    told_on: str = ""
    told: int = 0
    failures: int = 0
    paused: bool = False


class ToolboxStore:
    def __init__(self, path: Path | None) -> None:
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(mode=0o600)
            path.chmod(0o600)
        self._conn = sqlite3.connect(path or ":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._migrate()

    def _migrate(self) -> None:
        (version,) = self._conn.execute("PRAGMA user_version").fetchone()
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            with self._conn:
                self._conn.executescript(script)
                self._conn.execute(f"PRAGMA user_version = {number}")

    # Tools

    def tools(self, *, deleted: bool = False) -> list[MadeTool]:
        where = "IS NOT NULL" if deleted else "IS NULL"
        return self._tools(f"WHERE deleted_at {where} ORDER BY name")

    def named(self, name: str) -> MadeTool | None:
        return _only(self._tools("WHERE name = ? AND deleted_at IS NULL", name))

    def get(self, tool_id: str) -> MadeTool | None:
        """The tool with this id, a deleted one included."""
        return _only(self._tools("WHERE id = ?", tool_id))

    def add(self, plan: ToolPlan, now: datetime) -> MadeTool:
        tool_id = secrets.token_hex(4)
        with self._conn:
            self._conn.execute(
                "INSERT INTO tools (id, name, plan, created_at) VALUES (?, ?, ?, ?)",
                (tool_id, plan.name, plan.model_dump_json(), _utc(now)),
            )
        return self._kept(tool_id)

    def change(
        self, tool: MadeTool, plan: ToolPlan, now: datetime, *, previous: ToolPlan | None
    ) -> MadeTool:
        """Gives the tool a new plan and turns it on."""
        with self._conn:
            self._conn.execute(
                "UPDATE tools SET plan = ?, previous = ?, changed_at = ?, is_on = 1,"
                " last_error = '' WHERE id = ?",
                (
                    plan.model_dump_json(),
                    previous.model_dump_json() if previous else None,
                    _utc(now),
                    tool.id,
                ),
            )
        return self._kept(tool.id)

    def narrow(self, tool: MadeTool, plan: ToolPlan) -> MadeTool:
        """Keeps the tool with less access, and turned off."""
        with self._conn:
            self._conn.execute(
                "UPDATE tools SET plan = ?, is_on = 0 WHERE id = ?",
                (plan.model_dump_json(), tool.id),
            )
        return self._kept(tool.id)

    def turn(self, tool_id: str, *, on: bool) -> None:
        with self._conn:
            self._conn.execute("UPDATE tools SET is_on = ? WHERE id = ?", (on, tool_id))

    def mark_deleted(self, tool_id: str, now: datetime | None) -> None:
        """Deletes a tool, or with `now` as None brings it back."""
        with self._conn:
            self._conn.execute(
                "UPDATE tools SET deleted_at = ? WHERE id = ?",
                (_utc(now) if now else None, tool_id),
            )

    def ran(self, tool_id: str, now: datetime, error: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE tools SET runs = runs + 1, last_run_at = ?, last_error = ? WHERE id = ?",
                (_utc(now), error, tool_id),
            )

    def purge(self, before: datetime) -> int:
        """Removes for good what was deleted before `before`, its timers too."""
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM tools WHERE deleted_at IS NOT NULL AND deleted_at < ?", (_utc(before),)
            )
        return cursor.rowcount

    # Timers

    def timers(self) -> list[Timer]:
        """Every timer of a tool that isn't deleted, soonest first."""
        return self._timers("WHERE t.deleted_at IS NULL ORDER BY r.due_at")

    def due(self, now: datetime) -> list[Timer]:
        """Those whose time has come and whose tool is on."""
        return self._timers(
            "WHERE t.deleted_at IS NULL AND t.is_on = 1 AND r.paused = 0 AND r.due_at <= ?"
            " ORDER BY r.due_at",
            _utc(now),
        )

    def timer(self, timer_id: str) -> Timer | None:
        return _only(self._timers("WHERE r.id = ?", timer_id))

    def add_timer(self, timer: Timer) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO timers (id, tool_id, title, arguments, tell, wording, once, due_at,"
                " first_at, repeat, between_hours, until)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    timer.id,
                    timer.tool_id,
                    timer.title,
                    json.dumps(timer.arguments),
                    timer.tell,
                    timer.wording,
                    timer.once,
                    _utc(timer.due_at),
                    _utc(timer.first_at),
                    timer.repeat,
                    timer.between,
                    timer.until.isoformat() if timer.until else None,
                ),
            )

    def update_timer(self, timer: Timer) -> None:
        """Keeps where a timer has got to: when it is next due and what it last saw."""
        with self._conn:
            self._conn.execute(
                "UPDATE timers SET due_at = ?, seen = ?, told_on = ?, told = ?, failures = ?,"
                " paused = ? WHERE id = ?",
                (
                    _utc(timer.due_at),
                    timer.seen,
                    timer.told_on,
                    timer.told,
                    timer.failures,
                    timer.paused,
                    timer.id,
                ),
            )

    def remove_timer(self, timer_id: str) -> bool:
        with self._conn:
            cursor = self._conn.execute("DELETE FROM timers WHERE id = ?", (timer_id,))
        return cursor.rowcount == 1

    # Rows

    def _kept(self, tool_id: str) -> MadeTool:
        return self._tools("WHERE id = ?", tool_id)[0]

    def _tools(self, where: str, *params: str) -> list[MadeTool]:
        rows = self._conn.execute(f"SELECT * FROM tools {where}", params)
        return [
            MadeTool(
                id=r["id"],
                plan=ToolPlan.model_validate_json(r["plan"]),
                previous=ToolPlan.model_validate_json(r["previous"]) if r["previous"] else None,
                on=bool(r["is_on"]),
                created_at=datetime.fromisoformat(r["created_at"]),
                changed_at=_moment(r["changed_at"]),
                runs=r["runs"],
                last_run_at=_moment(r["last_run_at"]),
                last_error=r["last_error"],
                deleted_at=_moment(r["deleted_at"]),
            )
            for r in rows
        ]

    def _timers(self, where: str, *params: str) -> list[Timer]:
        rows = self._conn.execute(
            f"SELECT r.* FROM timers r JOIN tools t ON t.id = r.tool_id {where}", params
        )
        return [
            Timer(
                id=r["id"],
                tool_id=r["tool_id"],
                title=r["title"],
                arguments=json.loads(r["arguments"]),
                tell=r["tell"],
                wording=r["wording"],
                once=bool(r["once"]),
                due_at=datetime.fromisoformat(r["due_at"]),
                first_at=datetime.fromisoformat(r["first_at"]),
                repeat=r["repeat"],
                between=r["between_hours"],
                until=date.fromisoformat(r["until"]) if r["until"] else None,
                seen=r["seen"],
                told_on=r["told_on"],
                told=r["told"],
                failures=r["failures"],
                paused=bool(r["paused"]),
            )
            for r in rows
        ]


def _only[T](found: list[T]) -> T | None:
    return found[0] if found else None


def _moment(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()
