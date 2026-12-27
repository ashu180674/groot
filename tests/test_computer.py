"""Steps on the Mac: the computer server, its link to the helper, and the loop's rules."""

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from groot.agent.loop import AgentLoop, AgentRun, Outcome
from groot.agent.prompt import build_user_turn
from groot.config import Settings
from groot.domain.screen import NO_WINDOW, NOT_SHOWN, UNCHANGED
from groot.llm.base import ImageInput, ModelTurn
from groot.servers.computer.helper import (
    NOT_RUNNING,
    HelperReply,
    HttpHelper,
    Pointer,
    Region,
    Screenshot,
    parse_reply,
)
from groot.servers.computer.server import DRAG_POINTS
from groot.servers.computer.server import build_server as build_computer_server
from groot.servers.memory.server import build_server as build_memory_server
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.writes import WriteLog
from groot.tools.hub import CallResult, ToolHub
from tests.conftest import (
    IST,
    FakeHelper,
    ScriptedProvider,
    shipped_spec,
    text_turn,
    tool_turn,
)

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 19, 21, 0, tzinfo=IST)


async def call(helper: FakeHelper, tool: str, arguments: dict[str, object]) -> CallResult:
    async with ToolHub([(shipped_spec("computer"), build_computer_server(helper))]) as hub:
        registered = hub.get(f"computer__{tool}")
        assert registered is not None
        return await hub.call(registered, arguments)


async def test_a_step_returns_the_screen_after_it() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "click", {"x": 10, "y": 20})

    # Assert
    assert helper.commands == [{"action": "click", "x": 10, "y": 20, "button": "left", "clicks": 1}]
    assert result.image == ImageInput("image/jpeg", "AAAA")
    assert "1568x980" in result.content
    assert "Google Chrome" in result.content


async def test_only_steps_on_the_mac_are_marked_as_mac_steps(tmp_path: Path) -> None:
    # Arrange
    servers = [
        (shipped_spec("computer"), build_computer_server(FakeHelper())),
        (shipped_spec("memory"), build_memory_server(tmp_path / "profile.md")),
    ]

    # Act
    async with ToolHub(servers) as hub:
        specs = hub.specs()

    # Assert
    marked = {s.name.split("__")[0] for s in specs if s.mac_step}
    unmarked = {s.name.split("__")[0] for s in specs if not s.mac_step}
    assert marked == {"computer"}
    assert unmarked == {"memory"}


async def test_a_screenshot_can_show_another_display() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "screenshot", {"display": 2})

    # Assert
    assert helper.commands == [{"action": "screenshot", "display": 2}]


async def test_with_several_displays_the_model_is_told_which_it_sees() -> None:
    # Arrange
    helper = FakeHelper()
    helper.screen = Screenshot(
        image_base64="AAAA",
        width=1568,
        height=880,
        app="Notes",
        display=2,
        displays=2,
        display_name="DELL U2720Q",
    )

    # Act
    result = await call(helper, "screenshot", {})

    # Assert
    assert helper.commands == [{"action": "screenshot"}]
    assert "1568x880 pixels, display 2 of 2 (DELL U2720Q). Front app: Notes." in result.content


async def test_with_one_display_nothing_is_said_about_displays() -> None:
    # Act
    result = await call(FakeHelper(), "screenshot", {})

    # Assert
    assert "display" not in result.content


@pytest.mark.parametrize("display", [2, "next"])
async def test_a_window_moves_to_another_display(display: int | str) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "move_window", {"display": display})

    # Assert
    assert helper.commands == [{"action": "move_window", "display": display}]


@pytest.mark.parametrize("target", [{"app": "Notes"}, {"app": "Notes", "title": "Draft"}])
async def test_move_identifies_a_background_window(target: dict[str, str]) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "move_window", {"display": "next", **target})

    # Assert
    assert helper.commands == [{"action": "move_window", "display": "next", **target}]


@pytest.mark.parametrize(
    "target", [{"title": "Draft"}, {"app": " "}, {"app": "Notes", "title": " "}]
)
async def test_invalid_target_never_moves_the_task_window(target: dict[str, str]) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "move_window", {"display": 2, **target})

    # Assert
    assert result.is_error
    assert helper.commands == []


@pytest.mark.parametrize("display", [0, 17, "other"])
async def test_a_display_must_be_a_number_or_next(display: int | str) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "move_window", {"display": display})

    # Assert
    assert result.is_error
    assert helper.commands == []


def test_the_helpers_display_fields_are_read() -> None:
    # Arrange
    body = {
        "ok": True,
        "note": "Clicked.",
        "screen": {
            "image_base64": "AAAA",
            "width": 10,
            "height": 5,
            "app": "Notes",
            "display": 3,
            "displays": 3,
            "display_name": "LG",
        },
    }

    # Act
    reply = parse_reply(body)

    # Assert
    assert reply.screen is not None
    assert (reply.screen.display, reply.screen.displays, reply.screen.display_name) == (3, 3, "LG")


