"""What a card on the board is made of: plain data, which the client only draws.

Nothing here can run, load anything from the web or reach outside its card, whoever
wrote the words in it. A new kind of drawing is a model here, a way to write it in
markup.py, and a view in the helper (clients/macos/Sources/BoardBlocks.swift).
"""

from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict

from groot.errors import GrootError

ChartStyle = Literal["bar", "line", "area", "pie"]
Form = Literal["box", "circle", "line", "arrow", "text"]
Ink = Literal["ink", "green", "yellow", "red", "blue", "gray"]
CHART_STYLES: tuple[ChartStyle, ...] = get_args(ChartStyle)
FORMS: tuple[Form, ...] = get_args(Form)
INKS: tuple[Ink, ...] = get_args(Ink)

MAX_ROWS = 200
MAX_COLUMNS = 10
MAX_POINTS = 200
MAX_SERIES = 6
MAX_SLICES = 12
MAX_NODES = 40
MAX_EDGES = 80
MAX_SHAPES = 200


class BoardError(GrootError):
    """Something can't be drawn as it is written. The message says which line, and how."""


class _Part(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Heading(_Part):
    kind: Literal["heading"] = "heading"
    text: str
    level: int


class Text(_Part):
    """A paragraph, with markdown's own emphasis, code and links left in."""

    kind: Literal["text"] = "text"
    text: str
    quote: bool = False


class Item(_Part):
    text: str
    depth: int = 0
    # Whether a box is ticked; None: it has no box.
    done: bool | None = None
    number: int | None = None


class Items(_Part):
    kind: Literal["list"] = "list"
    items: tuple[Item, ...]


class Table(_Part):
    kind: Literal["table"] = "table"
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    # Which columns hold only numbers, to be set to the right.
    numbers: tuple[bool, ...]
    # Rows there were no room for.
    more: int = 0


class Code(_Part):
    kind: Literal["code"] = "code"
    text: str
    language: str = ""


class Rule(_Part):
    kind: Literal["rule"] = "rule"


class Stat(_Part):
    label: str
    value: str
    note: str = ""


class Stats(_Part):
    kind: Literal["stats"] = "stats"
    items: tuple[Stat, ...]


class Series(_Part):
    name: str
    # None: nothing is known there.
    values: tuple[float | None, ...]


class Chart(_Part):
    kind: Literal["chart"] = "chart"
    style: ChartStyle
    labels: tuple[str, ...]
    series: tuple[Series, ...]
    # Written before and after each number: "₹", "%".
    before: str = ""
    after: str = ""


class Moment(_Part):
    when: str
    what: str
    note: str = ""


class Timeline(_Part):
    kind: Literal["timeline"] = "timeline"
    items: tuple[Moment, ...]


class Node(_Part):
    text: str
    # Where it stands: how many steps from the start, and which one in that layer.
    layer: int
    slot: int


class Edge(_Part):
    # By their places in `nodes`.
    start: int
    end: int
    text: str = ""


class Flow(_Part):
    kind: Literal["flow"] = "flow"
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]


class Shape(_Part):
    form: Form
    ink: Ink = "ink"
    # box: x y width height. circle: x y radius. text: x y. line, arrow: x y x y ...
    at: tuple[float, ...]
    text: str = ""


class Sketch(_Part):
    kind: Literal["sketch"] = "sketch"
    width: float
    height: float
    shapes: tuple[Shape, ...]


Block = Heading | Text | Items | Table | Code | Rule | Stats | Chart | Timeline | Flow | Sketch
