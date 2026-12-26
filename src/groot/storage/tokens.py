"""Aggregate local usage. No access to prompts, replies, tool arguments or traces."""

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from groot.domain.timing import MODEL
from groot.storage.request_log import INSTANT_PROVIDER, TIMER_CLIENT, TOOL_WRITING


@dataclass
class Counts:
    name: str
    requests: int = 0
    fresh: int = 0
    cached: int = 0
    writes: int = 0
    output: int = 0

    def add(self, row: sqlite3.Row) -> None:
        self.requests += 1
        self.fresh += row["input_tokens"] or 0
        self.cached += row["cache_read_tokens"] or 0
        self.writes += row["cache_write_tokens"] or 0
        self.output += row["output_tokens"] or 0

    @property
    def total(self) -> int:
        return self.fresh + self.cached + self.writes + self.output


@dataclass
class TokenReport:
    daily: list[Counts]
    usage: Counts = field(default_factory=lambda: Counts("All requests"))
    preparation: Counts = field(default_factory=lambda: Counts("Preparation"))
    unreported: int = 0
    activity: list[Counts] = field(default_factory=list)
    models: list[Counts] = field(default_factory=list)
    questions: int = 0
    successful: int = 0
    successful_tokens: int = 0
    instant: int = 0
    instant_ok: int = 0
    rounds: int = 0
    timed: int = 0
    measured: int = 0
    images: int = 0
    cold_input: int = 0

    def lines(self) -> list[str]:
        u = self.usage
        inputs = u.total - u.output
        hit = f"{u.cached / inputs:.1%}" if inputs else "—"
        return [
            f"{self.daily[0].name} to {self.daily[-1].name} · {self.questions} questions",
            f"{u.total:,} tokens · {u.fresh:,} fresh input · {u.cached:,} cached input "
            f"· {u.writes:,} cache writes · {u.output:,} output · {hit} cache hit rate",
            *(
                f"{c.name} · {c.total:,} tokens · {c.requests} requests"
                for c in [*self.activity, *self.models]
            ),
            f"{self.rounds} model rounds over {self.timed} measured questions · "
            f"{self.instant_ok}/{self.instant} instant commands OK",
            f"{self.images} images · {self.cold_input:,} cold input tokens "
            f"({self.measured}/{self.questions} questions instrumented)",
            f"Separate preparation · {self.preparation.requests} calls · "
            f"{self.preparation.total:,} reported tokens · {self.unreported} missing reports",
        ]


def token_report(conn: sqlite3.Connection, now: datetime, days: int) -> TokenReport:
    """Calendar days in the configured zone. Preparation is separate from requests."""
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    daily = {
        (start + timedelta(days=i)).date(): Counts((start + timedelta(days=i)).date().isoformat())
        for i in range(days)
    }
    report = TokenReport(list(daily.values()))
    activity: dict[str, Counts] = {}
    models: dict[str, Counts] = {}
    bounds = (start.isoformat(), now.isoformat())
    rows = conn.execute(
        """SELECT r.*, COALESCE(t.count,0) AS rounds FROM request_log r
        LEFT JOIN request_timing t ON t.request_id=r.id AND t.stage=?
        WHERE julianday(r.created_at) BETWEEN julianday(?) AND julianday(?)""",
        (MODEL, *bounds),
    )
    for row in rows:
        day = datetime.fromisoformat(row["created_at"]).astimezone(now.tzinfo).date()
        daily[day].add(row)
        report.usage.add(row)
        if row["client"] == TIMER_CLIENT:
            writing = row["event_type"] == TOOL_WRITING
            category = "Making tools" if writing else "Background jobs"
        else:
            report.questions += 1
            report.rounds += row["rounds"]
            report.timed += int(row["rounds"] > 0 or row["provider"] == INSTANT_PROVIDER)
            if row["images"] is not None:
                report.measured += 1
                report.images += row["images"]
                report.cold_input += row["cold_input"] or 0
            if row["outcome"] == "ok":
                report.successful += 1
                report.successful_tokens += sum(
                    row[k]
                    for k in (
                        "input_tokens",
                        "cache_read_tokens",
                        "cache_write_tokens",
                        "output_tokens",
                    )
                )
            if row["provider"] == INSTANT_PROVIDER:
                category = "Instant"
                report.instant += 1
                report.instant_ok += int(row["outcome"] == "ok")
            elif any(name.startswith("computer__") for name in json.loads(row["tools_called"])):
                category = "Mac control"
            else:
                category = "Other questions"
        activity.setdefault(category, Counts(category)).add(row)
        if row["model"]:
            name = f"{row['provider']} / {row['model']}"
            models.setdefault(name, Counts(name)).add(row)
    report.activity = sorted(activity.values(), key=lambda c: -c.total)
    report.models = sorted(models.values(), key=lambda c: -c.total)
    for row in conn.execute(
        "SELECT * FROM preparation WHERE julianday(created_at) "
        "BETWEEN julianday(?) AND julianday(?)",
        bounds,
    ):
        report.preparation.add(row)
        report.unreported += int(row["input_tokens"] is None)
    return report
