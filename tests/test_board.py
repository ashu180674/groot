"""Groot's whiteboard: its server, what follows a drawing in the loop, and live cards."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError as Refused

from groot.agent.loop import AgentLoop, AgentRun
from groot.agent.prompt import BOARD_GUIDE
from groot.agent.routing import Scope, selected
from groot.config import Settings
from groot.core.board import FRESH_SECONDS, NO_SCREEN, OUTSIDE_SECONDS, UNSEEN, Board, CardView
from groot.domain.board.blocks import Table
from groot.domain.permissions import PermissionLevel
from groot.errors import ToolError
from groot.llm.base import ModelTurn, ToolOutcome
from groot.servers.whiteboard.server import MAX_UP, build_server
from groot.servers.whiteboard.store import BoardStore, Face
from groot.storage.actions import ActionStore
from groot.storage.database import connect
from groot.storage.writes import WriteLog
from groot.tools.hub import ToolHub
from groot.tools.registry import ServerSpec
from tests.conftest import IST, ScriptedProvider, shipped_spec, text_turn, tool_turn

NOW = datetime(2026, 7, 24, 9, 0, tzinfo=IST)
KEEP_FOR = timedelta(days=30)
SHOW = "whiteboard__show"
WINDOW = "whiteboard__window"
LIVE: dict[str, object] = {"title": "Stock", "live": "shop__stock"}

SHOP = ServerSpec(
    name="shop",
    command="x",
    untrusted_content=True,
    tool_permissions={
        "stock": PermissionLevel.READ,
        "sell": PermissionLevel.PRIVATE_WRITE,
        "buy": PermissionLevel.IRREVERSIBLE_WRITE,
    },
)

pytestmark = pytest.mark.anyio


class Shop:
    """Another server: `stock` only reads, `sell` changes what it returns."""

    def __init__(self) -> None:
        self.left = 5
        self.reads = 0
        self.closed = False

    def server(self) -> MCPServer:
        server = MCPServer("shop")

        @server.tool()
        def stock() -> dict[str, Any]:
            """What is left."""
            self.reads += 1
            if self.closed:
                raise Refused("closed today")
            return {"items": [{"item": "Tea", "left": self.left}]}

        @server.tool()
        def sell() -> str:
            """Sell one."""
            self.left -= 1
            return "sold"

        @server.tool()
        def buy() -> str:
            """Buy one."""
            return "bought"

        return server


@dataclass
class Room:
    """The board with what it hangs in: a loop, a hub and the shop."""

    hub: ToolHub
    agent: AgentLoop
    board: Board
    writes: WriteLog
    provider: ScriptedProvider
    shop: Shop
    time: float = 1000.0

    async def ask(self) -> AgentRun:
        return await self.agent.run("show me", self.agent.start(""), now=NOW, request_id="r1")

    async def call(self, tool: str, **arguments: object) -> str:
        """Calls the server as the loop would, without what follows."""
        found = self.hub.lookup(tool)
        assert found is not None
        return (await self.hub.call(found, arguments)).content

    async def cards(self) -> list[CardView]:
        return (await self.board.view()).cards

    async def settled(self) -> None:
        """Waits for what is read on its own after a change."""
        await asyncio.gather(*self.board.reading)

    @property
    def outcome(self) -> ToolOutcome:
        """What the model was told of its first call."""
        return self.provider.outcomes[0]


def table_of(card: CardView) -> list[tuple[str, ...]]:
    (block,) = card.blocks
    assert isinstance(block, Table)
    return list(block.rows)


@asynccontextmanager
async def room(
    settings: Settings,
    *turns: ModelTurn,
    store: BoardStore | None = None,
    shop_spec: ServerSpec = SHOP,
) -> AsyncIterator[Room]:
    conn = connect(settings.db_path)
    provider = ScriptedProvider(settings, [*turns, text_turn("There.")])
    server = build_server(store or BoardStore(None), tz=IST, retention=KEEP_FOR)
    shop = Shop()
    async with ToolHub([(shipped_spec("whiteboard"), server), (shop_spec, shop.server())]) as hub:
        writes = WriteLog(conn)
        agent = AgentLoop(provider, hub, ActionStore(conn), writes=writes, max_rounds=5)
        board = Board(hub, agent.read_live, IST, clock=lambda: here.time)
        hub.on_change, agent.follow = board.changed, board.follow
        here = Room(hub, agent, board, writes, provider, shop)
        yield here
        await board.close()
    conn.close()


# Drawing


async def test_a_drawing_is_put_up_without_asking_and_kept_in_history(settings: Settings) -> None:
    # Arrange
    drawing: dict[str, object] = {"title": "Plan", "body": "- [ ] Pack"}

    async with room(settings, tool_turn((SHOW, drawing))) as here:
        # Act
        run = await here.ask()

        # Assert
        (card,) = await here.cards()
        assert (card.title, card.kept, card.source) == ("Plan", False, "")
        assert [block.kind for block in card.blocks] == ["list"]
        assert run.proposals == []
        (write,) = here.writes.since(NOW)
        assert (write.tool, write.ref) == (SHOW, card.id)


async def test_what_cannot_be_drawn_goes_back_to_the_model(settings: Settings) -> None:
    # Arrange
    wrong: dict[str, object] = {"title": "Sales", "body": "```chart bar\nMon | lots\n```"}

    async with room(settings, tool_turn((SHOW, wrong))) as here:
        # Act
        await here.ask()

        # Assert
        assert here.outcome.is_error
        assert "line 2: 'lots' is not a number" in here.outcome.content
        assert await here.cards() == []
        assert here.writes.since(NOW) == []


async def test_the_same_title_redraws_the_card_and_undo_brings_it_back(settings: Settings) -> None:
    async with room(settings) as here:
        # Arrange
        await here.call(SHOW, title="Plan", body="One")
        await here.call(SHOW, title="plan ", body="Two", keep=True)

        # Act
        await here.call("whiteboard__clear", titles=["Plan"], undo=True)

        # Assert
        (card,) = await here.cards()
        assert [block.model_dump()["text"] for block in card.blocks] == ["One"]
        assert card.kept


async def test_adding_keeps_what_the_card_has(settings: Settings) -> None:
    async with room(settings) as here:
        # Arrange
        await here.call(SHOW, title="Plan", body="One", wide=True)

        # Act
        await here.call(SHOW, title="Plan", body="Two", add=True)

        # Assert
        (card,) = await here.cards()
        assert [block.model_dump()["text"] for block in card.blocks] == ["One", "Two"]
        assert card.wide


@pytest.mark.parametrize(
    ("arguments", "why"),
    [
        ({"title": "X"}, "nothing to draw"),
        ({"title": "X", "body": "a", "live": "shop__stock"}, "not both"),
        ({"title": "X", "add": True}, "add needs a body"),
        ({"title": "Stock", "body": "a", "add": True}, "use another title"),
        ({"title": "X", "body": "a" * 12_001}, "over 12000 characters"),
    ],
)
async def test_a_drawing_that_makes_no_sense_is_refused(
    settings: Settings, arguments: dict[str, object], why: str
) -> None:
    async with room(settings) as here:
        # Arrange
        await here.call(SHOW, **LIVE)

        # Act
        answer = await here.call(SHOW, **arguments)

        # Assert
        assert why in answer


async def test_clearing_leaves_what_is_kept_and_can_be_undone(settings: Settings) -> None:
    async with room(settings) as here:
        # Arrange
        await here.call(SHOW, title="Kept", body="a", keep=True)
        await here.call(SHOW, title="Loose", body="b")

        # Act
        cleared = await here.call("whiteboard__clear")
        left = [card.title for card in await here.cards()]
        await here.call("whiteboard__clear", undo=True)

        # Assert
        assert json.loads(cleared) == {"taken_off": 1}
        assert left == ["Kept"]
        assert [card.title for card in await here.cards()] == ["Kept", "Loose"]


async def test_a_full_board_lets_go_of_the_oldest_loose_card(settings: Settings) -> None:
    async with room(settings) as here:
        # Arrange
        await here.call(SHOW, title="First, kept", body="a", keep=True)
        for number in range(MAX_UP):
            await here.call(SHOW, title=f"Card {number}", body="a")

        # Act
        titles = [card.title for card in await here.cards()]

        # Assert
        assert len(titles) == MAX_UP
        assert titles[0] == "First, kept"
        assert "Card 0" not in titles


# Live cards


async def test_a_live_card_shows_what_the_model_never_reads(settings: Settings) -> None:
    async with room(settings, tool_turn((SHOW, LIVE))) as here:
        # Act
        run = await here.ask()

        # Assert
        (card,) = await here.cards()
        assert table_of(card) == [("Tea", "5")]
        assert (card.source, card.problem) == ("shop: stock", "")
        assert "1 row (Item, Left)" in here.outcome.content
        assert "Tea" not in here.outcome.content
        assert run.tools_called == [SHOW]


async def test_a_live_card_of_other_peoples_text_taints_the_conversation(
    settings: Settings,
) -> None:
    async with room(settings, tool_turn((SHOW, LIVE))) as here:
        # Arrange
        chat = here.agent.start("")

        # Act
        await here.agent.run("show the stock", chat, now=NOW, request_id="r1")

        # Assert
        assert chat.state.read_untrusted


async def test_a_drawing_of_its_own_does_not_taint_the_conversation(settings: Settings) -> None:
    async with room(settings, tool_turn((SHOW, {"title": "A", "body": "b"}))) as here:
        # Arrange
        chat = here.agent.start("")

        # Act
        await here.agent.run("draw", chat, now=NOW, request_id="r1")

        # Assert
        assert not chat.state.read_untrusted


@pytest.mark.parametrize(
    "tool", ["shop__sell", "shop__buy", "shop__steal", "whiteboard__cards", "gone"]
)
async def test_only_what_reads_can_be_live(settings: Settings, tool: str) -> None:
    # Arrange
    card: dict[str, object] = {"title": "Stock", "live": tool}

    async with room(settings, tool_turn((SHOW, card))) as here:
        # Act
        await here.ask()

        # Assert
        assert here.outcome.is_error
        assert here.outcome.content.startswith("Not drawn: ")
        assert here.shop.left == 5
        assert await here.cards() == []


async def test_a_live_card_that_fails_leaves_the_one_before_as_it_was(settings: Settings) -> None:
    async with room(settings, tool_turn((SHOW, LIVE))) as here:
        # Arrange
        await here.call(SHOW, title="Stock", body="Ask me")
        here.shop.closed = True

        # Act
        await here.ask()

        # Assert
        (card,) = await here.cards()
        assert "closed today" in here.outcome.content
        assert card.source == ""
        assert [block.kind for block in card.blocks] == ["text"]


async def test_a_change_on_its_server_is_seen_on_the_card(settings: Settings) -> None:
    turns = [tool_turn((SHOW, LIVE)), tool_turn(("shop__sell", {}))]
    async with room(settings, *turns) as here:
        # Act
        await here.ask()
        await here.settled()

        # Assert
        (card,) = await here.cards()
        assert table_of(card) == [("Tea", "4")]
        assert here.shop.reads == 2


async def test_looking_again_reads_only_what_is_not_fresh(settings: Settings) -> None:
    async with room(settings, tool_turn((SHOW, LIVE))) as here:
        # Arrange
        await here.ask()

        # Act
        await here.board.refresh()
        fresh = here.shop.reads
        here.time += FRESH_SECONDS + 1
        await here.board.refresh()

        # Assert
        assert (fresh, here.shop.reads) == (1, 2)


async def test_a_server_the_user_added_is_asked_again_less_often(settings: Settings) -> None:
    # Arrange
    added = ServerSpec(
        name="shop",
        command="x",
        added=True,
        untrusted_content=True,
        tool_permissions={"stock": PermissionLevel.READ},
    )

    async with room(settings, tool_turn((SHOW, LIVE)), shop_spec=added) as here:
        await here.ask()

        # Act
        here.time += FRESH_SECONDS + 1
        await here.board.refresh()
        soon = here.shop.reads
        here.time += OUTSIDE_SECONDS
        await here.board.refresh()

        # Assert
        assert (soon, here.shop.reads) == (1, 2)


async def test_a_card_keeps_what_it_showed_when_its_tool_fails_later(settings: Settings) -> None:
    async with room(settings, tool_turn((SHOW, LIVE))) as here:
        # Arrange
        await here.ask()
        here.shop.closed = True
        (card,) = await here.cards()

        # Act
        await here.board.refresh(card.id)

        # Assert
        (card,) = await here.cards()
        assert card.problem == "closed today"
        assert table_of(card) == [("Tea", "5")]


async def test_what_a_live_card_showed_is_never_on_disk(settings: Settings, tmp_path: Path) -> None:
    # Arrange
    path = tmp_path / "board.db"

    async with room(settings, tool_turn((SHOW, LIVE)), store=BoardStore(path)) as here:
        # Act
        await here.ask()

    # Assert
    assert b"shop__stock" in path.read_bytes()
    assert b"Tea" not in path.read_bytes()
    assert path.stat().st_mode & 0o777 == 0o600


# Clients


async def test_a_client_hears_of_a_change_and_then_waits(settings: Settings) -> None:
    async with room(settings) as here:
        # Arrange
        first = await here.board.next(None, 0)
        assert first is not None
        waiting = asyncio.ensure_future(here.board.next(first.revision, 5))
        await asyncio.sleep(0)

        # Act
        await here.board.keep(
            json.loads(await here.call(SHOW, title="A", body="b"))["id"], keep=True
        )
        heard = await waiting

        # Assert
        assert heard is not None
        assert [(card.title, card.kept) for card in heard.cards] == [("A", True)]
        assert await here.board.next(heard.revision, 0.01) is None


async def test_the_model_is_told_when_no_screen_shows_the_board(settings: Settings) -> None:
    # Arrange
    drawing = tool_turn((SHOW, {"title": "A", "body": "b"}))

    async with room(settings, drawing, text_turn("ok"), drawing) as here:
        # Act
        await here.ask()
        await here.board.next("old", 0)
        await here.ask()

        # Assert
        unseen, seen = here.provider.outcomes
        assert UNSEEN in unseen.content
        assert UNSEEN not in seen.content


async def test_an_empty_board_is_opened_on_the_screen_that_shows_it(settings: Settings) -> None:
    async with room(settings, tool_turn((WINDOW, {"open": True}))) as here:
        # Arrange
        first = await here.board.next(None, 0)
        assert first is not None

        # Act
        await here.ask()
        heard = await here.board.next(first.revision, 0)

        # Assert
        assert not here.outcome.is_error
        assert first.window is None
        assert heard is not None and heard.window is not None
        assert heard.window.open
        assert heard.cards == []


async def test_asking_again_is_told_from_the_time_before(settings: Settings) -> None:
    # Arrange
    turns = [tool_turn((WINDOW, {"open": open})) for open in (True, False)]

    async with room(settings, turns[0], text_turn("ok"), turns[1]) as here:
        seen = []

        # Act
        for _ in turns:
            await here.board.next("old", 0)
            await here.ask()
            seen.append((await here.board.view()).window)
        await here.call(SHOW, title="A", body="b")
        after = (await here.board.view()).window

        # Assert
        opened, closed = seen
        assert opened is not None and closed is not None
        assert (opened.open, closed.open) == (True, False)
        assert opened.id != closed.id
        assert after == closed


async def test_the_model_is_told_when_there_is_no_screen_to_open_the_board_on(
    settings: Settings,
) -> None:
    async with room(settings, tool_turn((WINDOW, {"open": True}))) as here:
        # Act
        await here.ask()

        # Assert
        assert here.outcome.is_error
        assert here.outcome.content == NO_SCREEN
        assert (await here.board.view()).window is None


async def test_a_card_the_user_takes_off_can_be_put_back(settings: Settings) -> None:
    async with room(settings) as here:
        # Arrange
        card_id = json.loads(await here.call(SHOW, title="A", body="b"))["id"]
        await here.board.remove(card_id)
        gone = await here.cards()

        # Act
        await here.board.restore(card_id)

        # Assert
        assert gone == []
        assert [card.id for card in await here.cards()] == [card_id]


async def test_a_click_on_a_card_that_is_gone_says_so(settings: Settings) -> None:
    async with room(settings) as here:
        # Act & Assert
        with pytest.raises(ToolError, match="there is no card 'zz'"):
            await here.board.remove("zz")


# What the model is given


async def test_the_model_is_taught_the_board_only_when_it_has_one(settings: Settings) -> None:
    async with room(settings) as here:
        # Act
        here.agent.start("")

        # Assert
        assert "whiteboard" in here.provider.systems[0]
        names = [tool.name for tool in here.provider.tools]
        assert [name for name in names if name.startswith("whiteboard__")] == [
            "whiteboard__clear",
            "whiteboard__look",
            "whiteboard__show",
            "whiteboard__window",
        ]
        assert set(names) >= {t.name for t in selected(here.hub.specs(), Scope.PERSONAL)}
        assert SHOW in {t.name for t in selected(here.hub.specs(), Scope.PERSONAL)}


async def test_a_task_behind_the_windows_is_not_told_to_draw_unasked(settings: Settings) -> None:
    async with room(settings) as here:
        # Act
        here.agent.start("", background=True)

        # Assert
        assert BOARD_GUIDE not in here.provider.systems[0]
        assert SHOW in {tool.name for tool in here.provider.tools}


async def test_looking_at_the_board_is_reading_what_others_may_have_written(
    settings: Settings,
) -> None:
    async with room(settings, tool_turn(("whiteboard__look", {}))) as here:
        # Arrange
        await here.call(SHOW, title="Mail", body="From Ariel")
        await here.call(SHOW, **LIVE)
        chat = here.agent.start("")

        # Act
        await here.agent.run("what is on the board?", chat, now=NOW, request_id="r1")

        # Assert
        listed = json.loads(here.outcome.content)["cards"]
        assert [(card["title"], card.get("live")) for card in listed] == [
            ("Stock", "shop__stock"),
            ("Mail", None),
        ]
        assert chat.state.read_untrusted


# Cleaning up


def test_old_cards_go_for_good_but_kept_ones_stay() -> None:
    # Arrange
    store = BoardStore(None)
    old, lately = NOW - timedelta(days=40), NOW - timedelta(hours=1)
    store.add(Face("Old", "a"), old, kept=False)
    store.add(Face("Old, kept", "a"), old, kept=True)
    taken = store.add(Face("Taken off", "a"), lately, kept=False)
    just_now = store.add(Face("Just taken off", "a"), lately, kept=False)
    store.take_down([taken.id], NOW - timedelta(days=2))
    store.take_down([just_now.id], lately)

    # Act
    purged = store.purge(down_before=NOW - timedelta(days=1), changed_before=NOW - KEEP_FOR)

    # Assert
    assert purged == 2
    assert [card.face.title for card in store.up()] == ["Old, kept"]
    assert store.get(just_now.id) is not None
