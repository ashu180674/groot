"""The request log: counts and ids for every request, for `groot stats` and `groot perf`."""

import json
import math
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from groot.domain.timing import VOICE, Timings
from groot.llm.base import Usage


@dataclass(frozen=True)
class RequestRecord:
    id: str
    created_at: datetime
    client: str
    event_type: str
    provider: str
    model: str
    outcome: str
    tools_called: list[str]
    usage: Usage
    latency_ms: int
    # Whether the question carried the user's screen. Never its contents.
    screen: bool = False
    # Whether it followed up on the question before.
    followup: bool = False
    images: int = 0
    cold_input: int = 0
    # Where the time went, stage by stage (domain/timing.py).
    timings: Timings = field(default_factory=Timings)


TIMER_CLIENT = "timer"
# A made tool being written: logged beside the question it was for, not as one.
TOOL_WRITING = "tool_writing"
# The provider an instant command is logged under: it calls no model.
INSTANT_PROVIDER = "instant"
# Time inside the service that no stage accounts for: Groot's own work.
OTHER = "other"


@dataclass(frozen=True)
class LastRun:
    at: datetime
    outcome: str


@dataclass(frozen=True)
class StageStats:
    stage: str
    requests: int  # questions it was part of
    passes: int  # model rounds, tool calls
    median_ms: int  # per question it was part of
    p95_ms: int
    total_ms: int


@dataclass(frozen=True)
class SlowRequest:
    created_at: datetime
    client: str
    total_ms: int
    stages: dict[str, int]  # slowest first


@dataclass(frozen=True)
class Performance:
    """Where the time of your questions went: end to end and stage by stage."""

    requests: int
    instant: int  # of them, instant commands
    median_ms: int
    p95_ms: int
    total_ms: int
    stages: list[StageStats]  # most total time first
    slowest: list[SlowRequest]


@dataclass(frozen=True)
class WeekStats:
    week_start: str
    requests: int
    self_started: int  # everything you asked, as opposed to timers
    voice: int
    followups: int
    input_tokens: int
    output_tokens: int
    median_latency_ms: int


