"""The short text a card is written in, and data drawn by its shape (domain/board)."""

import json

import pytest

from groot.domain.board.blocks import (
    BoardError,
    Chart,
    Code,
    Flow,
    Heading,
    Items,
    Rule,
    Sketch,
    Stats,
    Table,
    Text,
    Timeline,
)
from groot.domain.board.data import View, drawn, said, shown
from groot.domain.board.markup import parse
from groot.domain.board.plain import plain
from tests.conftest import IST


def fenced(info: str, *lines: str) -> str:
    return "\n".join([f"```{info}", *lines, "```"])


def test_markdown_becomes_blocks_in_order() -> None:
    # Arrange
    text = (
        "# Trip\n\nTwo **days**\nin Goa\n\n- [x] Book\n- [ ] Pack\n  - Shoes\n\n---\n\n> Go early"
    )

    # Act
    blocks = parse(text)

    # Assert
    assert blocks[0] == Heading(text="Trip", level=1)
    assert blocks[1] == Text(text="Two **days**\nin Goa")
    assert isinstance(blocks[2], Items)
    assert [(i.text, i.depth, i.done) for i in blocks[2].items] == [
        ("Book", 0, True),
        ("Pack", 0, False),
        ("Shoes", 1, None),
    ]
    assert blocks[3] == Rule()
    assert blocks[4] == Text(text="Go early", quote=True)


def test_table_knows_its_number_columns_and_evens_out_its_rows() -> None:
    # Arrange
    text = "| Item | Cost |\n|---|--:|\n| Tea | ₹20 |\n| Bun |\n| a \\| b | ₹1,200 | extra |"

    # Act
    (table,) = parse(text)

    # Assert
    assert isinstance(table, Table)
    assert table.columns == ("Item", "Cost")
    assert table.rows == (("Tea", "₹20"), ("Bun", ""), ("a | b", "₹1,200"))
    assert table.numbers == (False, True)


def test_a_picture_from_the_web_is_never_loaded() -> None:
    # Act
    blocks = parse("![the plan](https://example.com/track.png)")

    # Assert
    assert blocks == (Text(text="the plan"),)


def test_chart_has_its_series_named_by_the_first_row() -> None:
    # Arrange
    text = fenced("chart line", "Day | Tea | Coffee", "Mon | ₹3 | ₹5", "Tue | - | ₹1,000")

    # Act
    (chart,) = parse(text)

    # Assert
    assert isinstance(chart, Chart)
    assert (chart.style, chart.labels, chart.before) == ("line", ("Mon", "Tue"), "₹")
    assert [(s.name, s.values) for s in chart.series] == [
        ("Tea", (3.0, None)),
        ("Coffee", (5.0, 1000.0)),
    ]


def test_chart_row_that_ends_with_a_bar_leaves_a_gap() -> None:
    # Arrange
    text = fenced("chart line", "Month | Rain | Sun", "Jan | 12 | 30", "Feb | 22 |")

    # Act
    (chart,) = parse(text)

    # Assert
    assert isinstance(chart, Chart)
    assert [series.values for series in chart.series] == [(12.0, 22.0), (30.0, None)]


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (fenced("chart donut", "A | 1"), "use bar, line, area, pie"),
        (fenced("chart bar", "A | 1", "B | many"), "line 3: 'many' is not a number"),
        (fenced("chart pie", "A | 1 | 2"), "a pie has one number"),
        (fenced("stats", "Sales"), "line 2: write it as `label | value`"),
        (fenced("timeline", "09:00"), "line 2: write it as `when | what`"),
        (fenced("flow", "A ->"), "line 2: write it as `A -> B`"),
        (fenced("sketch 100x60", "star 1 2 3"), "line 2: no shape 'star'"),
        (fenced("sketch 100x60", "box 1 2 3"), "box [colour] x y width height"),
        (fenced("sketch big", "box 1 2 3 4"), "sketch 100x60"),
        (fenced("stats"), "the stats block is empty"),
    ],
)
def test_what_cannot_be_drawn_says_where_and_how(text: str, why: str) -> None:
    # Act
    with pytest.raises(BoardError) as refused:
        parse(text)

    # Assert
    assert why in str(refused.value)


def test_what_cannot_be_drawn_is_shown_as_written_when_nobody_can_fix_it() -> None:
    # Act
    blocks = parse("Before\n\n" + fenced("chart bar", "not a chart") + "\n\nAfter", strict=False)

    # Assert
    assert blocks == (Text(text="Before"), Code(text="not a chart"), Text(text="After"))


def test_flow_is_laid_out_in_layers_even_with_a_loop() -> None:
    # Arrange
    text = fenced("flow", "Ask -> Loop -> Model: reads", "Loop -> Tools", "Tools -> Loop: result")

    # Act
    (flow,) = parse(text)

    # Assert
    assert isinstance(flow, Flow)
    assert [(n.text, n.layer) for n in flow.nodes] == [
        ("Ask", 0),
        ("Loop", 1),
        ("Model", 2),
        ("Tools", 2),
    ]
    assert len({(n.layer, n.slot) for n in flow.nodes}) == 4
    assert [(e.start, e.end, e.text) for e in flow.edges] == [
        (0, 1, ""),
        (1, 2, "reads"),
        (1, 3, ""),
        (3, 1, "result"),
    ]


