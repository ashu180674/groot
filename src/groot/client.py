"""Talking to the running service: what every client sends and how long it waits.

The `groot` client commands and the voice runtime (`groot voice`) both ask
through here, so a question travels the same way whoever asks it.
"""

import contextlib
import json
import os
import re
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
from pydantic import ValidationError

from groot.api.auth import read_token
from groot.config import Settings
from groot.domain.screen import ScreenCapture
from groot.errors import GrootError

# Seconds a client waits for the service: anything but a question, a question, or a
# task on the Mac.
REQUEST_TIMEOUT = 180.0
# Longer than making a tool may take (agent/loop.py, WRITING_SECONDS).
# A planned task (agent/plan.py) may take a long while, more so on the Mac. The user
# can stop it at any time, and a service that has gone is noticed at once.
ASK_TIMEOUT = 1800.0
CONTROL_TIMEOUT = 3600.0
# Seconds without a word before a task being followed counts as gone: several
# of the service's heartbeats (core/background.py).
FOLLOW_TIMEOUT = 60.0
# How long the service holds a request for the next finished work, or for the board to
# change, when there is none yet.
FINISHED_WAIT = 25.0
# Between two tries to see the board while the service is away.
AWAY_SECONDS = 2.0
# Said after an answer that proposes something.
WAITS_FOR_OK = "Nothing has run yet: it waits for your OK."


def request(
    settings: Settings,
    method: str,
    path: str,
    payload: dict[str, object] | None = None,
    *,
    content: bytes | None = None,
    timeout: float = REQUEST_TIMEOUT,
) -> Any:
    token = read_token(settings.api_token_path)
    try:
        response = httpx2.request(
            method,
            settings.base_url + path,
            json=payload,
            content=content,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
        )
    except httpx2.ConnectError:
        raise GrootError("the service is not running; start it with `groot serve`") from None
    except httpx2.TimeoutException:
        raise GrootError("the service took too long to answer") from None
    except httpx2.HTTPError:
        raise GrootError("the connection to the service failed") from None
    is_json = response.headers.get("content-type", "").startswith("application/json")
    try:
        body = response.json() if is_json else None
    except ValueError:
        raise GrootError("the service returned invalid JSON") from None
    if response.is_error:
        # Validation errors can include the original question or a screen capture.
        detail = body.get("detail") if isinstance(body, dict) else None
        reason = detail if isinstance(detail, str) else "request failed"
        raise GrootError(f"service error {response.status_code}: {reason}")
    return body


def take_screen(path: Path) -> dict[str, Any]:
    """Reads the helper's capture of the front window, then deletes it at once."""
    try:
        return ScreenCapture.model_validate_json(path.read_bytes()).model_dump()
    except OSError as exc:
        raise GrootError(f"cannot read the screen capture: {exc.strerror}") from None
    except ValidationError as exc:
        raise GrootError(f"the screen capture is not valid: {exc.error_count()} error(s)") from None
    finally:
        path.unlink(missing_ok=True)


def ask(settings: Settings, event: dict[str, object]) -> dict[str, Any]:
    """Posts one question event and returns the service's whole result."""
    timeout = CONTROL_TIMEOUT if event.get("can_control") else ASK_TIMEOUT
    body: dict[str, Any] = request(settings, "POST", "/events", event, timeout=timeout)
    if not isinstance(body, dict) or not isinstance(body.get("answer"), str):
        raise GrootError("the service returned an invalid answer")
    return body


def ask_streaming(
    settings: Settings, event: dict[str, object], say: Callable[[str], None]
) -> dict[str, Any]:
    """Posts one question event to /events/stream: `say` gets each sentence of
    a spoken reply as the model writes it; returns the whole result."""
    timeout = CONTROL_TIMEOUT if event.get("can_control") else ASK_TIMEOUT
    result: Any = None
    for item in _json_lines(settings, "POST", "/events/stream", event, timeout=timeout):
        if isinstance(item.get("say"), str):
            say(item["say"])
        elif "error" in item:
            raise GrootError(f"service error: {item['error']}")
        elif "result" in item:
            result = item["result"]
    if not isinstance(result, dict) or not isinstance(result.get("answer"), str):
        raise GrootError("the service returned an invalid answer")
    return result