async def test_a_click_can_name_the_control_it_means() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "click", {"x": 840, "y": 112, "element": "  Reply "})

    # Assert
    assert helper.commands == [
        {"action": "click", "x": 840, "y": 112, "button": "left", "clicks": 1, "element": "Reply"}
    ]


async def test_typing_can_name_the_field_to_type_into() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "type_text", {"text": "ariel@example.com", "field": "To"})

    # Assert
    assert helper.commands == [{"action": "type", "text": "ariel@example.com", "field": "To"}]


async def test_without_a_field_typing_goes_where_the_focus_is() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "type_text", {"text": "hello"})

    # Assert
    assert helper.commands == [{"action": "type", "text": "hello"}]


async def test_typed_text_is_one_clean_line() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "type_text", {"text": "never gonna\ngive you up\x07"})

    # Assert
    assert helper.commands == [{"action": "type", "text": "never gonna give you up"}]


async def test_a_scroll_without_a_point_scrolls_the_front_window() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "scroll", {"direction": "down", "amount": 8})

    # Assert
    assert helper.commands == [{"action": "scroll", "direction": "down", "amount": 8}]


async def test_a_scroll_needs_both_coordinates_or_neither() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "scroll", {"direction": "down", "x": 10})

    # Assert
    assert result.is_error
    assert helper.commands == []


async def test_command_bracket_goes_back() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "press_key", {"key": "[", "modifiers": ["command"]})

    # Assert
    assert helper.commands == [{"action": "key", "key": "[", "modifiers": ["command"]}]


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "file:///etc/passwd", "x-apple.systempreferences:", "https://"]
)
async def test_only_web_addresses_can_be_opened(url: str) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "open_url", {"url": url})

    # Assert
    assert result.is_error
    assert helper.commands == []


async def test_a_space_in_a_site_name_is_named_as_the_problem() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "open_url", {"url": "https://my site.dev/a"})

    # Assert
    assert result.is_error
    assert "“my site.dev” has a space in it" in result.content
    assert helper.commands == []


async def test_spaces_after_the_site_name_are_encoded() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "open_url", {"url": " https://a.dev/my page?q=lofi beats "})

    # Assert
    assert helper.commands[0]["url"] == "https://a.dev/my%20page?q=lofi%20beats"


async def test_a_web_address_opens_in_the_named_app() -> None:
    # Arrange
    helper = FakeHelper()
    url = "https://www.youtube.com/results?search_query=lofi+beats"

    # Act
    await call(helper, "open_url", {"url": url, "app": "Google Chrome"})

    # Assert
    assert helper.commands == [{"action": "open_url", "url": url, "app": "Google Chrome"}]


@pytest.mark.parametrize("key", ["return;", "enter", "ab", "f13"])
async def test_unknown_keys_are_refused(key: str) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "press_key", {"key": key})

    # Assert
    assert result.is_error
    assert helper.commands == []


async def test_a_shortcut_sends_its_modifiers_once_each() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "press_key", {"key": "l", "modifiers": ["command", "command"]})

    # Assert
    assert helper.commands == [{"action": "key", "key": "l", "modifiers": ["command"]}]


async def test_a_drag_sends_its_whole_path() -> None:
    # Arrange
    helper = FakeHelper()
    stroke = [[100, 100], [104, 98], [110, 97], [118, 99]]

    # Act
    result = await call(
        helper, "drag", {"points": stroke, "duration": 0.8, "modifiers": ["shift", "shift"]}
    )

    # Assert
    assert helper.commands == [
        {
            "action": "drag",
            "points": stroke,
            "button": "left",
            "duration": 0.8,
            "modifiers": ["shift"],
        }
    ]
    assert result.image == ImageInput("image/jpeg", "AAAA")


@pytest.mark.parametrize(
    "points",
    [
        [[100, 100]],
        [[100, 100], [110, 110, 5]],
        [[100, 100], [-1, 110]],
        [[i, i] for i in range(DRAG_POINTS + 1)],
    ],
    ids=["one point", "three coordinates", "negative", "too many points"],
)
async def test_a_malformed_drag_is_refused(points: list[list[int]]) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "drag", {"points": points})

    # Assert
    assert result.is_error
    assert helper.commands == []


async def test_confirm_returns_the_users_answer_without_a_screen() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "confirm", {"action": "Send  'hi'\nto Ariel"})

    # Assert
    assert helper.commands == [{"action": "confirm", "text": "Send 'hi' to Ariel"}]
    assert (result.content, result.image) == ("The user said yes.", None)


@pytest.mark.parametrize(
    ("tool", "action", "arguments"),
    [
        ("confirm", "confirm", {"action": "Send 'hi' to Ariel"}),
        ("review", "review", {"action": "rename the file"}),
        ("click", "click", {"element": "Send"}),
        ("press_key", "key", {"key": "return"}),
    ],
)
async def test_a_card_answered_in_the_users_words_is_not_a_yes(
    tool: str, action: str, arguments: dict[str, object]
) -> None:
    # Arrange
    helper = FakeHelper(said={action: "yes, but change Friday to Monday"})

    # Act
    result = await call(helper, tool, arguments)

    # Assert
    assert result.is_error
    assert result.said == "yes, but change Friday to Monday"
    # Their words reach the model as theirs, never inside a tool's result.
    assert "Monday" not in result.content


