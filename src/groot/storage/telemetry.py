"""What Groot's own records say went wrong or slowly: read-only, numbers only.

Reads the request log and its timings (`groot.db`), the steps of the
conversation trace (`trace.db`) and the service's log files. Never selects a
question, an answer, a tool's arguments or a log line's message: what comes
out is names from a fixed list, counts, times and milliseconds, so it can be
shown, stored and put in a brief for a coding agent. A tool of a server the
user added is named by a hash.
"""

import hashlib
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median

from groot.config import Settings
from groot.domain.improvement import FindingKind
from groot.domain.timing import MODEL, PAUSED, TOOL, VOICE

_PHASES = {
    "helper:act",
    "helper:settle",
    "helper:capture",
    "voice:pause",
    "voice:transcribe",
    "voice:helper",
    MODEL,
}
# Groot's own servers, in config/servers.toml. A server the user adds can't take one
# of these names, so their tools can be named; a test keeps the two lists equal.
OWN_SERVERS = frozenset(
    {
        "rules",
        "google_calendar",
        "gmail",
        "memory",
        "recall",
        "reminders",
        "todos",
        "tasks",
        "workspace",
        "improve",
        "whiteboard",
        "desk",
        "computer",
        "toolbox",
    }
)
# Runs that ended without the answer the user asked for.
GAVE_UP = ("max_rounds", "truncated")
FINISHED = ("ok", "error", *GAVE_UP)
# A stage counts as slower than before from this many questions in each period,
# this many times its earlier median, and this much time on top of it.
SLOWER_SAMPLES = 5
SLOWER_TIMES = 1.5
SLOWER_MS = 300
# The newest part of a log file that is read.
LOG_BYTES = 2_000_000
_LOG_LINE = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d+ (WARNING|ERROR|CRITICAL) ([A-Za-z_][\w.]*): "
)
_EXCEPTION = re.compile(r"^(?:[A-Za-z_]\w*\.)*([A-Z]\w*(?:Error|Exception|Timeout))\b")


@dataclass(frozen=True)
class Hit:
    """One question (or log line) that showed a symptom."""

    at: int  # epoch seconds
    value: int
    rounds: int = 0
    calls: int = 0


@dataclass
class Symptom:
    title: str
    unit: str
    limit: int
    advice: str
    kind: FindingKind
    area: str
    hits: list[Hit] = field(default_factory=list)

    @property
    def high(self) -> bool:
        return max(h.value for h in self.hits) >= 2 * self.limit or len(self.hits) >= 3


@dataclass(frozen=True)
class Slowdown:
    """A stage whose typical time went up between two periods of the same length."""

    area: str
    label: str
    before_ms: int
    now_ms: int
    before_samples: int
    now_samples: int
    last: int  # epoch seconds

    @property
    def times(self) -> float:
        return self.now_ms / max(1, self.before_ms)


@dataclass(frozen=True)
class Scan:
    since: datetime
    until: datetime
    requests: int
    timed: int
    coverage: str
    symptoms: list[Symptom]
    slowdowns: list[Slowdown]
    logged: list[Symptom]


def label(name: str) -> str:
    if name.partition("__")[0] in OWN_SERVERS and re.fullmatch(r"[a-z_]{1,60}", name):
        return name
    return "operation-" + hashlib.sha256(name.encode()).hexdigest()[:12]


def database(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)


def scan(settings: Settings, now: datetime, *, days: int = 7) -> Scan:
    period = timedelta(days=days)
    since = now - period
    with closing(database(settings.db_path)) as db:
        requests, stages = _requests(db, since, now)
        slowdowns = _slowdowns(db, since - period, since, now)
    observed, errors, coverage = _trace(settings, requests, since, now)
    return Scan(
        since=since,
        until=now,
        requests=len(requests),
        timed=len(stages),
        coverage=coverage,
        symptoms=_symptoms(requests, stages, observed, errors),
        slowdowns=slowdowns,
        logged=_logged(settings, since, now),
    )


@dataclass(frozen=True)
class _Request:
    stamp: int
    latency: int
    outcome: str


type _Stages = dict[str, dict[str, tuple[int, int]]]


