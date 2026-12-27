"""Improving Groot the way a person does it: the real `groot` command and the real
service, each in a process of its own, used from outside only.

Simulated: the model (a local server with scripted replies), Claude Code (a
scripted command) and Groot's own code (a small project with a bug). Real: the
service, its MCP servers, the permission step, the logs it writes about itself,
git, the sandbox and the checks. No microphone, screen or Mac helper is used.
"""

import json
import os
import pty
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from groot.config import REPO_ROOT, Settings
from groot.servers.improve import process
from tests.improve_kit import CODE, FIX, FIXED, WORSE, FakeClaude, git, log_question, make_project

GROOT = [sys.executable, "-c", "from groot.cli import main; main()"]
SANDBOXED = process.can_sandbox()
NO_SANDBOX = [] if SANDBOXED else ["--no-sandbox"]
FIX_STEP: dict[str, Any] = {"write": FIX}
CRASH = "mean() of nothing crashes"


class Person:
    """Someone at a terminal, with a Groot, a checkout and Claude Code of their own."""

    def __init__(self, tmp_path: Path) -> None:
        self.repo = make_project(tmp_path / "repo")
        self.claude = FakeClaude(tmp_path / "bin", FIX_STEP)
        home = tmp_path / "home"
        home.mkdir()
        self.settings = Settings(
            timezone="Asia/Kolkata",
            data_dir=tmp_path / "data",
            improve_repo=self.repo,
            port=free_port(),
            llm_provider="openai_compatible",
            trace_enabled=True,
            _env_file=None,
        )
        self.env = {"PATH": self.claude.path, "HOME": str(home), "LANG": "en_US.UTF-8"}
        self._folder = tmp_path

    def environment(self) -> dict[str, str]:
        """Every setting spelled out, so none comes from this machine's own `.env`."""
        values = self.settings.model_dump(mode="json") | {"compat_api_key": "k"}
        shown = {
            f"GROOT_{k.upper()}": "" if set(str(v)) == {"*"} else str(v) for k, v in values.items()
        }
        return self.env | shown

    def start(self, *args: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [*GROOT, *args],
            env=self.environment(),
            cwd=self._folder,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

    def types(self, *args: str) -> str:
        """Runs a `groot` command to its end and returns what it printed."""
        said: str = self.start(*args).communicate(timeout=60)[0]
        return said

    def work(self) -> list[dict[str, Any]]:
        found = json.loads(self.types("improve", "status", "--json"))["improvements"]
        assert isinstance(found, list)
        return found

    def reports_a_bug(self) -> str:
        said = self.types("improve", "add", "bug", "mean() of nothing crashes")
        return str(re.findall(r"f[0-9a-f]{6}", said)[0])


@pytest.fixture
def person(tmp_path: Path) -> Person:
    return Person(tmp_path)


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port: int = server.getsockname()[1]
    return port


def until(done: Callable[[], bool], seconds: float = 30) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.1)


# At a terminal, with the service stopped


def test_from_the_logs_to_a_branch_to_merge(person: Person) -> None:
    # Arrange: a week in which questions failed.
    person.settings.data_dir.mkdir()
    for hours in range(1, 4):
        log_question(
            person.settings, datetime.now(UTC) - timedelta(hours=hours), {}, outcome="error"
        )

    # Act
    ran = person.types("improve", "run", "--yes", *NO_SANDBOX)
    (item,) = person.work()
    shown = person.types("improve", "show", item["id"])
    diff = person.types("improve", "show", item["id"], "--diff")
    accepted = person.types("improve", "accept", item["id"])

    # Assert
    assert "Most pressing: " in ran and "Request failure" in ran
    assert "review: Ready for review" in ran
    assert "Nothing in your checkout has changed" in ran
    assert "| tests | ok: 1 passed | ok: 2 passed |" in shown
    assert "if values else 0.0" in diff
    branch = re.findall(r"branch (improve/[\w-]+)", accepted)[0]
    assert git(person.repo, "show", f"{branch}:{CODE}") == FIXED
    assert git(person.repo, "branch", "--show-current") == "main\n"
    assert "Nothing was pushed" in accepted
    assert person.work()[0]["state"] == "accepted"


