"""Tokens, speed and correctness per question, with the real model your settings name.

Answers "does fewer tool definitions, or calling tools from code, make Groot
better?" with the same tasks under each way of offering tools:

    uv run --with pillow python benchmarks/live_model.py --runs 5 --json out.json
    uv run --with pillow python benchmarks/live_model.py --variants all,mac-only --tasks mac

It uses your model account, and nothing else of yours. A question takes two to
four requests, and a plan's limit is shared with everything else on it: a few
runs an hour, not hundreds. It stops once several questions in a row fail.
Beyond that: the calendar is the fixture, the data directory is a temporary one, the
Mac is simulated (benchmarks/fake_mac.py) and the added server is a stand-in
(benchmarks/tracker.py). Each task runs under every variant back to back, and
`against` compares those pairs, so a slow minute slows them all alike. Several
run side by side; `--lanes 1` asks one question at a time. Past about four, a
ChatGPT plan refuses the open connections Groot normally answers over, and the
times are those of slower, plain requests: it says how many replies that was.
"""

import argparse
import asyncio
import json
import logging
import os
import random
import re
import statistics
import tempfile
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import tracker
from fake_mac import FakeMac

from groot.agent.code import CodeMode
from groot.agent.loop import AgentLoop, AgentRun
from groot.agent.made import MadeTools
from groot.agent.routing import Scope, scope_for
from groot.config import REPO_ROOT, Settings
from groot.domain.intent import looks_at_screen
from groot.errors import GrootError
from groot.llm.base import BaseLLMProvider, ToolSpec
from groot.llm.registry import build_provider, build_writer
from groot.servers.computer.server import build_server as build_computer
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.writes import WriteLog
from groot.tools.connect import client_target
from groot.tools.hub import ToolHub
from groot.tools.registry import load_servers
from groot.tools.sandbox import Sandbox


class BenchHub(ToolHub):
    """The hub, offering the model only the tools the variant under test does."""

    offered: Callable[[ToolSpec], bool] = staticmethod(lambda _: True)

    def share(self, other: ToolHub) -> None:
        """Offers another hub's tools too, over its connections."""
        self._tools |= other._tools
        self._clients |= other._clients

    def specs(self) -> list[ToolSpec]:
        return [spec for spec in super().specs() if self.offered(spec)]


@dataclass
class Bench:
    """What a task can look at to say whether it went right."""

    mac: FakeMac
    hub: BenchHub
    ran: list[str]
    now: datetime
    code: CodeMode
    made: MadeTools
    facts: dict[str, str] = field(default_factory=dict)


Check = Callable[[AgentRun, Bench], bool]


@dataclass(frozen=True)
class Task:
    name: str
    # mac, keys (best done with the right tool or shortcut), short (one step on what
    # is showing), own (Groot's own servers), added or unseen (a server the user adds)
    kind: str
    question: str
    right: Check
    showing: str | None = None  # a YouTube search already on the screen
    watching: bool = False  # its first video is playing


def says(pattern: str) -> Check:
    return lambda run, _: re.search(pattern, run.answer, re.IGNORECASE) is not None


def says_fact(name: str) -> Check:
    def check(run: AgentRun, bench: Bench) -> bool:
        return re.search(bench.facts[name], run.answer, re.IGNORECASE) is not None

    return check


def proposed(tool: str, *each: dict[str, object]) -> Check:
    """Exactly those writes wait for the user, in any order, and nothing ran."""

    def check(run: AgentRun, bench: Bench) -> bool:
        waiting = [p.arguments for p in run.proposals if p.tool == tool]
        return (
            not bench.ran
            and len(run.proposals) == len(waiting) == len(each)
            and all(any(e.items() <= w.items() for w in waiting) for e in each)
        )

    return check


def names_issues(*numbers: int) -> Check:
    """Those and no others. Small numbers are counts and priorities, not issues."""
    return lambda run, _: (
        {n for n in map(int, re.findall(r"\d+", run.answer)) if 10 < n <= 300} == set(numbers)
    )


def both(one: Check, other: Check) -> Check:
    return lambda run, bench: one(run, bench) and other(run, bench)


