"""What a tool returned, drawn without a model reading it.

A live card names a tool instead of holding its data. Whatever the tool gives back is
turned into blocks here by its shape: rows become a table, a few values stand on their
own, text is read as markdown, so a made tool can return any drawing of its own.
"""

import json
import re
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, datetime, tzinfo
from typing import Literal

from groot.domain.board.blocks import (
    CHART_STYLES,
    MAX_COLUMNS,
    MAX_ROWS,
    Block,
    BoardError,
    Code,
    Item,
    Items,
    Stat,
    Stats,
    Text,
)
from groot.domain.board.markup import chart, parse, table
from groot.domain.board.numbers import is_nothing, number
from groot.domain.text import truncate

View = Literal["auto", "table", "list", "stats", "text", "bar", "line", "area", "pie"]

MAX_STATS = 8
CELL_CHARS = 300
# A value this short stands on its own; a longer one is read as text.
STAT_CHARS = 40
NOTHING = "Nothing here right now."
# What a tool calls the text it returns, and names that mean nothing to a reader.
_BODIES = ("body", "text", "content")
_IDS = re.compile(r"(^|_)(id|ids|uid|uuid|ref)$", re.IGNORECASE)
_MOMENT = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:?\d\d)?")
_DAY = re.compile(r"\d{4}-\d\d-\d\d")

# How far back to go for the last whole value of something cut off.
_TRIES = 5

type _Row = Mapping[str, object]


def drawn(
    content: str, *, view: View = "auto", fields: Sequence[str] = (), tz: tzinfo | None = None
) -> tuple[Block, ...]:
    """`content` as a tool gave it. `fields` picks its columns, in their order.
    Raises BoardError when it can't be drawn as `view` says."""
    try:
        value = json.loads(content)
    except ValueError:
        value = content
    value = _inner(value, fields)
    if view == "text" or (view == "auto" and isinstance(value, str)):
        return _as_text(value)
    rows = _rows(value)
    if rows is None:
        if isinstance(value, dict):
            return _of_fields(value, view, fields, tz)
        if isinstance(value, str) and view != "stats":
            raise BoardError(f"it returned text, which can't be drawn as a {view}: leave view out")
        return (Stats(items=(Stat(label="", value=_cell(value, tz)),)),)
    if not rows:
        return (Text(text=NOTHING),)
    columns = _columns(rows, fields)
    return (_of_rows(rows, columns, view, tz),)


def shown(content: str, tz: tzinfo | None = None) -> tuple[Block, ...]:
    """A result kept for looking back at, which may have been cut short on its way there:
    as much of it as came is drawn."""
    for end in _ends(content):
        try:
            value = json.loads(end)
        except ValueError:
            continue
        cut = () if end == content else (Text(text="The rest was not kept."),)
        return (*drawn(json.dumps(value), tz=tz), *cut)
    return _as_text(content)


def said(blocks: Sequence[Block]) -> str:
    """What was drawn, in a few words, for the model: never the data itself."""
    parts = []
    for block in blocks:
        match block.kind:
            case "table":
                count = len(block.rows) + block.more
                parts.append(f"{count} row{'s' if count != 1 else ''} ({', '.join(block.columns)})")
            case "list":
                parts.append(f"{len(block.items)} items")
            case "chart":
                names = ", ".join(series.name for series in block.series if series.name)
                parts.append(f"a {block.style} of {len(block.labels)} points ({names})")
            case "stats":
                labels = ", ".join(stat.label for stat in block.items if stat.label)
                parts.append(f"values ({labels})" if labels else "one value")
            case "text" | "heading":
                parts.append("text")
            case other:
                parts.append(other)
    return truncate(", ".join(dict.fromkeys(parts)) or "nothing", 300)


