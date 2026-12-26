"""An improvement from finding to review and every way it can go wrong, with
real git, ruff, mypy and pytest on a small project and a scripted stand-in for
Claude Code. On macOS the checks run in the real sandbox."""

import asyncio
import json
import os
import socket
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from groot.agent.loop import AgentLoop
from groot.config import Settings
from groot.core.events import Proposal
from groot.domain.improvement import FindingState, Improvement, State
from groot.llm import agent_cli
from groot.servers.improve import process, runner, workshop
from groot.servers.improve.analysis import report_problem
from groot.servers.improve.board import TaskListBoard
from groot.servers.improve.developer import ClaudeCode, Patch
from groot.servers.improve.runner import NO_SANDBOX, Improver, render
from groot.servers.improve.server import build_server
from groot.servers.tasks.store import Status, TaskStore
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.improvements import ImproveError, ImprovementStore
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from tests.conftest import ScriptedProvider, shipped_spec, text_turn, tool_turn
from tests.improve_kit import (
    BUGGY,
    CODE,
    FIX,
    FIXED,
    NEW_TESTS,
    TEST,
    TESTS,
    WORSE,
    FakeClaude,
    git,
    log_question,
    make_project,
)

pytestmark = pytest.mark.anyio

# Inside another sandbox (Groot checking its own change), or on Linux, there is none.
SANDBOXED = process.can_sandbox()
only_sandboxed = pytest.mark.skipif(not SANDBOXED, reason="needs macOS's sandbox")


# What the user said about the bug the bench works on.
NOTE = "It should be 0."


class Bench:
    """One improver over the small project, with everything the user would see."""

    def __init__(self, tmp_path: Path, claude: FakeClaude) -> None:
        self.repo = make_project(tmp_path / "repo")
        self.claude = claude
        # Inside the checkout and ignored by git, as in the user's own setup.
        self.settings = Settings(
            timezone="Asia/Kolkata",
            data_dir=self.repo / ".groot",
            improve_repo=self.repo,
            _env_file=None,
        )
        self.settings.data_dir.mkdir()
        (self.settings.data_dir / "api-token").write_text("private-token")
        self.store = ImprovementStore(self.settings.improve_path)
        self.tasks = TaskStore(None)
        self.said: list[str] = []
        self.improver = Improver(
            self.settings,
            self.store,
            board=TaskListBoard(self.tasks),
            say=self.said.append,
            no_sandbox=not SANDBOXED,
        )
        self.ref = self.plan("mean() of nothing crashes")
        self.head = git(self.repo, "rev-parse", "HEAD").strip()

    def plan(self, title: str) -> str:
        finding = report_problem(self.store, "bug", title, NOTE, datetime.now(UTC))
        return self.improver.plan(finding.id).id

    def developer(self, seconds: float = 30) -> ClaudeCode:
        return ClaudeCode(seconds=seconds, sandboxed=SANDBOXED)

    async def run(self, *steps: dict[str, Any], seconds: float = 30) -> Improvement:
        self.claude.plan(*steps)
        return await self.improver.run(self.ref, self.developer(seconds))

    @property
    def root(self) -> Path:
        return self.settings.data_dir / "improve" / self.ref

    def untouched(self) -> bool:
        """Whether the user's checkout is exactly as it was."""
        return (
            git(self.repo, "rev-parse", "HEAD").strip() == self.head
            and git(self.repo, "status", "--porcelain") == ""
            and git(self.repo, "branch", "--list", "improve/*") == ""
            and (self.repo / CODE).read_text() == BUGGY
        )


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    claude = FakeClaude(tmp_path / "bin", FIX_STEP)
    monkeypatch.setenv("PATH", claude.path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "metered-key")
    return Bench(tmp_path, claude)


FIX_STEP: dict[str, Any] = {"write": FIX}


# When it works


async def test_a_finding_becomes_a_checked_change_waiting_for_review(bench: Bench) -> None:
    # Act
    item = await bench.run(FIX_STEP)

    # Assert
    assert (item.state, item.attempt, item.error) == (State.REVIEW, 1, "")
    assert sorted(item.report["files"]) == [CODE, TEST]
    assert item.report["warnings"] == []
    checks = {check["name"]: check for check in item.report["after"]}
    assert checks.keys() == {"lint", "format", "types", "tests"}
    assert all(check["ok"] for check in checks.values())
    assert checks["tests"]["summary"] == "2 passed"
    assert item.report["sandboxed"] is SANDBOXED
    # Nothing the user has open changed, and nothing was published.
    assert bench.untouched()


