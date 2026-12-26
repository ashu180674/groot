"""What is due soon or already late, from the notebook and the to-do list.

The heads-up job tells it ahead of time and the briefing lists it, under the
same keys, so neither repeats the other. A key holds ids and a date, never text.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from groot.core.jobs.base import local_iso
from groot.errors import GrootError
from groot.tools.hub import ToolHub

log = logging.getLogger(__name__)

ITEMS_TOOL = "workspace__find"
TODOS_TOOL = "todos__dated_todos"
_PAGE = 25
# A deadline noted down this shortly before it needs no reminding ahead of it.
_LEAD = timedelta(days=1)


@dataclass(frozen=True)
class Deadline:
    ref: str
    text: str
    due: datetime  # midnight at the start of the day when only a date was given
    timed: bool
    noted: datetime
    # Its own list says so when it comes due (a to-do's nudge).
    nudges: bool

    def key(self, now: datetime) -> str:
        phase = "late" if self.late(now) else "soon"
        return f"{self.ref}:{self.due:%Y-%m-%dT%H:%M}:{phase}"

    def late(self, now: datetime) -> bool:
        return self.due.date() < now.date()

    def worth_telling(self, now: datetime) -> bool:
        """Whether to say so unasked: not when you only just wrote it down, nor
        when its own list has spoken up already."""
        if self.nudges and self.due <= now:
            return False
        if self.noted.astimezone(now.tzinfo).date() >= now.date():
            return False
        return self.late(now) or self.due - self.noted >= _LEAD

    def line(self, now: datetime) -> str:
        if self.late(now):
            return f"Overdue since {self.due:%a %d %b}: {self.text}"
        day = "today" if self.due.date() == now.date() else "tomorrow"
        return f"Due {day}{f' {self.due:%H:%M}' if self.timed else ''}: {self.text}"


async def deadlines(hub: ToolHub, now: datetime, tools: list[str]) -> list[Deadline]:
    """Everything open that is late or due by the end of tomorrow, soonest first.
    The tools it read are added to `tools`; one that fails is left out."""
    found: list[Deadline] = []
    readers: tuple[tuple[str, Callable[[ToolHub, datetime], Awaitable[list[Deadline]]]], ...] = (
        (ITEMS_TOOL, _items),
        (TODOS_TOOL, _todos),
    )
    for tool, read in readers:
        if hub.lookup(tool) is None:
            continue
        tools.append(tool)
        try:
            found += await read(hub, now)
        except GrootError as exc:
            log.warning("deadlines: %s failed (%s)", tool, type(exc).__name__)
    return sorted(found, key=lambda deadline: deadline.due)


async def _items(hub: ToolHub, now: datetime) -> list[Deadline]:
    until = (now + timedelta(days=1)).date()
    found: list[Deadline] = []
    offset: int | None = 0
    while offset is not None:
        page = await hub.read_json(
            ITEMS_TOOL,
            {"view": "open", "due_to": until.isoformat(), "limit": _PAGE, "offset": offset},
        )
        found += [
            Deadline(
                ref=f"item:{entry['id']}",
                text=entry["title"],
                due=datetime.combine(date.fromisoformat(entry["due"]), time(), now.tzinfo),
                timed=False,
                noted=datetime.fromisoformat(entry["created"]),
                nudges=False,
            )
            for entry in page["entries"]
        ]
        offset = page.get("next_offset")
    return found


async def _todos(hub: ToolHub, now: datetime) -> list[Deadline]:
    midnight = datetime.combine(now.date() + timedelta(days=2), time(), now.tzinfo)
    data = await hub.call_internal_json(TODOS_TOOL, {"before": local_iso(midnight)})
    return [
        Deadline(
            ref=f"todo:{todo['id']}",
            text=todo["text"],
            due=datetime.fromisoformat(todo["due"]).astimezone(now.tzinfo),
            timed=True,
            noted=datetime.fromisoformat(todo["added"]),
            nudges=True,
        )
        for todo in data["todos"]
    ]
