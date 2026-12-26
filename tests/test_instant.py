"""Instant commands: scrolling, tabs and going back, without the model."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

from groot.agent import instant
from groot.agent.loop import AgentLoop
from groot.config import Settings
from groot.core.events import EventResult, UserMessage
from groot.core.handler import EventHandler
from groot.domain.screen import NO_WINDOW, NOT_SHOWN, UNCHANGED
from groot.servers.computer.server import build_server as build_computer_server
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.request_log import RequestLog
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from tests.conftest import FakeHelper, ScriptedProvider, shipped_spec, text_turn


@pytest.mark.parametrize(
    ("said", "tool", "arguments", "done"),
    [
        ("scroll down", "scroll", {"direction": "down", "amount": 8}, "Scrolled down."),
        ("Scroll up a little.", "scroll", {"direction": "up", "amount": 3}, "Scrolled up."),
        ("scroll down a lot", "scroll", {"direction": "down", "amount": 20}, "Scrolled down."),
        ("scroll down 4 times", "scroll", {"direction": "down", "amount": 12}, "Scrolled down."),
        ("Hey Groot, scroll down please", "scroll", {"direction": "down", "amount": 8}, None),
        ("page down", "press_key", {"key": "page_down", "modifiers": []}, "Paged down."),
        ("scroll to the top", "press_key", {"key": "up", "modifiers": ["command"]}, None),
        ("next tab", "press_key", {"key": "tab", "modifiers": ["control"]}, None),
        ("Previous tab.", "press_key", {"key": "tab", "modifiers": ["control", "shift"]}, None),
        ("go back", "press_key", {"key": "[", "modifiers": ["command"]}, "Went back."),
        ("go forward", "press_key", {"key": "]", "modifiers": ["command"]}, None),
        ("reload the page", "press_key", {"key": "r", "modifiers": ["command"]}, None),
        ("tab 3", "press_key", {"key": "3", "modifiers": ["command"]}, None),
        (
            "move this to the other screen",
            "move_window",
            {"display": "next"},
            "Moved it to the other display.",
        ),
        ("Move it to the main monitor.", "move_window", {"display": 1}, "Moved it to display 1."),
        ("move this window to display 2", "move_window", {"display": 2}, None),
        ("send it to the second display", "move_window", {"display": 2}, None),
    ],
)
def test_a_bare_navigation_phrase_is_an_instant_command(
    said: str, tool: str, arguments: dict[str, object], done: str | None
) -> None:
    # Act
    command = instant.match(said)

    # Assert
    assert command is not None
    assert command.steps == (instant.Step(tool, arguments),)
    assert done is None or command.done == done


@pytest.mark.parametrize(
    "said",
    [
        "scroll down to the comments",
        "scroll down and click play",
        "go back to the inbox",
        "don't scroll down",
        "what's in the next tab?",
        "scroll down 0 times",
        "back up my files",
        "again",
        "move this to the other screen and make it bigger",
        "move it to display 0",
    ],
)
def test_anything_more_than_the_phrase_goes_to_the_model(said: str) -> None:
    # Act
    command = instant.match(said)

    # Assert
    assert command is None


def test_keys_that_mean_something_else_outside_a_browser_are_browser_only() -> None:
    # Act
    back, tab = instant.match("go back"), instant.match("next tab")

    # Assert
    assert back is not None and back.browser_only
    assert tab is not None and not tab.browser_only


@pytest.mark.parametrize(
    ("said", "since", "amount"),
    [("again", 3.0, 8), ("keep going", 14.0, 8), ("a little more", 3.0, 4), ("again", 20.0, None)],
)
def test_again_repeats_a_recent_command(said: str, since: float, amount: int | None) -> None:
    # Arrange
    last = instant.match("scroll down")

    # Act
    command = instant.repeat(said, last, since=since)

    # Assert
    if amount is None:
        assert command is None
    else:
        assert command is not None
        assert command.steps[0].arguments["amount"] == amount


@pytest.mark.parametrize(
    ("app", "browser"),
    [("Google Chrome", True), ("Safari Technology Preview", True), ("Arc", True), ("Notes", False)],
)
def test_browsers_are_known_by_name(app: str, browser: bool) -> None:
    # Act
    known = instant.is_browser(app)

    # Assert
    assert known is browser


@dataclass
class Groot:
    handler: EventHandler
    provider: ScriptedProvider
    helper: FakeHelper
    log: RequestLog

    async def ask(
        self, text: str, *, can_control: bool = True, in_session: bool = False
    ) -> EventResult:
        message = UserMessage(
            text=text, client="voice", can_control=can_control, in_session=in_session
        )
        return await self.handler.handle(message)


@asynccontextmanager
async def groot(settings: Settings, helper: FakeHelper | None = None) -> AsyncIterator[Groot]:
    """Groot with a Mac helper and a model that answers "From the model." once."""
    helper = helper or FakeHelper()
    provider = ScriptedProvider(settings, [text_turn("From the model.")])
    async with ToolHub([(shipped_spec("computer"), build_computer_server(helper))]) as hub:
        conn = connect(None)
        loop = AgentLoop(provider, hub, ActionStore(conn), writes=WriteLog(conn), max_rounds=4)
        log = RequestLog(conn)
        yield Groot(EventHandler(settings, loop, log, {}), provider, helper, log)


@pytest.mark.anyio
async def test_scroll_down_runs_at_once_without_the_model(settings: Settings) -> None:
    async with groot(settings) as g:
        # Act
        result = await g.ask("Scroll down.")

    # Assert
    assert g.helper.commands == [
        {"action": "scroll", "direction": "down", "amount": 8, "until": "change"}
    ]
    assert result.answer == "Scrolled down."
    assert not result.speak
    assert g.provider.systems == []
    assert "tool:computer__scroll" in result.timings


@pytest.mark.anyio
async def test_again_scrolls_once_more(settings: Settings) -> None:
    async with groot(settings) as g:
        # Arrange
        await g.ask("scroll down")

        # Act
        result = await g.ask("again")

    # Assert
    assert len(g.helper.commands) == 2
    assert g.helper.commands[0] == g.helper.commands[1]
    assert result.answer == "Scrolled down."


@pytest.mark.anyio
async def test_go_back_in_a_browser_presses_command_bracket(settings: Settings) -> None:
    async with groot(settings, FakeHelper(app="Google Chrome")) as g:
        # Act
        await g.ask("go back")

    # Assert
    assert g.helper.commands == [
        {"action": "screenshot"},
        {"action": "key", "key": "[", "modifiers": ["command"], "until": "change"},
    ]


@pytest.mark.anyio
async def test_go_back_outside_a_browser_goes_to_the_model(settings: Settings) -> None:
    async with groot(settings, FakeHelper(app="Notes")) as g:
        # Act
        result = await g.ask("go back")

    # Assert
    assert {c["action"] for c in g.helper.commands} == {"screenshot"}
    assert result.answer == "From the model."


@pytest.mark.anyio
async def test_a_client_that_cannot_act_asks_the_model(settings: Settings) -> None:
    async with groot(settings) as g:
        # Act
        result = await g.ask("scroll down", can_control=False)

    # Assert
    assert g.helper.commands == []
    assert result.answer == "From the model."


@pytest.mark.anyio
async def test_instant_commands_can_be_turned_off(settings: Settings) -> None:
    # Arrange
    settings = settings.model_copy(update={"instant_commands": False})

    async with groot(settings) as g:
        # Act
        result = await g.ask("scroll down")

    # Assert
    assert {c["action"] for c in g.helper.commands} <= {"screenshot"}
    assert result.answer == "From the model."


@pytest.mark.anyio
async def test_a_refused_step_is_said_aloud(settings: Settings) -> None:
    # Arrange
    refusal = "The user stopped the task with Esc. Stop and say so."

    async with groot(settings, FakeHelper(refusal)) as g:
        # Act
        result = await g.ask("scroll down")

    # Assert
    assert result.speak
    assert result.answer.startswith("Couldn't do that.")
    assert g.provider.systems == []


@pytest.mark.anyio
async def test_a_card_answered_with_a_change_goes_to_the_model(settings: Settings) -> None:
    # Arrange
    helper = FakeHelper(said={"key": "change Friday to Monday first"})

    async with groot(settings, helper) as g:
        # Act
        result = await g.ask("press enter", in_session=True)

    # Assert
    assert result.answer == "From the model."
    (asked,) = g.provider.user_texts
    assert "press enter" in asked
    assert "change Friday to Monday first" in asked


@pytest.mark.anyio
async def test_a_scroll_that_moved_nothing_is_said_aloud(settings: Settings) -> None:
    # Arrange
    helper = FakeHelper(note=f"Scrolled. {UNCHANGED}")

    async with groot(settings, helper) as g:
        # Act
        result = await g.ask("scroll down")

    # Assert
    assert result.speak
    assert result.answer == "Nothing changed on screen."
    assert g.provider.systems == []


@pytest.mark.anyio
async def test_moving_a_window_needs_no_model(settings: Settings) -> None:
    async with groot(settings) as g:
        # Act
        result = await g.ask("move this to the other monitor")

    # Assert
    assert g.helper.commands == [{"action": "move_window", "display": "next", "until": "change"}]
    assert result.answer == "Moved it to the other display."
    assert not result.speak


@pytest.mark.parametrize(
    ("said", "tool", "arguments", "done"),
    [
        ("open youtube", "open_url", {"url": "https://www.youtube.com"}, "Opened Youtube."),
        (
            "search youtube for lofi beats",
            "open_url",
            {"url": "https://www.youtube.com/results?search_query=lofi+beats"},
            None,
        ),
        (
            "show me pune railway station on the map",
            "open_url",
            {"url": "https://www.google.com/maps/search/pune+railway+station"},
            "Showing pune railway station on the map.",
        ),
        ("open github.com", "open_url", {"url": "https://github.com"}, "Opened github.com."),
    ],
)
def test_a_conversation_runs_more_commands_without_the_model(
    said: str, tool: str, arguments: dict[str, object], done: str | None
) -> None:
    # Act
    command = instant.match_session(said)

    # Assert
    assert command is not None
    assert command.steps == (instant.Step(tool, arguments),)
    assert done is None or command.done == done


@pytest.mark.parametrize("said", ["open the file I sent yesterday", "open chrome and find my tabs"])
def test_a_conversation_sends_longer_requests_to_the_model(said: str) -> None:
    # Act
    command = instant.match_session(said)

    # Assert
    assert command is None


@pytest.mark.anyio
async def test_an_unknown_app_falls_back_to_the_model(settings: Settings) -> None:
    # Arrange
    helper = FakeHelper("No app named Zorp.")

    async with groot(settings, helper) as g:
        # Act
        result = await g.ask("open zorp", in_session=True)

    # Assert
    assert result.answer == "From the model."


@pytest.mark.anyio
@pytest.mark.usefixtures("apps")
async def test_a_held_question_opens_an_installed_app_without_the_model(settings: Settings) -> None:
    async with groot(settings) as g:
        # Act
        result = await g.ask("open chrome")

    # Assert
    assert result.answer == "Opened Google Chrome."
    assert not g.provider.systems


@pytest.mark.anyio
async def test_the_model_is_told_what_an_instant_command_did(settings: Settings) -> None:
    async with groot(settings) as g:
        # Arrange
        await g.ask("scroll down")

        # Act
        await g.ask("click the second video")

    # Assert
    assert "“scroll down”; Groot did it without you" in g.provider.user_texts[0]
    assert "scroll direction=down amount=8" in g.provider.user_texts[0]


@pytest.mark.anyio
async def test_a_task_on_the_screen_starts_with_a_screenshot(settings: Settings) -> None:
    async with groot(settings) as g:
        # Act
        await g.ask("click the second video")

    # Assert
    assert g.helper.commands[0] == {"action": "screenshot"}
    assert g.provider.user_images[0] is not None
    assert "The screen now" in g.provider.user_texts[0]


@pytest.mark.anyio
async def test_a_request_for_groots_own_records_takes_no_screenshot(settings: Settings) -> None:
    async with groot(settings) as g:
        # Act
        await g.ask("remember that this is my work laptop")

    # Assert
    assert g.helper.commands == []
    assert g.provider.user_images[0] is None


@pytest.fixture
def apps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("Google Chrome", "Grammarly Desktop", "Dropover", "Slack"):
        (tmp_path / f"{name}.app").mkdir()
    monkeypatch.setattr(instant, "APP_FOLDERS", (tmp_path,))


@pytest.mark.usefixtures("apps")
@pytest.mark.parametrize(
    ("said", "app"),
    [
        ("open chrome", "Google Chrome"),
        ("switch to slack", "Slack"),
        ("open Google Chrome", "Google Chrome"),
    ],
)
def test_an_app_is_opened_by_its_name_on_this_mac(said: str, app: str) -> None:
    # Act
    command = instant.match_session(said)

    # Assert
    assert command is not None
    assert command.steps == (instant.Step("open_app", {"name": app}),)
    assert command.done == f"Opened {app}."


@pytest.mark.usefixtures("apps")
@pytest.mark.parametrize("said", ["go to top", "start over", "open zorp"])
def test_a_word_inside_an_app_name_opens_nothing(said: str) -> None:
    # Act
    command = instant.match_session(said)

    # Assert
    assert command is None


# Clicking and typing by name


@pytest.mark.parametrize(
    ("said", "element"),
    [
        ("click Reply", "Reply"),
        ("Click on the reply button.", "reply"),
        ("tap the settings icon", "settings"),
        ("press play", "play"),
        ("hit the Subscribe button", "Subscribe"),
        ("click next", "next"),
        ("click sign in", "sign in"),
        ("Hey Groot, click compose please", "compose"),
        ("press the button New chat", "New chat"),
    ],
)
def test_a_control_is_clicked_by_its_name(said: str, element: str) -> None:
    # Act
    command = instant.match(said)

    # Assert
    assert command is not None
    assert command.steps == (instant.Step("click", {"element": element}),)
    assert command.done == f"Clicked “{element}”."


@pytest.mark.parametrize(
    "said",
    [
        "click it",
        "click here",
        "click the second link",
        "click the last one",
        "click the red button",
        "click the link at the bottom",
        "click next to the search box",
        "click reply and say thanks",
        "click reply, then type hi",
        "click the button",
        "click the reply button on the message from Ariel about lunch",
        "press command s",
        "press f5",
        "press the enter key",
        "press escape",
        "press page down twice",
        "did you click reply?",
        "click reply?",
    ],
)
def test_a_click_that_needs_a_look_at_the_screen_goes_to_the_model(said: str) -> None:
    # Act
    command = instant.match(said)

    # Assert
    assert command is None


@pytest.mark.parametrize(
    ("said", "text", "field", "submits"),
    [
        ("type hello world", "hello world", None, False),
        ("Type Hello there.", "Hello there", None, False),
        ("type I'll be there by five.", "I'll be there by five.", None, False),
        ("please type 42", "42", None, False),
        ("type “in the end”", "in the end", None, False),
        ('type "a lot of milk"', "a lot of milk", None, False),
        ("type lo-fi beats in the search box", "lo-fi beats", "search", False),
        ("type Milk into the item name field and press enter", "Milk", "item name", True),
        ("type thanks for the help and hit return", "thanks for the help", None, True),
    ],
)
def test_the_exact_words_after_type_are_typed(
    said: str, text: str, field: str | None, submits: bool
) -> None:
    # Arrange
    typed: dict[str, object] = {"text": text}
    if field is not None:
        typed["field"] = field
    pressed = (instant.Step("press_key", {"key": "return", "modifiers": []}),) if submits else ()

    # Act
    command = instant.match(said)

    # Assert
    assert command is not None
    assert command.steps == (instant.Step("type_text", typed), *pressed)


@pytest.mark.parametrize(
    "said",
    [
        "type",
        "type a reply to Ariel",
        "type my email address",
        "type it again",
        "type something nice",
        "type out the summary",
        "type notes for the meeting",
        "type list of animals",
        "type hello in WhatsApp",
        "type hi to mom",
        "type hello and send it",
        "type hello then press tab",
        "type hello, then press tab",
        "type yes please",
        "what should I type",
        "type hello?",
    ],
)
def test_text_that_is_not_plainly_literal_goes_to_the_model(said: str) -> None:
    # Act
    command = instant.match(said)

    # Assert
    assert command is None


@pytest.mark.anyio
async def test_a_click_by_name_runs_at_once_without_the_model(settings: Settings) -> None:
    async with groot(settings) as g:
        # Act
        result = await g.ask("Click Reply.")

    # Assert
    assert g.helper.commands == [
        {"action": "click", "element": "Reply", "button": "left", "clicks": 1, "until": "change"}
    ]
    assert result.answer == "Clicked “Reply”."
    assert not result.speak
    assert g.provider.systems == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("said", "refusal"),
    [
        ("click reply", "There is no control named “reply” in that window."),
        ("click reply", "Several controls are named “reply” in that window."),
        ("click reply", "The control named “reply” is covered or off screen."),
        ("type hello", "Nothing is focused in Notes. Click the field first."),
    ],
)
async def test_the_model_takes_over_when_the_mac_cannot_tell_what_was_meant(
    settings: Settings, said: str, refusal: str
) -> None:
    async with groot(settings, FakeHelper(refusal)) as g:
        # Act
        result = await g.ask(said)

    # Assert
    assert result.answer == "From the model."


@pytest.mark.anyio
@pytest.mark.parametrize(
    "refusal",
    [
        "The user said no to: Click “Send” in Mail. Stop and tell them.",
        "The user stopped the task with Esc. Stop and say so.",
        "Groot doesn't type into password fields.",
        "The typing target changed.",
    ],
)
async def test_a_no_or_a_refusal_is_never_handed_to_the_model(
    settings: Settings, refusal: str
) -> None:
    async with groot(settings, FakeHelper(refusal)) as g:
        # Act
        result = await g.ask("type hello")

    # Assert
    assert g.provider.systems == []
    assert result.speak
    assert refusal in result.answer


@pytest.mark.anyio
async def test_return_is_not_pressed_when_the_text_did_not_land(settings: Settings) -> None:
    # Arrange
    helper = FakeHelper(note=f"Typed. {NOT_SHOWN}: check before going on.")

    async with groot(settings, helper) as g:
        # Act
        result = await g.ask("type hello and press enter")

    # Assert
    assert [c["action"] for c in helper.commands] == ["type"]
    assert result.speak
    assert result.answer == "I typed it, but the field doesn't show it."


@pytest.mark.anyio
@pytest.mark.usefixtures("apps")
async def test_an_opened_app_that_shows_no_window_is_said_so(settings: Settings) -> None:
    # Arrange
    helper = FakeHelper(note=f"Opened Slack. {NO_WINDOW}: what is on the screen is not Slack.")

    async with groot(settings, helper) as g:
        # Act
        result = await g.ask("open slack", in_session=True)

    # Assert
    assert result.speak
    assert result.answer == "It's open, but it shows no window."


@pytest.mark.anyio
async def test_again_never_types_the_same_text_twice(settings: Settings) -> None:
    async with groot(settings) as g:
        # Arrange
        await g.ask("type hello")

        # Act
        result = await g.ask("again")

    # Assert
    assert [c["action"] for c in g.helper.commands].count("type") == 1
    assert result.answer == "From the model."
