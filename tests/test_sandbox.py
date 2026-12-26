"""What code the model wrote can reach: the functions it is given, and nothing else."""

import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from groot.errors import ConfigError
from groot.tools import sandbox as module
from groot.tools.sandbox import Sandbox

pytestmark = pytest.mark.anyio


@pytest.fixture
async def sandbox(tmp_path: Path) -> AsyncIterator[Sandbox]:
    async with Sandbox(tmp_path, compute_seconds=0.5, total_seconds=5) as box:
        yield box


async def test_code_gives_back_its_last_value_and_what_it_printed(sandbox: Sandbox) -> None:
    # Act
    done = await sandbox.run("print('working')\nsum(n * n for n in range(4))", {})

    # Assert
    assert (done.value, done.printed, done.error) == (14, "working\n", None)


async def test_code_calls_the_functions_it_is_given_side_by_side(sandbox: Sandbox) -> None:
    # Arrange
    both = asyncio.Barrier(2)

    async def look(n: int) -> int:
        await both.wait()  # only passed if the two calls overlap
        return n * 10

    # Act
    done = await sandbox.run(
        "import asyncio\nawait asyncio.gather(look(1), look(n=2))", {"look": look}
    )

    # Assert
    assert done.value == [10, 20]


@pytest.mark.parametrize(
    "code",
    [
        "open('/etc/passwd').read()",
        "open('out.txt', 'w').write('x')",
        "from pathlib import Path\nPath('/etc/passwd').read_text()",
        "import os\nos.listdir('/')",
        "import os\nos.environ['GROOT_TIMEZONE']",
        "import os\nos.getenv('HOME')",
        "import os\nos.system('true')",
        "import subprocess",
        "import socket",
        "import urllib.request",
        "import ctypes",
        "__import__('os').system('true')",
        "().__class__.__bases__[0].__subclasses__()",
        "(lambda: 0).__globals__",
        "computer__click(x=1, y=2)",
        "import time\ntime.sleep(60)",
    ],
)
async def test_code_has_no_other_way_out(sandbox: Sandbox, code: str) -> None:
    # Act
    done = await sandbox.run(code, {})

    # Assert
    assert done.error is not None
    assert done.value is None


@pytest.mark.parametrize(
    ("code", "why"),
    [
        ("while True: pass", "TimeoutError"),
        ("held = []\nwhile True: held.append('x' * 1_000_000)", "MemoryError"),
        ("def again(): return again()\nagain()", "RecursionError"),
    ],
)
async def test_runaway_code_is_stopped(sandbox: Sandbox, code: str, why: str) -> None:
    # Act
    done = await sandbox.run(code, {})

    # Assert
    assert why in (done.error or "")


async def test_a_run_finds_nothing_of_the_one_before(sandbox: Sandbox) -> None:
    # Arrange
    await sandbox.run("secret = 'kept'", {})

    # Act
    done = await sandbox.run("secret", {})

    # Assert
    assert "NameError" in (done.error or "")


async def test_a_run_that_waits_too_long_is_given_up_with_its_calls(tmp_path: Path) -> None:
    # Arrange
    ended: list[str] = []

    async def slow() -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            ended.append("cancelled")
            raise

    # Act
    async with Sandbox(tmp_path, total_seconds=0.3) as box:
        done = await box.run("await slow()", {"slow": slow})

    # Assert
    assert "longer than 0.3 seconds" in (done.error or "")
    assert ended == ["cancelled"]


async def test_a_cancelled_run_takes_its_calls_with_it(sandbox: Sandbox) -> None:
    # Arrange
    started, ended = asyncio.Event(), list[str]()

    async def slow() -> None:
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            ended.append("cancelled")
            raise

    running = asyncio.create_task(sandbox.run("await slow()", {"slow": slow}))
    await started.wait()

    # Act
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)

    # Assert
    assert ended == ["cancelled"]


def launched(program: str, folder: Path, monkeypatch: pytest.MonkeyPatch, *args: str) -> str:
    """What a program prints when started the way the interpreter is."""
    monkeypatch.setattr(module, "_interpreter", lambda: Path(program))
    done = subprocess.run(
        [module._launcher(folder), *args], capture_output=True, text=True, check=False
    )
    return done.stdout


def test_the_interpreter_is_started_without_groots_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setenv("GROOT_COMPAT_API_KEY", "s3cret")

    # Act
    printed = launched("/usr/bin/env", tmp_path, monkeypatch)

    # Assert
    assert "s3cret" not in printed
    assert "GROOT" not in printed


@pytest.mark.skipif(sys.platform != "darwin", reason="the system's jail is a Mac's")
def test_on_a_mac_even_the_interpreter_cannot_read_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    note = tmp_path / "note.txt"
    note.write_text("private")
    unjailed = subprocess.run(["/bin/cat", note], capture_output=True, text=True, check=True)

    # Act
    jailed = launched("/bin/cat", tmp_path, monkeypatch, str(note))

    # Assert
    assert unjailed.stdout == "private"
    assert jailed == ""


async def test_a_sandbox_that_breaks_while_groot_runs_fails_only_the_run(
    sandbox: Sandbox, tmp_path: Path
) -> None:
    # Arrange
    (tmp_path / "monty").unlink()
    await sandbox.run("1", {})  # uses up the process that was ready

    # Act
    done = await sandbox.run("1", {})

    # Assert
    assert done.error == "The sandbox broke down."


@pytest.mark.parametrize("program", ["/usr/bin/false", "/nowhere/monty"])
async def test_a_sandbox_that_does_not_work_says_so_when_entered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str
) -> None:
    # Arrange
    monkeypatch.setattr(module, "_interpreter", lambda: Path(program))

    # Act & Assert
    with pytest.raises(ConfigError, match="sandbox"):
        async with Sandbox(tmp_path):
            pass