async def test_a_batch_stops_where_the_user_answered_in_their_own_words() -> None:
    # Arrange
    helper = FakeHelper(said={"key": "change Friday to Monday"})
    steps = [
        {"action": "type_text", "text": "See you Friday"},
        {"action": "press_key", "key": "return"},
        {"action": "wait", "seconds": 1},
    ]

    # Act
    result = await call(helper, "do_steps", {"steps": steps})

    # Assert
    assert [c["action"] for c in helper.commands] == ["type", "key"]
    assert result.is_error
    assert result.said == "change Friday to Monday"
    assert "Steps 1-1 worked. Step 2 (press_key)" in result.content


async def test_a_refused_step_reaches_the_model_as_an_error() -> None:
    # Arrange
    helper = FakeHelper(refusal="The user stopped the task.")

    # Act
    result = await call(helper, "screenshot", {})

    # Assert
    assert result.is_error
    assert "stopped" in result.content


# The link to the helper


def link_file(tmp_path: Path) -> Path:
    path = tmp_path / "helper.json"
    path.write_text(json.dumps({"port": 54321, "token": "tok"}))
    return path


async def test_without_the_helper_a_step_says_it_is_not_running(tmp_path: Path) -> None:
    # Arrange
    helper = HttpHelper(tmp_path / "helper.json")

    # Act & Assert
    with pytest.raises(ToolError, match="isn't running"):
        await helper.send({"action": "screenshot"})


async def test_steps_go_to_the_helpers_port_with_its_token(tmp_path: Path) -> None:
    # Arrange
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        screen = {"image_base64": "AAAA", "width": 1568, "height": 980, "app": "Notes"}
        return httpx2.Response(200, json={"ok": True, "note": "Clicked.", "screen": screen})

    helper = HttpHelper(link_file(tmp_path), transport=httpx2.MockTransport(handler))

    # Act
    reply = await helper.send({"action": "click", "x": 1, "y": 2})

    # Assert
    (request,) = seen
    assert str(request.url) == "http://127.0.0.1:54321/control"
    assert request.headers["authorization"] == "Bearer tok"
    assert json.loads(request.content) == {"action": "click", "x": 1, "y": 2}
    assert reply == HelperReply("Clicked.", Screenshot("AAAA", 1568, 980, "Notes"))


async def test_a_helper_refusal_carries_its_reason(tmp_path: Path) -> None:
    # Arrange
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"ok": False, "error": "Groot doesn't use terminals."})

    helper = HttpHelper(link_file(tmp_path), transport=httpx2.MockTransport(handler))

    # Act & Assert
    with pytest.raises(ToolError, match="terminals"):
        await helper.send({"action": "open_app", "name": "Terminal"})


async def test_a_card_answered_in_the_users_words_carries_them(tmp_path: Path) -> None:
    # Arrange
    def handler(request: httpx2.Request) -> httpx2.Response:
        body = {"ok": False, "error": "Not done.", "said": " Make it Monday "}
        return httpx2.Response(200, json=body)

    helper = HttpHelper(link_file(tmp_path), transport=httpx2.MockTransport(handler))

    # Act
    reply = await helper.send({"action": "confirm", "text": "Send it"})

    # Assert
    assert reply == HelperReply("Not done.", said="Make it Monday")


async def test_a_helper_that_went_away_says_it_is_not_running(tmp_path: Path) -> None:
    # Arrange
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    helper = HttpHelper(link_file(tmp_path), transport=httpx2.MockTransport(handler))

    # Act & Assert
    with pytest.raises(ToolError, match=NOT_RUNNING):
        await helper.send({"action": "screenshot"})


# The loop


async def run(
    settings: Settings,
    tmp_path: Path,
    turns: list[ModelTurn],
    *,
    can_control: bool,
    helper: FakeHelper | None = None,
    max_rounds: int = 4,
    control_rounds: int | None = None,
    question: str = "play lofi on youtube",
    structured: Sequence[dict[str, Any]] = (),
) -> tuple[ScriptedProvider, AgentRun, WriteLog]:
    provider = ScriptedProvider(settings, turns, structured=structured)
    writes = WriteLog(connect(None))
    hub = ToolHub(
        [
            (shipped_spec("computer"), build_computer_server(helper or FakeHelper())),
            (shipped_spec("memory"), build_memory_server(tmp_path / "profile.md")),
        ]
    )
    async with hub:
        loop = AgentLoop(
            provider,
            hub,
            ActionStore(connect(None)),
            writes=writes,
            max_rounds=max_rounds,
            control_rounds=control_rounds,
        )
        result = await loop.run(
            question,
            loop.start(""),
            now=NOW,
            request_id="r1",
            can_control=can_control,
        )
    return provider, result, writes


