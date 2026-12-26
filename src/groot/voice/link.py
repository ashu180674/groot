"""How clients reach the voice runtime: JSON lines.

- Over stdin and stdout (`groot voice --stdio`), for a client that starts the
  runtime itself: the Mac helper. Commands come in on stdin, every event goes
  out on stdout, and the runtime ends when stdin closes.
- Over a Unix socket in the data directory, readable only by you, for
  `groot voice-ctl` (on Linux, where Groot has no hotkeys of its own). One command per connection,
  answered with the state after it.
"""

import asyncio
import contextlib
import json
import socket
import sys
import threading
from pathlib import Path
from typing import Any

from groot.errors import GrootError, VoiceError
from groot.voice.runtime import Emit, VoiceRuntime

CONNECT_SECONDS = 2.0
CONTROLS = ("talk", "arm", "disarm", "toggle", "stop", "status")


def stdout_emitter() -> Emit:
    lock = threading.Lock()

    def emit(event: dict[str, Any]) -> None:
        with lock:
            sys.stdout.write(json.dumps(event) + "\n")
            sys.stdout.flush()

    return emit


def log_emitter() -> Emit:
    """For a runtime on its own: state changes and errors, one line each, to stderr
    (the journal, under systemd). Never what was heard or answered."""
    lock = threading.Lock()
    # Model downloads: a line per tenth of each, not every progress event.
    logged: dict[str, object] = {}

    def emit(event: dict[str, Any]) -> None:
        kind = event.get("event")
        if kind == "state":
            line = f"voice: {event['state']}"
        elif kind == "error":
            line = "voice error"
        elif kind == "ignored":
            line = "voice: ignored words heard over what this Mac plays (no wake phrase)"
        elif kind == "setup":
            percent = event.get("percent")
            step = "ready" if event.get("ready") else None if percent is None else percent // 10
            if logged.get(event["model"], -1) == step:
                return
            logged[event["model"]] = step
            line = f"voice: {event['message']}"
        else:
            return
        with lock:
            print(line, file=sys.stderr, flush=True)

    return emit


def both(first: Emit, second: Emit) -> Emit:
    """The helper's events on stdout and the same state changes in its log."""

    def emit(event: dict[str, Any]) -> None:
        first(event)
        second(event)

    return emit


async def serve(runtime: VoiceRuntime, socket_path: Path, *, stdio: bool) -> None:
    """Runs until stdin closes (with `stdio`) or the process is stopped."""
    await asyncio.to_thread(_claim, socket_path)

    async def connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.closing(writer):
            line = await reader.readline()
            if not line:
                return
            writer.write(
                (json.dumps(await _dispatch(runtime, line, controls_only=True)) + "\n").encode()
            )
            await writer.drain()

    try:
        server = await asyncio.start_unix_server(connected, path=str(socket_path))
        async with server:
            await asyncio.to_thread(socket_path.chmod, 0o600)
            await asyncio.to_thread(runtime.ready)
            if stdio:
                await _read_stdin(runtime)
            else:
                await server.serve_forever()
    except OSError as exc:
        raise VoiceError(f"cannot run voice socket at {socket_path}: {exc}") from None
    finally:
        await asyncio.to_thread(runtime.close)


async def _read_stdin(runtime: VoiceRuntime) -> None:
    loop = asyncio.get_running_loop()
    while line := await loop.run_in_executor(None, sys.stdin.buffer.readline):
        reply = await _dispatch(runtime, line)
        if "error" in reply:
            stdout_emitter()({"event": "error", "message": reply["error"]})


async def _dispatch(
    runtime: VoiceRuntime, line: bytes, *, controls_only: bool = False
) -> dict[str, Any]:
    try:
        command = json.loads(line)
        if not isinstance(command, dict):
            raise VoiceError("a voice command is a JSON object")
        if controls_only and command.get("command") not in CONTROLS:
            raise VoiceError("the socket accepts only voice-ctl commands")
        return await asyncio.to_thread(runtime.handle, command)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {"error": "a voice command is one line of JSON"}
    except GrootError as exc:
        return {"error": str(exc)}


def _claim(socket_path: Path) -> None:
    """Takes the socket over from a runtime that exited without cleaning up,
    but never from one that still runs."""
    if not socket_path.exists():
        socket_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        return
    if not socket_path.is_socket() or socket_path.is_symlink():
        raise VoiceError(f"{socket_path} is not a voice socket")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(CONNECT_SECONDS)
        try:
            connection.connect(str(socket_path))
        except ConnectionRefusedError:
            socket_path.unlink(missing_ok=True)
            return
        except OSError as exc:
            raise VoiceError(f"cannot check the existing voice socket: {exc}") from None
    raise VoiceError("the voice runtime is already running (`groot voice-ctl status`)")


def send(socket_path: Path, command: dict[str, Any]) -> dict[str, Any]:
    """One command to a running runtime, for `groot voice-ctl`."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(CONNECT_SECONDS)
            connection.connect(str(socket_path))
            connection.sendall((json.dumps(command) + "\n").encode())
            connection.settimeout(10)
            reply = connection.makefile("rb").readline()
    except OSError:
        raise VoiceError("the voice runtime is not running; start it with `groot voice`") from None
    try:
        answer: dict[str, Any] = json.loads(reply)
    except (ValueError, UnicodeDecodeError):
        raise VoiceError("invalid response from the voice runtime") from None
    if "error" in answer:
        raise VoiceError(answer["error"])
    return answer
