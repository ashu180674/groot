"""The short text a card is written in: markdown, and fenced blocks for what it can't say.

A model writes markdown without being taught, and a table or a chart in it is half of
the same thing as JSON. So this is what `whiteboard__show` takes, and also what a made tool can
return for its card. The blocks, a row to a line, with `|` between what is in it:

    ```stats                     ```chart bar            ```timeline
    Sales | ₹4.2L | +12%         Day | Tea | Coffee      09:30 | Standup | Room 4
    ```                          Mon | 3 | 5             ```
                                 ```
    ```flow                      ```sketch 100x60
    Ask -> Loop -> Model: reads  box green 5 5 30 20 Service
    Loop -> Tools                arrow 35 15 60 15 asks
    ```                          ```

Plain markdown is never refused: what isn't understood is shown as it is. A block that
can't be drawn is, with a message the model can act on.
"""

import re
from collections.abc import Callable, Sequence
from itertools import pairwise

from groot.domain.board.blocks import (
    CHART_STYLES,
    FORMS,
    INKS,
    MAX_COLUMNS,
    MAX_EDGES,
    MAX_NODES,
    MAX_POINTS,
    MAX_ROWS,
    MAX_SERIES,
    MAX_SHAPES,
    MAX_SLICES,
    Block,
    BoardError,
    Chart,
    ChartStyle,
    Code,
    Edge,
    Flow,
    Form,
    Heading,
    Ink,
    Item,
    Items,
    Moment,
    Node,
    Rule,
    Series,
    Shape,
    Sketch,
    Stat,
    Stats,
    Table,
    Text,
    Timeline,
)
from groot.domain.board.flow import placed
from groot.domain.board.numbers import Number, is_nothing, number, one_unit

_FENCE = re.compile(r"^\s*(```+|~~~+)\s*(.*?)\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*$")
_RULE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_ITEM = re.compile(r"^(\s*)(?:[-*+•]|(\d{1,3})[.)])\s+(?:\[([ xX])\]\s+)?(.*)$")
_QUOTE = re.compile(r"^\s*>\s?(.*)$")
_DIVIDER = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
# Never loaded: it would tell its website that you looked.
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_ARROW = re.compile(r"\s*(?:-+>|=+>|→)\s*")
_SIZE = re.compile(r"(\d{1,4})\s*[x\u00d7]\s*(\d{1,4})")
DEEPEST = 4
BIGGEST_SKETCH = 2000


def parse(text: str, *, strict: bool = True) -> tuple[Block, ...]:
    """Raises BoardError when a fenced block can't be drawn. When not `strict`, because
    nobody is there to put it right, that block is shown as it was written."""
    lines = _IMAGE.sub(r"\1", text.replace("\r\n", "\n")).split("\n")
    blocks: list[Block] = []
    said: list[str] = []

    def paragraph() -> None:
        if words := "\n".join(said).strip():
            blocks.append(Text(text=words))
        said.clear()

    at = 0
    while at < len(lines):
        line = lines[at]
        if fence := _FENCE.match(line):
            paragraph()
            end = _closing(lines, at, fence[1])
            inside = lines[at + 1 : end]
            try:
                blocks.append(_fenced(fence[2], inside, at + 2))
            except BoardError:
                if strict:
                    raise
                blocks.append(Code(text="\n".join(inside).strip()))
            at = end + 1
        elif not line.strip():
            paragraph()
            at += 1
        elif heading := _HEADING.match(line):
            paragraph()
            blocks.append(Heading(text=heading[2], level=min(3, len(heading[1]))))
            at += 1
        elif _RULE.match(line):
            paragraph()
            blocks.append(Rule())
            at += 1
        elif "|" in line and at + 1 < len(lines) and _is_divider(lines[at + 1]):
            paragraph()
            end = _until(lines, at, lambda later: "|" not in later)
            blocks.append(table(_cells(line), [_cells(row) for row in lines[at + 2 : end]]))
            at = end
        elif _ITEM.match(line):
            paragraph()
            end = _until(lines, at, lambda later: not (_ITEM.match(later) or later[:2] == "  "))
            blocks.append(_list(lines[at:end]))
            at = end
        elif _QUOTE.match(line):
            paragraph()
            end = _until(lines, at, lambda later: not _QUOTE.match(later))
            words = "\n".join(q[1] for q in map(_QUOTE.match, lines[at:end]) if q).strip()
            blocks.append(Text(text=words, quote=True))
            at = end
        else:
            said.append(line.strip())
            at += 1
    paragraph()
    return tuple(blocks)


def table(columns: Sequence[str], rows: Sequence[Sequence[str]]) -> Table:
    """A table whose every row has as many cells as there are columns, cut to what fits."""
    columns = columns[:MAX_COLUMNS]
    width = len(columns)
    even = [(*row[:width], *[""] * (width - len(row))) for row in rows[:MAX_ROWS]]
    return Table(
        columns=tuple(columns),
        rows=tuple(even),
        numbers=tuple(_all_numbers([row[index] for row in even]) for index in range(width)),
        more=max(0, len(rows) - MAX_ROWS),
    )


