"""What Groot knows of macOS shortcuts, against what its Mac tools can really do."""

import re
from pathlib import Path

import pytest

from groot.agent.loop import AgentLoop, AgentRun, Outcome
from groot.agent.prompt import CONTROL_GUIDE, SHORTCUTS
from groot.config import REPO_ROOT, Settings
from groot.domain.permissions import PermissionLevel
from groot.domain.screen import UNCLEAR
from groot.llm.base import ModelTurn
from groot.servers.computer.server import KEY_PATTERN, SYSTEM_SHORTCUTS, build_server
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from tests.conftest import FakeHelper, ScriptedProvider, shipped_spec, text_turn, tool_turn
from tests.test_computer import NOW, call

pytestmark = pytest.mark.anyio

MODIFIERS = {"cmd": "command", "opt": "option", "ctrl": "control", "shift": "shift"}
HELPER = REPO_ROOT / "clients/macos/Sources"


def taught() -> list[tuple[str, frozenset[str]]]:
    """Every shortcut in the guide, as (key, modifiers). "cmd+1..8" is its first and last."""
    found = []
    for written in re.findall(r"\b((?:(?:cmd|opt|ctrl|shift)\+)+)(\d\.\.\d|[a-z_]+|\S)", SHORTCUTS):
        held = frozenset(MODIFIERS[name] for name in written[0].rstrip("+").split("+"))
        found += [(key, held) for key in re.split(r"\.\.", written[1])]
    return found


async def run(settings: Settings, helper: FakeHelper, turns: list[ModelTurn]) -> AgentRun:
    provider = ScriptedProvider(settings, turns)
    async with ToolHub([(shipped_spec("computer"), build_server(helper))]) as hub:
        conn = connect(None)
        loop = AgentLoop(provider, hub, ActionStore(conn), writes=WriteLog(conn), max_rounds=6)
        return await loop.run(
            "find the notes app", loop.start(""), now=NOW, request_id="r1", can_control=True
        )


def test_every_shortcut_taught_is_one_groot_can_press() -> None:
    # Act
    shortcuts = taught()

    # Assert
    assert len(shortcuts) > 50
    assert [key for key, _ in shortcuts if re.match(KEY_PATTERN, key) is None] == []


def test_no_shortcut_taught_belongs_to_macos() -> None:
    # Act
    system = [(key, held) for key, held in taught() if held | {key} in SYSTEM_SHORTCUTS]

    # Assert
    assert system == []


def test_the_helper_knows_every_key_the_tool_takes() -> None:
    # Arrange
    table = (HELPER / "ControlHeld.swift").read_text()

    # Act
    unknown = {key for key, _ in taught() if len(key) > 1 and f'"{key}": kVK_' not in table}

    # Assert
    assert unknown == set()


def test_keys_go_to_one_app_and_never_to_the_system() -> None:
    # Arrange: were this to change, the system shortcuts would work and the guide be wrong.
    sources = [p.read_text() for p in Path(HELPER).glob("Control*.swift")]

    # Act
    system_wide = [text for text in sources if re.search(r"\.post\(tap:|CGEventPost\(", text)]

    # Assert
    assert system_wide == []


def test_the_users_own_pointer_is_never_moved() -> None:
    # Arrange
    sources = [p.read_text() for p in Path(HELPER).glob("*.swift")]

    # Act
    moving = [text for text in sources if re.search(r"CGWarpMouse|CGDisplayMoveCursor", text)]

    # Assert
    assert moving == []


def test_an_app_is_asked_to_quit_and_never_forced() -> None:
    # Arrange: forced, an app loses unsaved work without asking.
    sources = [p.read_text() for p in Path(HELPER).glob("Control*.swift")]

    # Act
    forced = [text for text in sources if re.search(r"forceTerminate|\bkill\(", text)]

    # Assert
    assert any(".terminate()" in text for text in sources)
    assert forced == []


