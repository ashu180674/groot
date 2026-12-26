"""Control-path latency: Groot's own overhead, model rounds, interruption and voice turn ends.

Runs in-process, with no real model, helper or microphone, so it measures what
the service itself adds and what each design forces (how many model rounds a
task needs, how long a stop takes to land), not the Mac's or the model's own
speed. Simulated latencies are labelled and configurable. It works against any
Groot checkout, so the same file benchmarks the baseline:

    uv run python benchmarks/control_latency.py --json out.json
    git worktree add /tmp/groot-base <commit>
    PYTHONPATH=/tmp/groot-base/src uv run python benchmarks/control_latency.py

Real per-step helper timings (acting, waiting for the screen, the screenshot)
come from the helper itself: see them with `groot perf` after using Groot.
"""

import argparse
import asyncio
import json
import logging
import statistics
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

import groot
from groot.agent.loop import AgentLoop
from groot.config import REPO_ROOT, Effort, Settings
from groot.llm.base import (
    BaseLLMProvider,
    ImageInput,
    LLMSession,
    ModelTurn,
    StopReason,
    StructuredResult,
    ToolCall,
    ToolOutcome,
    ToolSpec,
    Usage,
)
from groot.servers.computer.helper import HelperReply, HttpHelper, Screenshot
from groot.servers.computer.server import build_server as build_computer
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from groot.tools.registry import ServerSpec, load_servers

NOW = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
# A small JPEG-sized payload: Groot's own handling, not image size, is measured.
SCREEN = {"image_base64": "A" * 4000, "width": 1568, "height": 980, "app": "Google Chrome"}


def has(module: str, name: str) -> bool:
    try:
        return hasattr(__import__(module, fromlist=[name]), name)
    except ImportError:
        return False


STEERING = has("groot.agent.steering", "Steering")
BATCHING = has("groot.servers.computer.server", "batch_command")
ONE_ROUND = has("groot.servers.computer.server", "WaitForStep")
ADAPTIVE_PAUSE = has("groot.domain.intent", "pause_scale")


def computer_spec() -> ServerSpec:
    specs = {s.name: s for s in load_servers(REPO_ROOT / "config" / "servers.toml")}
    return specs["computer"]


def turn(*calls: tuple[str, dict[str, Any]], text: str = "") -> ModelTurn:
    return ModelTurn(
        text=text,
        stop=StopReason.TOOL_USE if calls else StopReason.END,
        usage=Usage(10, 5),
        tool_calls=tuple(ToolCall(f"c{i}", name, args) for i, (name, args) in enumerate(calls)),
    )


class Session(LLMSession):
    def __init__(self, provider: "Model") -> None:
        self._provider = provider

    def add_user_text(self, text: str, image: ImageInput | None = None) -> None:
        pass

    def add_tool_outcomes(self, outcomes: Sequence[ToolOutcome]) -> None:
        self._provider.outcomes.extend(outcomes)

    async def complete(self, on_text: object = None) -> ModelTurn:
        self._provider.rounds += 1
        await asyncio.sleep(self._provider.latency)
        return self._provider.turns.pop(0)


class Model(BaseLLMProvider):
    """Plays back turns, each after `latency` seconds, as a model would."""

    name = "bench"
    model_setting = "anthropic_model"

    def __init__(self, settings: Settings, turns: list[ModelTurn], latency: float) -> None:
        super().__init__(settings)
        self.turns = turns
        self.latency = latency
        self.rounds = 0
        self.outcomes: list[ToolOutcome] = []

    @property
    def model(self) -> str:
        return "bench"

    def open_session(
        self, *, system: str, tools: Sequence[ToolSpec], effort: Effort | None = None
    ) -> LLMSession:
        return Session(self)

    async def complete_structured(
        self, *, system: str, prompt: str, schema: dict[str, Any]
    ) -> StructuredResult:
        raise NotImplementedError