def test_an_agent_that_gets_it_wrong_leaves_a_failure_that_explains_itself(
    person: Person,
) -> None:
    # Arrange
    person.claude.plan({"write": {**FIX, CODE: WORSE}})
    finding = person.reports_a_bug()

    # Act
    ran = person.start("improve", "start", finding, "--yes", *NO_SANDBOX)
    said, _ = ran.communicate(timeout=60)
    (item,) = person.work()
    status = person.types("improve")
    shown = person.types("improve", "show", item["id"])

    # Assert
    assert ran.returncode == 1
    assert "FAILED tests: 1 failed, 1 passed" in said
    assert "The change still fails after 2 attempt(s)" in status
    assert "| tests | ok: 1 passed | FAILED: 1 failed, 1 passed |" in shown
    assert git(person.repo, "status", "--porcelain") == ""


def test_a_killed_run_is_noticed_and_done_again(person: Person) -> None:
    # Arrange
    person.claude.plan({"sleep": 60})
    finding = person.reports_a_bug()
    run = person.start("improve", "start", finding, "--yes", *NO_SANDBOX)
    until(lambda: person.claude.calls == 1)

    # Act
    run.kill()
    run.communicate()
    noticed = person.types("improve")
    person.claude.plan(FIX_STEP)
    again = person.types("improve", "start", person.work()[0]["id"], "--yes", *NO_SANDBOX)

    # Assert
    assert "was interrupted. Start it again with" in noticed
    assert "review: Ready for review" in again
    assert [i["state"] for i in person.work()] == ["review"]


@pytest.mark.parametrize("how", ["ctrl-c", "another terminal"])
def test_a_run_can_be_stopped(person: Person, how: str) -> None:
    # Arrange
    person.claude.plan({"sleep": 60})
    finding = person.reports_a_bug()
    run = person.start("improve", "start", finding, "--yes", *NO_SANDBOX)
    until(lambda: person.claude.calls == 1)

    # Act
    if how == "ctrl-c":
        run.send_signal(signal.SIGINT)
    else:
        person.types("improve", "cancel", person.work()[0]["id"])
    said, _ = run.communicate(timeout=20)

    # Assert
    assert run.returncode == 1 and "cancelled" in said.lower() and "Traceback" not in said
    assert [i["state"] for i in person.work()] == ["cancelled"]


def test_nothing_is_sent_without_a_yes(person: Person) -> None:
    # Arrange
    finding = person.reports_a_bug()

    # Act: at a real prompt, answering no; then from a script, which can't be asked.
    ours, theirs = pty.openpty()
    run = subprocess.Popen(
        [*GROOT, "improve", "start", finding, *NO_SANDBOX],
        env=person.environment(),
        stdin=theirs,
        stdout=subprocess.PIPE,
        text=True,
    )
    os.write(ours, b"n\n")
    asked, _ = run.communicate(timeout=20)
    os.close(ours)
    os.close(theirs)
    unattended = person.types("improve", "start", finding, *NO_SANDBOX)

    # Assert
    assert "This goes to Anthropic" in asked and "mean() of nothing crashes" in asked
    assert "Not started." in asked
    assert "Pass --yes" in unattended
    assert person.claude.calls == 0 and person.work() == []


# Talking to a running Groot