@pytest.mark.parametrize(
    ("task", "way"),
    [
        ("find an app", "call open_app with the name or a part of it"),
        ("switch to an open app", "already open use focus_window"),
        ("quit an app with no window", "use quit_app: it works when the app has no window"),
        ("open Spotlight", "Spotlight (command+space)"),
        ("reopen a closed tab", "shift+cmd+t reopens"),
        ("find a file", "cmd+f finds files"),
        ("open Downloads", "opt+cmd+l Downloads"),
        ("replace a field's text", "cmd+a, then type"),
        ("go full screen", "ctrl+cmd+f full screen"),
        ("anything without a shortcut", "open its menu by name"),
        ("click as a last resort", "a position in the screenshot, last"),
        ("sending with a shortcut", "no way round confirm"),
    ],
)
def test_the_guide_covers_the_task(task: str, way: str) -> None:
    # Act
    guide = " ".join(CONTROL_GUIDE.split())

    # Assert
    assert way in guide, task


@pytest.mark.parametrize(
    ("key", "modifiers", "instead"),
    [
        ("space", ["command"], "open_app"),
        ("space", ["option", "command"], "Finder"),
        ("tab", ["command"], "focus_window"),
        ("left", ["control"], "focus_window"),
        ("4", ["shift", "command"], "screenshot"),
    ],
)
async def test_a_shortcut_of_macos_is_not_pressed_and_names_what_works(
    key: str, modifiers: list[str], instead: str
) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "press_key", {"key": key, "modifiers": modifiers})

    # Assert
    assert result.is_error
    assert instead in result.content
    assert helper.commands == []


async def test_a_batch_that_would_open_spotlight_does_nothing_at_all() -> None:
    # Arrange: typed after it, the app's name would land in the app in front.
    helper = FakeHelper()
    steps = [
        {"action": "press_key", "key": "space", "modifiers": ["command"]},
        {"action": "type_text", "text": "Notes"},
        {"action": "press_key", "key": "return"},
    ]

    # Act
    result = await call(helper, "do_steps", {"steps": steps})

    # Assert
    assert result.is_error
    assert helper.commands == []


@pytest.mark.parametrize(
    ("key", "modifiers"),
    [("tab", ["control"]), ("space", []), ("space", ["control"]), ("f", ["command", "control"])],
)
async def test_an_apps_own_shortcut_is_still_pressed(key: str, modifiers: list[str]) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "press_key", {"key": key, "modifiers": modifiers})

    # Assert
    assert helper.commands == [{"action": "key", "key": key, "modifiers": sorted(modifiers)}]


async def test_a_model_that_tries_spotlight_goes_on_with_open_app(settings: Settings) -> None:
    # Arrange
    helper = FakeHelper()
    turns = [
        tool_turn(("computer__press_key", {"key": "space", "modifiers": ["command"]})),
        tool_turn(("computer__open_app", {"name": "Notes"})),
        text_turn("Opened Notes."),
    ]

    # Act
    result = await run(settings, helper, turns)

    # Assert
    assert (result.outcome, result.answer) == (Outcome.OK, "Opened Notes.")
    assert helper.commands == [{"action": "open_app", "name": "Notes"}]


async def test_a_file_is_found_from_finder_in_one_go() -> None:
    # Arrange
    helper = FakeHelper()
    steps = [
        {"action": "open_app", "name": "Finder"},
        {"action": "press_key", "key": "f", "modifiers": ["command"]},
        {"action": "type_text", "text": "budget"},
    ]

    # Act
    await call(helper, "do_steps", {"steps": steps})

    # Assert
    assert [c["action"] for c in helper.commands] == ["open_app", "key", "type"]


def test_an_app_name_that_fits_several_goes_to_the_model() -> None:
    # Arrange
    finder = (HELPER / "ControlApps.swift").read_text()

    # Act
    said = [reason for reason in UNCLEAR if reason in finder]

    # Assert
    assert said == ["There is no app called", "Several apps match"]


def test_keys_stay_steps_the_helper_guards() -> None:
    # Act
    spec = shipped_spec("computer")

    # Assert
    assert spec.permission is PermissionLevel.LOCAL_CONTROL