def _requests(
    db: sqlite3.Connection, since: datetime, until: datetime
) -> tuple[dict[str, _Request], _Stages]:
    requests: dict[str, _Request] = {}
    stages: _Stages = defaultdict(dict)
    marks = ",".join("?" * len(FINISHED))
    for rid, stamp, latency, outcome, name, ms, count in db.execute(
        f"""
        SELECT r.id, unixepoch(r.created_at), r.latency_ms, r.outcome, t.stage, t.ms, t.count
        FROM request_log r LEFT JOIN request_timing t ON t.request_id=r.id
        WHERE r.client!='timer' AND r.outcome IN ({marks})
        AND unixepoch(r.created_at) BETWEEN ? AND ?
        """,
        (*FINISHED, int(since.timestamp()), int(until.timestamp())),
    ):
        if type(latency) is not int or latency < 0:
            continue
        requests[rid] = _Request(stamp, latency, outcome)
        if (
            isinstance(name, str)
            and type(ms) is int
            and ms >= 0
            and type(count) is int
            and count >= 0
        ):
            stages[rid][name] = ms, count
    return requests, stages


def _trace(
    settings: Settings, requests: dict[str, _Request], since: datetime, until: datetime
) -> tuple[Counter[tuple[str, str]], dict[str, Counter[str]], str]:
    """Model rounds and tool calls seen per request, tool errors, and how far to trust it."""
    observed: Counter[tuple[str, str]] = Counter()
    errors: dict[str, Counter[str]] = defaultdict(Counter)
    coverage = "Trace unavailable or disabled. Tool errors unknown."
    if not settings.trace_enabled or not settings.trace_db_path.is_file():
        return observed, errors, coverage
    try:
        with closing(database(settings.trace_db_path)) as db:
            for rid, name, kind, failed in db.execute(
                """
                SELECT request_id,name,kind,status='error' FROM steps
                WHERE kind IN ('model','tool') AND at BETWEEN ? AND ?
                """,
                (since.timestamp(), until.timestamp()),
            ):
                if rid in requests and isinstance(name, str):
                    observed[rid, kind] += 1
                    if kind == "tool" and failed:
                        errors[rid][name] += 1
    except sqlite3.Error:
        return Counter(), {}, coverage
    return (
        observed,
        errors,
        "Tool errors from retained trace steps only. Missing steps are possible.",
    )


def _symptoms(
    requests: dict[str, _Request],
    stages: _Stages,
    observed: Counter[tuple[str, str]],
    errors: dict[str, Counter[str]],
) -> list[Symptom]:
    found: dict[str, Symptom] = {}
    for rid, request in requests.items():
        parts = stages.get(rid, {})
        rounds = max(parts.get(MODEL, (0, 0))[1], observed[rid, "model"])
        calls = max(
            sum(n for k, (_, n) in parts.items() if k.startswith(TOOL)), observed[rid, "tool"]
        )
        total = max(0, request.latency - parts.get(PAUSED, (0, 0))[0]) + sum(
            ms for k, (ms, _) in parts.items() if k.startswith(VOICE)
        )

        def check(
            title: str,
            value: int,
            limit: int,
            unit: str,
            advice: str,
            *,
            area: str,
            kind: FindingKind = "slow",
            seen: tuple[int, int, int] = (request.stamp, rounds, calls),
        ) -> None:
            if value >= limit:
                stamp, seen_rounds, seen_calls = seen
                symptom = found.setdefault(title, Symptom(title, unit, limit, advice, kind, area))
                symptom.hits.append(Hit(stamp, value, seen_rounds, seen_calls))

        check(
            "Question time",
            total,
            15000,
            "ms",
            "Compare stage totals with service latency.",
            area="question",
        )
        check(
            "Model rounds",
            rounds,
            5,
            "rounds",
            "Check if independent reads can share a round.",
            area="rounds",
        )
        check(
            "Tool volume",
            calls,
            6,
            "calls",
            "Look for redundant reads or polling.",
            area="rounds",
        )
        check(
            "Request failure",
            int(request.outcome == "error"),
            1,
            "failure",
            "Reproduce with a sanitized fixture.",
            area="question",
            kind="bug",
        )
        check(
            "Gave up before answering",
            int(request.outcome in GAVE_UP),
            1,
            "question",
            "Reproduce the round or length limit with scripted model turns.",
            area="rounds",
            kind="bug",
        )
        for name, (ms, n) in parts.items():
            if name.startswith(TOOL):
                op = label(name.removeprefix(TOOL))
                area = TOOL + op
                check(
                    op + " repeated",
                    n,
                    3,
                    "calls",
                    "Check whether each call advanced the task.",
                    area=area,
                )
                check(op, ms, 3000, "ms", "Separate call cost from repeated calls.", area=area)
            elif name in _PHASES:
                check(
                    name,
                    ms,
                    10000 if name == MODEL else 2000,
                    "ms",
                    "Benchmark this stage separately with a fixed input.",
                    area=name,
                )
        for tool, count in errors.get(rid, Counter[str]()).items():
            op = label(tool)
            check(
                op + " failed",
                count,
                1,
                "errors",
                "Check error handling and retry bounds.",
                area=TOOL + op,
                kind="bug",
            )
    return list(found.values())


