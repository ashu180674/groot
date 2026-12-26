"""The computer server: doing what the user asked on their Mac, step by step.

Each tool is one step (a click, a drag, some typing, a key, opening an app or a
site, moving a window to another display) that the macOS helper performs while
the user watches. The helper waits until the screen has answered the step (it
changed, then held still), says so when nothing changed, and answers with a
fresh screenshot of the display the task's app is on, with that app brought to
the front. Once the user has gone to another app, theirs stays in front: the
answer is then that window alone, or what it says as text. The helper is the
guard, in code the model cannot talk past: it acts only during a question it sent, refuses
terminals, password managers and password fields, asks the user before a
Send/Buy/Delete-style click or a Return that sends a message, and stops at Esc.
A card can be answered in the user's own words ("change Friday to Monday"): the
step is then not done, and the loop hands the model what they said.

`do_steps` runs several steps in one call, looking at the screen only after
the last (or the first that fails): one model round instead of one per step.
A task's last step can carry its own closing line (`done`): when the step
visibly worked, that line ends the task without another model round.
Annotations are drawn on a click-through overlay that is never in a
screenshot and never sends input to an app.

The registry gives these tools the `local_control` level; the loop offers them
only when the client says it can act. Screens are other people's text, so the
server is marked `untrusted_content`.
"""

import re
from collections.abc import Sequence
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent
from pydantic import BaseModel, ConfigDict, Field

from groot.domain.screen import CLOSING_LIMIT, NO_WINDOW, NOT_SHOWN, UNCHANGED
from groot.domain.timing import HELPER, HELPER_STAGES
from groot.servers.computer.helper import Helper, HelperReply

TYPE_LIMIT = 2000
# A drag is one stroke: enough points for a detailed curve, held to one step.
DRAG_POINTS = 500
# Steps in one do_steps call: enough for "click, type, press return" and the
# like, few enough that the model looks again before going far.
BATCH_STEPS = 12
ANNOTATION_POINTS = 500
KEY_NAMES = (
    "return",
    "tab",
    "escape",
    "space",
    "delete",
    "forward_delete",
    "up",
    "down",
    "left",
    "right",
    "home",
    "end",
    "page_up",
    "page_down",
)
_PUNCTUATION = r"\[\],./;'\-=`\\"
KEY_PATTERN = rf"^({'|'.join(KEY_NAMES)}|f([1-9]|1[0-2])|[a-z0-9{_PUNCTUATION}])$"
# hold_key also takes a modifier on its own (hold shift while clicking).
# Shortcuts macOS answers itself. The helper's keys go to one app and never to the
# system, so these would do nothing, or something else in that app: what to call instead.
_OPEN_APPS = "To find or open an app, call open_app with its name"
_FIND_FILES = "To find a file, open_app Finder, press command+f and type its name"
_WINDOWS = (
    "To switch apps, windows or desktops, call focus_window (list_windows shows what is open)"
)
_CAPTURE = "To see the screen, call screenshot"
SYSTEM_SHORTCUTS: dict[frozenset[str], str] = {
    frozenset({"command", "space"}): f"{_OPEN_APPS}. {_FIND_FILES}",
    frozenset({"command", "option", "space"}): _FIND_FILES,
    frozenset({"command", "tab"}): _WINDOWS,
    frozenset({"command", "shift", "tab"}): _WINDOWS,
    **{frozenset({"control", arrow}): _WINDOWS for arrow in ("up", "down", "left", "right")},
    **{frozenset({"command", "shift", digit}): _CAPTURE for digit in "345"},
}
HOLD_PATTERN = KEY_PATTERN.replace("^(", "^(command|shift|option|control|", 1)
COLOR_PATTERN = r"^(red|green|blue|yellow|orange|purple|white|black|#[0-9a-fA-F]{6})$"
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