class Model:
    """A model behind a local web address. Each question has a scripted way to go:
    a reply, a tool to call first, a delay or a failure."""

    def __init__(self) -> None:
        self.delay = 0.0
        self.failing = False
        self.requests: list[dict[str, Any]] = []

    def reply(self, request: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(request)
        messages = request["messages"]
        asked = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        results = []
        for message in reversed(messages):
            if message["role"] != "tool":
                break
            results.append(message["content"])
        if "what do you do badly" in asked:
            return self._overview(results)
        if "fix the crash" in asked:
            return self._fix(results)
        return {"content": "All good."}

    def _overview(self, results: list[str]) -> dict[str, Any]:
        if not results:
            return tool("improve__overview", {})
        titles = [finding["title"] for finding in json.loads(results[0])["findings"]]
        return {"content": "I see: " + "; ".join(titles)}

    def _fix(self, results: list[str]) -> dict[str, Any]:
        """Notes the crash when nobody has, and proposes to fix it when it is noted."""
        if not results:
            return tool("improve__overview", {})
        if not results[0].startswith("{"):
            return {"content": "Shall I?"}
        if "findings" not in (found := json.loads(results[0])):
            return {"content": "Noted."}
        for finding in found["findings"]:
            if finding["title"] == CRASH:
                return tool("improve__start", {"finding": finding["id"], "title": CRASH})
        return tool("improve__report", {"kind": "bug", "title": CRASH})


def tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    function = {"name": name, "arguments": json.dumps(arguments)}
    return {
        "content": None,
        "tool_calls": [{"id": f"call-{name}", "type": "function", "function": function}],
    }


@contextmanager
def serving(model: Model) -> Iterator[int]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            time.sleep(model.delay)
            if model.failing:
                self._send(400, {"error": {"message": "broken", "type": "invalid_request_error"}})
                return
            message = {"role": "assistant", **model.reply(request)}
            finish = "tool_calls" if message.get("tool_calls") else "stop"
            self._send(
                200,
                {
                    "id": "c1",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "stand-in",
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 9, "total_tokens": 109},
                },
            )

        def _send(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def running_groot(person: Person, model: Model) -> Iterator[None]:
    with serving(model) as port:
        person.settings.compat_base_url = f"http://127.0.0.1:{port}/v1"
        person.settings.compat_model = "stand-in"
        person.types("init")
        person.settings.added_servers_path.write_text('enabled = ["improve"]\n')
        logs = person.settings.data_dir / "logs"
        logs.mkdir(exist_ok=True)
        with (logs / "serve.log").open("w") as log:
            service = subprocess.Popen(
                [*GROOT, "serve"], env=person.environment(), cwd=REPO_ROOT, stdout=log, stderr=log
            )
        try:
            until(lambda: _answers(person.settings.port))
            yield
        finally:
            service.terminate()
            assert service.wait(20) is not None


def _answers(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def test_groot_notices_its_own_failures_and_slowdown(person: Person) -> None:
    # Arrange: last week the model answered in a tenth of a second.
    person.settings.data_dir.mkdir(mode=0o700)
    for hours in range(1, 6):
        at = datetime.now(UTC) - timedelta(days=8, hours=hours)
        log_question(person.settings, at, {"model": (100, 1)}, model="stand-in")
    model = Model()

    # Act: a person's day with it. It is slow, then broken, then they ask.
    with running_groot(person, model):
        model.delay = 0.6
        slow = [person.types("ask", f"question {n}", "--new") for n in range(5)]
        model.delay, model.failing = 0.0, True
        broken = [person.types("ask", f"broken {n}", "--new") for n in range(3)]
        model.failing = False
        said = person.types("ask", "what do you do badly?", "--new")
    at_the_terminal = person.types("improve", "analyze")

    # Assert
    assert all("All good." in answer for answer in slow)
    assert all("groot: service error" in answer for answer in broken)
    assert "Request failure" in said and "model (stand-in) got slower" in said
    assert "bug        Request failure, 3 time(s)" in at_the_terminal
    # The questions themselves are nowhere in what it found.
    kept = person.types("improve", "status", "--json")
    assert "question 1" not in kept and "broken 1" not in kept


@pytest.mark.skipif(not SANDBOXED, reason="the service never runs unreviewed code unsandboxed")
def test_asking_groot_to_fix_itself_waits_for_a_yes_and_ends_in_a_review(person: Person) -> None:
    # Arrange
    model = Model()

    # Act: they say it, which notes it, say it again and agree to the work.
    with running_groot(person, model):
        noting = person.types("ask", "fix the crash in mean()", "--new")
        asked = person.types("ask", "fix the crash in mean()", "--new")
        before = person.claude.calls
        waiting = person.types("actions")
        confirmed = person.types("confirm", proposed(person, "improve__start"), "--yes")
        until(lambda: person.work()[0]["state"] == "review")
        tasks = person.types("tasks")
    (item,) = person.work()
    accepted = person.types("improve", "accept", item["id"])

    # Assert
    assert "Noted." in noting and "Shall I?" in asked
    assert before == 0
    assert "on your subscription" in waiting and f"title: {CRASH}" in waiting
    assert "preparing" in confirmed
    assert re.search(r"done +Improve Groot: mean\(\) of nothing crashes", tasks)
    assert "Nothing was pushed" in accepted
    assert git(person.repo, "status", "--porcelain") == ""


def proposed(person: Person, tool: str) -> str:
    """The id of the action waiting for a yes."""
    return str(re.findall(rf"Proposed action (\w+): {tool}", person.types("actions"))[0])
