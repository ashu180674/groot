import json
from datetime import date

import pytest

from groot.agent.values import from_json, to_json, to_text
from groot.errors import ToolError

LIMIT = 1000


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ({"a": [1, 2.5, None, True], "b": "é"}, '{"a": [1, 2.5, null, true], "b": "é"}'),
        ({(1, 2): 3, 4: 5}, '{"[1, 2]": 3, "4": 5}'),
        ({date(2026, 1, 2): (1,)}, '{"\\"2026-01-02\\"": [1]}'),
        ([b"raw", {1}, date(2026, 1, 2)], '["raw", [1], "2026-01-02"]'),
        ("cut \ud83d here", '"cut ? here"'),
    ],
)
def test_a_value_is_written_as_json(value: object, text: str) -> None:
    # Act
    got = to_json(value, LIMIT)

    # Assert
    assert got == text


def test_text_is_handed_over_as_it_is() -> None:
    # Act
    got = to_text('5 "open" bugs', LIMIT)

    # Assert
    assert got == '5 "open" bugs'


def test_a_value_that_would_grow_without_end_is_given_up_on() -> None:
    # Arrange
    many: object = "x" * 100
    for _ in range(60):
        many = [many, many]

    # Act
    got = to_json(many, LIMIT)

    # Assert
    assert LIMIT < len(got) < 2 * LIMIT


@pytest.mark.parametrize(
    ("value", "why"),
    [
        ([10**5000], "too long to write"),
        (object(), "can't leave the code"),
        ("<coroutine external_future(0)>", "not awaited"),
        (["<coroutine external_future(3)>"], "not awaited"),
    ],
)
def test_what_json_cannot_hold_is_said_plainly(value: object, why: str) -> None:
    # Act & Assert
    with pytest.raises(ToolError, match=why):
        to_json(value, LIMIT)


def test_a_value_inside_itself_is_refused() -> None:
    # Arrange
    loop: list[object] = []
    loop.append(loop)

    # Act & Assert
    with pytest.raises(ToolError, match="deep"):
        to_json(loop, LIMIT)


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ('{"a": 1}', {"a": 1}),
        ("not json", "not json"),
        (r'{"a": "\ud83d"}', {"a": "?"}),
        (r'{"a": "\ud83d\ude00"}', {"a": "😀"}),
        ("[" * 200_000, "[" * 200_000),
    ],
)
def test_a_result_is_read_as_json_when_it_is(text: str, value: object) -> None:
    # Act
    got = from_json(text)

    # Assert
    assert got == value


def test_a_warning_quoted_in_a_text_is_not_a_forgotten_await() -> None:
    # Arrange
    title = "RuntimeWarning: <coroutine external_future(0)> was never awaited"

    # Act
    got = to_json({"title": title}, LIMIT)

    # Assert
    assert json.loads(got) == {"title": title}
