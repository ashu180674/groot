"""Takes one improvement from a task to something the user can review.

    queued → preparing → developing → checking → review → accepted / rejected
                             ↑____________|  (a check failed, an attempt is left)

Anything can go wrong on the way, and each way ends in a state that says so:
failed (with why), cancelled (the user said so) or interrupted (the process
went away). All three can be started again. Nothing after `review` happens
without the user, and nothing here pushes, installs or restarts anything.
"""

import asyncio
import contextlib
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from groot.config import LOOPBACK_HOSTS, Settings
from groot.domain.improvement import Improvement, State
from groot.domain.text import truncate
from groot.errors import GrootError, ToolError
from groot.servers.improve.analysis import brief, evidence_line, why_not
from groot.servers.improve.developer import Developer, Work
from groot.servers.improve.process import can_sandbox
from groot.servers.improve.workshop import Change, Checked, Workshop
from groot.storage.improvements import ImproveError, ImprovementStore

ATTEMPTS = 2
CHECK_SECONDS = 600.0
BEAT_SECONDS = 1.0
FEEDBACK_LIMIT = 6000

NO_SANDBOX = (
    "There is no sandbox here to run unreviewed code in. Pass --no-sandbox to run it "
    "without one, as your own user"
)


class Board(Protocol):
    """Where the user sees Groot's tasks: `groot tasks` and the task list."""

    def opened(self, title: str) -> str: ...

    def noted(self, task: str, note: str) -> None: ...

    def closed(self, task: str, status: str) -> None: ...