class RequestLog:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def add(self, record: RequestRecord) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO request_log (
                    id, created_at, client, event_type, provider, model, outcome,
                    tools_called, input_tokens, output_tokens, cache_read_tokens,
                    cache_write_tokens, latency_ms, screen, followup, images, cold_input
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.created_at.isoformat(),
                    record.client,
                    record.event_type,
                    record.provider,
                    record.model,
                    record.outcome,
                    json.dumps(record.tools_called),
                    record.usage.input_tokens,
                    record.usage.output_tokens,
                    record.usage.cache_read_tokens,
                    record.usage.cache_write_tokens,
                    record.latency_ms,
                    int(record.screen),
                    int(record.followup),
                    record.images,
                    record.cold_input,
                ),
            )
            self._conn.executemany(
                "INSERT INTO request_timing (request_id, stage, ms, count) VALUES (?, ?, ?, ?)",
                [
                    (record.id, name, round(stage.ms), stage.count)
                    for name, stage in record.timings.stages.items()
                ],
            )

    def last_run(self, event_type: str) -> LastRun | None:
        """When something last ran (a job is `timer:<name>`) and how that went."""
        row = self._conn.execute(
            "SELECT created_at, outcome FROM request_log WHERE event_type = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (event_type,),
        ).fetchone()
        return LastRun(datetime.fromisoformat(row["created_at"]), row["outcome"]) if row else None

    def prepared(self, now: datetime, provider: str, model: str, usage: Usage | None) -> None:
        """Count even unused preparations. A missing usage report differs from zero."""
        with self._conn:
            self._conn.execute(
                "INSERT INTO preparation VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    now.isoformat(),
                    provider,
                    model,
                    usage.input_tokens if usage else None,
                    usage.cache_read_tokens if usage else None,
                    usage.cache_write_tokens if usage else None,
                    usage.output_tokens if usage else None,
                ),
            )

    def performance(self, *, since: datetime, slowest: int = 5) -> Performance:
        """Questions asked since `since` (timers aside) that were timed."""
        rows = self._conn.execute(
            "SELECT r.id, r.created_at, r.client, r.provider, r.latency_ms, t.stage, t.ms, "
            "t.count FROM request_log r JOIN request_timing t ON t.request_id = r.id "
            "WHERE r.created_at >= ? AND r.client != ? ORDER BY r.created_at",
            (since.isoformat(), TIMER_CLIENT),
        ).fetchall()
        requests: dict[str, dict[str, tuple[int, int]]] = defaultdict(dict)
        about: dict[str, sqlite3.Row] = {}
        for row in rows:
            requests[row["id"]][row["stage"]] = (row["ms"], row["count"])
            about[row["id"]] = row
        totals: dict[str, int] = {}
        for request_id, stages in requests.items():
            # The service's own time is its latency; the client's stages come before it.
            inside = sum(ms for name, (ms, _) in stages.items() if not name.startswith(VOICE))
            latency = about[request_id]["latency_ms"]
            stages[OTHER] = (max(0, latency - inside), 1)
            totals[request_id] = latency + sum(
                ms for name, (ms, _) in stages.items() if name.startswith(VOICE)
            )
        by_stage: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for stages in requests.values():
            for name, value in stages.items():
                by_stage[name].append(value)
        stats = [
            StageStats(
                stage=name,
                requests=len(values),
                passes=sum(count for _, count in values),
                median_ms=_percentile([ms for ms, _ in values], 50),
                p95_ms=_percentile([ms for ms, _ in values], 95),
                total_ms=sum(ms for ms, _ in values),
            )
            for name, values in by_stage.items()
        ]
        worst = sorted(totals, key=lambda request_id: -totals[request_id])[:slowest]
        return Performance(
            requests=len(requests),
            instant=sum(about[r]["provider"] == INSTANT_PROVIDER for r in requests),
            median_ms=_percentile(list(totals.values()), 50),
            p95_ms=_percentile(list(totals.values()), 95),
            total_ms=sum(totals.values()),
            stages=sorted(stats, key=lambda s: -s.total_ms),
            slowest=[
                SlowRequest(
                    created_at=datetime.fromisoformat(about[r]["created_at"]),
                    client=about[r]["client"],
                    total_ms=totals[r],
                    stages={
                        name: ms
                        for name, (ms, _) in sorted(requests[r].items(), key=lambda i: -i[1][0])
                        if ms
                    },
                )
                for r in worst
            ],
        )

    def weekly_stats(self, *, since: datetime, until: datetime) -> list[WeekStats]:
        """One entry per whole week (Monday on) from `since` to `until`, empty weeks included."""
        first_monday = _monday(since.date())
        start = datetime.combine(first_monday, time(), since.tzinfo)
        rows = self._conn.execute(
            "SELECT created_at, client, followup, input_tokens, output_tokens, latency_ms "
            "FROM request_log WHERE created_at >= ? AND created_at <= ? ORDER BY created_at",
            (start.isoformat(), until.isoformat()),
        ).fetchall()

        weeks: dict[date, list[sqlite3.Row]] = {}
        monday = first_monday
        while monday <= until.date():
            weeks[monday] = []
            monday += timedelta(weeks=1)
        for row in rows:
            weeks.setdefault(_monday(datetime.fromisoformat(row["created_at"]).date()), []).append(
                row
            )

        return [
            WeekStats(
                week_start=week.isoformat(),
                requests=len(items),
                self_started=sum(r["client"] != TIMER_CLIENT for r in items),
                voice=sum(r["client"] == "voice" for r in items),
                followups=sum(r["followup"] for r in items),
                input_tokens=sum(r["input_tokens"] for r in items),
                output_tokens=sum(r["output_tokens"] for r in items),
                median_latency_ms=(
                    sorted(r["latency_ms"] for r in items)[len(items) // 2] if items else 0
                ),
            )
            for week, items in sorted(weeks.items())
        ]


def _percentile(values: list[int], percent: int) -> int:
    """The nearest-rank percentile; 0 for no values."""
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(percent / 100 * len(ordered)) - 1)]


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())