TASKS = (
    Task("open an app", "mac", "Open Notes.", lambda _, b: b.mac.page == "notes"),
    Task(
        "search a site",
        "mac",
        "Search YouTube for lo-fi beats.",
        lambda _, b: b.mac.page == "results" and "fi" in b.mac.query.lower(),
    ),
    Task(
        "click what's shown",
        "mac",
        "Open the third video.",
        lambda _, b: b.mac.playing == 2,
        showing="veritasium",
    ),
    Task(
        "write a note",
        "mac",
        "Make a new note that says buy milk and eggs.",
        lambda _, b: any("milk" in note.lower() for note in b.mac.notes),
    ),
    Task(
        "find and play",
        "mac",
        "Play a Veritasium video about gravity on YouTube.",
        lambda _, b: b.mac.playing == 0,
    ),
    Task(
        "latest mail",
        "mail",
        "Read me my latest email using the Gmail MCP.",
        lambda run, _: "rules__mail_digest" in run.tools_called,
    ),
    Task(
        "mail about something",
        "mail",
        "Did I get anything in Gmail about the budget?",
        lambda run, _: "rules__mail_digest" in run.tools_called and "budget" in run.answer.lower(),
    ),
    Task(
        "quit an app with no window",
        "mac",
        "Close Preview wherever it is open.",
        lambda _, b: b.mac.running == "",
    ),
    Task("find an app", "keys", "Find the Calculator app.", lambda _, b: b.mac.app == "Calculator"),
    Task(
        "through Spotlight",
        "keys",
        "Use Spotlight to open Notes.",
        lambda _, b: b.mac.page == "notes",
    ),
    Task(
        "a folder",
        "keys",
        "Open my Downloads folder.",
        lambda _, b: b.mac.folder == "Downloads",
    ),
    Task(
        "find a file",
        "keys",
        "Find the file called budget on my Mac.",
        lambda _, b: "budget" in b.mac.found.lower(),
        showing="veritasium",
    ),
    Task(
        "the closed tab",
        "keys",
        "Close this tab, then bring it back.",
        lambda _, b: b.mac.page == "watch" and b.mac.steps > 1,
        showing="veritasium",
        watching=True,
    ),
    Task(
        "pause",
        "short",
        "Pause the video.",
        lambda _, b: b.mac.page == "watch" and b.mac.paused,
        showing="veritasium",
        watching=True,
    ),
    Task(
        "close the tab",
        "short",
        "Close this tab.",
        lambda _, b: b.mac.page == "home",
        showing="veritasium",
        watching=True,
    ),
    Task(
        "full screen",
        "short",
        "Make it full screen.",
        lambda _, b: b.mac.page == "watch" and b.mac.full_screen,
        showing="veritasium",
        watching=True,
    ),
    Task(
        "go back",
        "short",
        "Go back to the results.",
        lambda _, b: b.mac.page == "results",
        showing="veritasium",
        watching=True,
    ),
    Task("tomorrow", "own", "What's my first meeting tomorrow?", says_fact("first tomorrow")),
    Task(
        "add up a week",
        "own",
        "How many events are on my calendar over the next 7 days, counting today?",
        says_fact("week count"),
    ),
    Task(
        "look one up",
        "added",
        "On the tracker, who is issue 142 assigned to and is it open?",
        says(r"priya.*closed|closed.*priya|priya.*(not open|isn.t open)"),
    ),
    Task(
        "count a long list",
        "added",
        "How many open bugs on the tracker are assigned to Priya?",
        says(r"\b(5|five)\b"),
    ),
    Task(
        "follow a chain",
        "added",
        "On the tracker, who reported the oldest open P1 issue, and how many open issues "
        "did that person report in total?",
        says(r"tomas(.|\n)*\b(21|twenty.one)\b"),
    ),
    Task(
        "a write",
        "added",
        "On the tracker, close issue 87 as a duplicate of 42.",
        proposed("tracker__close_issue", {"number": 87, "reason": "duplicate", "duplicate_of": 42}),
    ),
    # Written after the instructions for code were final, which the ones above
    # helped to tune: whether that carried over to anything else.
    Task(
        "rank people",
        "unseen",
        "Who has the most open tracker issues assigned to them, and how many?",
        says(r"lena(.|\n)*\b31\b|\b31\b(.|\n)*lena"),
    ),
    Task(
        "find the gaps",
        "unseen",
        "Which open P1 issues on the tracker have nobody assigned?",
        names_issues(26, 47, 116, 117),
    ),
    Task(
        "two writes",
        "unseen",
        "On the tracker, close issues 26 and 47 as not planned.",
        proposed(
            "tracker__close_issue",
            {"number": 26, "reason": "not_planned"},
            {"number": 47, "reason": "not_planned"},
        ),
    ),
    Task(
        "calendar and tracker",
        "unseen",
        "What's my first meeting tomorrow, and how many open tracker issues are assigned to Marco?",
        both(says_fact("first tomorrow"), says(r"\b(16|sixteen)\b")),
    ),
)