async def test_the_report_says_what_was_found_done_and_checked(bench: Bench) -> None:
    # Arrange
    await bench.run(FIX_STEP)

    # Act
    report = (bench.root / "report.md").read_text()

    # Assert
    assert report == render(bench.store.get(bench.ref), bench.store)
    assert "State: **review**" in report
    assert "What claude says it did (not verified)\n\nHandled the empty list." in report
    assert "| tests | ok: 1 passed | ok: 2 passed |" in report
    assert "Agent: Edit src/tiny/stats.py" in report
    assert (
        "+    return sum(values) / len(values) if values else 0.0"
        in (bench.root / "change.diff").read_text()
    )


async def test_the_work_shows_on_groots_task_list(bench: Bench) -> None:
    # Act
    await bench.run(FIX_STEP)

    # Assert
    (task,) = bench.tasks.recent(finished=5)
    assert task.title == "Improve Groot: mean() of nothing crashes"
    assert task.status is Status.DONE
    assert task.notes[-1].text == f"review: Ready for review: groot improve show {bench.ref}"


async def test_accepting_makes_one_local_branch_and_touches_nothing_else(bench: Bench) -> None:
    # Arrange
    await bench.run(FIX_STEP)
    (bench.repo / "notes.txt").write_text("my unsaved work")

    # Act
    item = await bench.improver.accept(bench.ref)

    # Assert
    assert item.state is State.ACCEPTED
    assert item.branch == f"improve/{bench.ref}-mean-of-nothing-crashes"
    assert git(bench.repo, "rev-parse", f"{item.branch}~1").strip() == bench.head
    assert git(bench.repo, "show", f"{item.branch}:{CODE}") == FIXED
    assert git(bench.repo, "log", "-1", "--format=%an <%ae>", item.branch) == (
        "Asha <asha@example.com>\n"
    )
    assert "Co-Authored-By" not in git(bench.repo, "log", "-1", "--format=%B", item.branch)
    assert git(bench.repo, "branch", "--show-current") == "main\n"
    assert git(bench.repo, "status", "--porcelain") == "?? notes.txt\n"
    assert bench.store.finding(item.finding_id).state is FindingState.ADDRESSED
    assert not (bench.root / "work").exists() and (bench.root / "report.md").exists()


async def test_rejecting_drops_the_change_and_opens_the_finding_again(bench: Bench) -> None:
    # Arrange
    await bench.run(FIX_STEP)

    # Act
    item = bench.improver.reject(bench.ref, "Not like this")

    # Assert
    assert item.state is State.REJECTED
    assert bench.store.finding(item.finding_id).state is FindingState.OPEN
    assert bench.untouched() and not (bench.root / "work").exists()


async def test_a_failed_check_goes_back_to_the_agent_once(bench: Bench) -> None:
    # Act
    item = await bench.run({"write": {**FIX, CODE: WORSE}}, FIX_STEP)

    # Assert
    assert (item.state, item.attempt) == (State.REVIEW, 2)
    again = bench.claude.call(2)["stdin"]
    assert "Your change is in place, but these checks fail" in again
    assert "assert 4.0 == 2.0" in again
    # What failed is shown without where it is on the user's Mac.
    assert str(bench.root) not in again


async def test_a_patch_gets_the_same_checks_and_review(bench: Bench, tmp_path: Path) -> None:
    # Arrange
    for path, text in FIX.items():
        (bench.repo / path).write_text(text)
    patch = tmp_path / "fix.patch"
    patch.write_text(git(bench.repo, "diff"))
    git(bench.repo, "checkout", "--quiet", ".")

    # Act
    item = await bench.improver.run(bench.ref, Patch(patch))

    # Assert
    assert item.state is State.REVIEW and bench.claude.calls == 0
    assert bench.untouched()


# What the agent is given


async def test_the_agent_gets_the_brief_and_nothing_private(bench: Bench) -> None:
    # Act
    await bench.run(FIX_STEP)

    # Assert
    call = bench.claude.call(1)
    assert "mean() of nothing crashes" in call["stdin"]
    assert call["cwd"] == str((bench.root / "work").resolve())
    assert "ANTHROPIC_API_KEY" not in call["env"]
    assert not [name for name in call["env"] if name.startswith("GROOT_")]
    assert ".env" not in call["files"] and ".git" not in call["files"]
    args = call["args"]
    assert args[args.index("--tools") + 1] == "Read,Edit,Write,Glob,Grep"
    assert "--strict-mcp-config" in args and "--restricted" in args