def test_sketch_reads_shapes_colours_and_words() -> None:
    # Arrange
    text = fenced(
        "sketch 80x40",
        "box green 5 5 30 20 The service",
        "circle 60 20 8",
        "arrow 35 15 52 20 3 calls",
        "text gray 5 38 below",
    )

    # Act
    (sketch,) = parse(text)

    # Assert
    assert isinstance(sketch, Sketch)
    assert (sketch.width, sketch.height) == (80, 40)
    assert [(s.form, s.ink, s.at, s.text) for s in sketch.shapes] == [
        ("box", "green", (5, 5, 30, 20), "The service"),
        ("circle", "ink", (60, 20, 8), ""),
        ("arrow", "ink", (35, 15, 52, 20), "3 calls"),
        ("text", "gray", (5, 38), "below"),
    ]


def test_stats_and_timeline_keep_their_notes() -> None:
    # Act
    stats, timeline = parse(
        fenced("stats", "Sales | ₹4.2L | +12%") + "\n" + fenced("timeline", "09:30 | Standup | R4")
    )

    # Assert
    assert isinstance(stats, Stats)
    assert stats.items[0].model_dump() == {"label": "Sales", "value": "₹4.2L", "note": "+12%"}
    assert isinstance(timeline, Timeline)
    assert timeline.items[0].model_dump() == {"when": "09:30", "what": "Standup", "note": "R4"}


# Data drawn by its shape


def test_the_one_list_in_a_result_becomes_a_table_without_its_ids() -> None:
    # Arrange
    content = json.dumps(
        {
            "count": 1,
            "todos": [
                {"id": "a1", "text": "Call Ariel", "due_at": "2026-07-23T18:00:00+05:30"},
                {"id": "a2", "text": "Send deck", "due_at": None},
            ],
        }
    )

    # Act
    (table,) = drawn(content, tz=IST)

    # Assert
    assert isinstance(table, Table)
    assert table.columns == ("Text", "Due at")
    assert table.rows == (("Call Ariel", "Thu 23 Jul, 18:00"), ("Send deck", ""))


def test_rows_become_a_chart_of_the_fields_named() -> None:
    # Arrange
    content = json.dumps(
        [{"day": "Mon", "rain": 3, "wind": 9}, {"day": "Tue", "rain": 1, "wind": 4}]
    )

    # Act
    (chart,) = drawn(content, view="bar", fields=["day", "rain"])

    # Assert
    assert isinstance(chart, Chart)
    assert chart.labels == ("Mon", "Tue")
    assert [(s.name, s.values) for s in chart.series] == [("Rain", (3.0, 1.0))]


def test_one_short_record_stands_as_values() -> None:
    # Act
    (stats,) = drawn('{"id": "x1", "temperature": 31, "unread": 0, "rain": false, "note": ""}')

    # Assert
    assert isinstance(stats, Stats)
    assert [(s.label, s.value) for s in stats.items] == [
        ("Temperature", "31"),
        ("Unread", "0"),
        ("Rain", "No"),
    ]


def test_text_from_a_tool_can_hold_drawings_of_its_own() -> None:
    # Act
    blocks = drawn("Prices\n\n" + fenced("chart bar", "Gold | 3", "Silver | 1"))

    # Assert
    assert [block.kind for block in blocks] == ["text", "chart"]


@pytest.mark.parametrize(
    ("content", "view", "fields", "why"),
    [
        ('[{"a": 1}]', "table", ["b"], "no field b. It has: a"),
        ('[{"a": "x"}]', "bar", [], "no numbers to chart. It has: a"),
        ('"only words"', "line", [], "leave view out"),
    ],
)
def test_a_view_the_data_cannot_have_says_what_it_has(
    content: str, view: View, fields: list[str], why: str
) -> None:
    # Act & Assert
    with pytest.raises(BoardError, match=why):
        drawn(content, view=view, fields=fields)


def test_the_model_hears_what_was_drawn_and_none_of_it() -> None:
    # Arrange
    blocks = drawn('[{"subject": "Secret merger", "from": "Ariel"}]')

    # Act
    told = said(blocks)

    # Assert
    assert told == "1 row (Subject, From)"


def test_a_result_that_was_cut_short_is_drawn_as_far_as_it_goes() -> None:
    # Arrange
    whole = json.dumps({"rows": [{"name": f"n{i}", "size": i} for i in range(50)]})

    # Act
    blocks = shown(whole[:200] + "… [900 more characters]")

    # Assert
    assert isinstance(blocks[0], Table)
    assert blocks[0].rows[0] == ("n0", "0")
    assert 3 < len(blocks[0].rows) < 50
    assert blocks[1] == Text(text="The rest was not kept.")


def test_text_that_only_starts_like_json_stays_text() -> None:
    # Act
    blocks = shown("[quiet] Playing it.")

    # Assert
    assert blocks == (Text(text="[quiet] Playing it."),)


def test_every_kind_of_block_can_be_printed_in_a_terminal() -> None:
    # Arrange
    text = "\n\n".join(
        [
            "# Title",
            "> quoted",
            "1. one\n- [x] two",
            "| A | B |\n|--|--|\n| x | 10 |",
            "```py\nprint(1)\n```",
            "---",
            fenced("stats", "Sales | 4 | up"),
            fenced("chart bar", "Mon | 3", "Tue | 6"),
            fenced("timeline", "09:30 | Standup | R4"),
            fenced("flow", "A -> B: reads", "C"),
            fenced("sketch", "box 1 1 5 5 Here"),
        ]
    )

    # Act
    printed = plain(parse(text)).split("\n")

    # Assert
    for line in (
        "TITLE",
        "> quoted",
        "1. one",
        "- [x] two",
        "x  10",
        "    print(1)",
        "Sales: 4  up",
        "Mon  ############ 3",
        "09:30  Standup  (R4)",
        "A -> B: reads",
        "C",
        "[a sketch: Here]",
    ):
        assert line in printed
