"""Running a notification command with a time limit. Text travels as arguments
or on stdin, never through a shell."""

import asyncio

from groot.errors import NotifyError


async def run(args: list[str], *, what: str, seconds: float, stdin: str | None = None) -> None:
    try:
        async with asyncio.timeout(seconds):
            process = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await process.communicate(stdin.encode() if stdin is not None else None)
    except TimeoutError as exc:
        raise NotifyError(f"{what} timed out") from exc
    except OSError as exc:
        raise NotifyError(f"{what} failed: {exc}") from exc
    if process.returncode != 0:
        raise NotifyError(f"{what} failed: {stderr.decode().strip()[:200]}")