class SimHelper:
    """The Mac helper, taking `step` seconds a step. After `refuse_after` is
    set, it refuses every step, as the real one does after Esc."""

    def __init__(self, step: float) -> None:
        self.step = step
        self.refusing = False
        self.commands: list[dict[str, Any]] = []
        self.first = asyncio.Event()

    async def send(self, command: dict[str, Any]) -> HelperReply:
        self.commands.append(command)
        self.first.set()
        if self.refusing:
            raise ToolError("The user stopped the task with Esc. Stop and say so.")
        await asyncio.sleep(self.step)
        if command.get("observe") is False:
            return HelperReply("Done.")
        return HelperReply("Done.", Screenshot("A" * 4000, 1568, 980, "Google Chrome"))


@dataclass
class Rig:
    loop: AgentLoop
    model: Model


def rig(settings: Settings, hub: ToolHub, turns: list[ModelTurn], latency: float) -> Rig:
    conn = connect(None)
    model = Model(settings, turns, latency)
    loop = AgentLoop(
        model,
        hub,
        ActionStore(conn),
        writes=WriteLog(conn),
        max_rounds=8,
        control_rounds=len(turns) + 1,
    )
    return Rig(loop, model)


async def service_overhead(settings: Settings, steps: int) -> dict[str, float]:
    """Groot's own time per Mac step: MCP, the helper link and the loop, with an
    instant helper and an instant model."""

    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"ok": True, "note": "Clicked.", "screen": SCREEN})

    link = settings.data_dir / "helper.json"
    link.write_text(json.dumps({"port": 54321, "token": "t"}))
    helper = HttpHelper(link, transport=httpx2.MockTransport(answer))
    click = ("computer__click", {"x": 10, "y": 20})
    turns = [turn(click) for _ in range(steps)] + [turn(text="Done.")]
    async with ToolHub([(computer_spec(), build_computer(helper))]) as hub:
        r = rig(settings, hub, turns, 0.0)
        samples: list[float] = []
        started = time.perf_counter()
        run = await r.loop.run("click", r.loop.start(""), now=NOW, request_id="b", can_control=True)
        total = time.perf_counter() - started
        for name, stage in run.timings.stages.items():
            if name.startswith("tool:"):
                samples.append(stage.ms / stage.count)
    return {
        "steps": steps,
        "ms_per_step_total": round(total * 1000 / steps, 2),
        "ms_per_step_tool_stage": round(statistics.fmean(samples), 2),
    }


async def search_task(settings: Settings, model_s: float, helper_s: float) -> dict[str, Any]:
    """Open a site's search, click its field, type, press return, answer.
    Without do_steps each step is its own model round; with steps that can open
    a page and end the task, all of it is one."""
    helper = SimHelper(helper_s)
    open_url = ("computer__open_url", {"url": "https://example.com"})
    click = {"action": "click", "x": 400, "y": 80, "element": "Search"}
    typed = {"action": "type_text", "text": "lo-fi beats"}
    enter = {"action": "press_key", "key": "return"}
    if ONE_ROUND:
        steps = [
            {"action": "open_url", "url": "https://example.com"},
            {"action": "wait_for", "element": "Search"},
            typed | {"field": "Search"},
            enter,
        ]
        turns = [turn(("computer__do_steps", {"steps": steps, "done": "Searching."}))]
    elif BATCHING:
        turns = [turn(open_url), turn(("computer__do_steps", {"steps": [click, typed, enter]}))]
    else:
        turns = [
            turn(open_url),
            turn(("computer__click", {k: v for k, v in click.items() if k != "action"})),
            turn(("computer__type_text", {"text": "lo-fi beats"})),
            turn(("computer__press_key", {"key": "return"})),
        ]
    if not ONE_ROUND:
        turns.append(turn(text="Searching."))
    async with ToolHub([(computer_spec(), build_computer(helper))]) as hub:
        r = rig(settings, hub, turns, model_s)
        started = time.perf_counter()
        await r.loop.run("search", r.loop.start(""), now=NOW, request_id="b", can_control=True)
        total = time.perf_counter() - started
    return {
        "simulated_model_s": model_s,
        "simulated_helper_step_s": helper_s,
        "model_rounds": r.model.rounds,
        "screenshots_returned": sum(1 for c in helper.commands if c.get("observe") is not False),
        "end_to_end_s": round(total, 3),
    }