Coordinate = Annotated[int, Field(ge=0, le=20_000)]
Size = Annotated[int, Field(ge=1, le=20_000)]
DisplayNumber = Annotated[int, Field(ge=1, le=16)]
# A control's visible label, as the model reads it in the screenshot.
Name = Annotated[str, Field(min_length=1, max_length=200)]
Point = Annotated[list[Coordinate], Field(min_length=2, max_length=2)]
Modifier = Literal["command", "shift", "option", "control"]
Modifiers = Annotated[list[Modifier], Field(max_length=4)]
Button = Literal["left", "right", "middle"]
Key = Annotated[str, Field(pattern=KEY_PATTERN)]
HeldKey = Annotated[str, Field(pattern=HOLD_PATTERN)]
Color = Annotated[str, Field(pattern=COLOR_PATTERN)]
AnnotationId = Annotated[str, Field(pattern=r"^a\d{1,4}$")]
TypedText = Annotated[str, Field(min_length=1, max_length=TYPE_LIMIT)]
AppName = Annotated[str, Field(min_length=1, max_length=100)]
WindowTitle = Annotated[str, Field(min_length=1, max_length=200)]
Url = Annotated[str, Field(min_length=1, max_length=2000)]
Done = Annotated[
    str,
    Field(
        min_length=1,
        max_length=CLOSING_LIMIT,
        description="Only on the task's last step: the closing line, such as "
        '"Opened Notes." If the step works, the task ends with it.',
    ),
]


# Steps that are over once the screen has answered: when one ends the task,
# nobody looks at what the screen does next. The others still have something to
# check then (the text in the field, a window that has yet to open).
_OVER_ON_CHANGE = frozenset({"click", "drag", "key", "move_window", "open_url", "scroll"})


