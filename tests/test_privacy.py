from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from groot.config import Settings
from groot.core.privacy import Kept, Privacy
from groot.core.workspaces import Workspaces
from groot.servers.improve.analysis import report_problem
from groot.servers.memory.server import build_server as build_memory_server
from groot.servers.todos.server import build_server as build_todos_server
from groot.servers.todos.store import TodoStore
from groot.storage.improvements import ImprovementStore
from groot.storage.journal import Journal
from groot.storage.trace import NO_TRACE, Trace, TraceLog, trace_extent
from groot.tools.hub import ToolHub
from tests.conftest import IST, shipped_spec

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=IST)
SECRET = "xylophone"


@pytest.fixture
def journal(settings: Settings) -> Iterator[Journal]:
    journal = Journal(settings.journal_path)
    journal.add(NOW - timedelta(days=2), f"where is my {SECRET}", "In the attic.", tainted=False)
    journal.add(NOW, "thanks", "Any time.", tainted=False)
    yield journal
    journal.close()


@pytest.fixture
def trace(settings: Settings) -> Iterator[TraceLog]:
    trace = TraceLog(settings.trace_db_path)
    trace.begin("one", client="cli", kind="question", text=f"where is my {SECRET}")
    trace.step("one", "tool", "memory__remember", detail={"arguments": SECRET})
    yield trace
    trace.close()


class Asked:
    """Counts how often the running conversation was forgotten."""

    def __init__(self) -> None:
        self.forgotten = 0

    def __call__(self) -> None:
        self.forgotten += 1


def files_in(settings: Settings, hub: ToolHub) -> Workspaces:
    return Workspaces(hub, settings.workspace_files)


async def listed(
    settings: Settings, journal: Journal | None = None, trace: Trace = NO_TRACE
) -> dict[str, Kept]:
    server = build_memory_server(settings.profile_path)
    async with ToolHub([(shipped_spec("memory"), server)]) as hub:
        privacy = Privacy(settings, hub, files_in(settings, hub), journal, trace, Asked())
        return {kept.id: kept for kept in await privacy.listing()}


def privacy_for(
    settings: Settings, journal: Journal | None, trace: Trace, forget: Asked
) -> Privacy:
    # Deleting never asks the memory server anything.
    hub = ToolHub([])
    return Privacy(settings, hub, files_in(settings, hub), journal, trace, forget)


def on_disk(path: Path) -> bytes:
    return b"".join(file.read_bytes() for file in path.parent.glob(f"{path.name}*"))


async def test_lists_counts_and_ages_but_never_what_was_said(
    settings: Settings, journal: Journal
) -> None:
    # Act
    found = await listed(settings, journal)

    # Assert
    assert (found["journal"].count, found["journal"].oldest) == (2, "2026-12-24")
    assert found["memory"].count == 0
    assert SECRET not in str(found)


async def test_conversations_never_outlive_the_mail_they_may_repeat(
    settings: Settings, journal: Journal
) -> None:
    # Arrange
    settings.journal_days = 30
    settings.retention_days = 5

    # Act
    found = await listed(settings, journal)

    # Assert
    assert found["journal"].kept_for == "5 days, then deleted."


async def test_a_timeline_left_from_before_it_was_turned_off_is_shown(
    settings: Settings, trace: TraceLog
) -> None:
    # Arrange
    trace.close()
    settings.trace_enabled = False

    # Act
    found = await listed(settings)

    # Assert
    assert found["trace"].count == 1
    assert "older ones stay" in found["trace"].kept_for
    assert found["trace"].deleting


async def test_deleting_conversations_leaves_no_word_on_disk(
    settings: Settings, journal: Journal
) -> None:
    # Arrange
    forget = Asked()
    privacy = privacy_for(settings, journal, NO_TRACE, forget)

    # Act
    await privacy.delete("journal")

    # Assert
    assert journal.extent() == (0, None)
    assert journal.search(SECRET) == []
    assert SECRET.encode() not in on_disk(settings.journal_path)
    assert forget.forgotten == 1


async def test_deleting_the_timeline_leaves_no_word_on_disk(
    settings: Settings, trace: TraceLog
) -> None:
    # Arrange
    privacy = privacy_for(settings, None, trace, Asked())

    # Act
    await privacy.delete("trace")

    # Assert
    assert trace_extent(settings.trace_db_path) == (0, None)
    assert SECRET.encode() not in on_disk(settings.trace_db_path)


async def test_steps_of_a_request_deleted_while_it_ran_are_not_kept(
    settings: Settings, trace: TraceLog
) -> None:
    # Arrange
    await privacy_for(settings, None, trace, Asked()).delete("trace")

    # Act
    trace.step("one", "tool", "memory__recall", detail={"arguments": SECRET})
    trace.close()

    # Assert
    assert SECRET.encode() not in on_disk(settings.trace_db_path)


async def test_a_timeline_that_is_off_is_deleted_with_its_file(
    settings: Settings, trace: TraceLog
) -> None:
    # Arrange
    trace.close()
    settings.trace_enabled = False

    # Act
    await privacy_for(settings, None, NO_TRACE, Asked()).delete("trace")

    # Assert
    assert not settings.trace_db_path.exists()


async def test_the_journal_can_be_used_after_it_was_cleared(journal: Journal) -> None:
    # Arrange
    journal.clear()

    # Act
    journal.add(NOW, "the piano arrived", "Good.", tainted=False)

    # Assert
    assert [entry.said for entry in journal.search("piano")] == ["the piano arrived"]


async def test_what_is_kept_is_listed_with_its_servers_off(
    settings: Settings, journal: Journal
) -> None:
    # Act
    found = {
        kept.id: kept for kept in await privacy_for(settings, journal, NO_TRACE, Asked()).listing()
    }

    # Assert
    unknown = ["memory", "todos", "reminders", "made_tools", "workspace"]
    assert [found[name].count for name in unknown] == [None] * 5
    assert found["journal"].count == 2


async def test_problems_the_user_reported_are_listed_but_never_shown(
    settings: Settings, journal: Journal
) -> None:
    # Arrange
    store = ImprovementStore(settings.improve_path)
    report_problem(store, "bug", f"it lost my {SECRET}", "", NOW)

    # Act
    listing = await privacy_for(settings, journal, NO_TRACE, Asked()).listing()

    # Assert
    (kept,) = [kept for kept in listing if kept.id == "improve"]
    assert kept.where == str(settings.improve_path)
    assert SECRET not in str(listing)


async def test_to_dos_are_counted_but_never_shown(settings: Settings) -> None:
    # Arrange
    store = TodoStore(settings.todos_path)
    server = build_todos_server(store, tz=IST, retention=timedelta(days=30))
    async with ToolHub([(shipped_spec("todos"), server)]) as hub:
        await hub.call_user_json("todos__add_todo", {"text": f"find the {SECRET}"})
        privacy = Privacy(settings, hub, files_in(settings, hub), None, NO_TRACE, Asked())

        # Act
        found = {kept.id: kept for kept in await privacy.listing()}

    # Assert
    assert found["todos"].count == 1
    assert SECRET not in str(found)
