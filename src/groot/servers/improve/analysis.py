"""From what the telemetry shows to findings, and from a finding to a brief."""

import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from groot.config import Settings
from groot.domain.improvement import Finding, FindingKind, FindingState
from groot.domain.text import truncate
from groot.domain.timing import HELPER, MODEL, TOOL, VOICE
from groot.errors import ToolError
from groot.storage.improvements import ImprovementStore
from groot.storage.telemetry import Hit, Scan, Slowdown, Symptom, scan

EVIDENCE = 5
TITLE_LIMIT = 100
NOTE_LIMIT = 2000
# What the user reports in their own words, rather than something measured.
REPORTED = "reported"

# Where to start reading for each area. The longest matching prefix wins.
_START_AT: dict[str, tuple[str, ...]] = {
    MODEL: ("src/groot/agent/loop.py", "src/groot/agent/prompt.py", "src/groot/llm/"),
    "rounds": ("src/groot/agent/loop.py", "src/groot/agent/prompt.py"),
    "question": ("src/groot/core/handler.py", "src/groot/agent/loop.py"),
    TOOL: ("src/groot/tools/hub.py", "src/groot/agent/loop.py"),
    TOOL + "computer__": ("src/groot/servers/computer/server.py",),
    TOOL + "workspace__": ("src/groot/servers/workspace/",),
    TOOL + "rules__": ("src/groot/servers/rules/",),
    VOICE: ("src/groot/voice/runtime.py", "src/groot/voice/stt/"),
    "log:": ("src/groot/",),
}


def analyse(settings: Settings, store: ImprovementStore, now: datetime, *, days: int = 7) -> Scan:
    """Scans the records and saves what they show. Says what it looked at."""
    if not settings.db_path.is_file():
        raise ToolError("Groot has no request log yet: ask it something first")
    found = scan(settings, now, days=days)
    for symptom in [*found.symptoms, *found.logged]:
        store.saw(_from_symptom(symptom))
    for slowdown in found.slowdowns:
        store.saw(_from_slowdown(slowdown))
    return found


def report_problem(
    store: ImprovementStore, kind: FindingKind, title: str, details: str, now: datetime
) -> Finding:
    """A bug or a suggestion in the user's own words."""
    title, details = truncate(" ".join(title.split()), TITLE_LIMIT), details.strip()
    if not title:
        raise ToolError("Say in a few words what is wrong or what could be better")
    return store.saw(
        Finding(
            id=_ref(REPORTED, title),
            kind=kind,
            title=title,
            area=REPORTED,
            severity="high" if kind == "bug" else "review",
            occurrences=1,
            first_seen=now,
            last_seen=now,
            advice=truncate(details, NOTE_LIMIT),
        )
    )


def why_not(finding: Finding) -> str | None:
    """Why no agent can work on this one, or None when it can."""
    if finding.state is FindingState.DISMISSED:
        return "it was dismissed"
    if finding.area.startswith(HELPER) or finding.area.startswith("log:helper"):
        return "the Mac helper is Swift, which the automated checks don't cover"
    if finding.area == VOICE + "pause":
        return "it is your own voice_pause_seconds setting"
    if finding.area == VOICE + "helper":
        return "it is time spent in the Mac helper, which the automated checks don't cover"
    return None


def pick(findings: Sequence[Finding]) -> Finding | None:
    """The most pressing finding an agent can work on. `findings` come in that order."""
    return next((f for f in findings if f.state is FindingState.OPEN and why_not(f) is None), None)


def brief(finding: Finding) -> str:
    """All a coding agent is told. Only names, counts and times, or the user's
    own report: never a question, an answer or a log line."""
    start = max(
        (area for area in _START_AT if finding.area.startswith(area)), key=len, default=None
    )
    lines = [f"# {finding.title}", "", f"Kind: {finding.kind}. Area: `{finding.area}`."]
    if finding.area == REPORTED:
        lines += ["", "Reported by the user:", "", finding.advice or finding.title]
    else:
        lines += [
            f"Seen {finding.occurrences} time(s) between {_day(finding.first_seen)} and "
            f"{_day(finding.last_seen)}.",
            "",
            "Evidence, worst first:",
            *(f"- {evidence_line(e)}" for e in finding.evidence),
            "",
            f"Where to begin: {finding.advice}",
        ]
    if start is not None:
        lines += ["", "Likely files: " + ", ".join(f"`{path}`" for path in _START_AT[start])]
    return "\n".join(lines) + "\n"


def evidence_line(item: dict[str, Any]) -> str:
    if "before_ms" in item:
        return (
            f"typically {item['before_ms']} ms over {item['before_samples']} questions, now "
            f"{item['now_ms']} ms over {item['now_samples']}"
        )
    extra = [f"{item[name]} {name}" for name in ("rounds", "calls") if item.get(name)]
    return f"{item['value']} {item['unit']} at {item['at']}" + (
        f" ({', '.join(extra)})" if extra else ""
    )


def _from_symptom(symptom: Symptom) -> Finding:
    stamps = [hit.at for hit in symptom.hits]
    worst = sorted(symptom.hits, key=lambda hit: (-hit.value, -hit.at))[:EVIDENCE]
    return Finding(
        id=_ref(symptom.kind, symptom.title),
        kind=symptom.kind,
        title=symptom.title,
        area=symptom.area,
        severity="high" if symptom.high else "review",
        occurrences=len(symptom.hits),
        first_seen=_moment(min(stamps)),
        last_seen=_moment(max(stamps)),
        advice=symptom.advice,
        evidence=[_shown(hit, symptom) for hit in worst],
    )


def _shown(hit: Hit, symptom: Symptom) -> dict[str, Any]:
    return {
        "at": _moment(hit.at).isoformat(),
        "value": hit.value,
        "unit": symptom.unit,
        "limit": symptom.limit,
        "rounds": hit.rounds,
        "calls": hit.calls,
    }


def _from_slowdown(slow: Slowdown) -> Finding:
    title = f"{slow.label} got slower"
    return Finding(
        id=_ref("slowdown", title),
        kind="slowdown",
        title=title,
        area=slow.area,
        severity="high" if slow.times >= 2 else "review",
        occurrences=slow.now_samples,
        first_seen=_moment(slow.last),
        last_seen=_moment(slow.last),
        advice="Find what changed between the two periods and measure it with a fixed input.",
        evidence=[
            {
                "before_ms": slow.before_ms,
                "now_ms": slow.now_ms,
                "before_samples": slow.before_samples,
                "now_samples": slow.now_samples,
            }
        ],
    )


def _ref(kind: str, title: str) -> str:
    """The same id every time the same thing is found."""
    return "f" + hashlib.sha256(f"{kind}:{title}".encode()).hexdigest()[:6]


def _moment(stamp: int) -> datetime:
    return datetime.fromtimestamp(stamp, UTC)


def _day(moment: datetime) -> str:
    return f"{moment:%Y-%m-%d}"