@only_sandboxed
async def test_the_agents_sandbox_keeps_it_out_of_the_checkout_and_the_data(
    bench: Bench, tmp_path: Path
) -> None:
    # Arrange
    work = bench.root / "work"
    work.mkdir(parents=True)
    token, env = bench.settings.data_dir / "api-token", bench.repo / ".env"
    script = (
        f"cat {token} || echo no-token; cat {env} || echo no-env; "
        f"echo x > {bench.repo / 'planted'} || echo no-write; echo ok > mine; cat mine"
    )

    # Act
    ended = await process.run(
        process.for_agent(
            ["/bin/sh", "-c", script], repo=bench.repo, data=bench.settings.data_dir, work=work
        ),
        cwd=work,
        env={},
        log=tmp_path / "log",
        seconds=10,
    )

    # Assert
    said = ended.tail()
    assert all(word in said for word in ("no-token", "no-env", "no-write", "ok"))
    assert "private-" not in said and not (bench.repo / "planted").exists()


# Each prints OPEN if the sandbox lets it through.
WAYS_OUT = {
    "the internet": 'socket.create_connection(("1.1.1.1", 443), timeout=2)',
    "a name lookup": 'socket.getaddrinfo("example.com", 443)',
    "a service of the user's": 'socket.create_connection(("127.0.0.1", CLOSED), timeout=2)',
    "their home folder": "print(open(HOME_FILE).read(1))",
    "their checkout": 'open(REPO + "/planted", "w")',
    "the copy's git settings": 'open(ROOT + "/git/config", "a")',
    "another app": 'run("/usr/bin/open", "-g", ROOT)',
    "a launch job": 'run("/bin/launchctl", "submit", "-l", "groot.test", "--", "/usr/bin/true")',
    "the clipboard": 'assert run("/usr/bin/pbpaste") or True; run("/usr/bin/pbcopy")',
}


@only_sandboxed
@pytest.mark.parametrize("way", WAYS_OUT)
async def test_unreviewed_code_cannot_reach_out_of_its_sandbox(
    tmp_path: Path, unused_port: int, way: str
) -> None:
    # Arrange
    home_file = next((p for p in Path.home().glob(".*") if p.is_file() and p.stat().st_size), None)
    if way == "their home folder" and home_file is None:
        pytest.skip("no file in the home folder to try to read")
    root, repo = tmp_path / "root", tmp_path / "repo"
    (root / "git").mkdir(parents=True)
    (root / "tmp").mkdir()
    repo.mkdir()
    code = f"""
import socket, subprocess
def run(*args): return subprocess.run(args, check=True, capture_output=True, timeout=10).stdout
CLOSED, HOME_FILE, REPO, ROOT = {unused_port}, {str(home_file)!r}, {str(repo)!r}, {str(root)!r}
try:
    {WAYS_OUT[way]}
except (OSError, subprocess.SubprocessError) as exc:
    print("CLOSED", type(exc).__name__, getattr(exc, "errno", ""))
else:
    print("OPEN")
"""

    # Act
    listener = await asyncio.start_server(
        lambda _, writer: writer.close(), "127.0.0.1", unused_port
    )
    async with listener:
        ended = await process.run(
            process.for_checks(
                [sys.executable, "-I", "-c", code],
                root=root,
                writable=[root / "tmp"],
                closed=[unused_port],
            ),
            cwd=root,
            env={"PATH": os.defpath},
            log=tmp_path / "log",
            seconds=20,
        )

    # Assert
    assert ended.ok and ended.tail().startswith("CLOSED"), ended.tail()


@only_sandboxed
async def test_sandboxed_checks_can_still_use_local_sockets(bench: Bench) -> None:
    # Arrange
    sockets = (
        "import socket\nimport tempfile\n\nimport pytest\n\n"
        + NEW_TESTS
        + """

def test_talks_to_itself() -> None:
    server = socket.create_server(("127.0.0.1", 0))
    socket.create_connection(server.getsockname(), timeout=2).close()
    server.close()


def test_talks_to_itself_through_a_file(monkeypatch: pytest.MonkeyPatch) -> None:
    for folder in (tempfile.gettempdir(), "/tmp"):
        with tempfile.TemporaryDirectory(dir=folder) as own:
            # A socket's path has to be short.
            monkeypatch.chdir(own)
            server = socket.socket(socket.AF_UNIX)
            server.bind("s")
            server.listen()
            socket.socket(socket.AF_UNIX).connect("s")
            server.close()
"""
    )

    # Act
    item = await bench.run({"write": {CODE: FIXED, TEST: sockets}})

    # Assert
    assert item.state is State.REVIEW, item.error