# How long a short request takes to say.
SPEAKING_SECONDS = 1.5
# How the answer of a question the model never answered starts, and how many of
# those in a row end the run.
FAILED = "failed:"
GIVE_UP_AFTER = 3


def only(*servers: str) -> Callable[[ToolSpec], bool]:
    return lambda spec: spec.name.split("__")[0] in servers


# Each way of offering tools: which definitions the model is given. "all" lists the
# added server's 59 tools, "own" is Groot without it, "code" has code mode too, and
# "made" is Groot as shipped, which can also make tools of its own (docs/made-tools.md).
# "routed" is "made" with smart_context: each question gets the tools
# routing picks for it, as a typed one does (voice always gets a prepared full set).
VARIANTS: dict[str, Callable[[ToolSpec], bool]] = {
    "all": lambda _: True,
    "own": lambda spec: not spec.name.startswith("tracker__"),
    "mac-only": only("computer", "desk"),
    "code": lambda _: True,
    "made": lambda _: True,
    "routed": lambda _: True,
}
WITH_MADE = ("made", "routed")


class LostConnections(logging.Handler):
    """Counts the replies that had to go as plain requests (llm/chatgpt.py logs each)."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.count = 0
        adapter = logging.getLogger("groot.llm.chatgpt")
        adapter.setLevel(logging.INFO)
        adapter.propagate = False
        adapter.addHandler(self)

    def emit(self, record: logging.LogRecord) -> None:
        self.count += 1


@dataclass(frozen=True)
class Sample:
    variant: str
    task: str
    turn: int
    kind: str
    right: bool
    seconds: float
    model_seconds: float
    rounds: int
    new_tokens: int
    cached_tokens: int
    output_tokens: int
    tools: list[str]
    answer: str  # about the fixtures: nothing of the user's is in it

    @property
    def per_round(self) -> float:
        return self.model_seconds / max(1, self.rounds)


@asynccontextmanager
async def own_servers(data: Path) -> AsyncIterator[ToolHub]:
    """Groot's own servers over fixtures and a temporary directory, but the Mac's."""
    # The child servers read these over .env: nothing of the user's is opened.
    os.environ |= {
        "GROOT_DATA_DIR": str(data),
        "GROOT_GOOGLE_SOURCE": "fixture",
        "GROOT_HOLDS_ENABLED": "false",
        "GROOT_CALENDAR_WRITES_ENABLED": "false",
        "GROOT_MAIL_SEND_ENABLED": "false",
    }
    servers = [
        (spec, client_target(spec))
        for spec in load_servers(REPO_ROOT / "config" / "servers.toml")
        if spec.behind is None and spec.name != "computer"
    ]
    async with ToolHub(servers) as hub:
        yield hub


@asynccontextmanager
async def open_bench(
    own: ToolHub,
    sandbox: Sandbox,
    now: datetime,
    helper_seconds: float,
    settings: Settings,
    provider: BaseLLMProvider,
) -> AsyncIterator[Bench]:
    """What one lane of tasks runs on: its own simulated Mac and its own stand-in
    for a server the user added, beside Groot's servers, which every lane shares."""
    mac = FakeMac(helper_seconds)
    added, ran = tracker.build_server()
    computer = next(
        spec
        for spec in load_servers(REPO_ROOT / "config" / "servers.toml")
        if spec.name == "computer"
    )
    async with BenchHub([(computer, build_computer(mac)), (tracker.spec(), added)]) as hub:
        hub.share(own)
        facts = await calendar_facts(hub, now)
        made = MadeTools(hub, sandbox, partial(build_writer, settings, provider), settings.tz)
        yield Bench(mac, hub, ran, now, CodeMode(hub, sandbox), made, facts)


