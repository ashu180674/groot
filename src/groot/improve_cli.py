"""`groot improve`: find what Groot does badly, have it worked on, review the result.

    groot improve                 what was found and where the work stands
    groot improve analyze         read the logs for failures, slowdowns and slow spots
    groot improve run             analyse, take the most pressing finding and work on it
    groot improve show ID         the report to review (--diff for the change itself)
    groot improve accept ID       keep it, as a new local branch. Never merged or pushed

It runs in-process with the same engine as the improve server, so it works
while the service is stopped, and both see the same tasks.
"""

import argparse
import asyncio
import json
import signal
import sys
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from groot.config import Settings
from groot.domain.improvement import RESTARTABLE, FindingState, Improvement, State
from groot.errors import GrootError

if TYPE_CHECKING:
    from groot.servers.improve.runner import Improver
    from groot.storage.improvements import ImprovementStore

SHOWN = 15


def add_parser(sub: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    improve = sub.add_parser("improve", help="find what Groot does badly, and have it worked on")
    steps = improve.add_subparsers(dest="step")
    status = steps.add_parser("status", help="findings and work in progress (the default)")
    status.add_argument("--json", action="store_true")
    analyze = steps.add_parser("analyze", help="read the logs for failures and slow spots")
    analyze.add_argument("--days", type=_days, default=7)
    analyze.add_argument("--json", action="store_true")
    add = steps.add_parser("add", help="note a bug or a suggestion yourself")
    add.add_argument("kind", choices=["bug", "suggestion"])
    add.add_argument("title")
    add.add_argument("--details", default="", help="what you saw, and what you expected")
    plan = steps.add_parser("plan", help="make a task of a finding, without starting it")
    plan.add_argument("finding")
    start = steps.add_parser("start", help="work on a finding, or on a task again")
    start.add_argument("id", help="a finding (f…) or an improvement (i…)")
    run = steps.add_parser("run", help="analyse, then work on the most pressing finding")
    run.add_argument("--days", type=_days, default=7)
    for parser in (start, run):
        by = parser.add_mutually_exclusive_group()
        by.add_argument("--model", default="", help="the model Claude Code uses")
        by.add_argument("--patch", type=Path, help="check this diff instead of asking an agent")
        parser.add_argument("--yes", action="store_true", help="don't ask before sending the brief")
        parser.add_argument(
            "--no-sandbox", action="store_true", help="run unreviewed code as your own user"
        )
    show = steps.add_parser("show", help="the report of one improvement, or a finding's evidence")
    show.add_argument("id")
    show.add_argument("--diff", action="store_true", help="the change itself")
    for name, text in (
        ("accept", "keep a reviewed change, as a new local branch"),
        ("cancel", "stop one that is queued or running"),
    ):
        steps.add_parser(name, help=text).add_argument("id")
    reject = steps.add_parser("reject", help="drop an improvement")
    reject.add_argument("id")
    reject.add_argument("--reason", default="")
    steps.add_parser("dismiss", help="never work on a finding").add_argument("id")


def _days(text: str) -> int:
    days = int(text)
    if not 1 <= days <= 90:
        raise argparse.ArgumentTypeError("give 1 to 90 days")
    return days


def cmd_improve(settings: Settings, args: argparse.Namespace) -> None:
    from groot.storage.improvements import ImprovementStore

    store = ImprovementStore(settings.improve_path)
    try:
        for ref in store.recover(_now()):
            print(f"{ref} was interrupted. Start it again with `groot improve start {ref}`.")
        STEPS[args.step or "status"](settings, store, args)
    finally:
        store.close()


# Looking


def _status(settings: Settings, store: "ImprovementStore", args: argparse.Namespace) -> None:
    findings, items = store.findings(), store.improvements()
    if getattr(args, "json", False):
        print(json.dumps({"findings": _plain(findings), "improvements": _plain(items)}))
        return
    _print_findings(store)
    if items:
        print("\nWork")
    for item in items[:SHOWN]:
        print(f"  [{item.id}] {item.state.value:<11} {item.title}")
        if item.error:
            print(f"      {item.error}")
        elif item.state is State.REVIEW:
            print(f"      Review it: groot improve show {item.id}")


def _print_findings(store: "ImprovementStore") -> None:
    from groot.servers.improve.analysis import why_not

    findings = [f for f in store.findings() if f.state is FindingState.OPEN]
    if not findings:
        print("No open findings. `groot improve analyze` looks for some.")
        return
    print("Findings, most pressing first")
    for finding in findings[:SHOWN]:
        note = f"  (yours to fix: {why_not(finding)})" if why_not(finding) else ""
        print(
            f"  [{finding.id}] {finding.kind:<10} {finding.title}, "
            f"{finding.occurrences} time(s){note}"
        )
    if len(findings) > SHOWN:
        print(f"  and {len(findings) - SHOWN} more: groot improve status --json")


def _analyze(settings: Settings, store: "ImprovementStore", args: argparse.Namespace) -> None:
    from groot.servers.improve.analysis import analyse

    scanned = analyse(settings, store, _now(), days=args.days)
    if args.json:
        print(json.dumps({"questions": scanned.requests, "findings": _plain(store.findings())}))
        return
    print(f"Read {scanned.requests} question(s) from the last {args.days} day(s).\n")
    _print_findings(store)


def _add(settings: Settings, store: "ImprovementStore", args: argparse.Namespace) -> None:
    from groot.servers.improve.analysis import report_problem

    finding = report_problem(store, args.kind, args.title, args.details, _now())
    print(f"Noted as {finding.id}. Work on it with `groot improve start {finding.id}`.")


def _show(settings: Settings, store: "ImprovementStore", args: argparse.Namespace) -> None:
    from groot.servers.improve.analysis import brief
    from groot.servers.improve.runner import render

    if args.id.startswith("f"):
        finding = store.finding(args.id)
        print(f"{finding.id}, {finding.state.value}. What an agent would be told:\n")
        print(brief(finding), end="")
        return
    item = store.get(args.id)
    if args.diff:
        diff = settings.data_dir / "improve" / item.id / "change.diff"
        if not diff.is_file():
            raise GrootError(f"{item.id} has no change yet")
        print(diff.read_text(), end="")
        return
    print(render(item, store), end="")
    if item.state is State.REVIEW:
        print(
            f"\nThe change: groot improve show {item.id} --diff\n"
            f"Keep it:    groot improve accept {item.id}\n"
            f"Drop it:    groot improve reject {item.id}"
        )


# Working


def _plan(settings: Settings, store: "ImprovementStore", args: argparse.Namespace) -> None:
    item = _improver(settings, store).plan(args.finding)
    print(f"{item.id} is queued. Start it with `groot improve start {item.id}`.")


def _run(settings: Settings, store: "ImprovementStore", args: argparse.Namespace) -> None:
    from groot.servers.improve.analysis import analyse, pick

    scanned = analyse(settings, store, _now(), days=args.days)
    print(f"Read {scanned.requests} question(s) from the last {args.days} day(s).")
    finding = pick(store.findings())
    if finding is None:
        print("Nothing to work on: no open finding an agent can fix.")
        return
    print(f"Most pressing: [{finding.id}] {finding.title}\n")
    args.id = finding.id
    _start(settings, store, args)


def _start(settings: Settings, store: "ImprovementStore", args: argparse.Namespace) -> None:
    from groot.servers.improve import process
    from groot.servers.improve.analysis import brief, why_not
    from groot.servers.improve.developer import ClaudeCode, Developer, Patch

    improver = _improver(settings, store, no_sandbox=args.no_sandbox)
    if args.id.startswith("f"):
        finding = store.finding(args.id)
        if reason := why_not(finding):
            raise GrootError(f"Groot can't work on {finding.id} by itself: {reason}")
        again = [
            i for i in store.improvements() if i.finding_id == finding.id and i.state in RESTARTABLE
        ]
        item, shown = (again[0], again[0].brief) if again else (None, brief(finding))
    else:
        item = store.get(args.id)
        shown = item.brief
    by: Developer
    if args.patch:
        by = Patch(args.patch)
    else:
        by = ClaudeCode(
            seconds=settings.improve_agent_minutes * 60,
            sandboxed=process.can_sandbox() and not args.no_sandbox,
            model=args.model,
        )
        if not args.yes and not _agreed(shown):
            print("Not started.")
            return
    item = item or improver.plan(args.id)
    print(f"Working on {item.id}. Ctrl-C stops it; so does `groot improve cancel {item.id}`.\n")
    done = asyncio.run(_until_done(improver, item.id, by))
    print()
    if done.state is not State.REVIEW:
        print(f"See what happened: groot improve show {done.id}")
        raise GrootError(f"{done.id} {done.state.value}: {done.error or 'start it again anytime'}")
    print(render_next(done))


def render_next(item: Improvement) -> str:
    return (
        f"{item.id} is ready for your review. Nothing in your checkout has changed.\n"
        f"  groot improve show {item.id}          the report\n"
        f"  groot improve show {item.id} --diff   the change\n"
        f"  groot improve accept {item.id}        keep it, as a local branch"
    )


async def _until_done(improver: "Improver", ref: str, by: Any) -> Improvement:
    """Ctrl-C and a plain `kill` end it as cancelled rather than half done."""
    job = asyncio.ensure_future(improver.run(ref, by))
    loop = asyncio.get_running_loop()
    for name in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(name, job.cancel)
    try:
        return await job
    except asyncio.CancelledError:
        raise GrootError(f"{ref} cancelled. Start it again with `groot improve start {ref}`") from (
            None
        )


def _agreed(brief: str) -> bool:
    print("This goes to Anthropic through Claude Code, on your subscription, with a copy of")
    print("the code it can read (your last commit; no settings, logs or data):\n")
    print("  " + brief.strip().replace("\n", "\n  ") + "\n")
    if not sys.stdin.isatty():
        raise GrootError("Pass --yes to start without being asked")
    return input("Start? [y/N] ").strip().lower() == "y"


# Deciding


def _accept(settings: Settings, store: "ImprovementStore", args: argparse.Namespace) -> None:
    item = asyncio.run(_improver(settings, store).accept(args.id))
    print(
        f"Accepted: the change is on the local branch {item.branch}. Your files haven't changed.\n"
        f"Merge it with `git merge {item.branch}`, then restart Groot. Nothing was pushed."
    )


def _reject(settings: Settings, store: "ImprovementStore", args: argparse.Namespace) -> None:
    _improver(settings, store).reject(args.id, args.reason)
    print("Rejected. The finding is open again; `groot improve dismiss` closes it for good.")


def _cancel(settings: Settings, store: "ImprovementStore", args: argparse.Namespace) -> None:
    item = store.ask_to_stop(args.id, _now())
    print("Cancelled." if item.state is State.CANCELLED else "Stopping it.")


def _dismiss(settings: Settings, store: "ImprovementStore", args: argparse.Namespace) -> None:
    finding = store.finding(args.id)
    if finding.state is FindingState.PLANNED:
        raise GrootError(f"{finding.id} is being worked on: reject the improvement first")
    store.settle(finding.id, FindingState.DISMISSED, _now())
    print("Dismissed. Groot won't work on it.")


def _improver(
    settings: Settings, store: "ImprovementStore", *, no_sandbox: bool = False
) -> "Improver":
    from groot.servers.improve.board import open_board
    from groot.servers.improve.runner import Improver

    def say(line: str) -> None:
        print(f"{datetime.now():%H:%M:%S}  {line}", flush=True)

    return Improver(
        settings, store, board=open_board(settings.tasks_path), say=say, no_sandbox=no_sandbox
    )


def _plain(items: "list[Any]") -> Any:
    """Dates as text, ready for JSON."""
    return json.loads(json.dumps([asdict(item) for item in items], default=str))


def _now() -> datetime:
    return datetime.now(UTC)


STEPS: dict[str, Callable[[Settings, "ImprovementStore", argparse.Namespace], None]] = {
    "status": _status,
    "analyze": _analyze,
    "add": _add,
    "plan": _plan,
    "start": _start,
    "run": _run,
    "show": _show,
    "accept": _accept,
    "reject": _reject,
    "cancel": _cancel,
    "dismiss": _dismiss,
}