class _Step(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClickStep(_Step):
    action: Literal["click"]
    x: Coordinate | None = None
    y: Coordinate | None = None
    button: Button = "left"
    clicks: Annotated[int, Field(ge=1, le=3)] = 1
    element: Name | None = None
    modifiers: Modifiers | None = None


class MoveStep(_Step):
    action: Literal["move_pointer"]
    x: Coordinate
    y: Coordinate


class TypeStep(_Step):
    action: Literal["type_text"]
    text: TypedText
    field: Name | None = None


class KeyStep(_Step):
    action: Literal["press_key"]
    key: Key
    modifiers: Modifiers | None = None


class ScrollStep(_Step):
    action: Literal["scroll"]
    direction: Literal["up", "down", "left", "right"]
    amount: Annotated[int, Field(ge=1, le=25)] = 5
    x: Coordinate | None = None
    y: Coordinate | None = None


class HoldKeyStep(_Step):
    action: Literal["hold_key"]
    key: HeldKey


class ReleaseKeyStep(_Step):
    action: Literal["release_key"]
    key: HeldKey


class MouseDownStep(_Step):
    action: Literal["mouse_down"]
    x: Coordinate
    y: Coordinate
    button: Button = "left"


class MouseUpStep(_Step):
    action: Literal["mouse_up"]
    x: Coordinate | None = None
    y: Coordinate | None = None
    button: Button = "left"


class WaitStep(_Step):
    action: Literal["wait"]
    seconds: Annotated[float, Field(ge=0.1, le=10)] = 1


# A control that comes at all comes in well under a second once the page has
# settled. Waiting longer only delays seeing what is there instead.
WAIT_FOR_SECONDS = 5


class WaitForStep(_Step):
    action: Literal["wait_for"]
    element: Name
    seconds: Annotated[float, Field(ge=0.5, le=30)] = WAIT_FOR_SECONDS


class OpenAppStep(_Step):
    action: Literal["open_app"]
    name: AppName


class OpenUrlStep(_Step):
    action: Literal["open_url"]
    url: Url
    app: Annotated[str, Field(max_length=100)] | None = None


class FocusWindowStep(_Step):
    action: Literal["focus_window"]
    app: AppName
    title: WindowTitle | None = None


class QuitAppStep(_Step):
    action: Literal["quit_app"]
    name: AppName


type BatchStep = Annotated[
    ClickStep
    | MoveStep
    | TypeStep
    | KeyStep
    | ScrollStep
    | HoldKeyStep
    | ReleaseKeyStep
    | MouseDownStep
    | MouseUpStep
    | WaitStep
    | WaitForStep
    | OpenAppStep
    | OpenUrlStep
    | FocusWindowStep
    | QuitAppStep,
    Field(discriminator="action"),
]
# Steps that put another window in front: positions read off the last
# screenshot mean nothing after one.
_OPENS = (OpenAppStep, OpenUrlStep, FocusWindowStep, QuitAppStep)


def build_server(helper: Helper) -> MCPServer:
    server = MCPServer(
        "computer",
        instructions=(
            "Doing what the user asked on their Mac. Every step returns the screen "
            "afterwards; coordinates are pixels in the latest screenshot."
        ),
    )

    async def step(command: dict[str, Any], done: str | None = None) -> CallToolResult:
        return as_result(await helper.send(ending(command, done)), done=done)

    async def note(command: dict[str, Any]) -> CallToolResult:
        """A step that needs no screenshot back: the overlay, focus, the window list."""
        return as_result(await helper.send(command | {"observe": False}))

    @server.tool()
    async def screenshot(
        display: DisplayNumber | None = None, controls: bool = False
    ) -> CallToolResult:
        """See the display the app you work in is on. Start a task with this unless
        opening an app or a site is enough to begin. With several displays, `display`
        (1 is the main one) sees another. For labels alone, controls=true asks for
        visible buttons and links instead of an image when available."""
        command: dict[str, Any] = {"action": "screenshot"}
        if display is not None:
            command["display"] = display
        elif controls:
            command["controls"] = True
        return await step(command)

    @server.tool()
    async def zoom(x: Coordinate, y: Coordinate, width: Size, height: Size) -> CallToolResult:
        """See the region at (x, y), `width` by `height` pixels of the latest
        screenshot, at the screen's full resolution: for small text, icons or a
        precise spot. Until the next screenshot, coordinates are pixels of this
        zoomed image."""
        return await step({"action": "zoom", "x": x, "y": y, "width": width, "height": height})

    @server.tool()
    async def click(
        x: Coordinate | None = None,
        y: Coordinate | None = None,
        button: Button = "left",
        clicks: Annotated[int, Field(ge=1, le=3)] = 1,
        element: Name | None = None,
        modifiers: Modifiers | None = None,
        done: Done | None = None,
    ) -> CallToolResult:
        """Click at (x, y), in pixels of the latest screenshot. `clicks` 2 double-clicks,
        3 triple-clicks. `modifiers` are held during the click (command-click to open
        in a new tab, shift-click to extend a selection).
        For a labelled button, link, tab or field, also give its visible label as
        `element` (such as "Reply"): the click lands exactly on the control so named
        nearest (x, y). Leave it out for an unlabelled icon or a spot in a picture.
        `element` without x and y clicks the only control with that label, seen or
        not: it clicks nothing if there are several or none. Menus work the same way:
        click "File" or "Apple menu" in the menu bar, then the item in it. So do the
        status icons at its right: click one by its app's name, without x and y.

        A click on a button such as Send, Buy, Pay, Delete, Post or Shut Down first
        asks the user; if they say no, the click does not happen.
        """
        return await step(
            click_command(
                ClickStep(
                    action="click",
                    x=x,
                    y=y,
                    button=button,
                    clicks=clicks,
                    element=element,
                    modifiers=modifiers,
                )
            ),
            done,
        )

    @server.tool()
    async def move_pointer(x: Coordinate, y: Coordinate) -> CallToolResult:
        """Move Groot's pointer anywhere in the latest screenshot, including the
        desktop. Outside app windows this only shows the pointer. In apps it can
        reveal a tooltip or hover menu. With a button held, this drags within the
        same window. The user's own pointer never moves."""
        return await step({"action": "move", "x": x, "y": y})

    @server.tool()
    async def mouse_down(
        x: Coordinate, y: Coordinate, button: Button = "left", modifiers: Modifiers | None = None
    ) -> CallToolResult:
        """Press and hold a mouse button at (x, y). Move with move_pointer, then let
        go with mouse_up. Prefer drag for one continuous stroke."""
        return await step(
            {
                "action": "mouse_down",
                "x": x,
                "y": y,
                "button": button,
                "modifiers": sorted(set(modifiers or [])),
            }
        )

    @server.tool()
    async def mouse_up(
        x: Coordinate | None = None, y: Coordinate | None = None, button: Button = "left"
    ) -> CallToolResult:
        """Release the held mouse button, at (x, y) or where it is now."""
        command: dict[str, Any] = {"action": "mouse_up", "button": button}
        if (x is None) != (y is None):
            raise ToolError("give both x and y, or neither")
        if x is not None:
            command |= {"x": x, "y": y}
        return await step(command)

    @server.tool()
    async def type_text(
        text: TypedText, field: Name | None = None, done: Done | None = None
    ) -> CallToolResult:
        """Type `text` exactly, in the target app, as one line. Click the field first,
        or name it in `field` (its label or placeholder, such as "To" or "Search") and
        Groot clicks into it. It never presses Return: use press_key for that. The
        note says what the field holds afterwards: check it before submitting."""
        return await step(type_command(TypeStep(action="type_text", text=text, field=field)), done)

    @server.tool()
    async def press_key(
        key: Key, modifiers: Modifiers | None = None, done: Done | None = None
    ) -> CallToolResult:
        """Press one key in the task app, never in macOS itself, with modifiers held:
        "return", "tab", "escape", "space", "delete", arrows ("up"...), "home", "end",
        "page_up", "page_down", "f1"-"f12", or a letter, digit or one of [ ] , . / ; ' - = ` \\
        (with "command" for shortcuts like command+l).

        Return in a messaging or mail app, which sends, first asks the user, as
        does emptying the Bin or deleting files for good in Finder.
        """
        return await step(
            key_command(KeyStep(action="press_key", key=key, modifiers=modifiers)), done
        )

    @server.tool()
    async def hold_key(key: HeldKey) -> CallToolResult:
        """Press and hold a key or a modifier ("shift", "command", "option",
        "control") until release_key. Held modifiers apply to later clicks and keys."""
        return await step({"action": "key_down", "key": key})

    @server.tool()
    async def release_key(key: HeldKey) -> CallToolResult:
        """Let go of a key hold_key is holding."""
        return await step({"action": "key_up", "key": key})

    @server.tool()
    async def interrupt() -> dict[str, bool]:
        """Internal: the user stopped the task. The helper ends the step it is
        doing (a wait, a batch, a countdown), lets go of anything held and takes
        no further step for this question."""
        await helper.send({"action": "interrupt", "observe": False})
        return {"interrupted": True}

    @server.tool()
    async def release_all() -> CallToolResult:
        """Let go of every key and mouse button Groot is holding. Use it whenever
        something went wrong while holding, before trying again."""
        return await note({"action": "release_all"})

    @server.tool()
    async def scroll(
        direction: Literal["up", "down", "left", "right"],
        amount: Annotated[int, Field(ge=1, le=25)] = 5,
        x: Coordinate | None = None,
        y: Coordinate | None = None,
        done: Done | None = None,
    ) -> CallToolResult:
        """Scroll the content under (x, y) by `amount` lines. Without x and y, scroll
        the middle of the task app's front window: no screenshot needed first."""
        return await step(
            scroll_command(
                ScrollStep(action="scroll", direction=direction, amount=amount, x=x, y=y)
            ),
            done,
        )

    @server.tool()
    async def drag(
        points: Annotated[list[Point], Field(min_length=2, max_length=DRAG_POINTS)],
        button: Button = "left",
        duration: Annotated[float, Field(ge=0.1, le=10)] = 0.5,
        modifiers: Modifiers | None = None,
        done: Done | None = None,
    ) -> CallToolResult:
        """Press at the first point, move through the others, release at the last:
        within one window, draw a stroke, move or resize an object, or select
        an area. `points` are [x, y] pixels in the latest screenshot; for a curve,
        give a point every few pixels along it. Hold "shift" for straight lines or
        to keep proportions. The button is always released by the end of the step.

        A drag that starts or ends on a button such as Delete or Trash first asks
        the user.
        """
        return await step(
            {
                "action": "drag",
                "points": points,
                "button": button,
                "duration": duration,
                "modifiers": sorted(set(modifiers or [])),
            },
            done,
        )

    @server.tool()
    async def do_steps(
        steps: Annotated[list[BatchStep], Field(min_length=1, max_length=BATCH_STEPS)],
        done: Done | None = None,
    ) -> CallToolResult:
        """Several steps in a row, seeing the screen only once, after the last: the
        quickest way to do anything that doesn't need a look in between, such as
        opening a page, waiting for its search field, typing in it and pressing
        return. Each step is an object with "action" (click, move_pointer,
        type_text, press_key, scroll, hold_key, release_key, mouse_down, mouse_up,
        wait, wait_for, open_app, open_url, focus_window, quit_app) and
        that tool's arguments. After opening an app, a page or a window in it, click and type
        by name (`element`, `field`): positions belong to the old screen. It stops
        at the first step that fails and shows the screen then. Every step goes
        through the same checks as on its own."""
        commands = batch_commands(steps)
        notes: list[str] = []
        timings: dict[str, int] = {}
        reply: HelperReply | None = None
        commands[-1] = ending(commands[-1], done)
        for number, command in enumerate(commands, start=1):
            unseen = {} if number == len(commands) else {"observe": False}
            try:
                reply = await helper.send(command | unseen)
            except ToolError as exc:
                seen = await helper.send({"action": "screenshot"})
                _add(timings, seen.timings)
                worked = f"Steps 1-{number - 1} worked. " if number > 1 else ""
                action = steps[number - 1].action
                return as_result(
                    HelperReply(
                        note=f"{worked}Step {number} ({action}) failed: {exc}",
                        screen=seen.screen,
                        timings=timings,
                    ),
                    is_error=True,
                )
            _add(timings, reply.timings)
            if reply.said:
                worked = f"Steps 1-{number - 1} worked. " if number > 1 else ""
                note = f"{worked}Step {number} ({steps[number - 1].action}): {reply.note}"
                return as_result(HelperReply(note, timings=timings, said=reply.said))
            notes.append(f"{number}. {reply.note or 'Done.'}")
        if reply is None:
            raise ToolError("give at least one step")
        return as_result(HelperReply(" ".join(notes), reply.screen, timings), done=done)

    @server.tool()
    async def open_app(name: AppName, done: Done | None = None) -> CallToolResult:
        """Find an installed app by its name, or part of it, and bring it to the front, such
        as "Google Chrome" or "Notes". It searches where Spotlight does. When several fit or
        none does, it opens nothing and names the likely ones."""
        return await step(app_command(OpenAppStep(action="open_app", name=name)), done)

    @server.tool()
    async def open_url(
        url: Url,
        app: Annotated[str, Field(max_length=100)] | None = None,
        done: Done | None = None,
    ) -> CallToolResult:
        """Open an http or https address, in `app` (such as "Google Chrome") or the
        default browser. Faster than typing it: for a search, open the site's own
        search address, such as https://www.youtube.com/results?search_query=..."""
        return await step(url_command(OpenUrlStep(action="open_url", url=url, app=app)), done)

    @server.tool()
    async def move_window(
        display: DisplayNumber | Literal["next"],
        app: AppName | None = None,
        title: WindowTitle | None = None,
        done: Done | None = None,
    ) -> CallToolResult:
        """Move a window to a display number (1 is main) or "next" relative to that
        window. Give app and optionally part of its window title for a background
        window, or omit both for the task window. Groot brings it forward, centres
        it and shrinks it to fit, restoring full screen if it was full screen."""
        command: dict[str, Any] = {"action": "move_window", "display": display}
        if app is not None:
            command["app"] = clean_typed(app)
        if title is not None:
            if app is None:
                raise ToolError("give the app for the window title")
            command["title"] = clean_typed(title)
        return await step(command, done)

    @server.tool()
    async def list_windows() -> CallToolResult:
        """The windows open on every display and desktop (Spaces), numbered, with
        their app, title and where they are, and the menu bar's status icons with
        the text they show. No screenshot."""
        return await note({"action": "windows"})

    @server.tool()
    async def focus_window(
        app: AppName, title: WindowTitle | None = None, done: Done | None = None
    ) -> CallToolResult:
        """Bring an app's window to the front, switching desktop if it is on another
        one: the window whose title contains `title`, or its main window. It then
        becomes the app you work in."""
        return await step(
            window_command(FocusWindowStep(action="focus_window", app=app, title=title)), done
        )

    @server.tool()
    async def quit_app(name: AppName, done: Done | None = None) -> CallToolResult:
        """Quit an open app by its name, only when the user asked: in front or not, and
        with no window too. It asks about unsaved work itself: if it hasn't quit,
        look at the screen and leave that answer to the user."""
        return await step(quit_command(QuitAppStep(action="quit_app", name=name)), done)

    @server.tool()
    async def read_focus() -> CallToolResult:
        """Which app, window and field has the keyboard, with the field's label, its
        contents and the selected text (never a password field's). No screenshot:
        use it to check focus and selection before typing or a shortcut."""
        return await note({"action": "focus"})

    @server.tool()
    async def wait(seconds: Annotated[float, Field(ge=0.5, le=60)] = 2) -> CallToolResult:
        """Wait this long, then see the screen: for a timed step the user asked for,
        or a page that is visibly still loading. Esc or "stop" ends it at once."""
        return await step({"action": "wait", "seconds": seconds})

    @server.tool()
    async def wait_for(
        element: Name, seconds: Annotated[float, Field(ge=0.5, le=30)] = WAIT_FOR_SECONDS
    ) -> CallToolResult:
        """Wait until a control labelled `element` appears in the task app's window
        (up to `seconds`), then see the screen. Quicker and surer than a fixed wait."""
        return await step(
            wait_for_command(WaitForStep(action="wait_for", element=element, seconds=seconds))
        )

    @server.tool()
    async def annotate(
        shape: Literal["arrow", "line", "rect", "ellipse", "pen", "marker", "text", "label"],
        points: Annotated[list[Point], Field(min_length=1, max_length=ANNOTATION_POINTS)],
        text: Annotated[str, Field(min_length=1, max_length=200)] | None = None,
        color: Color = "red",
        background: Color | None = None,
        width: Annotated[int, Field(ge=1, le=20)] | None = None,
        keep: bool = False,
        seconds: Annotated[int, Field(ge=1, le=600)] | None = None,
    ) -> CallToolResult:
        """Draw on the screen for the user, over everything, in pixels of the latest
        screenshot: "arrow" and "line" from the first point to the second, "rect"
        and "ellipse" between two corners, "pen" and "marker" (a translucent
        highlighter) through all the points, "text" at a point, "label" (text on a
        `background` with a pointer) at a point. Returns its id. It is gone when
        the answer ends unless `keep`, then after `seconds` (default 120). Never in
        a screenshot, and it sends nothing to any app."""
        if shape in ("text", "label") and not text:
            raise ToolError("text and label need `text`")
        needed = 1 if shape in ("text", "label") else 2
        if len(points) < needed:
            raise ToolError(f"{shape} needs at least {needed} point(s)")
        command: dict[str, Any] = {
            "action": "annotate",
            "op": "draw",
            "shape": shape,
            "points": points,
            "color": color,
            "keep": keep,
        }
        optional = {"background": background, "width": width, "seconds": seconds}
        command |= {k: v for k, v in optional.items() if v is not None}
        if text is not None:
            command["text"] = clean_typed(text)
        return await note(command)

    @server.tool()
    async def edit_annotations(
        op: Literal["select", "move", "resize", "copy", "paste", "erase", "clear", "list"],
        ids: Annotated[list[AnnotationId], Field(max_length=100)] | None = None,
        dx: Annotated[int, Field(ge=-20_000, le=20_000)] | None = None,
        dy: Annotated[int, Field(ge=-20_000, le=20_000)] | None = None,
        scale: Annotated[float, Field(ge=0.1, le=10)] | None = None,
    ) -> CallToolResult:
        """Change what annotate drew: "select" highlights `ids`, "move" shifts them by
        (dx, dy) pixels, "resize" scales them by `scale` about their centres, "copy"
        then "paste" duplicates them (offset by dx, dy), "erase" removes them,
        "clear" removes all, "list" says what is drawn. Erase ones that no longer apply."""
        if op in ("select", "move", "resize", "copy", "erase") and not ids:
            raise ToolError(f"{op} needs `ids`")
        if op == "move" and (dx is None or dy is None):
            raise ToolError("move needs dx and dy")
        if op == "resize" and scale is None:
            raise ToolError("resize needs scale")
        optional = {"ids": ids, "dx": dx, "dy": dy, "scale": scale}
        return await note(
            {"action": "annotate", "op": op} | {k: v for k, v in optional.items() if v is not None}
        )

    @server.tool()
    async def review(
        action: Annotated[str, Field(min_length=1, max_length=300)],
        seconds: Annotated[int, Field(ge=1, le=30)] = 5,
    ) -> CallToolResult:
        """Show the user what you are about to do with a countdown of `seconds`,
        when they asked to see it first or to have time to stop you. `action` is a
        verb phrase, read as "In 5 seconds I'll <action>" ("rename the file to
        Q3 budget"). If they stop it, don't do it. It never replaces confirm for
        sending, buying or deleting."""
        return await note(
            {"action": "review", "text": " ".join(action.split()), "seconds": seconds}
        )

    @server.tool()
    async def confirm(
        action: Annotated[str, Field(min_length=1, max_length=300)],
    ) -> CallToolResult:
        """Ask the user before anything that sends, posts, submits, buys, books,
        deletes or shares. `action` says exactly what will happen, such as
        "Send the message 'On my way' to Ariel in WhatsApp". Call it with everything
        filled in, right before the step itself: their yes covers that one step, so
        Groot doesn't ask again. They may answer in their own words: do what they
        say. Stop if they say no."""
        return as_result(await helper.send({"action": "confirm", "text": " ".join(action.split())}))

    return server


def click_command(step: ClickStep) -> dict[str, Any]:
    if (step.x is None) != (step.y is None) or (step.x is None and step.element is None):
        raise ToolError("give both x and y, or neither and the control's label as `element`")
    command: dict[str, Any] = {"action": "click", "button": step.button, "clicks": step.clicks}
    if step.x is not None:
        command |= {"x": step.x, "y": step.y}
    if step.element is not None:
        command["element"] = clean_typed(step.element)
    if step.modifiers:
        command["modifiers"] = sorted(set(step.modifiers))
    return command


def type_command(step: TypeStep) -> dict[str, Any]:
    command: dict[str, Any] = {"action": "type", "text": clean_typed(step.text)}
    if step.field is not None:
        command["field"] = clean_typed(step.field)
    return command


def key_command(step: KeyStep) -> dict[str, Any]:
    held = sorted(set(step.modifiers or []))
    if instead := SYSTEM_SHORTCUTS.get(frozenset({*held, step.key})):
        raise ToolError(
            f"not pressed: {'+'.join([*held, step.key])} belongs to macOS, and keys "
            f"reach only the app you work in. {instead}"
        )
    return {"action": "key", "key": step.key, "modifiers": held}


def scroll_command(step: ScrollStep) -> dict[str, Any]:
    if (step.x is None) != (step.y is None):
        raise ToolError("give both x and y, or neither")
    command: dict[str, Any] = {
        "action": "scroll",
        "direction": step.direction,
        "amount": step.amount,
    }
    if step.x is not None:
        command |= {"x": step.x, "y": step.y}
    return command


def app_command(step: OpenAppStep) -> dict[str, Any]:
    return {"action": "open_app", "name": step.name.strip()}


def url_command(step: OpenUrlStep) -> dict[str, Any]:
    return {"action": "open_url", "url": checked_url(step.url), "app": step.app}


def window_command(step: FocusWindowStep) -> dict[str, Any]:
    command: dict[str, Any] = {"action": "focus_window", "app": step.app.strip()}
    if step.title is not None:
        command["title"] = clean_typed(step.title)
    return command


def quit_command(step: QuitAppStep) -> dict[str, Any]:
    return {"action": "quit_app", "name": step.name.strip()}


def wait_for_command(step: WaitForStep) -> dict[str, Any]:
    return {
        "action": "wait_for",
        "element": clean_typed(step.element),
        "seconds": step.seconds,
    }


def batch_commands(steps: Sequence[BatchStep]) -> list[dict[str, Any]]:
    """Every step's command, checked before the first one runs."""
    commands: list[dict[str, Any]] = []
    opened = 0
    for number, step in enumerate(steps, start=1):
        command = batch_command(step)
        if opened and "x" in command:
            raise ToolError(
                f"nothing was done: step {number} uses a position, but step {opened} puts "
                "another window in front. Click and type there by name (`element`, `field`), "
                "or look at the screen first"
            )
        if isinstance(step, _OPENS):
            opened = number
        commands.append(command)
    return commands


def batch_command(step: BatchStep) -> dict[str, Any]:
    """The helper command for one step of do_steps: the same as the step's own tool sends."""
    match step:
        case ClickStep():
            return click_command(step)
        case TypeStep():
            return type_command(step)
        case ScrollStep():
            return scroll_command(step)
        case MoveStep():
            return {"action": "move", "x": step.x, "y": step.y}
        case KeyStep():
            return key_command(step)
        case HoldKeyStep():
            return {"action": "key_down", "key": step.key}
        case ReleaseKeyStep():
            return {"action": "key_up", "key": step.key}
        case MouseDownStep():
            return {"action": "mouse_down", "x": step.x, "y": step.y, "button": step.button}
        case MouseUpStep():
            command: dict[str, Any] = {"action": "mouse_up", "button": step.button}
            if (step.x is None) != (step.y is None):
                raise ToolError("give both x and y, or neither")
            if step.x is not None:
                command |= {"x": step.x, "y": step.y}
            return command
        case WaitStep():
            return {"action": "wait", "seconds": step.seconds}
        case WaitForStep():
            return wait_for_command(step)
        case OpenAppStep():
            return app_command(step)
        case OpenUrlStep():
            return url_command(step)
        case FocusWindowStep():
            return window_command(step)
        case QuitAppStep():
            return quit_command(step)


def ending(command: dict[str, Any], done: str | None) -> dict[str, Any]:
    """The task's last step: the helper waits until the screen has changed, and
    no longer for it to hold still."""
    if done is None or command["action"] not in _OVER_ON_CHANGE:
        return command
    return command | {"until": "change"}


def _add(total: dict[str, int], more: dict[str, int]) -> None:
    for name, ms in more.items():
        total[name] = total.get(name, 0) + ms


def as_result(
    reply: HelperReply, *, done: str | None = None, is_error: bool = False
) -> CallToolResult:
    """The step's note and screen for the model, and what only Groot reads in the
    structured part: the helper's timings, for `groot perf`, the task's closing
    line, passed on only when the step visibly worked, and what the user answered
    the step's card with, which is theirs and not the screen's."""
    timings = {HELPER + name: ms for name, ms in reply.timings.items() if name in HELPER_STAGES}
    structured: dict[str, Any] = {"timings": timings}
    if done is not None and not any(n in reply.note for n in (UNCHANGED, NOT_SHOWN, NO_WINDOW)):
        structured["finished"] = one_line(done)
    if reply.said:
        structured["said"] = reply.said
    return CallToolResult(
        content=list(as_content(reply)),
        structured_content=structured,
        is_error=is_error or bool(reply.said),
    )


def as_content(reply: HelperReply) -> list[TextContent | ImageContent]:
    if reply.screen is None:
        return [TextContent(type="text", text=reply.note or "Done.")]
    screen = reply.screen
    where = (
        f", display {screen.display} of {screen.displays} ({screen.display_name})"
        if screen.displays > 1
        else ""
    )
    about = (
        f"Screen: {screen.width}x{screen.height} pixels{where}. "
        f"Front app: {screen.app or 'unknown'}."
    )
    if (region := screen.region) is not None:
        about = (
            f"Zoomed {region.zoom:g}x into ({region.x}, {region.y}) {region.width}x"
            f"{region.height} of the last screenshot: {screen.width}x{screen.height} pixels; "
            "click in these pixels until the next screenshot. "
            f"Front app: {screen.app or 'unknown'}."
        )
    if (pointer := screen.pointer) is not None:
        about += (
            f" The user's pointer is at ({pointer.x}, {pointer.y})."
            if pointer.inside
            else f" The user's pointer is outside this view, beyond ({pointer.x}, {pointer.y})."
        )
    return [
        TextContent(type="text", text=f"{reply.note} {about}".strip()),
        ImageContent(type="image", data=screen.image_base64, mime_type="image/jpeg"),
    ]


def clean_typed(text: str) -> str:
    clean = one_line(text)
    if not clean:
        raise ToolError("text must not be empty")
    return clean


def one_line(text: str) -> str:
    """Line breaks become spaces, other control characters go."""
    return _CONTROL.sub("", re.sub(r"[\r\n\t]+", " ", text)).strip()


def checked_url(url: str) -> str:
    """Only web addresses: no files, scripts or other apps' schemes."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ToolError("only http and https addresses can be opened")
    if re.search(r"\s", parts.netloc):
        raise ToolError(f"“{parts.netloc}” has a space in it: write the site's name without one")
    return re.sub(r"\s", "%20", parts.geturl())
