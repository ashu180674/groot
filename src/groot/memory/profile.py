"""Memory you own: profile.md, written by you and loaded into the system prompt.

Nothing read from mail or calendar is ever written here. Additions come only
from your own words, through the memory server, under the "Learned" heading.
"""

import re
from pathlib import Path

LEARNED_HEADING = "## Learned"

PROFILE_TEMPLATE = """\
# Profile

Facts the assistant should always know. You write and edit this file; the
assistant never changes it on its own.

## About me
- Name:
- Usual working hours:

## People
<!-- - Ariel: my manager -->

## Preferences
<!-- - Keep answers to two or three lines. -->
"""


def load_profile(path: Path) -> str:
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        return ""


def hand_written(profile: str) -> str:
    """The profile without what Groot learned."""
    return profile.partition(f"\n{LEARNED_HEADING}")[0].strip()


SAVED = re.compile(r"\s*\((asked|learned|added) (\d{4}-\d{2}-\d{2})\)$")


def learned_lines(lines: list[str]) -> list[int]:
    """Indexes of the fact lines in the Learned section, up to the next heading."""
    start = next((i for i, line in enumerate(lines) if is_learned_heading(line)), None)
    if start is None:
        return []
    found: list[int] = []
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("#"):
            break
        if lines[index].startswith("- "):
            found.append(index)
    return found


def is_learned_heading(line: str) -> bool:
    # Profiles from before facts saved themselves say "## Learned (approved by you)".
    return line.startswith(LEARNED_HEADING)


def fact_of(line: str) -> str:
    return SAVED.sub("", line.removeprefix("- ")).strip()
