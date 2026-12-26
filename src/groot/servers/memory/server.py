"""The memory server: the only way the assistant can change profile.md.

Facts the user states about themselves are saved straight away (private_write)
and the answer says what was noted. The registry marks the server asked_only,
so once a run has read mail, invites or the screen a change runs only if the
user asked for it in their own words, and waits for their yes otherwise: nothing
other people wrote can become memory by itself. Only the "Learned" section is
ever changed; what the user wrote by hand is never touched. Each fact there ends
with when it was saved and how: `asked` (the user said to remember it) or
`learned` (picked up from what they said, by Groot's own job through `learn`).
"""

import difflib
import hashlib
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from groot.domain.text import strip_links
from groot.memory.profile import LEARNED_HEADING, SAVED, fact_of, is_learned_heading, learned_lines
from groot.servers.local import LocalServer

FACT_LIMIT = 300
MAX_FACTS = 200
# How alike a request to forget must be to a learned fact to remove it.
MATCH_THRESHOLD = 0.6
How = Literal["asked", "learned"]


def build_server(profile_path: Path) -> MCPServer:
    server = LocalServer("memory", instructions="Facts the user told you, in profile.md.")

    @server.tool()
    def remember(fact: str) -> dict[str, str]:
        """Save one durable fact the user told you about themselves. Runs straight away.

        Use for facts from the user's own message, such as "Ariel is my
        manager" or "I prefer meetings after 11". Never for one-off details, nor
        for something you read unless they ask you to save it. Tell the user
        "Noted: <fact>".
        """
        return save(fact, "asked")

    @server.tool()
    def learn(fact: str) -> dict[str, str]:
        """Internal: save one fact picked up from what the user said."""
        return save(fact, "learned")

    def save(fact: str, how: How) -> dict[str, str]:
        clean = _clean(fact)
        known = learned_facts(profile_path)
        if any(clean.casefold() == k.casefold() for k in known):
            return {"already_remembered": clean, "id": fact_id(clean)}
        if len(known) >= MAX_FACTS:
            raise ToolError(
                f"memory holds at most {MAX_FACTS} learned facts; ask the user which to forget"
            )
        append_fact(profile_path, clean, date.today(), how=how)
        return {"noted": clean, "id": fact_id(clean)}

    @server.tool()
    def forget(fact: str) -> dict[str, str]:
        """Forget a fact Groot learned, given in the user's words. Runs straight away."""
        removed = remove_fact(profile_path, fact)
        return {"forgot": removed, "id": fact_id(removed)}

    @server.tool()
    def revise(
        facts: Annotated[list[str], Field(min_length=1, max_length=20)], fact: str
    ) -> dict[str, str]:
        """Correct a fact Groot learned, or merge several into one. Runs straight away.

        `facts` are the ones to replace, as they are written under Learned, and
        `fact` is what takes their place. Use it instead of remember and forget
        whenever the user wants facts merged, updated or reworded.
        """
        clean = _clean(fact)
        revise_facts(profile_path, facts, clean, date.today())
        return {"noted": clean, "id": fact_id(clean)}

    @server.tool()
    def list_memories() -> dict[str, Any]:
        """List the facts Groot has learned about the user, with `since` when and `how`.

        `asked`: the user said to remember it. `learned`: picked up from what they
        said. Neither: an older fact, or one they wrote themselves.
        """
        return {"facts": [_shown(line) for line in _learned(profile_path)]}

    return server


def _clean(fact: str) -> str:
    clean = strip_links(" ".join(fact.split()))
    if not clean:
        raise ToolError("fact must not be empty")
    if len(clean) > FACT_LIMIT:
        raise ToolError(f"a fact may be at most {FACT_LIMIT} characters")
    return clean


def fact_id(fact: str) -> str:
    """A short, stable id for a fact, so history can point at it without keeping its text."""
    return hashlib.sha256(fact.casefold().encode()).hexdigest()[:10]


def append_fact(path: Path, fact: str, today: date, *, how: How = "asked") -> None:
    text = path.read_text() if path.exists() else "# Profile\n"
    if not any(is_learned_heading(line) for line in text.splitlines()):
        text = text.rstrip() + f"\n\n{LEARNED_HEADING}\n"
    path.write_text(f"{text.rstrip()}\n{_line(fact, how, today)}\n")


def _line(fact: str, how: How, today: date) -> str:
    return f"- {fact} ({how} {today.isoformat()})"


def learned_facts(path: Path) -> list[str]:
    """The facts under the Learned heading, without their dates."""
    return [fact_of(line) for line in _learned(path)]


def _learned(path: Path) -> list[str]:
    lines = path.read_text().splitlines() if path.exists() else []
    return [lines[i] for i in learned_lines(lines)]


def _shown(line: str) -> dict[str, str]:
    fact = fact_of(line)
    shown = {"id": fact_id(fact), "fact": fact}
    if saved := SAVED.search(line):
        how, since = saved.groups()
        shown["since"] = since
        if how != "added":
            shown["how"] = how
    return shown


def remove_fact(path: Path, fact: str) -> str:
    """Remove the learned fact most like `fact` and return it."""
    lines = path.read_text().splitlines() if path.exists() else []
    removed = fact_of(lines.pop(_closest(lines, fact, learned_lines(lines))))
    path.write_text("\n".join(lines) + "\n")
    return removed


def revise_facts(path: Path, facts: Sequence[str], fact: str, today: date) -> None:
    """Put `fact` in place of the learned facts most like `facts`, all or nothing."""
    lines = path.read_text().splitlines() if path.exists() else []
    left = learned_lines(lines)
    for old in facts:
        left.remove(_closest(lines, old, left))
    replaced = sorted(set(learned_lines(lines)) - set(left))
    known = any(fact_of(lines[index]).casefold() == fact.casefold() for index in left)
    lines[replaced[0]] = _line(fact, "asked", today)
    for index in reversed(replaced if known else replaced[1:]):
        del lines[index]
    path.write_text("\n".join(lines) + "\n")


def _closest(lines: list[str], fact: str, among: Sequence[int]) -> int:
    """Which of the lines `among` holds the learned fact most like `fact`."""
    wanted = " ".join(fact.split()).casefold()
    best = max(
        (
            (difflib.SequenceMatcher(None, wanted, fact_of(lines[i]).casefold()).ratio(), i)
            for i in among
        ),
        default=None,
    )
    if best is None or best[0] < MATCH_THRESHOLD:
        raise ToolError(f"no remembered fact like {fact!r}")
    return best[1]
