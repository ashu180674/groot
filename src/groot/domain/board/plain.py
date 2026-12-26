"""A card in plain characters, for a terminal (`groot board`)."""

from collections.abc import Iterator, Sequence

from groot.domain.board.blocks import Block, Chart, Flow, Items, Table

WIDEST_CELL = 40
BAR = 24


def plain(blocks: Sequence[Block]) -> str:
    return "\n\n".join("\n".join(_lines(block)) for block in blocks)


def _lines(block: Block) -> Iterator[str]:
    match block.kind:
        case "heading":
            yield block.text.upper() if block.level == 1 else block.text
        case "text":
            for line in block.text.split("\n"):
                yield f"> {line}" if block.quote else line
        case "list":
            yield from _items(block)
        case "table":
            yield from _table(block)
        case "code":
            yield from (f"    {line}" for line in block.text.split("\n"))
        case "rule":
            yield "-" * WIDEST_CELL
        case "stats":
            for stat in block.items:
                note = f"  {stat.note}" if stat.note else ""
                yield f"{stat.label}: {stat.value}{note}" if stat.label else f"{stat.value}{note}"
        case "chart":
            yield from _chart(block)
        case "timeline":
            width = max(len(moment.when) for moment in block.items)
            for moment in block.items:
                note = f"  ({moment.note})" if moment.note else ""
                yield f"{moment.when:<{width}}  {moment.what}{note}"
        case "flow":
            yield from _flow(block)
        case "sketch":
            words = [shape.text for shape in block.shapes if shape.text]
            yield f"[a sketch: {', '.join(words)}]" if words else "[a sketch]"


def _items(block: Items) -> Iterator[str]:
    for item in block.items:
        mark = "-" if item.number is None else f"{item.number}."
        box = "" if item.done is None else "[x] " if item.done else "[ ] "
        yield f"{'  ' * item.depth}{mark} {box}{item.text}"


def _table(block: Table) -> Iterator[str]:
    rows = [[cell[:WIDEST_CELL] for cell in row] for row in (block.columns, *block.rows)]
    widths = [max(len(row[index]) for row in rows) for index in range(len(block.columns))]
    for at, row in enumerate(rows):
        yield "  ".join(
            f"{cell:>{width}}" if right else f"{cell:<{width}}"
            for cell, width, right in zip(row, widths, block.numbers, strict=True)
        ).rstrip()
        if at == 0:
            yield "  ".join("-" * width for width in widths)
    if block.more:
        yield f"... and {block.more} more"


def _chart(block: Chart) -> Iterator[str]:
    most = max(abs(v) for series in block.series for v in series.values if v is not None) or 1
    width = max(len(label) for label in block.labels)
    for series in block.series:
        if series.name:
            yield f"{series.name}:"
        for label, value in zip(block.labels, series.values, strict=True):
            if value is None:
                yield f"{label:<{width}}"
                continue
            bar = "#" * round(abs(value) / most * BAR)
            yield f"{label:<{width}}  {bar} {block.before}{value:g}{block.after}"


def _flow(block: Flow) -> Iterator[str]:
    for edge in block.edges:
        label = f": {edge.text}" if edge.text else ""
        yield f"{block.nodes[edge.start].text} -> {block.nodes[edge.end].text}{label}"
    linked = {place for edge in block.edges for place in (edge.start, edge.end)}
    yield from (node.text for place, node in enumerate(block.nodes) if place not in linked)
