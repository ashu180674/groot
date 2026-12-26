"""The calendar data the rules layer works with.

Deliberately narrow: descriptions, attachments, conference codes and links are
never carried, so they can never reach the model.
"""

from datetime import date, datetime, time
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel


class Attendee(BaseModel):
    email: str
    name: str | None = None
    response: str | None = None
    organizer: bool = False
    is_me: bool = False

    def label(self) -> str:
        return f"{self.name} <{self.email}>" if self.name else self.email


class CalendarEvent(BaseModel):
    id: str
    title: str
    start: datetime | date  # datetime is aware, in the user's zone; date means all-day
    end: datetime | date
    status: str = "confirmed"
    location: str | None = None
    attendees: list[Attendee] = []
    calendar: str | None = None  # which of your calendars it is on, when there are several

    @property
    def all_day(self) -> bool:
        return not isinstance(self.start, datetime)

    @property
    def my_response(self) -> str | None:
        return next((a.response for a in self.attendees if a.is_me), None)

    def bounds(self, tz: ZoneInfo) -> tuple[datetime, datetime]:
        return _as_datetime(self.start, tz), _as_datetime(self.end, tz)

    def overlaps(self, start: datetime, end: datetime, tz: ZoneInfo) -> bool:
        event_start, event_end = self.bounds(tz)
        return event_start < end and event_end > start

    def for_model(self) -> dict[str, Any]:
        """The shape the model sees."""
        if isinstance(self.start, datetime) and isinstance(self.end, datetime):
            when = f"{self.start:%a %d %b %Y, %H:%M}-{self.end:%H:%M}"
            if self.end.date() != self.start.date():
                when = f"{self.start:%a %d %b %Y, %H:%M} - {self.end:%a %d %b %Y, %H:%M}"
        else:
            when = f"{self.start:%a %d %b %Y}, all day"
        summary: dict[str, Any] = {"title": self.title, "when": when}
        if self.location:
            summary["location"] = self.location
        if self.attendees:
            summary["attendees"] = [a.label() for a in self.attendees if not a.is_me]
        if self.my_response:
            summary["my_response"] = self.my_response
        return summary


class CalendarSource(Protocol):
    """Where calendar events come from. Times are aware datetimes in the user's zone."""

    async def list_events(
        self, start: datetime, end: datetime, query: str | None = None
    ) -> list[CalendarEvent]: ...


class CalendarWriter(Protocol):
    """Changes to events on your own calendars, run only after you confirm each."""

    @property
    def calendars(self) -> list[str]:
        """The calendars that may be changed; new events go on the first."""
        ...

    async def create_event(
        self,
        calendar: str,
        title: str,
        start: datetime,
        end: datetime,
        *,
        location: str | None,
        attendees: list[str],
    ) -> CalendarEvent: ...

    async def get_event(self, calendar: str, event_id: str) -> CalendarEvent: ...

    async def update_event(
        self,
        calendar: str,
        event_id: str,
        *,
        title: str | None,
        start: datetime | None,
        end: datetime | None,
        location: str | None,
    ) -> CalendarEvent: ...

    async def delete_event(self, calendar: str, event_id: str) -> None: ...


class HoldCalendar(Protocol):
    """The assistant-owned calendar where holds are written."""

    async def create_hold(self, title: str, start: datetime, end: datetime) -> CalendarEvent: ...

    async def get_hold(self, event_id: str) -> CalendarEvent:
        """Raises ToolError when the event is not a hold Groot created."""
        ...

    async def delete_hold(self, event_id: str) -> None: ...

    async def list_holds(self, start: datetime, end: datetime) -> list[CalendarEvent]: ...


HOLD_MARKER = "Created by Groot as a hold."
HOLD_PREFIX = "Hold: "


def _as_datetime(value: datetime | date, tz: ZoneInfo) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.combine(value, time.min, tzinfo=tz)
