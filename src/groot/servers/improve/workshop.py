"""A private copy of the code to work in, what may change in it, and its checks.

Each improvement has a folder of its own in the data directory:

    work/   the copy the agent edits: no `.git`, so it can't touch history
    git/    the copy's repository, kept apart. It has no remote to push to
    venv/   a Python that sees `work/src` and the packages already installed
    logs/   the output of the agent and of every check

The user's checkout is only ever read, until they accept: then one commit is
fetched into it as a new local branch, and nothing they have open changes.
"""

import asyncio
import json
import os
import re
import shutil
import sys
import sysconfig
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from groot.errors import ToolError
from groot.servers.improve import process
from groot.servers.improve.process import Ended

# Where a change may go, and what stays out of reach there: the guards
# themselves (permissions, sign-ins, redaction, this very package).
MAY_CHANGE = ("src/", "tests/", "docs/", "benchmarks/")
PROTECTED = (
    "src/groot/api/auth.py",
    "src/groot/domain/improvement.py",
    "src/groot/domain/permissions.py",
    "src/groot/domain/redact.py",
    "src/groot/integrations/google/oauth.py",
    "src/groot/llm/chatgpt_auth.py",
    "src/groot/llm/agent_cli.py",
    "src/groot/servers/improve/",
    "src/groot/storage/improvements.py",
    "tests/test_improve",
)
MAX_FILES = 15
MAX_LINES = 800
GIT_SECONDS = 120.0
BENCHMARK = "benchmarks/control_latency.py"
PYTEST = ("-m", "pytest", "-p", "no:cacheprovider", "--color=no")
# The test files are dealt out to this many pytest runs at the same time.
TEST_SHARDS = 2
_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)\b")
_TEST = re.compile(r"^\s*(?:async )?def (test_\w+)", re.MULTILINE)


class Refused(ToolError):
    """The change breaks a rule no check can make up for."""


@dataclass(frozen=True)
class Change:
    files: list[str]
    added: int
    removed: int
    warnings: list[str]


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    seconds: float
    summary: str
    log: str = ""


@dataclass
class Checked:
    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)

    def as_dicts(self) -> list[dict[str, Any]]:
        return [asdict(check) for check in self.checks]