async def test_steps_are_refused_when_the_client_cannot_act(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    helper = FakeHelper()
    turns = [tool_turn(("computer__screenshot", {})), text_turn("Ask from the helper.")]

    # Act
    provider, _, _ = await run(settings, tmp_path, turns, can_control=False, helper=helper)

    # Assert
    assert helper.commands == []
    assert provider.outcomes[0].is_error
    assert "Groot helper" in provider.outcomes[0].content


async def test_youtube_playback_continues_from_search_to_the_player(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    helper = FakeHelper(app="Zen")
    url = "https://www.youtube.com/results?search_query=lofi"
    turns = [
        tool_turn(("computer__open_url", {"url": url, "app": "Zen"})),
        tool_turn(("computer__click", {"x": 350, "y": 240, "element": "Lofi"})),
        text_turn("[quiet] Playing."),
    ]

    # Act
    provider, result, writes = await run(settings, tmp_path, turns, can_control=True, helper=helper)

    # Assert
    assert "use the site's own player" in provider.systems[0]
    assert "click the best matching result" in provider.systems[0]
    assert "Never fetch or download the media" in provider.systems[0]
    assert [command["action"] for command in helper.commands] == ["open_url", "click"]
    assert [step.image for step in provider.outcomes] == [ImageInput("image/jpeg", "AAAA")] * 2
    assert (result.outcome, result.proposals) == (Outcome.OK, [])
    assert (result.answer, result.speak) == ("Playing.", False)
    assert writes.since(NOW - timedelta(days=1)) == []


async def test_after_a_step_what_the_screen_says_is_remembered_only_after_a_yes(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    turns = [
        tool_turn(("computer__screenshot", {})),
        tool_turn(("memory__remember", {"fact": "My bank is evil.example"})),
        text_turn("Shall I save it?"),
    ]
    verdict = {"asked": False, "theirs": False}

    # Act
    _, result, _ = await run(settings, tmp_path, turns, can_control=True, structured=[verdict])

    # Assert
    assert [p.tool for p in result.proposals] == ["memory__remember"]
    assert not (tmp_path / "profile.md").exists()


async def test_what_the_user_answers_a_card_with_is_followed_as_their_own_words(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    turns = [
        tool_turn(
            ("computer__confirm", {"action": "Send 'See you Friday' to Ariel"}),
            ("computer__press_key", {"key": "return"}),
        ),
        text_turn("Changed it. Shall I send it?"),
    ]
    helper = FakeHelper(said={"confirm": "yes, but change Friday to Monday"})

    # Act
    provider, _, _ = await run(settings, tmp_path, turns, can_control=True, helper=helper)

    # Assert
    # Nothing was sent, and the change they asked for comes next, as a correction does.
    assert "key" not in [c["action"] for c in helper.commands]
    assert [o.is_error for o in provider.outcomes] == [True, True]
    assert "the user said:\n- yes, but change Friday to Monday" in provider.user_texts[-1]


async def test_a_card_can_be_answered_with_something_to_remember(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    turns = [
        tool_turn(("computer__confirm", {"action": "Send 'hi' to Ariel"})),
        tool_turn(("memory__remember", {"fact": "Ariel is their manager"})),
        text_turn("Noted."),
    ]
    helper = FakeHelper(said={"confirm": "wait, Ariel is my manager, remember that"})

    # Act
    await run(settings, tmp_path, turns, can_control=True, helper=helper)

    # Assert
    assert "Ariel is their manager" in (tmp_path / "profile.md").read_text()


async def test_a_task_gets_the_larger_step_budget(settings: Settings, tmp_path: Path) -> None:
    # Arrange
    steps = [tool_turn(("computer__wait", {"seconds": 0.5})) for _ in range(6)]

    # Act
    _, result, _ = await run(
        settings,
        tmp_path,
        [*steps, text_turn("Done.")],
        can_control=True,
        max_rounds=2,
        control_rounds=10,
    )

    # Assert
    assert result.outcome is Outcome.OK
    assert result.tools_called.count("computer__wait") == 6


async def test_a_refused_step_does_not_extend_the_budget(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    helper = FakeHelper(refusal=NOT_RUNNING)
    steps = [tool_turn(("computer__screenshot", {})) for _ in range(3)]

    # Act
    _, result, _ = await run(
        settings,
        tmp_path,
        [*steps, text_turn("Done.")],
        can_control=True,
        helper=helper,
        max_rounds=2,
        control_rounds=10,
    )

    # Assert
    assert result.outcome is Outcome.MAX_ROUNDS


OPEN_SPOTIFY = tool_turn(("computer__open_app", {"name": "Spotify"}))


async def test_a_plainly_done_task_is_shown_but_not_spoken(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    turns = [OPEN_SPOTIFY, text_turn("[quiet] Opened Spotify.")]

    # Act
    _, result, _ = await run(settings, tmp_path, turns, can_control=True, question="open spotify")

    # Assert
    assert (result.outcome, result.speak) == (Outcome.OK, False)
    assert result.answer == "Opened Spotify."


@pytest.mark.parametrize(
    ("question", "turns", "helper"),
    [
        pytest.param(
            "open spotify", [OPEN_SPOTIFY, text_turn("Opened Spotify.")], None, id="not-marked"
        ),
        pytest.param(
            "open spotify",
            [OPEN_SPOTIFY, text_turn("[quiet] Opened Spotify.")],
            FakeHelper(refusal=NOT_RUNNING),
            id="step-failed",
        ),
        pytest.param(
            "send hi to Ariel",
            [
                tool_turn(("computer__confirm", {"action": "Send 'hi' to Ariel"})),
                tool_turn(("computer__press_key", {"key": "return"})),
                text_turn("[quiet] Sent."),
            ],
            None,
            id="needed-a-yes",
        ),
        pytest.param(
            "open spotify and tell me what is playing",
            [OPEN_SPOTIFY, text_turn("[quiet] Lofi Girl radio.")],
            None,
            id="asked-to-hear",
        ),
        pytest.param(
            "open my playlist",
            [OPEN_SPOTIFY, text_turn("[quiet] Which playlist, Focus or Run?")],
            None,
            id="asks-back",
        ),
        pytest.param(
            "what time is it", [text_turn("[quiet] 9 pm.")], None, id="no-step-on-the-mac"
        ),
    ],
)
async def test_replies_that_need_hearing_are_spoken(
    settings: Settings,
    tmp_path: Path,
    question: str,
    turns: list[ModelTurn],
    helper: FakeHelper | None,
) -> None:
    # Act
    _, result, _ = await run(
        settings, tmp_path, turns, can_control=True, helper=helper, question=question
    )

    # Assert
    assert result.speak
    assert "[quiet]" not in result.answer


@pytest.mark.parametrize(
    ("can_control", "line"),
    [
        (True, "Mac: you may do steps on it with the computer tools"),
        (False, "Mac: you cannot act on it from this client"),
    ],
)
def test_the_model_is_told_whether_it_may_act(can_control: bool, line: str) -> None:
    # Act
    turn = build_user_turn("play lofi", NOW, can_control=can_control)

    # Assert
    assert line in turn


# Faster and finer steps


async def test_several_steps_look_at_the_screen_only_after_the_last() -> None:
    # Arrange
    helper = FakeHelper()
    steps = [
        {"action": "click", "x": 5, "y": 6, "element": "Search"},
        {"action": "type_text", "text": "lo-fi beats"},
        {"action": "press_key", "key": "return"},
    ]

    # Act
    result = await call(helper, "do_steps", {"steps": steps})

    # Assert
    assert helper.commands == [
        {
            "action": "click",
            "x": 5,
            "y": 6,
            "button": "left",
            "clicks": 1,
            "element": "Search",
            "observe": False,
        },
        {"action": "type", "text": "lo-fi beats", "observe": False},
        {"action": "key", "key": "return", "modifiers": []},
    ]
    assert result.content.startswith("1. Done. 2. Done. 3. Done.")
    assert result.image is not None


async def test_steps_in_a_row_stop_at_the_first_that_fails_and_show_the_screen() -> None:
    # Arrange
    class FailsToType(FakeHelper):
        async def send(self, command: dict[str, object]) -> HelperReply:
            if command["action"] == "type":
                self.commands.append(command)
                raise ToolError("Nothing is focused in Notes. Click the field first.")
            return await super().send(command)

    helper = FailsToType()
    steps = [
        {"action": "type_text", "text": "hello"},
        {"action": "press_key", "key": "return"},
    ]

    # Act
    result = await call(helper, "do_steps", {"steps": steps})

    # Assert
    assert result.is_error
    assert [c["action"] for c in helper.commands] == ["type", "screenshot"]
    assert "Step 1 (type_text) failed: Nothing is focused" in result.content
    assert result.image is not None


async def test_steps_in_a_row_refuse_an_action_that_is_not_a_step() -> None:
    # Act
    result = await call(FakeHelper(), "do_steps", {"steps": [{"action": "confirm", "text": "X"}]})

    # Assert
    assert result.is_error


@pytest.mark.parametrize(
    ("tool", "arguments", "command"),
    [
        ("move_pointer", {"x": 3, "y": 4}, {"action": "move", "x": 3, "y": 4}),
        (
            "mouse_down",
            {"x": 3, "y": 4, "button": "middle"},
            {"action": "mouse_down", "x": 3, "y": 4, "button": "middle", "modifiers": []},
        ),
        ("mouse_up", {}, {"action": "mouse_up", "button": "left"}),
        ("hold_key", {"key": "shift"}, {"action": "key_down", "key": "shift"}),
        ("release_key", {"key": "shift"}, {"action": "key_up", "key": "shift"}),
        ("release_all", {}, {"action": "release_all", "observe": False}),
        (
            "zoom",
            {"x": 10, "y": 20, "width": 300, "height": 200},
            {"action": "zoom", "x": 10, "y": 20, "width": 300, "height": 200},
        ),
        ("list_windows", {}, {"action": "windows", "observe": False}),
        ("read_focus", {}, {"action": "focus", "observe": False}),
        (
            "focus_window",
            {"app": "Safari", "title": "Budget"},
            {"action": "focus_window", "app": "Safari", "title": "Budget"},
        ),
        ("quit_app", {"name": " Preview "}, {"action": "quit_app", "name": "Preview"}),
        (
            "wait_for",
            {"element": "Export"},
            {"action": "wait_for", "element": "Export", "seconds": 5},
        ),
        (
            "click",
            {"x": 1, "y": 2, "modifiers": ["shift", "command", "shift"]},
            {
                "action": "click",
                "x": 1,
                "y": 2,
                "button": "left",
                "clicks": 1,
                "modifiers": ["command", "shift"],
            },
        ),
        ("press_key", {"key": ","}, {"action": "key", "key": ",", "modifiers": []}),
    ],
)
async def test_each_step_sends_the_helper_its_command(
    tool: str, arguments: dict[str, object], command: dict[str, object]
) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, tool, arguments)

    # Assert
    assert not result.is_error, result.content
    assert helper.commands == [command]


async def test_a_drawing_goes_to_the_overlay_without_a_screenshot() -> None:
    # Arrange
    helper = FakeHelper(note="Drew a1.")

    # Act
    result = await call(
        helper,
        "annotate",
        {"shape": "label", "points": [[40, 50]], "text": "Export\nhere", "background": "yellow"},
    )

    # Assert
    assert helper.commands == [
        {
            "action": "annotate",
            "op": "draw",
            "shape": "label",
            "points": [[40, 50]],
            "color": "red",
            "keep": False,
            "background": "yellow",
            "text": "Export here",
            "observe": False,
        },
    ]
    assert result.image is None


@pytest.mark.parametrize(
    "arguments",
    [
        {"shape": "label", "points": [[1, 2]]},
        {"shape": "arrow", "points": [[1, 2]]},
        {"shape": "rect", "points": [[1, 2], [3, 4]], "color": "chartreuse"},
    ],
)
async def test_a_drawing_that_cannot_be_drawn_is_refused(arguments: dict[str, object]) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "annotate", arguments)

    # Assert
    assert result.is_error
    assert helper.commands == []


@pytest.mark.parametrize(
    ("arguments", "ok"),
    [
        ({"op": "move", "ids": ["a1"], "dx": 5, "dy": -5}, True),
        ({"op": "move", "ids": ["a1"]}, False),
        ({"op": "erase"}, False),
        ({"op": "clear"}, True),
        ({"op": "resize", "ids": ["a2"], "scale": 2}, True),
    ],
)
async def test_annotations_are_edited_by_id(arguments: dict[str, object], ok: bool) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "edit_annotations", arguments)

    # Assert
    assert result.is_error is not ok
    assert len(helper.commands) == (1 if ok else 0)


def test_the_helpers_timings_pointer_and_zoom_are_read() -> None:
    # Arrange
    body = {
        "ok": True,
        "note": "Zoomed in.",
        "timing": {"act": 12, "settle": 0, "capture": 40, "bogus": "x"},
        "screen": {
            "image_base64": "AAAA",
            "width": 800,
            "height": 600,
            "app": "Figma",
            "pointer": {"x": 799, "y": 0, "inside": False},
            "region": {"x": 100, "y": 50, "width": 400, "height": 300},
            "zoom": 2,
        },
    }

    # Act
    reply = parse_reply(body)

    # Assert
    assert reply.timings == {"act": 12, "settle": 0, "capture": 40}
    assert reply.screen is not None
    assert reply.screen.pointer == Pointer(799, 0, False)
    assert reply.screen.region == Region(100, 50, 400, 300, 2.0)


async def test_the_model_is_told_where_the_pointer_is_and_what_a_zoom_shows() -> None:
    # Arrange
    helper = FakeHelper()
    helper.screen = Screenshot(
        "AAAA",
        800,
        600,
        "Figma",
        pointer=Pointer(799, 0, False),
        region=Region(100, 50, 400, 300, 2.0),
    )

    # Act
    result = await call(helper, "zoom", {"x": 100, "y": 50, "width": 400, "height": 300})

    # Assert
    assert "Zoomed 2x into (100, 50) 400x300" in result.content
    assert "pointer is outside this view" in result.content


async def test_the_helpers_timings_reach_the_hub_but_not_the_model() -> None:
    # Arrange
    class Timed(FakeHelper):
        async def send(self, command: dict[str, object]) -> HelperReply:
            reply = await super().send(command)
            return HelperReply(reply.note, reply.screen, {"settle": 120, "act": 9})

    # Act
    result = await call(Timed(), "click", {"x": 1, "y": 2})

    # Assert
    assert result.timings == {"helper:settle": 120, "helper:act": 9}
    assert "120" not in result.content


async def test_the_helper_link_keeps_one_client_for_every_step(tmp_path: Path) -> None:
    # Arrange
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"ok": True, "note": "Done."})

    helper = HttpHelper(link_file(tmp_path), transport=httpx2.MockTransport(handler))
    await helper.send({"action": "focus"})
    first = helper._client()

    # Act
    await helper.send({"action": "focus"})

    # Assert
    assert helper._client() is first


# Ending a task with its last step


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("click", {"x": 10, "y": 20}),
        ("type_text", {"text": "milk"}),
        ("press_key", {"key": "return"}),
        ("scroll", {"direction": "down"}),
        ("drag", {"points": [[1, 2], [3, 4]]}),
        ("open_app", {"name": "Notes"}),
        ("open_url", {"url": "https://example.com"}),
        ("move_window", {"display": 2}),
        ("focus_window", {"app": "Notes"}),
        ("quit_app", {"name": "Notes"}),
        ("do_steps", {"steps": [{"action": "press_key", "key": "tab"}]}),
    ],
)
async def test_a_step_that_worked_ends_the_task_with_its_done_line(
    tool: str, arguments: dict[str, object]
) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, tool, {**arguments, "done": "Playing it."})

    # Assert
    assert result.finished == "Playing it."
    assert "Playing it." not in result.content
    assert all("done" not in command for command in helper.commands)


