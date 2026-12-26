"""What passes between the model's code and Groot, as JSON of a limited size.

The sandbox limits what the code can hold, not what that turns into here: one
long text named a thousand times is small there and a gigabyte once written
out. So it is written piece by piece, and given up on past the limit.
"""

import json
import re
from collections.abc import Iterator
from datetime import date, time, timedelta

from groot.errors import ToolError

DEEPEST = 100
KEY_CHARS = 200
# What the sandbox hands over for a call the code forgot to await.
_NOT_AWAITED = re.compile(r"<coroutine \w+\(\d+\)>")


def to_text(value: object, limit: int) -> str:
    """`value` for the model to read: text as it is, anything else as JSON.
    Longer than `limit` when it had to stop early."""
    if isinstance(value, str):
        return encodable(_awaited(value)[: limit + 1])
    return to_json(value, limit)


def to_json(value: object, limit: int) -> str:
    """`value` as JSON. Longer than `limit`, and then not complete, when it had
    to stop early. Raises ToolError for what JSON can't hold."""
    pieces, size = [], 0
    for piece in _pieces(value, limit, 0):
        pieces.append(piece)
        size += len(piece)
        if size > limit:
            break
    return encodable("".join(pieces))


def from_json(text: str) -> object:
    """What a tool returned, for code to work on: `text` itself if it isn't JSON."""
    text = encodable(text)
    try:
        value = json.loads(text)
        if "\\ud" in text.lower():
            # An escaped half of a character is only one once it is read.
            value = json.loads(encodable(json.dumps(value, ensure_ascii=False)))
    except (ValueError, RecursionError):
        return text
    return value


def encodable(text: str) -> str:
    """`text` with any half of a character (an emoji cut in two) replaced, which
    neither the sandbox nor a request can carry."""
    return text.encode("utf-8", "replace").decode()


def _pieces(value: object, limit: int, depth: int) -> Iterator[str]:
    if depth > DEEPEST:
        raise ToolError(f"Nested more than {DEEPEST} deep.")
    if isinstance(value, str):
        yield json.dumps(_awaited(value)[: limit + 1], ensure_ascii=False)
    elif value is None or isinstance(value, bool | int | float):
        yield _number(value)
    elif isinstance(value, dict):
        yield "{"
        for index, (key, item) in enumerate(value.items()):
            name = key if isinstance(key, str) else to_json(key, KEY_CHARS)[:KEY_CHARS]
            yield f"{', ' if index else ''}{json.dumps(name[: limit + 1], ensure_ascii=False)}: "
            yield from _pieces(item, limit, depth + 1)
        yield "}"
    elif isinstance(value, list | tuple | set | frozenset):
        yield "["
        for index, item in enumerate(value):
            if index:
                yield ", "
            yield from _pieces(item, limit, depth + 1)
        yield "]"
    elif isinstance(value, date | time | timedelta):
        yield json.dumps(str(value))
    elif isinstance(value, bytes):
        yield json.dumps(value[: limit + 1].decode("utf-8", "replace"), ensure_ascii=False)
    else:
        raise ToolError(
            f"{type(value).__name__} can't leave the code: use text, numbers, lists and dicts."
        )


def _number(value: bool | int | float | None) -> str:
    try:
        return json.dumps(value)
    except ValueError as exc:  # Python writes no number of over 4,300 digits
        raise ToolError("A number is too long to write out.") from exc


def _awaited(text: str) -> str:
    if _NOT_AWAITED.fullmatch(text):
        raise ToolError("A tool call was not awaited: write `await tool_name(...)`.")
    return text