class Improver:
    def __init__(
        self,
        settings: Settings,
        store: ImprovementStore,
        *,
        board: Board | None = None,
        say: Callable[[str], None] = lambda line: None,
        no_sandbox: bool = False,
        check_seconds: float = CHECK_SECONDS,
    ) -> None:
        self._settings = settings
        self._store = store
        self._board = board
        self._say = say
        self._no_sandbox = no_sandbox
        self._check_seconds = check_seconds
        self._task: str | None = None

    @property
    def sandboxed(self) -> bool:
        return can_sandbox() and not self._no_sandbox

    def plan(self, finding_id: str) -> Improvement:
        """Turns a finding into a task of Groot's own."""
        finding = self._store.finding(finding_id)
        if reason := why_not(finding):
            raise ImproveError(f"Groot can't work on {finding.id} by itself: {reason}")
        return self._store.plan(finding, brief(finding), _now())

    def workshop(self, ref: str) -> Workshop:
        return Workshop(
            self._settings.improve_repo,
            self._settings.data_dir,
            ref,
            sandboxed=self.sandboxed,
            seconds=self._check_seconds,
            closed=[self._settings.port, *_local_port(self._settings.compat_base_url)],
        )

    def claim(self, ref: str, developer: Developer) -> Improvement:
        if not self.sandboxed and not self._no_sandbox:
            raise ImproveError(NO_SANDBOX)
        return self._store.claim(ref, developer.name, _now())

    async def run(self, ref: str, developer: Developer) -> Improvement:
        """Claims the improvement and works on it to its end, whatever that is."""
        self.claim(ref, developer)
        return await self.work(ref, developer)

    async def work(self, ref: str, developer: Developer) -> Improvement:
        """A claimed improvement, to its end. Raises only when cancelled from outside."""
        item = self._store.get(ref)
        if self._board is not None:
            self._task = self._board.opened(f"Improve Groot: {item.title}")
        self._note(ref, "Making a private copy of the code", kept=False)
        job = asyncio.ensure_future(self._steps(ref, developer))
        try:
            while not job.done():
                await asyncio.wait({job}, timeout=BEAT_SECONDS)
                if self._store.beat(ref, _now()) and not job.done():
                    await _cancel(job)
                    return self._end(ref, State.CANCELLED, "Cancelled")
            job.result()
        except asyncio.CancelledError:
            await _cancel(job)
            self._end(ref, State.CANCELLED, "Cancelled: Groot was stopped")
            raise
        except GrootError as exc:
            return self._end(ref, State.FAILED, str(exc))
        except Exception as exc:
            # Never left looking as if it still ran.
            return self._end(ref, State.FAILED, f"Unexpected {type(exc).__name__}: {exc}")
        return self._end(ref, State.REVIEW, f"Ready for review: groot improve show {ref}")

    async def _steps(self, ref: str, developer: Developer) -> None:
        shop = self.workshop(ref)
        base = await shop.prepare()
        if left_out := await shop.uncommitted():
            self._note(ref, f"{left_out} uncommitted file(s) of yours are not in the copy")
        self._note(ref, f"Checking the code as it is, at {base[:8]}")
        before = await shop.check("base")
        if not before.ok:
            raise ToolError(
                f"The code already fails its checks before any change ({_failed(before)}): "
                "fix that first"
            )
        item = self._store.get(ref)
        prompt = f"{item.brief}\nThe code is at commit {base}.\n"
        for attempt in range(1, ATTEMPTS + 1):
            self._move(
                ref,
                State.DEVELOPING,
                f"Attempt {attempt} of {ATTEMPTS} with {developer.name}",
                attempt=attempt,
                base=base,
            )
            work = await developer.develop(
                shop, prompt, attempt, lambda step: self._note(ref, step)
            )
            change = await shop.change(base)
            commit = await shop.commit(base, _message(item))
            self._move(
                ref,
                State.CHECKING,
                f"Checking {len(change.files)} changed file(s), "
                f"+{change.added} -{change.removed} lines",
            )
            after = await shop.check(f"attempt-{attempt}")
            for check in after.checks:
                self._note(ref, f"{'ok' if check.ok else 'FAILED'} {check.name}: {check.summary}")
            if after.ok:
                await self._report(ref, shop, base, commit, work, change, before, after)
                return
            self._store_report(ref, base, commit, work, change, before, after)
            if not developer.can_retry:
                break
            prompt = _again(item, after, shop)
        raise ToolError(
            f"The change still fails after {self._store.get(ref).attempt} attempt(s): "
            f"{_failed(after)}"
        )

    async def _report(
        self,
        ref: str,
        shop: Workshop,
        base: str,
        commit: str,
        work: Work,
        change: Change,
        before: Checked,
        after: Checked,
    ) -> None:
        if warning := await shop.proves_itself(base, change.files):
            change.warnings.append(warning)
        self._note(ref, "Measuring the old and the new code")
        measured = await shop.measure(base)
        if not await shop.matches(commit):
            raise ToolError("The copy changed while it was being checked: start it again")
        self._store_report(ref, base, commit, work, change, before, after, measured)

    def _store_report(
        self,
        ref: str,
        base: str,
        commit: str,
        work: Work,
        change: Change,
        before: Checked,
        after: Checked,
        measured: dict[str, Any] | None = None,
    ) -> None:
        self._store.keep_report(
            ref,
            commit,
            {
                "base": base,
                "summary": work.summary,
                "usage": work.usage,
                "files": change.files,
                "added": change.added,
                "removed": change.removed,
                "warnings": change.warnings,
                "before": before.as_dicts(),
                "after": after.as_dicts(),
                "measured": measured,
                "sandboxed": self.sandboxed,
            },
        )

    def _end(self, ref: str, state: State, message: str) -> Improvement:
        message = truncate(" ".join(message.split()), 500)
        item = self._move(
            ref, state, message, **({"error": message} if state is State.FAILED else {})
        )
        root = self.workshop(ref).root
        if root.is_dir():
            (root / "report.md").write_text(render(item, self._store))
        if state is not State.REVIEW:
            self.workshop(ref).tidy()
        if self._board is not None and self._task is not None:
            done = {State.REVIEW: "done", State.FAILED: "failed"}
            self._board.closed(self._task, done.get(state, "stopped"))
        return item

    def _move(self, ref: str, state: State, message: str, **changes: Any) -> Improvement:
        item = self._store.move(ref, state, message, _now(), **changes)
        self._tell(f"{state.value}: {message}")
        return item

    def _note(self, ref: str, message: str, *, kept: bool = True) -> None:
        if kept:
            self._store.note(ref, message, _now())
        self._tell(message)

    def _tell(self, message: str) -> None:
        self._say(message)
        if self._board is not None and self._task is not None:
            self._board.noted(self._task, message)

    # The user's decisions

    async def accept(self, ref: str) -> Improvement:
        """Puts a reviewed change on a new local branch. Merging it is up to the user."""
        item = self._store.get(ref)
        if item.state is not State.REVIEW:
            raise ImproveError(f"{ref} is {item.state.value}: only one in review can be accepted")
        shop = self.workshop(ref)
        if not await shop.matches(item.commit):
            raise ImproveError(
                f"The copy of {ref} is no longer what was checked: reject it and start again"
            )
        slug = re.sub(r"[^a-z0-9]+", "-", item.title.lower()).strip("-")[:40].strip("-")
        branch = f"improve/{ref}-{slug}"
        await shop.deliver(item.commit, branch)
        done = self._store.move(
            ref, State.ACCEPTED, f"Accepted on the branch {branch}", _now(), branch=branch
        )
        (shop.root / "report.md").write_text(render(done, self._store))
        shop.tidy()
        return done

    def reject(self, ref: str, reason: str = "") -> Improvement:
        done = self._store.move(
            ref, State.REJECTED, f"Rejected: {reason}" if reason else "Rejected", _now()
        )
        self.workshop(ref).tidy()
        return done


