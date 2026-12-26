"""Child processes with a time limit, their output in a log file, and nothing left behind."""

import asyncio
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from groot.errors import ToolError

LOG_LIMIT = 20_000_000
TAIL = 6000
POLL_SECONDS = 0.2
SANDBOX = "/usr/bin/sandbox-exec"
# System services that would act, or read the user's secrets, for sandboxed code.
_OUTSIDE_HELP = (
    "com.apple.coreservices.launchservicesd",
    "com.apple.lsd.open",
    "com.apple.pasteboard.1",
    "com.apple.SecurityServer",
    "com.apple.securityd.xpc",
)


@dataclass(frozen=True)
class Ended:
    code: int
    seconds: float
    log: Path
    # "" when it ended by itself.
    cut: str = ""

    @property
    def ok(self) -> bool:
        return self.code == 0 and not self.cut

    def tail(self, limit: int = TAIL) -> str:
        with self.log.open("rb") as log:
            log.seek(max(0, self.log.stat().st_size - limit))
            return log.read().decode(errors="replace").strip()


async def run(
    args: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    log: Path,
    seconds: float,
    stdin: str = "",
    on_line: Callable[[str], None] | None = None,
) -> Ended:
    """Runs `args` to the end, the time limit or a cancel; its whole process
    group goes with it. `on_line` gets each line of output as it comes."""
    started = time.monotonic()
    source = log.with_suffix(".in")
    source.write_text(stdin)
    try:
        with source.open("rb") as given, log.open("wb") as output:
            process = await asyncio.create_subprocess_exec(
                *args,
                cwd=cwd,
                env=dict(env),
                stdin=given,
                stdout=output,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as exc:
        raise ToolError(f"Could not run {Path(args[0]).name}: {exc.strerror}") from exc
    finally:
        source.unlink(missing_ok=True)
    cut, seen = "", 0
    waiting = asyncio.ensure_future(process.wait())
    try:
        while not waiting.done():
            await asyncio.wait({waiting}, timeout=POLL_SECONDS)
            if on_line is not None:
                seen = _new_lines(log, seen, on_line)
            if time.monotonic() - started > seconds:
                cut = f"took longer than {seconds:g} s"
            elif _size(log) > LOG_LIMIT:
                cut = "wrote too much output"
            if cut:
                break
    finally:
        # Also what it started and left running.
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        code = await asyncio.shield(waiting)
    if on_line is not None:
        _new_lines(log, seen, on_line)
    return Ended(code, time.monotonic() - started, log, cut)


def _size(log: Path) -> int:
    return log.stat().st_size


def _new_lines(log: Path, seen: int, on_line: Callable[[str], None]) -> int:
    with log.open("rb") as output:
        output.seek(seen)
        new = output.read()
    whole = new[: new.rfind(b"\n") + 1]
    for line in whole.decode(errors="replace").splitlines():
        on_line(line)
    return seen + len(whole)


@cache
def can_sandbox() -> bool:
    """Whether macOS's sandbox works here. It doesn't inside another sandbox."""
    if sys.platform != "darwin" or not Path(SANDBOX).exists():
        return False
    probe = [SANDBOX, "-p", "(version 1)(allow default)", "/usr/bin/true"]
    return subprocess.run(probe, capture_output=True, check=False).returncode == 0


def _subpath(path: Path) -> str:
    quoted = str(path.resolve()).replace("\\", "\\\\").replace('"', '\\"')
    return f'(subpath "{quoted}")'


def _paths(*paths: Path) -> str:
    return " ".join(_subpath(path) for path in paths)


def for_checks(
    args: Sequence[str], *, root: Path, writable: Sequence[Path], closed: Sequence[int] = ()
) -> list[str]:
    """`args` in a sandbox for code nobody has reviewed yet. It can use the network
    only to talk to itself (not to the services on the `closed` ports), read
    nothing in the user's home but Python itself and `root`, write only to
    `writable` (and the few fixed /tmp names the test suite uses), and not get
    another program to do any of it: no apps, launch jobs, keychain or clipboard.

    What goes out is one `deny` with its exceptions inside: `local ip` in an
    `allow` also matches every connection going out, and a port can't be denied
    again after `localhost:*` was allowed."""
    python = _paths(Path(sys.prefix), Path(sys.base_prefix))
    scratch = """(regex #"^/private/tmp/(tmp[a-z0-9_]+|groot-bench)(/|$)")"""
    mine = _paths(*writable)
    # One path to a filter: a socket filter given two matches neither.
    sockets = [f"unix-socket {path})" for path in (*map(_subpath, writable), scratch)]
    bound = " ".join(f"(local {socket}" for socket in sockets)
    reached = " ".join(f"(require-not (remote {socket})" for socket in sockets)
    ports = " ".join(f'(remote ip "localhost:{port}")' for port in closed)
    profile = f"""(version 1)
(allow default)
(deny network-bind network-inbound)
(allow network-bind network-inbound (local ip "localhost:*"))
(allow network-bind network-inbound {bound})
(deny network-outbound {ports} (require-all
  (require-not (remote ip "localhost:*"))
  {reached}))
(deny appleevent-send lsopen job-creation)
(deny mach-lookup {" ".join(f'(global-name "{name}")' for name in _OUTSIDE_HELP)})
(deny file-write*)
(deny file-read-data {_paths(Path.home())})
(allow file-read-data {python} {_paths(root)})
(allow file-write* {mine} (subpath "/dev") {scratch})
"""
    return [SANDBOX, "-p", profile, *args]


def for_agent(args: Sequence[str], *, repo: Path, data: Path, work: Path) -> list[str]:
    """`args` in a sandbox for the coding agent. It needs the network and its own
    sign-in, but never the user's checkout to write to, nor Groot's data to read."""
    private = _paths(data, repo / ".env", repo / ".ocp", repo / ".groot")
    profile = f"""(version 1)
(allow default)
(deny file-write* {_paths(repo)})
(deny file-read-data file-write* {private})
(allow file-read-data file-write* {_paths(work)})
"""
    return [SANDBOX, "-p", profile, *args]


def tool(name: str) -> str:
    """A development tool next to the Python running now, or on the PATH."""
    beside = Path(sys.executable).parent / name
    found = str(beside) if beside.exists() else shutil.which(name)
    if found is None:
        raise ToolError(f"{name} is not installed: run `uv sync` in the repository first")
    return found
