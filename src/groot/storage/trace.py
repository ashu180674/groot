"""The conversation trace: what was asked, what Groot did and said, step by step.

Every request (a question, a steer, a timer job) is one row; each model round,
tool call, proposal, confirmation, retry and error during it is a step linked
to it by the request's id. It lives in its own owner-only `trace.db`, apart
from `groot.db`, and is deleted after `trace_retention_days`.

It never slows an answer: `begin`, `step` and `end` only put a tuple on a
bounded queue (a few microseconds); one daemon thread redacts
(`domain/redact.py`) and writes in batches. If the disk falls behind and the
queue fills, steps are dropped and counted rather than waited for. Screenshots
are never stored: images are not passed in, and base64 left in text is cut.
"""

import contextvars
import json
import logging
import queue
import sqlite3
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from groot.domain.redact import redact, redact_text

log = logging.getLogger(__name__)

# The request being answered, for steps recorded far from it (an SDK's retry).
CURRENT: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "groot_trace_request", default=None
)

MAX_PENDING = 10_000
BATCH = 500
CLEAR_SECONDS = 5.0
# What a step's detail may hold before it is cut: tool results can be long.
DETAIL_LIMIT = 4000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id          TEXT PRIMARY KEY,
    parent      TEXT,
    started_at  REAL NOT NULL,
    client      TEXT NOT NULL,
    kind        TEXT NOT NULL,
    text        TEXT NOT NULL,
    answer      TEXT,
    outcome     TEXT,
    latency_ms  INTEGER,
    error       TEXT,
    details     TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS requests_started_at ON requests (started_at);
CREATE TABLE IF NOT EXISTS steps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  TEXT NOT NULL,
    at          REAL NOT NULL,
    kind        TEXT NOT NULL,
    name        TEXT NOT NULL,
    status      TEXT NOT NULL,
    duration_ms INTEGER,
    detail      TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS steps_request ON steps (request_id, id);