async def _cancel(job: "asyncio.Future[None]") -> None:
    job.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await job


def _message(item: Improvement) -> str:
    return f"{item.title}\n\nMade with `groot improve` ({item.id}, finding {item.finding_id})."


def _failed(checked: Checked) -> str:
    return "; ".join(f"{c.name}: {c.summary}" for c in checked.checks if not c.ok)


def _again(item: Improvement, checked: Checked, shop: Workshop) -> str:
    """What failed, for the second attempt: output of tests on synthetic data."""
    lines = [item.brief, "Your change is in place, but these checks fail. Fix the cause."]
    broken = [check for check in checked.checks if not check.ok]
    for check in broken:
        output = (shop.logs / check.log).read_text(errors="replace")
        shown = output.replace(str(shop.work) + "/", "")[-FEEDBACK_LIMIT // len(broken) :]
        lines += ["", f"## {check.name}: {check.summary}", "```", shown.strip(), "```"]
    return "\n".join(lines) + "\n"


def render(item: Improvement, store: ImprovementStore) -> str:
    """The report the user reviews."""
    finding, report = store.finding(item.finding_id), item.report
    lines = [
        f"# {item.id}: {item.title}",
        "",
        f"State: **{item.state.value}**" + (f". {item.error}" if item.error else ""),
        f"Finding {finding.id}: {finding.kind}, {finding.severity}, "
        f"seen {finding.occurrences} time(s).",
        *(f"- {evidence_line(e)}" for e in finding.evidence),
    ]
    if report:
        usage = ", ".join(f"{v} {k}" for k, v in report["usage"].items() if v is not None)
        lines += [
            "",
            f"## What {item.agent} says it did (not verified)",
            "",
            report["summary"],
            *(["", f"Used: {usage}."] if usage else []),
            "",
            f"## The change: {len(report['files'])} file(s), "
            f"+{report['added']} -{report['removed']} lines on {report['base'][:8]}",
            "",
            *(f"- {path}" for path in report["files"]),
            *(["", "Look at this:"] if report["warnings"] else []),
            *(f"- ! {warning}" for warning in report["warnings"]),
            "",
            "## Checks " + ("(sandboxed)" if report["sandboxed"] else "(NOT sandboxed)"),
            "",
            "| Check | Before | After |",
            "| --- | --- | --- |",
        ]
        for old, new in zip(report["before"], report["after"], strict=True):
            lines.append(f"| {new['name']} | {_result(old)} | {_result(new)} |")
        lines += _measurements(report["measured"])
    lines += ["", "## Log", ""]
    lines += [
        f"- {p.at.astimezone():%H:%M:%S} {p.state.value}: {p.message}"
        for p in store.progress(item.id)
    ]
    return "\n".join(lines) + "\n"


def _result(check: dict[str, Any]) -> str:
    return f"{'ok' if check['ok'] else 'FAILED'}: {check['summary']}".replace("|", "/")


def _measurements(measured: dict[str, Any] | None) -> list[str]:
    if measured is None:
        return []
    lines = ["", "## Offline benchmark (simulated model and helper)", ""]
    before, after = measured["before"], measured["after"]
    if after is None:
        return [*lines, "It fails on the new code, so nothing was measured."]
    if before is None:
        lines += ["It fails on the old code, so there is nothing to compare with.", ""]
    lines += ["| | Before | After |", "| --- | --- | --- |"]
    return lines + [
        f"| {name} | {before[name] if before else '-'} | {value} |" for name, value in after.items()
    ]


def _local_port(url: str) -> list[int]:
    parts = urlsplit(url)
    return [parts.port] if parts.port and parts.hostname in LOOPBACK_HOSTS else []


def _now() -> datetime:
    return datetime.now(UTC)


def report_path(settings: Settings, ref: str) -> Path:
    return settings.data_dir / "improve" / ref / "report.md"