def chart(
    style: ChartStyle, labels: Sequence[str], series: Sequence[tuple[str, Sequence[Number | None]]]
) -> Chart:
    if not labels or not series:
        raise BoardError("a chart needs at least one label with a number")
    if len(series) > MAX_SERIES:
        raise BoardError(f"a chart has at most {MAX_SERIES} series")
    if len(labels) > MAX_POINTS:
        raise BoardError(f"a chart has at most {MAX_POINTS} labels")
    numbers = [n for _, values in series for n in values if n is not None]
    if not numbers:
        raise BoardError("a chart needs at least one label with a number")
    if style == "pie":
        if len(series) > 1 or any(n.value < 0 for n in numbers) or len(labels) > MAX_SLICES:
            raise BoardError(
                f"a pie has one number, not below zero, for each of at most {MAX_SLICES} "
                "slices: use bar"
            )
        if not any(n.value for n in numbers):
            raise BoardError("a pie needs a number above zero")
    before, after = one_unit(numbers)
    return Chart(
        style=style,
        labels=tuple(labels),
        series=tuple(
            Series(name=name, values=tuple(None if n is None else n.value for n in values))
            for name, values in series
        ),
        before=before,
        after=after,
    )


def _closing(lines: Sequence[str], at: int, mark: str) -> int:
    """Where a fence ends. One left open goes on to the end."""
    for later in range(at + 1, len(lines)):
        if lines[later].strip().startswith(mark) and not lines[later].strip().strip(mark[0]):
            return later
    return len(lines)


def _until(lines: Sequence[str], at: int, over: Callable[[str], bool]) -> int:
    end = at + 1
    while end < len(lines) and lines[end].strip() and not over(lines[end]):
        end += 1
    return end


def _is_divider(line: str) -> bool:
    return "-" in line and _DIVIDER.match(line) is not None


def _cells(line: str) -> list[str]:
    """What is between the bars. `\\|` is a bar of the text itself."""
    inner = line.strip().removeprefix("|")
    if inner.endswith("|") and not inner.endswith("\\|"):
        inner = inner[:-1]
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", inner)]


def _all_numbers(cells: Sequence[str]) -> bool:
    known = [cell for cell in cells if not is_nothing(cell)]
    return bool(known) and all(number(cell) is not None for cell in known)


def _list(lines: Sequence[str]) -> Items:
    items: list[Item] = []
    margins = [0]
    for line in lines:
        found = _ITEM.match(line)
        if found is None:
            # An indented line goes on with the item above it.
            last = items[-1]
            items[-1] = last.model_copy(update={"text": f"{last.text} {line.strip()}"})
            continue
        margin = len(found[1].expandtabs(4))
        while margin < margins[-1]:
            margins.pop()
        if margin > margins[-1]:
            margins.append(margin)
        items.append(
            Item(
                text=found[4],
                depth=min(DEEPEST, len(margins) - 1),
                done=None if found[3] is None else found[3] != " ",
                number=None if found[2] is None else int(found[2]),
            )
        )
    return Items(items=tuple(items))


# Fenced blocks


def _fenced(info: str, lines: Sequence[str], first: int) -> Block:
    """`first` is the number of its first line, to say where something is wrong."""
    name, _, rest = info.partition(" ")
    draw = _DRAWN.get(name.lower())
    if draw is None:
        return Code(text="\n".join(lines).rstrip(), language=name)
    kept = [(first + index, line.strip()) for index, line in enumerate(lines) if line.strip()]
    if not kept:
        raise BoardError(f"line {first - 1}: the {name} block is empty")
    try:
        return draw(rest.strip().lower(), kept)
    except BoardError as exc:
        where = "" if str(exc).startswith("line ") else f"line {first - 1}, {name}: "
        raise BoardError(f"{where}{exc}") from None


type _Lines = Sequence[tuple[int, str]]


def _stats(_: str, lines: _Lines) -> Stats:
    items = []
    for at, line in lines:
        label, *values = _cells(line)
        if not values or not values[0]:
            raise BoardError(f"line {at}: write it as `label | value` or `label | value | note`")
        items.append(Stat(label=label, value=values[0], note=" ".join(values[1:])))
    return Stats(items=tuple(items))