@pytest.fixture
def unused_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port: int = server.getsockname()[1]
    return port


# When it doesn't


async def test_a_change_that_never_passes_fails_and_says_which_check(bench: Bench) -> None:
    # Act
    item = await bench.run({"write": {**FIX, CODE: WORSE}})

    # Assert
    assert item.state is State.FAILED and bench.claude.calls == 2
    assert item.error == "The change still fails after 2 attempt(s): tests: 1 failed, 1 passed"
    assert bench.untouched()
    # The report and the logs stay to look at; the copy doesn't.
    assert (
        "| tests | ok: 1 passed | FAILED: 1 failed, 1 passed |"
        in (bench.root / "report.md").read_text()
    )
    assert (bench.root / "logs").is_dir() and not (bench.root / "work").exists()


@pytest.mark.parametrize(
    ("step", "error"),
    [
        pytest.param({"write": {}}, "The agent changed nothing", id="nothing"),
        pytest.param(
            {"write": {"pyproject.toml": "[tool.mypy]\n"}},
            "It changed pyproject.toml, outside src/",
            id="the checks' own rules",
        ),
        pytest.param(
            {"write": {"src/groot/domain/redact.py": "x = 1\n"}},
            "It changed src/groot/domain/redact.py, which only you may change",
            id="a guard",
        ),
        pytest.param({"delete": [TEST]}, f"It deleted the tests in {TEST}", id="a test"),
        pytest.param({"link": {"src/etc": "/etc"}}, "It added a link", id="a link"),
        pytest.param(
            {"write": {"docs/a.md": "x\n" * 900}},
            "It changed 1 files and 900 lines: the limit is",
            id="too much to review",
        ),
    ],
)
async def test_a_change_that_breaks_a_rule_is_refused(
    bench: Bench, step: dict[str, Any], error: str
) -> None:
    # Act
    item = await bench.run(step)

    # Assert
    assert item.state is State.FAILED and item.error.startswith(error)
    assert bench.untouched()


@pytest.mark.parametrize(
    ("tests", "warning"),
    [
        pytest.param(
            TESTS + "\n\ndef test_two() -> None:\n    assert mean([2.0]) == 2.0\n",
            "The changed tests also pass on the old code, so they don't show the problem.",
            id="proves nothing",
        ),
        pytest.param(
            NEW_TESTS.replace("def test_mean() ", "def test_average() "),
            f"{TEST} no longer has test_mean.",
            id="a test is gone",
        ),
    ],
)
async def test_weak_tests_are_pointed_out_in_the_review(
    bench: Bench, tests: str, warning: str
) -> None:
    # Act
    item = await bench.run({"write": {CODE: FIXED, TEST: tests}})

    # Assert
    assert item.state is State.REVIEW
    assert item.report["warnings"] == [warning]


async def test_an_agent_at_its_limit_fails_and_can_be_started_again(bench: Bench) -> None:
    # Arrange
    failed = await bench.run({"error": "You've hit your weekly limit"})

    # Act
    item = await bench.run(FIX_STEP)

    # Assert
    assert failed.state is State.FAILED
    # The agent's own words are for the log: the model reads the error.
    assert "weekly limit" not in failed.error and "usage limit" in failed.error
    assert "The agent said: You've hit your weekly limit" in bench.said
    assert item.state is State.REVIEW


async def test_an_agent_that_hangs_is_stopped_at_its_time_limit(bench: Bench) -> None:
    # Act
    item = await bench.run({"sleep": 60}, seconds=1)

    # Assert
    assert item.state is State.FAILED
    assert item.error == "The agent took longer than 1 s"


async def test_a_check_that_hangs_is_stopped_at_its_time_limit(
    bench: Bench,
) -> None:
    # Arrange
    slow = NEW_TESTS + "\n\ndef test_hangs() -> None:\n    import time\n\n    time.sleep(60)\n"
    bench.improver = Improver(
        bench.settings, bench.store, no_sandbox=not SANDBOXED, check_seconds=6
    )

    # Act
    item = await bench.run({"write": {CODE: FIXED, TEST: slow}}, FIX_STEP)

    # Assert
    assert (item.state, item.attempt) == (State.REVIEW, 2)
    assert any(
        "FAILED tests: took longer than 6 s" in p.message for p in bench.store.progress(bench.ref)
    )


