"""The conversation timeline: the trace (storage/trace.py) in plain words.

Each request gets a one-line summary, what went wrong or was slow, and its
steps, each with a title, how long it took and whether it failed or was slow.
`groot timeline` prints it, and the helper's Logs window shows it.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from groot.domain.board.data import shown
from groot.storage.trace import read_requests

# Past these a request or step counts as slow and is highlighted.
SLOW_REQUEST_MS = 10_000
SLOW_MODEL_MS = 8_000
SLOW_TOOL_MS = 3_000
# A request with no reply after this was cut off (the service stopped). Longer than any
# may take, making a tool in the background included.
GAVE_UP_AFTER = timedelta(minutes=30)

# The board's own tools (servers/whiteboard/).
_BOARD = "whiteboard__"
_FAILED_OUTCOMES = {"error", "refused", "truncated", "max_rounds"}
_FAILED_STEPS = {"error", "failed", "rejected", "expired"}

_OUTCOME_WORDS = {
    "ok": "answered",
    "stopped": "stopped by you",
    "error": "failed",
    "refused": "refused by the model",
    "truncated": "cut short: the model ran out of room",
    "max_rounds": "gave up after too many steps",
    "steered": "steered the task in progress",
    "queued": "queued after the task in progress",
    "ignored": "ignored",
    "overheard": "not meant for Groot",
    "behind": "started in the background",
    "interrupted": "cut off before it was finished",
    "unfinished": "left something that needs the front",
    "executed": "done",
}


@dataclass(frozen=True)
class Window:
    hours: float = 24
    limit: int = 200
    search: str | None = None


def tool_words(name: str) -> str:
    """`calendar__list_events` is "calendar: list events"."""
    server, _, tool = name.partition("__")
    return f"{server}: {tool.replace('_', ' ')}" if tool else name.replace("_", " ")


def _seconds(ms: float | None) -> str:
    if ms is None:
        return ""
    return f"{ms / 1000:.1f} s" if ms >= 1000 else f"{round(ms)} ms"


def _step_title(step: dict[str, Any]) -> str:
    kind, name, status, detail = step["kind"], step["name"], step["status"], step["detail"]
    match kind:
        case "model":
            calls = detail.get("tool_calls") or []
            what = {
                "tool_use": "chose " + ", ".join(tool_words(c) for c in calls)
                if calls
                else "asked for tools",
                "end": "wrote the reply",
                "stopped": "stopped by you",
                "redone": "redone after your correction",
                "max_tokens": "ran out of room",
                "refusal": "refused",
            }.get(status, status)
            return f"Model round {detail.get('round', '?')}: {what}"
        case "sent_back":
            return f"Sent script {detail.get('round', '?')} back to be written again"
        case "tool":
            words = tool_words(name)
            if status == "proposed":
                return f"Proposed {words}: waiting for your OK"
            return f"Used {words}" + (": failed" if status == "error" else "")
        case "action":
            verb = {"executed": "done", "failed": "failed", "rejected": "rejected by you"}
            return f"Your decision on {tool_words(name)}: {verb.get(status, status)}"
        case "asked":
            words = f"that you asked for {tool_words(name)}"
            return f"Checked {words}" if status == "ok" else f"Couldn't tell {words}: shown to you"
        case "answered":
            return f"You answered the card with “{detail.get('said', '')}”"
        case "steer":
            return f"You said “{detail.get('said', name)}” while it worked ({name})"
        case "queued":
            return f"Then did: {detail.get('text', '')}"
        case "screen":
            return "Your window was attached"
        case "conversation":
            return "Followed up on the last question" if name == "follow-up" else "New conversation"
        case "fill":
            return f"Typed {detail.get('characters', 0)} characters into your field"
        case "retry":
            return f"Retried ({name}): {detail.get('message', '')}"
        case "log":
            return f"{status.capitalize()} from {name}: {detail.get('message', '')}"
    return f"{kind}: {name}"


def _slow(step: dict[str, Any]) -> bool:
    duration = step["duration_ms"] or 0
    limit = SLOW_MODEL_MS if step["kind"] == "model" else SLOW_TOOL_MS
    return step["kind"] in ("model", "tool", "action") and duration > limit


def _step_failed(step: dict[str, Any]) -> bool:
    return step["status"] in _FAILED_STEPS or step["kind"] == "retry"


def describe(request: dict[str, Any], tz: ZoneInfo, now: datetime) -> dict[str, Any]:
    """One request, ready to show: summary, problems and titled steps."""
    started = datetime.fromtimestamp(request["started_at"], tz)
    steps = []
    for step in request["steps"]:
        steps.append(
            {
                **step,
                "at": datetime.fromtimestamp(step["at"], tz).isoformat(timespec="milliseconds"),
                "offset_ms": round((step["at"] - request["started_at"]) * 1000),
                "title": _step_title(step),
                "failed": _step_failed(step),
                "slow": _slow(step),
            }
        )
    outcome = request["outcome"]
    latency = request["latency_ms"]
    running = outcome is None and now - started < GAVE_UP_AFTER
    problems: list[str] = []
    if request["error"]:
        problems.append(f"Error: {request['error']}")
    if outcome is None and not running:
        problems.append("No reply was recorded: the service may have stopped.")
    failed_tools = [s for s in steps if s["kind"] == "tool" and s["failed"]]
    if failed_tools:
        names = ", ".join(sorted({tool_words(s["name"]) for s in failed_tools}))
        count = len(failed_tools)
        problems.append(f"{count} tool call{'s' if count > 1 else ''} failed ({names}).")
    retries = sum(1 for s in steps if s["kind"] == "retry")
    if retries:
        problems.append(f"{retries} retr{'ies' if retries > 1 else 'y'} on the way.")
    for step in steps:
        if step["kind"] == "action" and step["failed"]:
            problems.append(f"{step['title']}.")
        if step["kind"] == "log" and step["status"] in ("error", "critical"):
            problems.append(step["title"])
    slow_steps = [s for s in steps if s["slow"]]
    for step in slow_steps:
        problems.append(f"Slow: {step['title']} took {_seconds(step['duration_ms'])}.")
    waiting = [
        s
        for s in steps
        if s["kind"] == "tool"
        and s["status"] == "proposed"
        and not any(
            a["kind"] == "action" and a["detail"].get("action") == s["detail"].get("action")
            for a in steps
        )
    ]
    slow = bool(slow_steps) or (latency or 0) > SLOW_REQUEST_MS
    failed = (
        outcome in _FAILED_OUTCOMES or bool(request["error"]) or any(s["failed"] for s in steps)
    )
    return {
        "id": request["id"],
        "parent": request["parent"],
        "at": started.isoformat(timespec="milliseconds"),
        "client": request["client"],
        "kind": request["kind"],
        "text": request["text"],
        "answer": request["answer"] or "",
        "outcome": outcome or ("running" if running else "unknown"),
        "latency_ms": latency,
        "error": request["error"],
        "details": request["details"],
        "summary": _summary(request, steps, running, waiting),
        "problems": problems,
        "failed": failed or (outcome is None and not running),
        "slow": slow,
        "waiting": bool(waiting),
        "steps": steps,
    }


def _summary(
    request: dict[str, Any], steps: list[dict[str, Any]], running: bool, waiting: list[Any]
) -> str:
    who = {
        "question": "question",
        "steer": "word to a running task",
        "job": "timer job",
        "background": "task in the background",
    }
    what = f"{request['client'].capitalize()} {who.get(request['kind'], request['kind'])}"
    if request["kind"] == "job":
        what = f"Timer job {request['text'].replace('_', ' ')}"
    if running:
        return f"{what}, still working…"
    outcome = request["outcome"]
    said = _OUTCOME_WORDS.get(outcome or "", outcome or "no reply recorded")
    parts = [f"{what}, {said}"]
    if request["latency_ms"] is not None:
        parts[0] += f" in {_seconds(request['latency_ms'])}"
    rounds = sum(1 for s in steps if s["kind"] == "model")
    tools = [s for s in steps if s["kind"] == "tool"]
    did = []
    if rounds:
        did.append(f"{rounds} model round{'s' if rounds > 1 else ''}")
    if tools:
        did.append(f"{len(tools)} tool call{'s' if len(tools) > 1 else ''}")
    if did:
        parts.append(" and ".join(did))
    if waiting:
        parts.append(f"{len(waiting)} waiting for your OK")
    return ", ".join(parts) + "."


def timeline(path: Path, tz: ZoneInfo, window: Window, now: datetime) -> list[dict[str, Any]]:
    """Requests in the window, oldest first, each described."""
    since = (now - timedelta(hours=window.hours)).timestamp()
    rows = read_requests(path, since=since, limit=window.limit, search=window.search)
    return [describe(row, tz, now) for row in rows]


def outputs(path: Path, tz: ZoneInfo, window: Window, now: datetime) -> list[dict[str, Any]]:
    """What each tool was given and returned, newest first, ready to draw: the board's
    Outputs. As much of a result as the trace kept, with secrets taken out."""
    found = []
    for request in reversed(timeline(path, tz, window, now)):
        for step in reversed(request["steps"]):
            detail = step["detail"]
            if step["kind"] != "tool" or "result" not in detail:
                continue
            if step["name"].startswith(_BOARD) and not step["failed"]:
                # It returns only that it drew. What it drew is there to be seen.
                continue
            blocks = shown(str(detail["result"]), tz)
            found.append(
                {
                    "id": f"{request['id']}-{step['id']}",
                    "at": step["at"],
                    "tool": tool_words(step["name"]),
                    "failed": step["failed"],
                    "duration_ms": step["duration_ms"],
                    "question": request["text"],
                    "arguments": detail.get("arguments") or {},
                    "blocks": [block.model_dump(mode="json") for block in blocks],
                }
            )
    return found