def follow_background(settings: Settings, run_id: str) -> Iterator[dict[str, Any]]:
    """What happens to a task in the background, until it ends. The service
    starts it when it is followed, and cuts it off when this stops."""
    return _json_lines(settings, "GET", f"/background/{run_id}", timeout=FOLLOW_TIMEOUT)


def _json_lines(
    settings: Settings,
    method: str,
    path: str,
    payload: dict[str, object] | None = None,
    *,
    timeout: float,
) -> Iterator[dict[str, Any]]:
    """The JSON objects of a streamed reply, one per line; empty lines, which
    only say that the service is still there, are left out."""
    token = read_token(settings.api_token_path)
    try:
        with httpx2.stream(
            method,
            settings.base_url + path,
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
        ) as response:
            if response.is_error:
                raise GrootError(f"service error {response.status_code}: request failed")
            for line in response.iter_lines():
                if not line.strip():
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    raise GrootError("the service returned invalid JSON") from None
    except httpx2.ConnectError:
        raise GrootError("the service is not running; start it with `groot serve`") from None
    except httpx2.TimeoutException:
        raise GrootError("the service took too long to answer") from None
    except httpx2.HTTPError:
        raise GrootError("the connection to the service failed") from None


def device_id(settings: Settings) -> str:
    """This device, for being told of work that finished in the background: whoever asks
    here, the voice runtime here tells it. A random name, kept with the device's data."""
    path = settings.data_dir / "device-id"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):
            # Written elsewhere first: nobody ever reads half of it.
            draft = path.with_name(f"device-id-{os.getpid()}")
            draft.write_text(uuid.uuid4().hex)
            try:
                os.link(draft, path)
            finally:
                draft.unlink()
        known = path.read_text().strip()
    except OSError as exc:
        raise GrootError(f"cannot keep this device's id in {path}: {exc.strerror}") from None
    if not re.fullmatch(r"[0-9a-f]{32}", known):
        raise GrootError(f"{path} is damaged; delete it and try again")
    return known


def next_finished(settings: Settings, after: str | None) -> dict[str, Any] | None:
    """The next work that finished in the background, waiting a while for one. `after`
    is the last one the user was told of."""
    query = f"device={device_id(settings)}&wait={FINISHED_WAIT:g}"
    if after is not None:
        query += f"&after={after}"
    found: dict[str, Any] | None = request(
        settings, "GET", f"/finished?{query}", timeout=FINISHED_WAIT + 10
    )
    return found


def board_changes(settings: Settings) -> Iterator[dict[str, Any] | None]:
    """The board, and again each time it changes, for as long as the caller wants. None
    now and then in between: nothing has changed, or the service is away."""
    after: str | None = None
    while True:
        query = "" if after is None else f"?after={after}&wait={FINISHED_WAIT:g}"
        try:
            board = request(settings, "GET", f"/board{query}", timeout=FINISHED_WAIT + 10)
        except GrootError:
            # Restarting perhaps. The same board may have another revision afterwards.
            yield None
            time.sleep(AWAY_SECONDS)
            continue
        after = after if board is None else board["revision"]
        yield board


def spoken_reply(body: dict[str, Any]) -> str | None:
    """What a voice client says for a result: the answer, and a word on any proposal.

    None when the service kept it quiet: a task on the Mac that plainly worked.
    """
    if body.get("speak") is False:
        return None
    if body.get("streamed"):
        # Already said a sentence at a time: only the word on a proposal is left.
        return WAITS_FOR_OK if body.get("proposals") else None
    spoken: str = body["answer"]
    if body.get("proposals"):
        spoken += f"\n{WAITS_FOR_OK}"
    return spoken