class Workshop:
    def __init__(
        self,
        repo: Path,
        data: Path,
        ref: str,
        *,
        sandboxed: bool,
        seconds: float,
        closed: Sequence[int] = (),
    ) -> None:
        self.repo = repo.resolve()
        self.data = data.resolve()
        self.root = self.data / "improve" / ref
        self.work = self.root / "work"
        self.logs = self.root / "logs"
        self._sandboxed = sandboxed
        self._seconds = seconds
        # Ports on this machine the checks may not reach: the user's own services.
        self._closed = closed

    # The copy

    async def prepare(self) -> str:
        """Makes the copy from the user's last commit; returns that commit."""
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, mode=0o700)
        (self.data / "improve").chmod(0o700)
        for folder in ("logs", "home", "tmp"):
            (self.root / folder).mkdir()
        if not (self.repo / ".git").exists():
            raise ToolError(f"{self.repo} is not a git checkout: Groot can't work on its code")
        base = (await self._git_in_repo("rev-parse", "HEAD")).strip()
        await self._git_in_repo(
            "clone",
            "--quiet",
            "--no-local",
            "--no-tags",
            "--template=",
            "--no-checkout",
            f"--separate-git-dir={self.root / 'git'}",
            str(self.repo),
            str(self.work),
        )
        (self.work / ".git").unlink()
        await self._git("remote", "remove", "origin")
        await self._git("checkout", "--quiet", "--detach", base)
        await self._make_python()
        return base

    async def uncommitted(self) -> int:
        """Files the user has changed since the commit the copy was made from."""
        return len((await self._git_in_repo("status", "--porcelain")).splitlines())

    async def _make_python(self) -> None:
        """No packages are installed: it reads those of the Python running now."""
        made = await self._run(
            [sys.executable, "-m", "venv", "--without-pip", "--symlinks", str(self.root / "venv")],
            "venv",
            sandboxed=False,
        )
        if not made.ok:
            raise ToolError("Could not make a Python environment for the copy")
        (packages,) = (self.root / "venv" / "lib").glob("python*/site-packages")
        (packages / "a_copy.pth").write_text(f"{self.work / 'src'}\n")
        installed = sysconfig.get_path("purelib")
        (packages / "b_installed.pth").write_text(f"import site; site.addsitedir({installed!r})\n")

    async def change(self, base: str) -> Change:
        """What the agent changed since `base`, or Refused when it isn't allowed."""
        await self._git("add", "--all")
        status = await self._git("diff", "--cached", "--name-status", "--no-renames", "-z", base)
        fields = status.split("\0")[:-1]
        changed = list(zip(fields[1::2], fields[::2], strict=True))
        if not changed:
            raise ToolError("The agent changed nothing")
        for path, kind in changed:
            if not path.startswith(MAY_CHANGE):
                raise Refused(f"It changed {path}, outside {', '.join(MAY_CHANGE)}")
            if path.startswith(PROTECTED):
                raise Refused(f"It changed {path}, which only you may change")
            if kind == "D" and path.startswith("tests/"):
                raise Refused(f"It deleted the tests in {path}")
        for line in (await self._git("diff", "--cached", "--raw", "--no-renames", base)).split(
            "\n"
        ):
            if line and line.split()[1] in ("120000", "160000"):
                raise Refused("It added a link, which could lead outside the copy")
        added = removed = 0
        for line in (await self._git("diff", "--cached", "--numstat", base)).splitlines():
            plus, minus, path = line.split("\t", 2)
            if plus == "-":
                raise Refused(f"It added a binary file, {path}")
            added, removed = added + int(plus), removed + int(minus)
        if len(changed) > MAX_FILES or added + removed > MAX_LINES:
            raise Refused(
                f"It changed {len(changed)} files and {added + removed} lines: the limit is "
                f"{MAX_FILES} files and {MAX_LINES} lines, so that you can review it"
            )
        files = [path for path, _ in changed]
        return Change(files, added, removed, await self._warnings(base, files))

    async def _warnings(self, base: str, files: list[str]) -> list[str]:
        """Allowed, but worth a look."""
        warnings = []
        if not any(path.startswith("tests/") for path in files):
            warnings.append("No test was added or changed.")
        for path in files:
            if not path.startswith("tests/"):
                continue
            before = await self._git("show", f"{base}:{path}", missing_ok=True)
            gone = set(_TEST.findall(before)) - set(_TEST.findall((self.work / path).read_text()))
            if gone:
                warnings.append(f"{path} no longer has {', '.join(sorted(gone))}.")
        return warnings

    async def commit(self, base: str, message: str) -> str:
        """Commits the copy as one change on `base`, in the user's name."""
        author = {}
        for key, name in (("user.name", "NAME"), ("user.email", "EMAIL")):
            value = (await self._git_in_repo("config", key, missing_ok=True)).strip()
            for role in ("AUTHOR", "COMMITTER"):
                author[f"GIT_{role}_{name}"] = value or "groot"
        tree = (await self._git("write-tree")).strip()
        made = await self._git("commit-tree", tree, "-p", base, "-m", message, env=author)
        (self.root / "change.diff").write_text(await self._git("diff", base, made.strip()))
        return made.strip()

    async def matches(self, commit: str) -> bool:
        """Whether the copy on disk is still exactly what was checked and committed."""
        await self._git("add", "--all")
        tree = (await self._git("write-tree")).strip()
        return tree == (await self._git("rev-parse", f"{commit}^{{tree}}")).strip()

    async def deliver(self, commit: str, branch: str) -> None:
        """The reviewed commit as a new local branch of the user's checkout. Their
        files, their index and the branch they are on stay as they are."""
        await self._git("update-ref", f"refs/heads/{branch}", commit)
        await self._git_in_repo(
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-write-fetch-head",
            str(self.root / "git"),
            f"refs/heads/{branch}:refs/heads/{branch}",
        )

    def tidy(self) -> None:
        """Drops the copy; the report, the diff and the logs stay."""
        for folder in ("work", "git", "venv", "home", "tmp", "before"):
            shutil.rmtree(self.root / folder, ignore_errors=True)

    # The checks

    async def check(self, name: str) -> Checked:
        """The project's own checks on the copy, as CI runs them, side by side.
        `name` keeps this run's logs apart."""
        python = str(self.root / "venv" / "bin" / "python")
        commands = {
            "lint": [process.tool("ruff"), "check", "--no-cache", "."],
            "format": [process.tool("ruff"), "format", "--no-cache", "--check", "."],
            "types": [python, "-m", "mypy", f"--cache-dir={self.root / 'tmp' / 'mypy'}"],
        }
        files = sorted(
            str(path.relative_to(self.work)) for path in (self.work / "tests").rglob("test_*.py")
        )
        shards = [part for n in range(TEST_SHARDS) if (part := files[n::TEST_SHARDS])]
        ended = await asyncio.gather(
            *(self._run(command, f"{name}-{check}") for check, command in commands.items()),
            *(
                self._run([python, *PYTEST, *part], f"{name}-tests-{n}")
                for n, part in enumerate(shards, start=1)
            ),
        )
        checks = [_check(check, end) for check, end in zip(commands, ended, strict=False)]
        return Checked([*checks, _tests(ended[len(commands) :])])

    async def proves_itself(self, base: str, files: Sequence[str]) -> str | None:
        """Runs the changed tests against the code from before the change: at
        least one should fail there. Returns a warning when none does."""
        tests = [f for f in files if re.search(r"(^|/)test_\w+\.py$", f)]
        if not tests:
            return None
        before = self.root / "before"
        shutil.rmtree(before, ignore_errors=True)
        before.mkdir()
        await self._git("checkout", base, "--", ".", work=before)
        for path in (p for p in files if p.startswith("tests/")):
            target = before / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.work / path, target)
        # `git checkout` moved the index to the old code: back to the copy's.
        await self._git("add", "--all")
        python = str(self.root / "venv" / "bin" / "python")
        ended = await self._run(
            [python, *PYTEST, *tests],
            "tests-before",
            cwd=before,
            env={"PYTHONPATH": str(before / "src")},
        )
        if ended.ok:
            return "The changed tests also pass on the old code, so they don't show the problem."
        return None

    async def measure(self, base: str) -> dict[str, Any] | None:
        """The offline latency benchmark on the old and the new code, when there is one."""
        if not (self.work / BENCHMARK).is_file():
            return None
        before = self.root / "before"
        if not before.is_dir():
            before.mkdir()
            await self._git("checkout", base, "--", ".", work=before)
            await self._git("add", "--all")
        results = {}
        for name, code in (("before", before), ("after", self.work)):
            out = self.root / "tmp" / f"benchmark-{name}.json"
            ended = await self._run(
                [
                    str(self.root / "venv" / "bin" / "python"),
                    BENCHMARK,
                    *("--steps", "50", "--model-seconds", "0.3", "--helper-seconds", "0.05"),
                    *("--json", str(out)),
                ],
                f"benchmark-{name}",
                cwd=code,
                env={"PYTHONPATH": str(code / "src")},
            )
            results[name] = _measured(out) if ended.ok else None
        return results

    async def _run(
        self,
        args: Sequence[str],
        log: str,
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        sandboxed: bool = True,
    ) -> Ended:
        if sandboxed and self._sandboxed:
            # Not `git/`: git runs outside the sandbox and obeys what is written there.
            writable = [self.root / name for name in ("work", "before", "home", "tmp")]
            args = process.for_checks(args, root=self.root, writable=writable, closed=self._closed)
        return await process.run(
            [process.tool("nice"), "-n", "10", *args],
            cwd=cwd or (self.work if self.work.is_dir() else self.root),
            env={
                "PATH": self._path(),
                "HOME": str(self.root / "home"),
                "TMPDIR": str(self.root / "tmp"),
                "LANG": "en_US.UTF-8",
                "PYTHONDONTWRITEBYTECODE": "1",
                **(env or {}),
            },
            log=self.logs / f"{log}.log",
            seconds=self._seconds,
        )

    def _path(self) -> str:
        """The copy's Python first, then the tools of the one running now."""
        ours = [str(self.root / "venv" / "bin"), str(Path(sys.executable).parent)]
        return os.pathsep.join([*ours, os.environ.get("PATH", os.defpath)])

    # Git

    async def _git(
        self,
        *args: str,
        env: dict[str, str] | None = None,
        work: Path | None = None,
        missing_ok: bool = False,
    ) -> str:
        """Git on the copy, deaf to any configuration but its own."""
        return await self._run_git(
            [f"--git-dir={self.root / 'git'}", f"--work-tree={work or self.work}", *args],
            cwd=work or self.work,
            env={"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", **(env or {})},
            missing_ok=missing_ok,
        )

    async def _git_in_repo(self, *args: str, missing_ok: bool = False) -> str:
        return await self._run_git(["-C", str(self.repo), *args], self.repo, {}, missing_ok)

    async def _run_git(
        self, args: list[str], cwd: Path, env: dict[str, str], missing_ok: bool
    ) -> str:
        ended = await process.run(
            [process.tool("git"), "-c", f"core.hooksPath={os.devnull}", *args],
            cwd=cwd,
            env={
                "PATH": os.environ.get("PATH", os.defpath),
                "HOME": str(Path.home()),
                "GIT_TERMINAL_PROMPT": "0",
                # Asking about the user's checkout never even refreshes its index.
                "GIT_OPTIONAL_LOCKS": "0",
                **env,
            },
            log=self.logs / "git.log",
            seconds=GIT_SECONDS,
        )
        if not ended.ok:
            if missing_ok:
                return ""
            raise ToolError(
                f"git {args[-1] if len(args) < 3 else args[2]} failed: {ended.tail(300)}"
            )
        return ended.log.read_text(errors="replace")


