"""Requests said aloud to a real Groot: the voice path without a microphone.

macOS's `say` speaks each request into a file, your own speech recognizer
(`GROOT_VOICE_STT`) turns the sound back into words, and a Groot started just for
this, with your own model but an empty data directory, does what it heard. What
happened is then read from that Groot, not taken from its answer.

    uv run python benchmarks/spoken_requests.py [--voice Rishi] [--json out.json]

Real: the sound, the recognizer, the service, its servers, the model (this uses
your plan) and what it changes. Not covered: the microphone, the wake phrase, a
person's voice, noise, the pause that ends a question and the speaker.
"""

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from groot import client
from groot.config import REPO_ROOT, Settings
from groot.domain.timing import Timings
from groot.llm.base import Usage
from groot.storage.database import connect
from groot.storage.request_log import RequestLog, RequestRecord
from groot.voice.audio import FRAME_BYTES, SAMPLE_RATE
from groot.voice.registry import build_transcriber

GROOT = [sys.executable, "-c", "from groot.cli import main; main()"]


@dataclass(frozen=True)
class Request:
    said: str
    # Whether it was done, from the answer and the state Groot is in afterwards.
    done: Callable[[Settings, str], bool]


def _todos(settings: Settings) -> str:
    return json.dumps(client.request(settings, "GET", "/todos")).lower()


REQUESTS = (
    Request("What is seventeen times twenty three?", lambda _, answer: "391" in answer),
    Request("Add buy milk to my to-do list.", lambda settings, _: "milk" in _todos(settings)),
    Request(
        "What do you do badly? Check your own logs.",
        lambda _, answer: bool(re.search("fail|error", answer, re.IGNORECASE)),
    ),
)


def speak(text: str, voice: str, path: Path) -> bytes:
    """The request as 16 kHz mono sound."""
    chosen = ["-v", voice] if voice else []
    format_ = f"--data-format=LEI16@{SAMPLE_RATE}"
    subprocess.run(["say", *chosen, "-o", str(path), format_, text], check=True)
    with wave.open(str(path)) as sound:
        return sound.readframes(sound.getnframes())


def heard_as(settings: Settings, pcm: bytes) -> tuple[str, float]:
    """What the recognizer makes of it, and the seconds it took after the last word."""
    stream = build_transcriber(settings).open()
    silence = bytes(FRAME_BYTES)
    frames = [pcm[i : i + FRAME_BYTES] for i in range(0, len(pcm), FRAME_BYTES)]
    for frame in [silence, *frames, silence, silence]:
        stream.feed(frame.ljust(FRAME_BYTES, b"\0"))
    started = time.monotonic()
    return stream.finish(), time.monotonic() - started


def failing_week(settings: Settings) -> None:
    """Three failed questions in the log, so there is something to find."""
    conn = connect(settings.db_path)
    for number in range(3):
        RequestLog(conn).add(
            RequestRecord(
                id=f"spoken-{number}",
                created_at=datetime.now(UTC),
                client="voice",
                event_type="user_message",
                provider="none",
                model="none",
                outcome="error",
                tools_called=[],
                usage=Usage(),
                latency_ms=900,
                timings=Timings(),
            )
        )
    conn.close()


def own_settings(folder: Path) -> tuple[Settings, dict[str, str]]:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    env = {
        **{name: value for name, value in os.environ.items() if not name.startswith("GROOT_")},
        "GROOT_DATA_DIR": str(folder),
        "GROOT_PORT": str(port),
        "GROOT_SERVICE_URL": "",
        "GROOT_GOOGLE_SOURCE": "fixture",
        "GROOT_SCHEDULER_ENABLED": "false",
        "GROOT_NOTIFY_CHANNEL": "none",
        # Never a second bot in the user's own chat.
        "GROOT_DISCORD_BOT_TOKEN": "",
    }
    env.pop("ANTHROPIC_API_KEY", None)
    os.environ.pop("ANTHROPIC_API_KEY", None)
    os.environ.update({name: value for name, value in env.items() if name.startswith("GROOT_")})
    return Settings(), env


def run(voice: str, folder: Path) -> list[dict[str, Any]]:
    settings, env = own_settings(folder)
    subprocess.run([*GROOT, "init"], env=env, check=True, stdout=subprocess.DEVNULL)
    failing_week(settings)
    results = []
    with (folder / "serve.log").open("w") as log:
        service = subprocess.Popen(
            [*GROOT, "serve"], env=env, cwd=REPO_ROOT, stdout=log, stderr=log
        )
    try:
        for _ in range(100):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", settings.port)) == 0:
                    break
            time.sleep(0.2)
        for request in REQUESTS:
            pcm = speak(request.said, voice, folder / "said.wav")
            heard, listening = heard_as(settings, pcm)
            started = time.monotonic()
            event: dict[str, object] = {
                "type": "user_message",
                "text": heard,
                "client": "voice",
                "new_conversation": True,
            }
            answer = str(client.ask(settings, event)["answer"]) if heard else ""
            results.append(
                {
                    "said": request.said,
                    "heard": heard,
                    "answer": answer,
                    "done": bool(heard) and request.done(settings, answer),
                    "recognize_s": round(listening, 2),
                    "answer_s": round(time.monotonic() - started, 2),
                }
            )
    finally:
        service.terminate()
        service.wait(20)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--voice", default="", help="a voice `say -v ?` lists")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("it needs macOS's `say`")
    with tempfile.TemporaryDirectory() as folder:
        results = run(args.voice, Path(folder))
    for result in results:
        print(
            f"{'done  ' if result['done'] else 'FAILED'} said:   {result['said']}\n"
            f"       heard:  {result['heard']}  ({result['recognize_s']} s)\n"
            f"       answer: {result['answer']}  ({result['answer_s']} s)"
        )
    if args.json:
        args.json.write_text(json.dumps(results, indent=2) + "\n")
    sys.exit(0 if all(result["done"] for result in results) else 1)


if __name__ == "__main__":
    main()