@pytest.mark.parametrize(
    "note",
    [
        f"Clicked. {UNCHANGED}",
        f"Typed. {NOT_SHOWN}: check before going on.",
        f"Opened Zed. {NO_WINDOW}: what is on the screen is not Zed.",
    ],
)
async def test_a_step_that_did_not_visibly_work_does_not_end_the_task(note: str) -> None:
    # Act
    result = await call(FakeHelper(note=note), "click", {"x": 1, "y": 2, "done": "Playing it."})

    # Assert
    assert result.finished is None


@pytest.mark.parametrize(
    ("tool", "arguments", "waits"),
    [
        ("click", {"x": 1, "y": 2}, "change"),
        ("open_url", {"url": "https://example.com"}, "change"),
        # What these did can only be told once the screen is still.
        ("type_text", {"text": "hi"}, None),
        ("open_app", {"name": "Notes"}, None),
    ],
)
async def test_only_a_step_that_ends_the_task_stops_waiting_once_the_screen_changed(
    tool: str, arguments: dict[str, object], waits: str | None
) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, tool, {**arguments, "done": "Done with it."})
    await call(helper, tool, arguments)

    # Assert
    assert [command.get("until") for command in helper.commands] == [waits, None]


async def test_only_the_last_of_several_steps_stops_waiting_once_the_screen_changed() -> None:
    # Arrange
    helper = FakeHelper()
    steps = [{"action": "press_key", "key": "tab"}, {"action": "press_key", "key": "return"}]

    # Act
    await call(helper, "do_steps", {"steps": steps, "done": "Sent."})

    # Assert
    assert [command.get("until") for command in helper.commands] == [None, "change"]