def _check(name: str, ended: Ended) -> Check:
    lines = [line for line in ended.tail().splitlines() if line.strip()]
    summary = ended.cut or (lines[-1].strip(" =") if lines else "no output")
    return Check(name, ended.ok, round(ended.seconds, 1), summary[:200], ended.log.name)


def _tests(parts: Sequence[Ended]) -> Check:
    """The parts of the test suite as one check, with its counts added up."""
    if not parts:
        return Check("tests", False, 0, "there are no tests")
    counts: dict[str, int] = {}
    for part in parts:
        lines = part.tail().splitlines()
        for number, what in _COUNT.findall(lines[-1] if lines else ""):
            what = what.removesuffix("s") if what == "errors" else what
            counts[what] = counts.get(what, 0) + int(number)
    bad = next((part for part in parts if not part.ok), None)
    said = ", ".join(f"{number} {what}" for what, number in counts.items())
    if bad is not None and (bad.cut or not {"failed", "error"} & counts.keys()):
        said = f"{bad.cut or f'pytest ended with code {bad.code}'}" + (f" ({said})" if said else "")
    log = (bad or parts[0]).log.name
    return Check("tests", bad is None, round(max(p.seconds for p in parts), 1), said, log)


def _measured(path: Path) -> dict[str, float] | None:
    """The few numbers worth comparing."""
    try:
        found = json.loads(path.read_text())
        return {
            "ms of Groot's own per step": found["service_overhead"]["ms_per_step_total"],
            "model rounds for a search": found["search_task"]["model_rounds"],
            "seconds for a search": found["search_task"]["end_to_end_s"],
            "seconds for three reads": found["parallel_reads"]["tool_time_s"],
            "seconds to stop": found["stop"]["stop_to_end_s"],
        }
    except (OSError, ValueError, KeyError, TypeError):
        return None