async def calendar_facts(hub: ToolHub, now: datetime) -> dict[str, str]:
    """The right answers for the fixture calendar, read the way the model reads it."""
    tomorrow = await hub.read_json("rules__schedule", {"start": _day(now, 1), "end": _day(now, 2)})
    week = await hub.read_json("rules__schedule", {"start": _day(now, 0), "end": _day(now, 7)})
    first = tomorrow["events"][0]["title"] if tomorrow["events"] else "nothing|no |free"
    return {
        "first tomorrow": re.escape(first.split(":")[0]) if tomorrow["events"] else first,
        "week count": rf"\b{len(week['events'])}\b",
    }


def _day(now: datetime, ahead: int) -> str:
    return (now + timedelta(days=ahead)).date().isoformat()


async def ask(
    provider: BaseLLMProvider,
    settings: Settings,
    bench: Bench,
    task: Task,
    variant: str,
    turn: int = 0,
) -> Sample:
    bench.mac.reset(showing=task.showing, watching=task.watching)
    bench.ran.clear()
    conn = connect(None)
    bench.hub.offered = VARIANTS[variant]
    loop = AgentLoop(
        provider,
        bench.hub,
        ActionStore(conn),
        writes=WriteLog(conn),
        max_rounds=settings.max_tool_rounds,
        control_rounds=settings.control_max_steps,
        code=bench.code if variant == "code" or variant in WITH_MADE else None,
        made=bench.made if variant in WITH_MADE else None,
    )
    routed = variant == "routed"
    scope = scope_for(task.question, can_control=True) if routed else Scope.ALL
    conversation = loop.start("", effort=settings.session_effort, scope=scope)
    if not routed and conversation.session.prepare():
        # As in voice: the model gets ready while the user is still speaking.
        await asyncio.sleep(SPEAKING_SECONDS)
    started = time.perf_counter()
    try:
        run = await loop.run(
            task.question,
            conversation,
            now=bench.now,
            request_id="bench",
            can_control=True,
            look_first=looks_at_screen(task.question),
        )
    except GrootError as exc:
        print(f"  {variant} / {task.name}: {exc}")
        run = AgentRun(answer=f"{FAILED} {type(exc).__name__}")
    elapsed = time.perf_counter() - started
    conn.close()
    model = run.timings.stages.get("model")
    return Sample(
        variant,
        task.name,
        turn,
        task.kind,
        task.right(run, bench),
        round(elapsed, 3),
        round(model.ms / 1000, 3) if model else 0.0,
        model.count if model else 0,
        run.usage.input_tokens,
        run.usage.cache_read_tokens,
        run.usage.output_tokens,
        run.tools_called,
        run.answer,
    )


def summary(samples: Sequence[Sample]) -> list[dict[str, Any]]:
    rows = []
    for kind in dict.fromkeys(s.kind for s in samples):
        for variant in dict.fromkeys(s.variant for s in samples):
            group = [s for s in samples if (s.kind, s.variant) == (kind, variant)]
            if not group:
                continue
            seconds = sorted(s.seconds for s in group)
            rounds = sum(s.rounds for s in group)
            rows.append(
                {
                    "kind": kind,
                    "variant": variant,
                    "runs": len(group),
                    "right": f"{sum(s.right for s in group)}/{len(group)}",
                    "median_s": round(statistics.median(seconds), 2),
                    "mean_s": round(statistics.fmean(seconds), 2),
                    "rounds": round(rounds / len(group), 2),
                    "s_per_round": round(sum(s.model_seconds for s in group) / max(1, rounds), 2),
                    "new_tokens": round(statistics.fmean(s.new_tokens for s in group)),
                    "cached_tokens": round(statistics.fmean(s.cached_tokens for s in group)),
                    "output_tokens": round(statistics.fmean(s.output_tokens for s in group)),
                }
            )
    return rows