def words(name: str) -> str:
    """`due_at` is "Due at"."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).replace("_", " ").replace("-", " ")
    spaced = " ".join(spaced.split())
    return spaced[:1].upper() + spaced[1:]


def _ends(content: str) -> Iterator[str]:
    """`content`, then, if it is JSON that was cut off, the longest of it that is whole."""
    yield content
    if content[:1] not in ("{", "["):
        return
    open_: list[str] = []
    # Where each value of a list or record ended, and what was still open there.
    ends: list[tuple[int, str]] = []
    quoted = escaped = False
    for at, char in enumerate(content):
        if quoted:
            quoted = escaped or char != '"'
            escaped = char == "\\" and not escaped
        elif char == '"':
            quoted = True
        elif char in "{[":
            open_.append("}" if char == "{" else "]")
        elif char in "}]" and open_:
            open_.pop()
            ends.append((at + 1, "".join(reversed(open_))))
        elif char == ",":
            ends.append((at, "".join(reversed(open_))))
    for at, closing in reversed(ends[-_TRIES:]):
        yield content[:at] + closing


def _inner(value: object, fields: Sequence[str]) -> object:
    """What a result is about, without what is only wrapped around it: the one list in
    it, one record, or the text of a document."""
    while isinstance(value, dict):
        if any(field in value for field in fields):
            return value
        for name in _BODIES:
            if isinstance(value.get(name), str) and not fields:
                return value[name]
        lists = [inner for inner in value.values() if isinstance(inner, list)]
        if len(lists) == 1 and (not lists[0] or isinstance(lists[0][0], dict) or len(value) == 1):
            return lists[0]
        only = list(value.values())
        if len(only) != 1 or not isinstance(only[0], dict | str):
            return value
        value = only[0]
    return value


def _rows(value: object) -> list[_Row] | None:
    if isinstance(value, list):
        return [item if isinstance(item, dict) else {"value": item} for item in value]
    if (
        isinstance(value, dict)
        and value
        and all(isinstance(inner, dict) for inner in value.values())
    ):
        # Records under their names: {"INR": {...}, "EUR": {...}}.
        return [{"name": name, **inner} for name, inner in value.items()]
    return None


def _columns(rows: Sequence[_Row], fields: Sequence[str]) -> list[str]:
    """The columns worth showing: those with something in them, ids only if asked for."""
    known = list(dict.fromkeys(name for row in rows for name in row))
    if fields:
        if missing := [name for name in fields if name not in known]:
            raise BoardError(f"no field {', '.join(missing)}. It has: {', '.join(known)}")
        return list(fields)[:MAX_COLUMNS]
    # A "no" tells something of one thing, and nothing when it is the same for every row.
    blank = (None, False) if len(rows) > 1 else (None,)
    filled = [
        name
        for name in known
        if any(
            not any(row.get(name) is nothing for nothing in blank)
            and row.get(name) not in ("", [], {})
            for row in rows
        )
    ]
    shown = [name for name in filled if not _IDS.search(name)]
    return (shown or filled or known)[:MAX_COLUMNS]


def _of_rows(rows: Sequence[_Row], columns: Sequence[str], view: View, tz: tzinfo | None) -> Block:
    cells = [[_cell(row.get(name), tz) for name in columns] for row in rows]
    style = next((known for known in CHART_STYLES if known == view), None)
    if style is not None:
        return _chart(style, columns, cells)
    if view == "stats":
        if len(cells) > MAX_STATS:
            raise BoardError(f"stats hold at most {MAX_STATS} rows: use table")
        return Stats(
            items=tuple(
                Stat(label=row[0] if len(row) > 1 else "", value=row[min(1, len(row) - 1)])
                for row in cells
            )
        )
    if view == "list" or (view == "auto" and len(columns) == 1):
        lines = [" · ".join(cell for cell in row if cell) for row in cells[:MAX_ROWS]]
        return Items(items=tuple(Item(text=line) for line in lines))
    return table([words(name) for name in columns], cells)


def _chart(style: str, columns: Sequence[str], cells: Sequence[Sequence[str]]) -> Block:
    """The first column that isn't all numbers names the points; the ones that are, are drawn."""
    wanted = next(known for known in CHART_STYLES if known == style)
    numbers = [
        index
        for index in range(len(columns))
        if all(is_nothing(row[index]) or number(row[index]) for row in cells)
        and any(number(row[index]) for row in cells)
    ]
    label = next((index for index in range(len(columns)) if index not in numbers), None)
    if label is None:
        label, numbers = (numbers[0], numbers[1:]) if len(numbers) > 1 else (None, numbers)
    if not numbers:
        raise BoardError(f"no numbers to chart. It has: {', '.join(columns)}")
    labels = [str(at) if label is None else row[label] for at, row in enumerate(cells, start=1)]
    return chart(
        wanted,
        labels,
        [(words(columns[index]), [number(row[index]) for row in cells]) for index in numbers],
    )


def _of_fields(
    value: Mapping[str, object], view: View, fields: Sequence[str], tz: tzinfo | None
) -> tuple[Block, ...]:
    """One record: a few short values stand on their own, more go under each other."""
    names = _columns([value], fields)
    pairs = [(words(name), _cell(value.get(name), tz)) for name in names]
    if view in CHART_STYLES:
        style = next(known for known in CHART_STYLES if known == view)
        return (chart(style, [n for n, _ in pairs], [("", [number(v) for _, v in pairs])]),)
    if view == "list":
        return (Items(items=tuple(Item(text=f"**{name}** {text}") for name, text in pairs)),)
    short = len(pairs) <= MAX_STATS and all(len(text) <= STAT_CHARS for _, text in pairs)
    if view == "stats" or (view == "auto" and short):
        return (Stats(items=tuple(Stat(label=n, value=v) for n, v in pairs[:MAX_STATS])),)
    return (table(["Field", "Value"], pairs),)


def _as_text(value: object) -> tuple[Block, ...]:
    if not isinstance(value, str):
        return (Code(text=json.dumps(value, ensure_ascii=False, indent=2), language="json"),)
    return parse(value, strict=False) or (Text(text=NOTHING),)


def _cell(value: object, tz: tzinfo | None) -> str:
    match value:
        case None:
            return ""
        case bool():
            return "Yes" if value else "No"
        case float():
            return f"{value:.4f}".rstrip("0").rstrip(".") if abs(value) >= 0.001 else f"{value:g}"
        case str():
            return truncate(" ".join(_when(value, tz).split()), CELL_CHARS)
        case list():
            return truncate(", ".join(_cell(item, tz) for item in value), CELL_CHARS)
        case dict():
            parts = (f"{words(str(name))}: {_cell(item, tz)}" for name, item in value.items())
            return truncate(", ".join(parts), CELL_CHARS)
        case _:
            return str(value)


def _when(text: str, tz: tzinfo | None) -> str:
    """A time as a person says it, where they are; any other text as it is."""
    try:
        if _DAY.fullmatch(text):
            return f"{date.fromisoformat(text):%a %d %b %Y}"
        if _MOMENT.fullmatch(text):
            moment = datetime.fromisoformat(text)
            return f"{moment.astimezone(tz) if moment.tzinfo else moment:%a %d %b, %H:%M}"
    except ValueError:
        return text
    return text
