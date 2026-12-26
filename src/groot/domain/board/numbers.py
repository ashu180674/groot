"""Numbers as people write them: "₹4,20,000", "12.5%", "-3 kg"."""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from groot.domain.board.blocks import BoardError

# A minus sign is a hyphen as typed, and U+2212 as typeset.
_NUMBER = re.compile(
    r"(?P<sign>[-+\u2212]?)\s*(?P<before>[^\d\s.,+\u2212-]{0,4})\s*(?P<minus>[-\u2212]?)"
    r"(?P<digits>\d[\d,]*(?:\.\d+)?|\.\d+)\s*(?P<after>[^\d\s][^\d]{0,11})?"
)
_NOTHING = frozenset({"", "-", "\u2013", "\u2014", "n/a", "none"})


@dataclass(frozen=True)
class Number:
    value: float
    before: str = ""
    after: str = ""


def number(text: str) -> Number | None:
    """`text` as a number with what is written around it; None when it isn't one."""
    found = _NUMBER.fullmatch(text.strip())
    if found is None:
        return None
    value = float(found["digits"].replace(",", ""))
    if found["minus"] or found["sign"] not in ("", "+"):
        value = -value
    return Number(value, found["before"], (found["after"] or "").strip())


def is_nothing(text: str) -> bool:
    return text.strip().lower() in _NOTHING


def one_unit(numbers: Iterable[Number]) -> tuple[str, str]:
    """What is written around all of them. Raises BoardError when that differs: side by
    side, 900k and 2M would be drawn as if 900 were more. A zero needs no unit."""
    counted = [number for number in numbers if number.value]
    units = {(number.before, number.after) for number in counted}
    if len(units) > 1:
        found = ", ".join(sorted(f"{before}1{after}" for before, after in units))
        raise BoardError(f"write every number in the same unit (found {found})")
    return next(iter(units), ("", ""))