def _chart(style: str, lines: _Lines) -> Chart:
    wanted = next((known for known in CHART_STYLES if known == (style or "bar")), None)
    if wanted is None:
        raise BoardError(f"no {style!r} chart: use {', '.join(CHART_STYLES)}")
    rows = [(at, _cells(line)) for at, line in lines]
    names = [""]
    _, first = rows[0]
    named = not any(is_nothing(cell) or number(cell) for cell in first[1:])
    if len(first) > 1 and len(rows) > 1 and named:
        names, rows = first[1:], rows[1:]
    elif len(first) > 2:
        names = [f"Series {index}" for index in range(1, len(first))]
    values: list[list[Number | None]] = [[] for _ in names]
    ends_open = {at for at, line in lines if line.rstrip().endswith("|")}
    for at, row in rows:
        if at in ends_open and len(row) == len(names):
            # `Apr | 22 |`: nothing is known for the last one.
            row.append("")
        if len(row) != len(names) + 1:
            raise BoardError(f"line {at}: expected `label | {' | '.join('n' for _ in names)}`")
        for index, cell in enumerate(row[1:]):
            found = number(cell)
            if found is None and not is_nothing(cell):
                raise BoardError(f"line {at}: {cell!r} is not a number")
            values[index].append(found)
    return chart(wanted, [row[0] for _, row in rows], list(zip(names, values, strict=True)))


def _timeline(_: str, lines: _Lines) -> Timeline:
    items = []
    for at, line in lines:
        when, *rest = _cells(line)
        if not rest or not rest[0]:
            raise BoardError(f"line {at}: write it as `when | what` or `when | what | note`")
        items.append(Moment(when=when, what=rest[0], note=" ".join(rest[1:])))
    return Timeline(items=tuple(items))


def _flow(_: str, lines: _Lines) -> Flow:
    names: dict[str, int] = {}
    edges: dict[tuple[int, int], str] = {}
    for at, line in lines:
        steps = _ARROW.split(line)
        label = ""
        if len(steps) > 1:
            last, _, label = steps[-1].partition(": ")
            steps[-1] = last
        if not all(step.strip() for step in steps):
            raise BoardError(f"line {at}: write it as `A -> B` or `A -> B: label`")
        ids = [names.setdefault(step.strip(), len(names)) for step in steps]
        for index, pair in enumerate(pairwise(ids)):
            # What is written after the last one belongs to the arrow that leads to it.
            text = label.strip() if index == len(ids) - 2 else ""
            edges[pair] = text or edges.get(pair, "")
    if len(names) > MAX_NODES or len(edges) > MAX_EDGES:
        raise BoardError(f"a flow has at most {MAX_NODES} boxes and {MAX_EDGES} arrows")
    places = placed(len(names), list(edges))
    return Flow(
        nodes=tuple(
            Node(text=name, layer=layer, slot=slot)
            for name, (layer, slot) in zip(names, places, strict=True)
        ),
        edges=tuple(Edge(start=a, end=b, text=text) for (a, b), text in edges.items()),
    )


# What each shape is drawn from, for the model to put right.
_SHAPES: dict[Form, tuple[int, str]] = {
    "box": (4, "box [colour] x y width height [words]"),
    "circle": (3, "circle [colour] x y radius [words]"),
    "text": (2, "text [colour] x y words"),
    "line": (4, "line [colour] x y x y ... [words]"),
    "arrow": (4, "arrow [colour] x y x y ... [words]"),
}


def _sketch(size: str, lines: _Lines) -> Sketch:
    width, height = 100, 60
    if size:
        found = _SIZE.fullmatch(size)
        if found is None or not all(0 < int(side) <= BIGGEST_SKETCH for side in found.groups()):
            raise BoardError("write its size as `sketch 100x60`")
        width, height = int(found[1]), int(found[2])
    if len(lines) > MAX_SHAPES:
        raise BoardError(f"a sketch has at most {MAX_SHAPES} shapes")
    return Sketch(width=width, height=height, shapes=tuple(_shape(at, line) for at, line in lines))


def _shape(at: int, line: str) -> Shape:
    words = line.split()
    form = next((known for known in FORMS if known == words[0].lower()), None)
    if form is None:
        raise BoardError(f"line {at}: no shape {words[0]!r}: use {', '.join(FORMS)}")
    rest = words[1:]
    ink: Ink = "ink"
    if rest and (chosen := next((i for i in INKS if i == rest[0].lower()), None)):
        ink, rest = chosen, rest[1:]
    needed, usage = _SHAPES[form]
    joined = form in ("line", "arrow")
    numbers: list[float] = []
    for word in rest:
        if len(numbers) == needed and not joined:
            break
        try:
            numbers.append(float(word))
        except ValueError:
            break
    if joined and len(numbers) > needed and len(numbers) % 2:
        numbers.pop()  # the first of its words: "arrow 5 5 20 5 3 calls"
    if len(numbers) < needed or (joined and len(numbers) % 2):
        raise BoardError(f"line {at}: write it as `{usage}`")
    if any(not -BIGGEST_SKETCH <= value <= BIGGEST_SKETCH for value in numbers):
        raise BoardError(f"line {at}: a number is out of bounds")
    text = " ".join(rest[len(numbers) :])
    if form == "text" and not text:
        raise BoardError(f"line {at}: write it as `{usage}`")
    return Shape(form=form, ink=ink, at=tuple(numbers), text=text)


_DRAWN: dict[str, Callable[[str, _Lines], Block]] = {
    "stats": _stats,
    "chart": _chart,
    "timeline": _timeline,
    "flow": _flow,
    "sketch": _sketch,
}
