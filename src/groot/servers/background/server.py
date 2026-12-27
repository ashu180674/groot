"""The background server: steps in a window that stays behind the others.

For a task the user asked for "in the background". The macOS helper reads the
window through Accessibility and presses a control by its name, so nothing
comes to the front, the pointer doesn't move and the user keeps typing where
they were. Text goes into a one-line field the same way, as its value. What needs
the front (keys, menus, dragging, a click at a position) isn't here: such a step
would land in the wrong app, or take the user's place. The task then says what is
left, and the user can have it finished in front.

The helper is the guard, as for the `computer` server, and stricter, because
nobody is watching: it acts only while it follows a background task the user
asked for, refuses the same apps and password fields, and asks before more
kinds of button. No picture is taken: a covered window may not have drawn its
latest state, but its controls and text are current. They are other people's
text, so the registry marks the server `untrusted_content`.
"""

from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from groot.servers.computer.helper import Helper
from groot.servers.computer.server import AppName, Name, Url, WindowTitle, checked_url, one_line

# The longest one step may wait for something to appear.
WAIT_LIMIT = 600
# Longer than any step: the wait above, or a yes the user hasn't given yet.
HELPER_SECONDS = WAIT_LIMIT + 60.0

Seconds = Annotated[float, Field(ge=1, le=WAIT_LIMIT)]
Words = Annotated[str, Field(min_length=1, max_length=200)]
Which = Annotated[int, Field(ge=1, le=200)]
FieldText = Annotated[str, Field(max_length=1000)]


def build_server(helper: Helper) -> MCPServer:
    server = MCPServer(
        "background",
        instructions="Working in a window behind the others, without taking the user's place.",
    )

    async def step(action: str, **arguments: object) -> str:
        given = {name: value for name, value in arguments.items() if value is not None}
        command: dict[str, Any] = {"action": action, "background": True, **given}
        reply = await helper.send(command)
        return "\n".join(part for part in (reply.note, reply.window) if part) or "Done."

    @server.tool()
    async def list_windows() -> str:
        """The windows open on every display and desktop: app, title and place."""
        return await step("windows")

    @server.tool()
    async def look(
        app: AppName, title: WindowTitle | None = None, find: Words | None = None
    ) -> str:
        """Read a window of `app`, wherever it is: its controls and text in reading
        order, one per line, such as [button] Reply or [checkbox, on] Weekly. Later
        steps in that app stay in this window. `title` picks one by its title.
        `find` returns only the lines with those words, for a window too long to
        read whole."""
        return await step("look", app=app, title=title, find=find)

    @server.tool()
    async def press(
        app: AppName, element: Name, which: Which | None = None, title: WindowTitle | None = None
    ) -> str:
        """Press the one button, link, tab or checkbox named `element` in the app's
        window, and read the window again. The name must be as `look` shows it. When
        several have it, nothing is pressed without `which`: 1 for the first that
        `look` lists. A button that sends, buys, deletes, accepts or shares first asks
        the user."""
        return await step("press", app=app, element=element, which=which, title=title)

    @server.tool()
    async def fill(
        app: AppName, field: Name, text: FieldText, title: WindowTitle | None = None
    ) -> str:
        """Put `text` in the one-line field named `field`, in place of what it holds,
        without the keyboard. It submits nothing: press the button for that."""
        return await step("fill", app=app, field=field, text=text, title=title)

    @server.tool()
    async def close_tab(app: AppName, tab: Words) -> str:
        """Close the one browser tab whose title has the words `tab`."""
        return await step("close_tab", app=app, tab=tab)

    @server.tool()
    async def wait_for(
        app: AppName, text: Words, seconds: Seconds = 60, title: WindowTitle | None = None
    ) -> str:
        """Wait until the app's window has a control or a line with `text`, such as
        "Export complete": the way to sit out something slow."""
        return await step("wait_for", app=app, text=text, seconds=seconds, title=title)

    @server.tool()
    async def open_app(name: AppName) -> str:
        """Open an app behind the others, or do nothing if it is running."""
        return await step("open_app", name=name)

    @server.tool()
    async def open_url(url: Url, app: AppName | None = None) -> str:
        """Open a web address in a new tab of the user's browser, or of `app`, behind the
        other windows: the only way to a new tab, so don't look for a blank one first.
        Refused while the user is working in that browser."""
        return await step("open_url", url=checked_url(url), app=app)

    @server.tool()
    async def confirm(text: Words) -> str:
        """Ask the user before anything that sends, posts, submits, buys, books,
        deletes or shares: say exactly what will happen ("send the invoice to
        Ariel"). A card shows it; go on only if they say yes."""
        return await step("confirm", text=one_line(text))

    @server.tool()
    async def interrupt() -> dict[str, bool]:
        """Internal: the user stopped the task, so the step under way ends."""
        await step("interrupt")
        return {"interrupted": True}

    return server