async def parallel_reads(settings: Settings, each_s: float) -> dict[str, Any]:
    """Three independent read tools asked for in one model turn."""
    slow = MCPServer("slow")

    @slow.tool()
    async def look(n: int) -> str:
        await asyncio.sleep(each_s)
        return f"seen {n}"

    calls = [("slow__look", {"n": n}) for n in range(3)]
    async with ToolHub([(ServerSpec(name="slow", command="x"), slow)]) as hub:
        r = rig(settings, hub, [turn(*calls), turn(text="ok")], 0.0)
        started = time.perf_counter()
        await r.loop.run("look", r.loop.start(""), now=NOW, request_id="b")
        total = time.perf_counter() - started
    return {"simulated_read_s": each_s, "reads": 3, "tool_time_s": round(total, 3)}


async def stop_latency(settings: Settings, model_s: float, said_at: float) -> dict[str, Any]:
    """The user says stop while the model works on the next step. Before
    steering, a stop could only refuse the helper's next step (Esc): the run
    still waited for that model call, and one more to say it stopped."""
    helper = SimHelper(0.05)
    click = ("computer__click", {"x": 1, "y": 2})
    turns = [turn(click), turn(click), turn(text="Stopped.")]
    async with ToolHub([(computer_spec(), build_computer(helper))]) as hub:
        r = rig(settings, hub, turns, model_s)
        r.model.latency = 0.0
        run_kwargs: dict[str, Any] = {"now": NOW, "request_id": "b", "can_control": True}
        steering = None
        if STEERING:
            from groot.agent.steering import Steering

            steering = Steering()
            run_kwargs["steering"] = steering

        running = asyncio.ensure_future(r.loop.run("go", r.loop.start(""), **run_kwargs))
        # The first step goes at once; the model then takes model_s per round.
        await helper.first.wait()
        r.model.latency = model_s
        await asyncio.sleep(said_at)
        said = time.perf_counter()
        if steering is not None:
            steering.stop()
        else:
            helper.refusing = True
        await running
        landed = time.perf_counter() - said
    return {
        "simulated_model_s": model_s,
        "stop_to_end_s": round(landed, 3),
        "mechanism": "service steering" if STEERING else "helper refuses next step (Esc)",
    }


def voice_turn_ends(pause: float) -> dict[str, Any]:
    """How long the voice client waits after the last word before acting, for
    typical things said to Groot (with a recognizer that streams words)."""
    said = [
        "stop",
        "hold on",
        "scroll down.",
        "Open YouTube and play the new Veritasium video.",
        "no, the other one",
        "open the",
        "what's on tomorrow?",
        "search for cats and",
    ]
    if ADAPTIVE_PAUSE:
        from groot.domain.intent import SHORTEST_PAUSE, pause_scale

        waits = [max(SHORTEST_PAUSE, pause * pause_scale(s)) for s in said]
    else:
        waits = [pause for _ in said]
    return {
        "configured_pause_s": pause,
        "mean_wait_s": round(statistics.fmean(waits), 3),
        "per_utterance_s": dict(zip(said, (round(w, 2) for w in waits), strict=True)),
    }


async def measure(settings: Settings, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "groot_source": str(Path(groot.__file__).parent),
        "features": {
            "steering": STEERING,
            "do_steps": BATCHING,
            "one_round": ONE_ROUND,
            "adaptive_pause": ADAPTIVE_PAUSE,
        },
        "service_overhead": await service_overhead(settings, args.steps),
        "search_task": await search_task(settings, args.model_seconds, args.helper_seconds),
        "parallel_reads": await parallel_reads(settings, 0.3),
        "stop": await stop_latency(settings, args.model_seconds, 0.2),
        "voice": voice_turn_ends(settings.voice_pause_seconds),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--model-seconds", type=float, default=1.5)
    parser.add_argument("--helper-seconds", type=float, default=0.4)
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    logging.disable(logging.INFO)
    data = Path("/tmp/groot-bench")
    data.mkdir(exist_ok=True)
    settings = Settings(timezone="UTC", data_dir=data, google_source="fixture", _env_file=None)
    results = asyncio.run(measure(settings, args))
    print(json.dumps(results, indent=2))
    if args.json:
        args.json.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