"""


def open_trace_db(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    if read_only:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        conn = sqlite3.connect(path, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        # What is deleted is overwritten, not only unlinked from its page.
        conn.execute("PRAGMA secure_delete=ON")
        conn.executescript(_SCHEMA)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=2000")
    return conn


class Trace:
    """Tracing off: every call does nothing. `TraceLog` is the one that records."""

    def begin(
        self,
        request_id: str,
        *,
        client: str,
        kind: str,
        text: str,
        details: Mapping[str, Any] | None = None,
        defer_words: bool = False,
    ) -> None:
        """A request arrived: what was said (or which job), before any work."""

    def step(
        self,
        request_id: str,
        kind: str,
        name: str,
        *,
        status: str = "ok",
        duration_ms: float | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        """Something done for `request_id`: a model round, a tool call, a retry."""

    def end(
        self,
        request_id: str,
        *,
        outcome: str,
        latency_ms: float,
        answer: str = "",
        error: str | None = None,
        parent: str | None = None,
    ) -> None:
        """The request is answered (or failed). `parent`: the run a steer was said to."""

    def purge(self, retention: timedelta) -> None:
        """Delete requests and their steps older than `retention`."""

    def clear(self) -> bool:
        """Delete everything, and wait for it. Whether it was done."""
        return True

    def close(self) -> None:
        """Write what is queued and stop."""


NO_TRACE = Trace()


@dataclass
class _Deferred:
    """Keep a possible aside out of the writer queue until it is classified."""

    text: str
    steps: list[tuple[Any, ...]] = field(default_factory=list)


class TraceLog(Trace):
    def __init__(self, path: Path, *, max_pending: int = MAX_PENDING) -> None:
        self._path = path
        self._deferred: dict[str, _Deferred] = {}
        self._queue: queue.Queue[tuple[str, tuple[Any, ...]] | None] = queue.Queue(max_pending)
        self.dropped = 0
        self._reported = 0
        self._thread = threading.Thread(target=self._write, name="groot-trace", daemon=True)
        self._thread.start()

    # The hot path: a timestamp and a non-blocking put, nothing else.

    def _put(self, op: str, *args: Any) -> None:
        try:
            self._queue.put_nowait((op, args))
        except queue.Full:
            self.dropped += 1

    def begin(
        self,
        request_id: str,
        *,
        client: str,
        kind: str,
        text: str,
        details: Mapping[str, Any] | None = None,
        defer_words: bool = False,
    ) -> None:
        if defer_words:
            self._deferred[request_id] = _Deferred(text)
            text = ""
        self._put("begin", request_id, time.time(), client, kind, text, details)

    def step(
        self,
        request_id: str,
        kind: str,
        name: str,
        *,
        status: str = "ok",
        duration_ms: float | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        step = (request_id, time.time(), kind, name, status, duration_ms, detail)
        pending = self._deferred.get(request_id)
        if pending is None:
            self._put("step", *step)
        elif len(pending.steps) < MAX_PENDING:
            pending.steps.append(step)
        else:
            self.dropped += 1

    def end(
        self,
        request_id: str,
        *,
        outcome: str,
        latency_ms: float,
        answer: str = "",
        error: str | None = None,
        parent: str | None = None,
    ) -> None:
        pending = self._deferred.pop(request_id, None)
        if pending is not None:
            # Only publish words after acceptance. Dropping any queue entry,
            # including the end, can never leave an aside on disk.
            if outcome in ("overheard", "error", "cancelled", "stopped"):
                answer, error = "", None
            else:
                self._put("question", request_id, pending.text)
                for step in pending.steps:
                    self._put("step", *step)
        self._put("end", request_id, outcome, latency_ms, answer, error, parent)

    def purge(self, retention: timedelta) -> None:
        self._put("purge", time.time() - retention.total_seconds())

    def clear(self) -> bool:
        done = threading.Event()
        self._put("clear", done)
        return done.wait(CLEAR_SECONDS)

    def close(self) -> None:
        self._queue.put(None)
        self._thread.join(timeout=5)

    # The writer thread.

    def _write(self) -> None:
        try:
            conn = open_trace_db(self._path)
        except (OSError, sqlite3.Error) as exc:
            log.warning("conversation trace is off: %s", exc)
            self._drain_forever()
            return
        while True:
            batch = [self._queue.get()]
            while len(batch) < BATCH:
                try:
                    batch.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            try:
                with conn:
                    for item in batch:
                        if item is not None:
                            _apply(conn, *item)
                for item in batch:
                    if item is not None and item[0] == "clear":
                        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
                        item[1][0].set()
            except (sqlite3.Error, ValueError, TypeError) as exc:
                # The trace is bookkeeping: a bad entry never stops the writer.
                log.warning("conversation trace could not write %d entries: %s", len(batch), exc)
            if self.dropped > self._reported:
                log.warning("conversation trace fell behind: %d steps dropped", self.dropped)
                self._reported = self.dropped
            if None in batch:
                break
        conn.close()

    def _drain_forever(self) -> None:
        while self._queue.get() is not None:
            pass


def _json(value: Mapping[str, Any] | None) -> str:
    return json.dumps(redact(dict(value or {}), DETAIL_LIMIT), default=str)


def _apply(conn: sqlite3.Connection, op: str, args: tuple[Any, ...]) -> None:
    match op:
        case "begin":
            request_id, at, client, kind, text, details = args
            conn.execute(
                "INSERT OR REPLACE INTO requests (id, started_at, client, kind, text, details) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (request_id, at, client, kind, redact_text(text), _json(details)),
            )
        case "step":
            request_id, at, kind, name, status, duration_ms, detail = args
            conn.execute(
                # Not for a request deleted while it ran: nothing would ever delete its steps.
                "INSERT INTO steps (request_id, at, kind, name, status, duration_ms, detail) "
                "SELECT ?1, ?2, ?3, ?4, ?5, ?6, ?7 "
                "WHERE EXISTS (SELECT 1 FROM requests WHERE id = ?1)",
                (
                    request_id,
                    at,
                    kind,
                    name,
                    status,
                    None if duration_ms is None else round(duration_ms),
                    _json(detail),
                ),
            )
        case "end":
            request_id, outcome, latency_ms, answer, error, parent = args
            conn.execute(
                "UPDATE requests SET outcome = ?, latency_ms = ?, answer = ?, error = ?, "
                "parent = COALESCE(?, parent) WHERE id = ?",
                (
                    outcome,
                    round(latency_ms),
                    redact_text(answer),
                    None if error is None else redact_text(error),
                    parent,
                    request_id,
                ),
            )
        case "question":
            request_id, text = args
            conn.execute(
                "UPDATE requests SET text = ? WHERE id = ?", (redact_text(text), request_id)
            )
        case "purge":
            (cutoff,) = args
            conn.execute(
                "DELETE FROM steps WHERE request_id IN "
                "(SELECT id FROM requests WHERE started_at < ?)",
                (cutoff,),
            )
            conn.execute("DELETE FROM requests WHERE started_at < ?", (cutoff,))
        case "clear":
            conn.execute("DELETE FROM steps")
            conn.execute("DELETE FROM requests")


def trace_extent(path: Path) -> tuple[int, float | None]:
    """How many requests are kept, and when the oldest was, also with tracing off."""
    if not path.exists():
        return 0, None
    conn = open_trace_db(path, read_only=True)
    try:
        row = conn.execute("SELECT COUNT(*), MIN(started_at) FROM requests").fetchone()
        return row[0], row[1]
    finally:
        conn.close()


def read_requests(
    path: Path, *, since: float, limit: int, search: str | None = None
) -> list[dict[str, Any]]:
    """The newest requests since `since` (epoch seconds), each with its steps, oldest first."""
    if not path.exists():
        return []
    conn = open_trace_db(path, read_only=True)
    try:
        where = "started_at >= ?"
        params: list[float | str] = [since]
        if search:
            like = f"%{search}%"
            where += (
                " AND (text LIKE ? OR answer LIKE ? OR error LIKE ? OR id LIKE ? OR id IN "
                "(SELECT request_id FROM steps WHERE name LIKE ? OR detail LIKE ?))"
            )
            params += [like] * 6
        rows = conn.execute(
            f"SELECT * FROM requests WHERE {where} ORDER BY started_at DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
        requests = [dict(row) for row in reversed(rows)]
        by_id = {request["id"]: request for request in requests}
        for request in requests:
            request["details"] = json.loads(request["details"] or "{}")
            request["steps"] = []
        if by_id:
            marks = ",".join("?" * len(by_id))
            for row in conn.execute(
                f"SELECT * FROM steps WHERE request_id IN ({marks}) ORDER BY id", tuple(by_id)
            ):
                step = dict(row)
                step["detail"] = json.loads(step["detail"] or "{}")
                by_id[step.pop("request_id")]["steps"].append(step)
        return requests
    finally:
        conn.close()


class TraceLogHandler(logging.Handler):
    """Puts retries and warnings logged while a request runs (by Groot or an SDK)
    on that request's timeline, through the same queue."""

    # Already steps of their own.
    _SKIP = ("groot.agent.loop", "groot.core.handler", "groot.storage.trace")

    def __init__(self, trace: Trace) -> None:
        super().__init__(logging.INFO)
        self._trace = trace

    def emit(self, record: logging.LogRecord) -> None:
        request_id = CURRENT.get()
        if request_id is None or record.name.startswith(self._SKIP):
            return
        template = str(record.msg)
        retry = "etry" in template
        if record.levelno < logging.WARNING and not retry:
            return
        self._trace.step(
            request_id,
            "retry" if retry else "log",
            record.name,
            status="retry" if retry else record.levelname.lower(),
            detail={"message": record.getMessage()},
        )
