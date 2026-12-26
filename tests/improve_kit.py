"""A small project with a bug, a scripted stand-in for Claude Code, and a request
log to fill: what the tests of `groot improve` share. Nothing here reaches a
model, the network or the user's own data."""

import json
import os
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from groot.config import Settings
from groot.domain.timing import Timings
from groot.llm.base import Usage
from groot.storage.database import connect
from groot.storage.request_log import RequestLog, RequestRecord

PYPROJECT = """\
[project]
name = "tiny"
version = "0"

[tool.mypy]
strict = true
files = ["src", "tests"]
mypy_path = "src"

[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-q"
"""
BUGGY = '''\
"""Averages."""


def mean(values: list[float]) -> float:
    return sum(values) / len(values)
'''
FIXED = '''\
"""Averages."""


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0
'''
# Breaks what already worked.
WORSE = FIXED.replace("/ len(values)", "/ 1")
TESTS = """\
from tiny.stats import mean


def test_mean() -> None:
    assert mean([1.0, 3.0]) == 2.0
"""
NEW_TESTS = (
    TESTS
    + """

def test_mean_of_nothing() -> None:
    assert mean([]) == 0.0
"""
)
CODE, TEST = "src/tiny/stats.py", "tests/test_stats.py"
FIX = {CODE: FIXED, TEST: NEW_TESTS}

FAKE_CLAUDE = '''\
#!{python}
"""Stands in for Claude Code: does what plan.json says for this attempt and
writes down what it was given."""
import json, os, sys, time
from pathlib import Path

here = Path(__file__).resolve().parent
count = here / "count"
n = int(count.read_text()) if count.exists() else 0
count.write_text(str(n + 1))
plan = json.loads((here / "plan.json").read_text())
step = plan[min(n, len(plan) - 1)]
(here / f"call-{{n + 1}}.json").write_text(json.dumps(
    {{"args": sys.argv[1:], "stdin": sys.stdin.read(), "env": dict(os.environ),
      "cwd": os.getcwd(), "files": sorted(os.listdir("."))}}))


def out(**event):
    print(json.dumps(event), flush=True)


for path, text in step.get("write", {{}}).items():
    out(type="assistant", message={{"content": [
        {{"type": "tool_use", "name": "Edit", "input": {{"file_path": os.path.abspath(path)}}}}]}})
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text)
for path in step.get("delete", []):
    Path(path).unlink()
for path, target in step.get("link", {{}}).items():
    Path(path).symlink_to(target)
time.sleep(step.get("sleep", 0))
if "error" in step:
    out(type="result", is_error=True, result=step["error"])
    sys.exit(1)
out(type="result", is_error=False, result=step.get("say", "Handled the empty list."),
    num_turns=3, usage={{"output_tokens": 120}})
'''


class FakeClaude:
    """A `claude` command in a folder of its own, to put on the PATH."""

    def __init__(self, folder: Path, *steps: dict[str, Any]) -> None:
        self.folder = folder
        folder.mkdir()
        script = folder / "claude"
        script.write_text(FAKE_CLAUDE.format(python=sys.executable))
        script.chmod(0o755)
        self.plan(*steps)

    def plan(self, *steps: dict[str, Any]) -> None:
        """What it does on its first call, its second and so on; the last repeats."""
        (self.folder / "count").unlink(missing_ok=True)
        (self.folder / "plan.json").write_text(json.dumps(steps))

    @property
    def path(self) -> str:
        return os.pathsep.join([str(self.folder), os.environ.get("PATH", os.defpath)])

    @property
    def calls(self) -> int:
        count = self.folder / "count"
        return int(count.read_text()) if count.exists() else 0

    def call(self, number: int) -> dict[str, Any]:
        found: dict[str, Any] = json.loads((self.folder / f"call-{number}.json").read_text())
        return found


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Asha",
            "-c",
            "user.email=asha@example.com",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
    ).stdout


def make_project(repo: Path) -> Path:
    """A git checkout whose `mean([])` crashes and whose tests don't notice."""
    files = {
        "pyproject.toml": PYPROJECT,
        "AGENTS.md": "Keep it small.\n",
        ".gitignore": ".groot/\n.env\n",
        "src/tiny/__init__.py": "",
        "src/tiny/py.typed": "",
        CODE: BUGGY,
        "tests/__init__.py": "",
        TEST: TESTS,
    }
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "init", "--quiet", "--initial-branch=main")
    git(repo, "config", "user.name", "Asha")
    git(repo, "config", "user.email", "asha@example.com")
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "-m", "A small project")
    # Never committed, so never copied, sent or readable by the agent.
    (repo / ".env").write_text("GROOT_COMPAT_API_KEY=private-key\n")
    return repo


def log_question(
    settings: Settings,
    at: datetime,
    stages: dict[str, tuple[int, int]],
    *,
    latency_ms: int = 900,
    outcome: str = "ok",
    model: str = "m",
) -> str:
    """One question in the request log, as the service writes it."""
    timings = Timings()
    for name, (ms, count) in stages.items():
        timings.add(name, ms, count)
    ref = uuid.uuid4().hex
    conn = connect(settings.db_path)
    try:
        RequestLog(conn).add(
            RequestRecord(
                id=ref,
                created_at=at,
                client="cli",
                event_type="user_message",
                provider="scripted",
                model=model,
                outcome=outcome,
                tools_called=[],
                usage=Usage(),
                latency_ms=latency_ms,
                timings=timings,
            )
        )
    finally:
        conn.close()
    return ref