def _slowdowns(
    db: sqlite3.Connection, start: datetime, split: datetime, until: datetime
) -> list[Slowdown]:
    """Stages slower per pass than in the period before. The model's own time is
    compared with the same model only: another model is another speed, not a bug."""
    passes: dict[tuple[str, str], tuple[list[float], list[float]]] = defaultdict(lambda: ([], []))
    last: dict[tuple[str, str], int] = {}
    for stamp, model, stage, ms, count in db.execute(
        """
        SELECT unixepoch(r.created_at), r.model, t.stage, t.ms, t.count
        FROM request_log r JOIN request_timing t ON t.request_id=r.id
        WHERE r.client!='timer' AND r.outcome='ok' AND t.count>0
        AND unixepoch(r.created_at) BETWEEN ? AND ?
        """,
        (int(start.timestamp()), int(until.timestamp())),
    ):
        if stage != MODEL and stage not in _PHASES and not stage.startswith(TOOL):
            continue
        key = (stage, model if stage == MODEL else "")
        recent = stamp >= split.timestamp()
        passes[key][int(recent)].append(ms / count)
        if recent:
            last[key] = max(last.get(key, 0), stamp)
    found = []
    for (stage, model), (before, after) in passes.items():
        if min(len(before), len(after)) < SLOWER_SAMPLES:
            continue
        old, new = median(before), median(after)
        if new < old * SLOWER_TIMES or new - old < SLOWER_MS:
            continue
        name = label(stage.removeprefix(TOOL)) if stage.startswith(TOOL) else stage
        found.append(
            Slowdown(
                area=TOOL + name if stage.startswith(TOOL) else stage,
                label=f"{name} ({model})" if model else name,
                before_ms=round(old),
                now_ms=round(new),
                before_samples=len(before),
                now_samples=len(after),
                last=last[stage, model],
            )
        )
    return found


def _logged(settings: Settings, since: datetime, until: datetime) -> list[Symptom]:
    """Warnings and errors in the service's log files, by who logged them. The
    message is never kept, only the class of an exception in a traceback."""
    found: dict[str, Symptom] = {}
    for path in sorted((settings.data_dir / "logs").glob("*.log")):
        for at, level, source in _log_problems(path, settings):
            if not since <= at <= until:
                continue
            serious = level != "WARNING"
            title = f"{'Errors' if serious else 'Warnings'} logged by {source}"
            symptom = found.setdefault(
                title,
                Symptom(
                    title,
                    "lines",
                    1,
                    "Find what logs it, reproduce it in a test and handle the cause.",
                    "bug",
                    f"log:{source}",
                ),
            )
            symptom.hits.append(Hit(int(at.timestamp()), 1))
    # One warning is normal life; an error is worth a look each time.
    return [s for s in found.values() if s.title.startswith("Errors") or len(s.hits) >= 3]


def _log_problems(path: Path, settings: Settings) -> Iterator[tuple[datetime, str, str]]:
    try:
        with path.open("rb") as log:
            log.seek(max(0, path.stat().st_size - LOG_BYTES))
            lines = log.read().decode(errors="replace").splitlines()
    except OSError:
        return
    pending: tuple[datetime, str, str] | None = None
    for line in lines:
        if match := _LOG_LINE.match(line):
            if pending:
                yield pending
            at = datetime.strptime(match[1], "%Y-%m-%d %H:%M:%S").replace(tzinfo=settings.tz)
            source = match[3]
            if source.partition(".")[0] not in ("groot", "helper", "uvicorn", "asyncio"):
                source = "a library"
            pending = at.astimezone(UTC), match[2], source
        elif pending and re.match(r"^\d{4}-\d\d-\d\d ", line):
            yield pending
            pending = None
        elif pending and (raised := _EXCEPTION.match(line)) and "(" not in pending[2]:
            pending = pending[0], pending[1], f"{pending[2]} ({raised[1]})"
    if pending:
        yield pending