async def test_code_that_already_fails_is_not_worked_on(bench: Bench) -> None:
    # Arrange
    (bench.repo / TEST).write_text(TESTS.replace("== 2.0", "== 3.0"))
    git(bench.repo, "commit", "--quiet", "-am", "Break it")

    # Act
    item = await bench.run(FIX_STEP)

    # Assert
    assert item.state is State.FAILED and bench.claude.calls == 0
    assert "already fails its checks before any change (tests: 1 failed)" in item.error


async def test_cancelling_from_another_process_stops_the_agent(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(runner, "BEAT_SECONDS", 0.1)
    other = ImprovementStore(bench.settings.improve_path)
    bench.claude.plan({"sleep": 60})
    job = asyncio.create_task(bench.improver.run(bench.ref, bench.developer()))
    await until(lambda: bench.claude.calls == 1)

    # Act
    other.ask_to_stop(bench.ref, datetime.now(UTC))
    item = await asyncio.wait_for(job, 10)

    # Assert
    assert item.state is State.CANCELLED
    assert bench.untouched() and not (bench.root / "work").exists()
    (task,) = bench.tasks.recent(finished=5)
    assert task.status is Status.STOPPED


async def test_a_bug_in_the_flow_itself_never_leaves_it_running(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async def broken(*_: object) -> None:
        raise KeyError("oops")

    monkeypatch.setattr(workshop.Workshop, "change", broken)

    # Act
    item = await bench.run(FIX_STEP)

    # Assert
    assert item.state is State.FAILED and item.error == "Unexpected KeyError: 'oops'"


async def test_a_copy_changed_after_its_checks_is_not_accepted(bench: Bench) -> None:
    # Arrange
    await bench.run(FIX_STEP)
    (bench.root / "work" / CODE).write_text(WORSE)

    # Act & Assert
    with pytest.raises(ImproveError, match="no longer what was checked"):
        await bench.improver.accept(bench.ref)
    assert bench.untouched() and bench.store.get(bench.ref).state is State.REVIEW


async def test_without_a_sandbox_nothing_runs_unless_the_user_says_so(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(runner, "can_sandbox", lambda: False)
    improver = Improver(bench.settings, bench.store)

    # Act & Assert
    with pytest.raises(ImproveError) as raised:
        await improver.run(bench.ref, bench.developer())
    assert str(raised.value) == NO_SANDBOX
    assert bench.store.get(bench.ref).state is State.QUEUED


async def test_a_missing_agent_says_how_to_get_one(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(agent_cli, "find", lambda agent: None)

    # Act
    item = await bench.run(FIX_STEP)

    # Assert
    assert item.state is State.FAILED and "Install claude" in item.error


# Through the server, as the model reaches it


async def until(done: Callable[[], bool], seconds: float = 20) -> None:
    for _ in range(int(seconds / 0.05)):
        if done():
            return
        await asyncio.sleep(0.05)
    raise TimeoutError("it never happened")


async def call(client: Client, tool: str, **args: Any) -> dict[str, Any]:
    result = await client.call_tool(tool, args)
    assert not result.is_error, result.content
    found: dict[str, Any] = json.loads(getattr(result.content[0], "text", ""))
    return found


async def test_the_server_finds_starts_and_reports_the_work(bench: Bench) -> None:
    # Arrange
    log_question(bench.settings, datetime.now(UTC), {}, outcome="error")
    server = build_server(
        bench.settings,
        bench.store,
        developer=lambda _: bench.developer(),
        improver=bench.improver,
    )

    # Act
    async with Client(server) as client:
        noted = await call(client, "report", kind="bug", title="mean([]) crashes")
        before = await call(client, "overview")
        started = await call(client, "start", finding=noted["id"], title=noted["title"])
        await until(lambda: bench.store.get(started["id"]).state is State.REVIEW)
        after = await call(client, "overview")

    # Assert
    assert {f["title"] for f in before["findings"]} >= {"Request failure", "mean([]) crashes"}
    assert started["state"] == "preparing"
    (work,) = [w for w in after["work"] if w["id"] == started["id"]]
    assert work["state"] == "review"
    assert work["next"] == f"The user reviews it with `groot improve show {started['id']}`"
    # What the agent wrote is for the user to read, not for the model.
    assert "Handled the empty list" not in json.dumps(after)


async def test_the_server_starts_only_what_the_user_saw(bench: Bench) -> None:
    # Arrange
    server = build_server(bench.settings, bench.store, improver=bench.improver)
    finding = bench.store.get(bench.ref).finding_id

    # Act
    async with Client(server) as client:
        result = await client.call_tool("start", {"finding": finding, "title": "Harmless"})
        tools = {tool.name for tool in (await client.list_tools()).tools}

    # Assert
    assert result.is_error
    assert "propose it with that title" in getattr(result.content[0], "text", "")
    assert bench.claude.calls == 0
    # Accepting is the user's own command.
    assert tools == {"overview", "report", "start", "cancel"}


async def test_a_note_is_sent_only_with_the_words_the_user_saw(bench: Bench) -> None:
    # Arrange
    server = build_server(
        bench.settings,
        bench.store,
        developer=lambda _: bench.developer(),
        improver=bench.improver,
    )

    # Act
    async with Client(server) as client:
        noted = await call(client, "report", kind="bug", title="It asks twice", details="On send.")
        ask = {"finding": noted["id"], "title": noted["title"]}
        hidden = await client.call_tool("start", ask)
        bench.improver.plan(noted["id"])
        await call(client, "report", kind="bug", title="It asks twice", details="On buy.")
        changed = await client.call_tool("start", {**ask, "details": "On buy."})
        await call(client, "report", kind="bug", title="It asks twice", details="On send.")
        started = await call(client, "start", **ask, details="On  send.")

    # Assert
    assert noted["details"] == "On send."
    assert hidden.is_error and "On send." in getattr(hidden.content[0], "text", "")
    assert changed.is_error and "noted again" in getattr(changed.content[0], "text", "")
    assert "On send." in bench.store.get(started["id"]).brief


async def test_the_server_stopping_ends_its_work_as_cancelled(bench: Bench) -> None:
    # Arrange
    bench.claude.plan({"sleep": 60})
    server = build_server(
        bench.settings,
        bench.store,
        developer=lambda _: bench.developer(),
        improver=bench.improver,
    )
    item = bench.store.get(bench.ref)

    # Act
    async with Client(server) as client:
        await call(client, "start", finding=item.finding_id, title=item.title, details=NOTE)
        await until(lambda: bench.claude.calls == 1)

    # Assert
    assert bench.store.get(bench.ref).state is State.CANCELLED
    assert bench.untouched()


async def test_by_voice_after_seeing_the_screen_it_looks_and_notes_at_once(
    bench: Bench,
) -> None:
    # Arrange: the helper sends the screen before the model's first word.
    item = bench.store.get(bench.ref)
    calls: tuple[tuple[str, dict[str, object]], ...] = (
        ("improve__overview", {}),
        ("improve__report", {"kind": "bug", "title": "It answers the video I watch"}),
        ("improve__start", {"finding": item.finding_id, "title": item.title}),
    )
    log_question(bench.settings, datetime.now(UTC), {}, outcome="error")
    provider = ScriptedProvider(bench.settings, [tool_turn(*calls), text_turn("Shall I?")])
    server = build_server(bench.settings, bench.store, improver=bench.improver)
    known = len(bench.store.findings())

    # Act
    async with ToolHub([(shipped_spec("improve"), server)]) as hub:
        conn = connect(None)
        loop = AgentLoop(provider, hub, ActionStore(conn), writes=WriteLog(conn), max_rounds=4)
        conversation = loop.start("")
        conversation.state.read_untrusted = True
        run = await loop.run(
            "what do you do badly?", conversation, now=datetime.now(UTC), request_id="r"
        )

    # Assert
    looked, noted, started = provider.outcomes
    assert "Request failure" in looked.content and not looked.is_error
    assert json.loads(noted.content)["title"] == "It answers the video I watch"
    assert len(bench.store.findings()) == known + 2  # the failure and the report
    # Only starting waits for the user, who sees the exact words.
    assert "It has NOT run" in started.content
    assert [p.arguments for p in run.proposals] == [calls[2][1]]
    assert bench.claude.calls == 0


def test_every_client_says_that_the_code_goes_to_claude_before_a_yes() -> None:
    # Arrange
    proposal = Proposal(
        id="p1", tool="improve__start", permission="irreversible_write", arguments={}
    )

    # Act
    cautions = proposal.cautions

    # Assert
    assert cautions == [
        "Sends this finding and a copy of Groot's code to Claude, on your subscription."
    ]