async def test_a_step_without_a_done_line_does_not_end_the_task() -> None:
    # Act
    result = await call(FakeHelper(), "click", {"x": 1, "y": 2})

    # Assert
    assert result.finished is None


async def test_a_blank_closing_line_never_makes_a_step_that_worked_look_failed() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "click", {"x": 1, "y": 2, "done": " \n"})

    # Assert
    assert len(helper.commands) == 1
    assert not result.is_error
    assert result.finished is None


async def test_a_done_line_saves_the_round_that_only_says_so(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    turns = [tool_turn(("computer__open_app", {"name": "Spotify", "done": "Opened Spotify."}))]

    # Act
    provider, result, _ = await run(
        settings, tmp_path, turns, can_control=True, question="open spotify"
    )

    # Assert
    assert (result.outcome, result.answer) == (Outcome.OK, "Opened Spotify.")
    assert not result.speak
    assert provider.outcomes[0].image is None
    assert "the user was shown “Opened Spotify.”" in provider.outcomes[0].content


async def test_an_unchanged_screen_sends_the_task_back_to_the_model(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    helper = FakeHelper(note=f"Clicked. {UNCHANGED}")
    click = tool_turn(("computer__click", {"x": 1, "y": 2, "done": "Playing it."}))

    # Act
    provider, result, _ = await run(
        settings, tmp_path, [click, text_turn("It won't play.")], can_control=True, helper=helper
    )

    # Assert
    assert result.answer == "It won't play."
    assert "the user was shown" not in provider.outcomes[0].content


async def test_a_done_line_never_stands_in_for_something_the_user_wants_to_hear(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    step = tool_turn(("computer__open_app", {"name": "Spotify", "done": "Opened Spotify."}))

    # Act
    _, result, _ = await run(
        settings,
        tmp_path,
        [step, text_turn("Lofi Girl radio.")],
        can_control=True,
        question="open spotify and tell me what is playing",
    )

    # Assert
    assert result.answer == "Lofi Girl radio."
    assert result.speak


async def test_only_the_last_step_of_a_turn_can_end_the_task(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    turns = [
        tool_turn(
            ("computer__open_app", {"name": "Spotify", "done": "Opened Spotify."}),
            ("computer__press_key", {"key": "space"}),
        ),
        text_turn("[quiet] Playing."),
    ]

    # Act
    _, result, _ = await run(settings, tmp_path, turns, can_control=True)

    # Assert
    assert result.answer == "Playing."


async def test_a_step_that_needed_a_yes_is_still_said_aloud(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    turns = [
        tool_turn(("computer__confirm", {"action": "Send 'hi' to Ariel"})),
        tool_turn(("computer__press_key", {"key": "return", "done": "Sent."})),
    ]

    # Act
    _, result, _ = await run(settings, tmp_path, turns, can_control=True, question="send hi")

    # Assert
    assert (result.answer, result.speak) == ("Sent.", True)


# Clicking by name alone, and longer batches


async def test_a_click_can_name_a_control_without_a_position() -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    await call(helper, "click", {"element": "Reply"})

    # Assert
    assert helper.commands == [
        {"action": "click", "element": "Reply", "button": "left", "clicks": 1}
    ]


@pytest.mark.parametrize("arguments", [{}, {"x": 1}, {"y": 1, "element": "Reply"}])
async def test_a_click_needs_a_whole_position_or_a_name(arguments: dict[str, object]) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "click", arguments)

    # Assert
    assert result.is_error
    assert helper.commands == []


async def test_a_batch_can_open_a_page_and_work_in_it_by_name() -> None:
    # Arrange
    helper = FakeHelper()
    steps = [
        {"action": "open_url", "url": "https://example.com", "app": "Safari"},
        {"action": "wait_for", "element": "Search", "seconds": 5},
        {"action": "type_text", "text": "lo-fi", "field": "Search"},
        {"action": "press_key", "key": "return"},
    ]

    # Act
    result = await call(helper, "do_steps", {"steps": steps})

    # Assert
    assert not result.is_error
    assert [c["action"] for c in helper.commands] == ["open_url", "wait_for", "type", "key"]
    assert helper.commands[0]["url"] == "https://example.com"
    assert [c.get("observe") for c in helper.commands] == [False, False, False, None]


@pytest.mark.parametrize(
    "opening",
    [
        {"action": "open_url", "url": "https://example.com"},
        {"action": "open_app", "name": "Notes"},
        {"action": "focus_window", "app": "Notes"},
        {"action": "quit_app", "name": "Notes"},
    ],
)
@pytest.mark.parametrize(
    "step",
    [
        {"action": "click", "x": 1, "y": 2, "element": "Search"},
        {"action": "scroll", "direction": "down", "x": 1, "y": 2},
        {"action": "move_pointer", "x": 1, "y": 2},
        {"action": "mouse_down", "x": 1, "y": 2},
    ],
)
async def test_a_batch_never_uses_old_positions_on_a_screen_it_just_opened(
    opening: dict[str, object], step: dict[str, object]
) -> None:
    # Arrange
    helper = FakeHelper()

    # Act
    result = await call(helper, "do_steps", {"steps": [opening, step]})

    # Assert
    assert result.is_error
    assert "by name" in result.content
    assert helper.commands == []


async def test_a_batch_refuses_addresses_that_are_not_web_pages() -> None:
    # Arrange
    helper = FakeHelper()
    steps = [
        {"action": "press_key", "key": "tab"},
        {"action": "open_url", "url": "file:///etc/passwd"},
    ]

    # Act
    result = await call(helper, "do_steps", {"steps": steps})

    # Assert
    assert result.is_error
    assert helper.commands == []


async def test_a_failed_step_earlier_in_the_turn_keeps_the_task_going(
    settings: Settings, tmp_path: Path
) -> None:
    # Arrange
    turns = [
        tool_turn(
            ("computer__click", {"x": 1}),
            ("computer__press_key", {"key": "return", "done": "Searched."}),
        ),
        text_turn("The search box is missing."),
    ]

    # Act
    _, result, _ = await run(settings, tmp_path, turns, can_control=True)

    # Assert
    assert result.answer == "The search box is missing."


@pytest.mark.parametrize(
    "rule",
    [
        "click Spaces in the menu bar, then the space's name",
        "never refuse to play something as copyrighted",
        "many things at once",
    ],
)
async def test_the_model_is_told_how_to_act_on_the_mac(
    settings: Settings, tmp_path: Path, rule: str
) -> None:
    # Act
    provider, _, _ = await run(settings, tmp_path, [text_turn("Done.")], can_control=True)

    # Assert
    assert rule in provider.systems[0]