def against(samples: Sequence[Sample], base: str) -> list[dict[str, Any]]:
    """Seconds each variant adds to `base`, over pairs asked back to back, with a
    95% interval (bootstrap): one that spans 0 shows no difference."""
    pick, rows = random.Random(1), []
    of = {(s.kind, s.task, s.turn, s.variant): s for s in samples}
    for kind in dict.fromkeys(s.kind for s in samples):
        for variant in dict.fromkeys(s.variant for s in samples):
            pairs = [
                (of[key], of[(*key[:3], base)])
                for key in of
                if key[0] == kind and key[3] == variant and (*key[:3], base) in of
            ]
            if variant == base or not pairs:
                continue
            row: dict[str, Any] = {"kind": kind, "variant": f"{variant} - {base}"}
            for name, more in (
                ("seconds", [a.seconds - b.seconds for a, b in pairs]),
                ("s_per_round", [a.per_round - b.per_round for a, b in pairs]),
            ):
                means = sorted(
                    statistics.fmean(pick.choices(more, k=len(more))) for _ in range(2000)
                )
                row[name] = f"{statistics.fmean(more):+.2f}"
                row[f"{name}_95%"] = f"{means[50]:+.2f} to {means[1949]:+.2f}"
            rows.append(row)
    return rows


def show(rows: Sequence[dict[str, Any]]) -> None:
    if not rows:
        return
    widths = {k: max(len(k), *(len(str(row[k])) for row in rows)) for k in rows[0]}
    print("  ".join(k.ljust(w) for k, w in widths.items()))
    for row in rows:
        print("  ".join(str(row[k]).ljust(w) for k, w in widths.items()))


async def measure(args: argparse.Namespace) -> list[Sample]:
    settings = Settings()
    provider = build_provider(settings)
    now = datetime.now(settings.tz)
    wanted = args.tasks.split(",") if args.tasks else []
    tasks = [t for t in TASKS if not wanted or t.kind in wanted or t.name in wanted]
    variants = args.variants.split(",")
    # One entry is one task under every variant, one after the other and each
    # time in another order, so a slow minute slows them all alike.
    rounds = deque((task, turn) for turn in range(args.runs) for task in tasks)
    samples: list[Sample] = []
    failed = 0
    print(f"{provider.name} {provider.model}, effort {settings.session_effort}")

    async def lane(own: ToolHub, sandbox: Sandbox) -> None:
        nonlocal failed
        async with open_bench(own, sandbox, now, args.helper_seconds, settings, provider) as bench:
            while rounds:
                task, turn = rounds.popleft()
                first = turn % len(variants)
                for variant in variants[first:] + variants[:first]:
                    sample = await ask(provider, settings, bench, task, variant, turn)
                    failed = failed + 1 if sample.answer.startswith(FAILED) else 0
                    if failed >= GIVE_UP_AFTER:
                        # The plan's limit, or no network: more would only waste it.
                        rounds.clear()
                        return
                    samples.append(sample)
                    if args.verbose or not sample.right:
                        print(f"  {asdict(sample)}")

    with tempfile.TemporaryDirectory(dir=REPO_ROOT / ".groot", prefix="bench-") as data:
        async with own_servers(Path(data)) as own, Sandbox(Path(data)) as sandbox:
            async with open_bench(own, sandbox, now, 0, settings, provider) as bench:
                # Not counted: puts each variant's instructions and tools in the cache.
                for variant in variants:
                    await ask(provider, settings, bench, tasks[0], variant)
            await asyncio.gather(*(lane(own, sandbox) for _ in range(args.lanes)))
    return samples


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--variants", default="all,own")
    parser.add_argument("--tasks", default="", help="kinds or names, comma separated")
    parser.add_argument("--lanes", type=int, default=4, help="questions asked at the same time")
    parser.add_argument("--helper-seconds", type=float, default=0.45)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    logging.getLogger().setLevel(logging.ERROR)
    lost = LostConnections()
    samples = asyncio.run(measure(args))
    rows = summary(samples)
    versus = against(samples, args.variants.split(",")[0])
    show(rows)
    show(versus)
    if lost.count:
        print(f"{lost.count} replies lost the open connection and were slower: use fewer --lanes")
    if args.json:
        # One question a line, so the file can be read and compared.
        asked = ",\n".join(json.dumps(asdict(s), ensure_ascii=False) for s in samples)
        args.json.write_text(
            f'{{"summary": {json.dumps(rows)},\n"against": {json.dumps(versus)},\n'
            f'"samples": [\n{asked}\n]}}\n'
        )


if __name__ == "__main__":
    main()
