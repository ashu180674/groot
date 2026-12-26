"""Runs Python the model wrote, with no way out but the functions it is given.

The only module that imports Monty (https://github.com/pydantic/monty), an
interpreter for a subset of Python with no file, network, process or
environment access of its own: a name it isn't given doesn't exist. Two more
layers sit around it:

- It runs in a process of its own, a new one for each run, started without
  Groot's environment. A crash or a leak ends with that process.
- On a Mac that process is also jailed by the system (`sandbox-exec`): it can
  read itself and the system's libraries, and do nothing else.

Time, memory and the number of calls out are limited, and a run that is
cancelled takes the calls it was waiting for with it.
"""

import asyncio
import shlex
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, files
from pathlib import Path
from types import TracebackType
from typing import Self

from pydantic_monty import (
    AsyncMonty,
    CollectString,
    MontyCrashedError,
    MontyError,
    ResourceLimits,
)

from groot.errors import ConfigError

# A run's own limits. Time spent waiting for a tool doesn't count as its own. Monty is a
# slow Python: going through a few thousand rows takes it several seconds.
COMPUTE_SECONDS = 30.0
TOTAL_SECONDS = 90.0
MEMORY_BYTES = 128 * 1024 * 1024
# Runs at once; another waits for one to end. Enough for the work in the background
# (agent/background.py, AT_ONCE), the question in front and a timer.
PROCESSES = 5
CALLS_OUT = 500
PRINTED_BYTES = 100_000

_JAILER = Path("/usr/bin/sandbox-exec")
_JAIL = """\
(version 1)
(deny default)
(import "/System/Library/Sandbox/Profiles/dyld-support.sb")
(allow process-exec (literal (param "PROGRAM")))
(allow file-read* (literal (param "PROGRAM")))
(allow sysctl-read)"""

# How Monty says it couldn't start a process: not one of its own errors.
_BROKEN = (OSError, RuntimeError)

# What the code may call: each name and what answers it.
type Functions = Mapping[str, Callable[..., Awaitable[object]]]


@dataclass(frozen=True)
class Finished:
    """How a run ended: the value of its last expression, or why it failed."""

    value: object = None
    printed: str = ""
    error: str | None = None


class Sandbox:
    """Keeps one fresh process ready, so a run starts in about a millisecond.

    Entering it tries it out, and raises ConfigError when it can't be had: code
    never runs with less around it than described above.
    """

    def __init__(
        self,
        folder: Path,
        *,
        compute_seconds: float = COMPUTE_SECONDS,
        total_seconds: float = TOTAL_SECONDS,
    ) -> None:
        """`folder` keeps the script that starts the interpreter. Not a temporary
        one: a Mac empties those while the service runs."""
        self._folder = folder
        self._total_seconds = total_seconds
        self._limits: ResourceLimits = {
            "max_feed_duration_secs": compute_seconds,
            "max_memory": MEMORY_BYTES,
            "max_suspensions": CALLS_OUT,
            "max_total_sleep_secs": 0.0,
        }
        self._stack = AsyncExitStack()
        self._pool: AsyncMonty | None = None

    async def __aenter__(self) -> Self:
        try:
            self._pool = await self._stack.enter_async_context(
                AsyncMonty(
                    binary_path=_launcher(self._folder),
                    # A process never serves twice: nothing carries over between runs.
                    max_checkouts_per_worker=1,
                    pre_warm=1,
                    max_processes=PROCESSES,
                )
            )
        except (*_BROKEN, MontyError) as exc:
            raise ConfigError(f"the sandbox doesn't start here: {exc}") from exc
        if (tried := await self.run("6 * 7", {})).value != 42:
            await self._stack.aclose()
            raise ConfigError(f"the sandbox doesn't work here: {tried.error}")
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._stack.aclose()

    async def run(self, code: str, functions: Functions) -> Finished:
        """Run `code`, answering its calls to `functions`. Never raises for what the code does."""
        assert self._pool is not None  # entered
        printed = CollectString(max_bytes=PRINTED_BYTES)
        calls: set[asyncio.Future[object]] = set()

        def answering(
            function: Callable[..., Awaitable[object]],
        ) -> Callable[..., Awaitable[object]]:
            async def call(*args: object, **kwargs: object) -> object:
                task = asyncio.ensure_future(function(*args, **kwargs))
                calls.add(task)
                task.add_done_callback(calls.discard)
                return await task

            return call

        lookup = {name: answering(function) for name, function in functions.items()}
        try:
            async with (
                asyncio.timeout(self._total_seconds),
                self._pool.checkout(script_name="code.py", limits=self._limits) as session,
            ):
                value = await session.feed_run(code, external_lookup=lookup, print_callback=printed)
        except TimeoutError:
            error = f"Stopped: it took longer than {self._total_seconds:g} seconds."
            return Finished(printed=printed.output, error=error)
        except (*_BROKEN, MontyCrashedError):
            return Finished(printed=printed.output, error="The sandbox broke down.")
        except MontyError as exc:
            return Finished(printed=printed.output, error=_told(exc))
        finally:
            # Monty leaves these running when a run is cancelled or never awaits them.
            for task in tuple(calls):
                task.cancel()
            await asyncio.gather(*calls, return_exceptions=True)
        return Finished(value, printed.output)


def _told(exc: MontyError) -> str:
    """The traceback, as Python shows it: what the model needs to fix the code."""
    display = getattr(exc, "display", None)
    return str(display() if display is not None else exc)


def _interpreter() -> Path:
    try:
        installed = files("pydantic-monty-runtime") or []
    except PackageNotFoundError:
        installed = []
    for file in installed:
        if file.name == "monty":
            return Path(str(file.locate())).resolve()
    raise ConfigError("the sandbox's interpreter is not installed: run `uv sync`")


def _launcher(folder: Path) -> Path:
    """A script that starts the interpreter with an empty environment and, on a
    Mac, inside the system's own sandbox."""
    program = str(_interpreter())
    command = ["/usr/bin/env", "-i"]
    if _JAILER.exists():
        command += [str(_JAILER), "-D", f"PROGRAM={program}", "-p", _JAIL]
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "monty"
    script.write_text(f'#!/bin/sh\nexec {shlex.join([*command, program])} "$@"\n')
    script.chmod(0o700)
    return script
