"""The performance backlog: a rolling, metadata-only review queue as Markdown."""

import os
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from groot.config import Settings
from groot.domain.backlog import BACKLOG
from groot.errors import GrootError
from groot.storage.telemetry import scan


def report(settings: Settings, now: datetime) -> str:
    found = scan(settings, now)
    lines = [
        "# Groot performance backlog",
        f"{found.since.isoformat()} through {found.until.isoformat()}",
        f"{found.requests} completed questions including errors, {found.timed} with timing.",
        found.coverage,
        "Review candidates only. Repetition may be intentional. "
        "Stage totals per question. Counts are lower bounds from timings and trace.",
        "",
    ]
    issues = []
    for symptom in found.symptoms:
        peak = max(symptom.hits, key=lambda hit: (hit.value, hit.at))
        issues.append(
            (
                not symptom.high,
                -len(symptom.hits),
                f"## {'High' if symptom.high else 'Review'} — {symptom.title}\n"
                f"Questions meeting >= {symptom.limit} {symptom.unit}: {len(symptom.hits)}. "
                f"Peak {peak.value} {symptom.unit} at "
                f"{datetime.fromtimestamp(peak.at, UTC).isoformat()} "
                f"({peak.rounds or 'unknown'} model rounds, {peak.calls or 'unknown'} calls). "
                f"{symptom.advice}\n",
            )
        )
    lines.extend(item for _, _, item in sorted(issues))
    if not issues:
        lines.append("No observed threshold crossings.")
    return "\n".join(lines) + "\n"


def publish(settings: Settings, path: Path = BACKLOG) -> str:
    try:
        content = report(settings, datetime.now(UTC))
        if path.parent.is_symlink():
            raise GrootError("Refusing linked backlog directory")
        path.parent.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
            tmp.write(content)
        try:
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
        return content
    except (sqlite3.Error, OSError) as exc:
        raise GrootError(
            "Cannot refresh backlog. Check Groot databases and output permissions."
        ) from exc
