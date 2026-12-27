"""The board server: Groot's whiteboard, where it draws what is better seen than heard.

It keeps the cards and checks that they can be drawn. A card is either a short text
(domain/board/markup.py) or live: the name of a tool that only reads. This server never
calls that tool. The service does (core/board.py), each time the card is looked at, so
what it returns costs the model nothing and is never kept.

Drawing touches only Groot's own board and one call undoes it, so it runs without a
confirmation, as an answer would. What is read back from it may repeat other people's
text: the registry marks `look` untrusted. Keeping, taking down and putting back one card
from the board itself are the user's own clicks, and internal.
"""

from datetime import datetime, timedelta
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from groot.domain.board.blocks import BoardError
from groot.domain.board.data import View
from groot.domain.board.markup import parse
from groot.domain.text import same_words
from groot.servers.local import LocalServer
from groot.servers.whiteboard.store import BoardStore, Card, Face

BODY_CHARS = 12_000
# More than anyone looks at: past it, the oldest card nobody keeps is taken down.
MAX_UP = 40
# How long a card that was taken down can be put back.
UNDO_FOR = timedelta(days=1)

Title = Annotated[str, Field(min_length=1, max_length=80, pattern=r"\S")]


def build_server(store: BoardStore, *, tz: ZoneInfo, retention: timedelta) -> MCPServer:
    server = LocalServer("whiteboard", instructions="Groot's whiteboard, which the user looks at.")

    def now() -> datetime:
        return datetime.now(tz)

    def titled(title: str) -> Card | None:
        return next((card for card in store.up() if same_words(card.face.title, title)), None)

    def found(title: str) -> Card:
        card = titled(title)
        if card is None:
            # Titles may be other people's words: only `look`, marked so, gives them.
            raise ToolError(f"no card {title!r}: see what there is with look")
        return card

    def known(card_id: str) -> Card:
        card = store.get(card_id)
        if card is None:
            raise ToolError(f"there is no card {card_id!r}")
        return card

    @server.tool()
    def show(
        title: Title,
        body: str = "",
        add: bool = False,
        live: str = "",
        arguments: dict[str, Any] | None = None,
        view: View = "auto",
        fields: list[str] | None = None,
        wide: bool | None = None,
        keep: bool | None = None,
    ) -> dict[str, Any]:
        """Draw a card on the user's whiteboard. One with the same title is redrawn, or with
        `add` gets `body` under what it has.

        `body` is markdown (tables, lists, - [x] boxes) and these fenced blocks, one row a line:
        ```stats: label | value | note
        ```chart bar (or line, area, pie): first Day | Tea | Coffee, then Mon | 3 | 5
        ```timeline: when | what | note
        ```flow: A -> B -> C: label
        ```sketch 100x60 (y goes down): box x y w h words, circle x y r words,
        text x y words, arrow x y x y words, line x y x y. A colour may follow the shape's
        name: green yellow red blue gray.

        To show what a tool returns, never copy it: instead of `body` give `live`, the name of
        a tool that only reads or of a made tool, and its `arguments`. Groot fetches it for
        the card and keeps it current; you are told only what came. `view` and `fields` (its
        columns, in order) say how to draw it.
        `wide` is for big tables and drawings. `keep` only if the user wants it to stay.
        """
        old = titled(title)
        if body and live:
            raise ToolError("give body or live, not both")
        if add and not body:
            raise ToolError("add needs a body")
        if add and old is not None and old.face.live:
            raise ToolError("a live card shows only what its tool returns: use another title")
        if not body and not live and old is None:
            raise ToolError("nothing to draw: give body or live")
        is_wide = wide if wide is not None else old is not None and old.face.wide
        if live:
            face = Face(
                title=title.strip(),
                live=live.strip(),
                arguments=arguments or {},
                view=view,
                fields=fields or [],
                wide=is_wide,
            )
        else:
            before = "" if old is None else old.face.body
            text = f"{before}\n\n{body}" if add and before else body or before
            if len(text) > BODY_CHARS:
                raise ToolError(f"over {BODY_CHARS} characters: use live, or more than one card")
            try:
                parse(body)
            except BoardError as exc:
                raise ToolError(str(exc)) from exc
            if body:
                face = Face(title=title.strip(), body=text, wide=is_wide)
            else:
                assert old is not None
                face = Face(**vars(old.face) | {"wide": is_wide})
        kept = keep if keep is not None else old is not None and old.kept
        if old is None:
            card = store.add(face, now(), kept=kept)
            tidy()
        else:
            card = store.change(old, face, now(), kept=kept)
        return {"id": card.id, "shown": face.title}

    def tidy() -> None:
        loose = [card for card in store.up() if not card.kept]
        too_many = len(store.up()) - MAX_UP
        if too_many > 0:
            store.take_down([card.id for card in loose[-too_many:]], now())

    @server.tool()
    def look(title: str = "") -> dict[str, Any]:
        """What is on the user's whiteboard: each card's title and kind. With `title`, that
        card's text, to change it."""
        if title:
            card = found(title)
            face = card.face
            if face.live:
                return {"title": face.title, "live": face.live, "arguments": face.arguments}
            return {"title": face.title, "body": face.body}
        return {
            "cards": [
                {"id": card.id, "title": card.face.title}
                | ({"live": card.face.live} if card.face.live else {})
                | ({"kept": True} if card.kept else {})
                for card in store.up()
            ]
        }

    @server.tool()
    def clear(titles: list[str] | None = None, undo: bool = False) -> dict[str, Any]:
        """Take cards off the whiteboard by title, or without titles all but the kept ones.
        `undo` puts back what was taken off last or, with a title, how that card was before
        its last change."""
        if undo and titles:
            for card in [found(title) for title in titles]:
                if card.previous is None:
                    raise ToolError(f"{card.face.title!r} was never changed")
                store.change(card, card.previous, now(), kept=card.kept)
            return {"put_back": len(titles)}
        if undo:
            cards = store.last_down()
            for card in cards:
                store.put_back(card.id)
            return {"put_back": len(cards)}
        cards = (
            [found(title) for title in titles]
            if titles
            else [card for card in store.up() if not card.kept]
        )
        store.take_down([card.id for card in cards], now())
        return {"taken_off": len(cards)}

    @server.tool()
    def window(open: bool) -> dict[str, Any]:
        """Open the whiteboard on the user's screen as it is, also when it is empty, or close
        it. It stays open until they want it closed."""
        # The service tells the screens (core/board.py): what is open where isn't kept.
        return {"open": open}

    @server.tool()
    def cards() -> dict[str, Any]:
        """Internal: everything on the board, ready to draw."""
        return {
            "cards": [
                {
                    "id": card.id,
                    "title": card.face.title,
                    "kept": card.kept,
                    "wide": card.face.wide,
                    "changed": card.changed_at.astimezone(tz).isoformat(timespec="milliseconds"),
                    "live": card.face.live,
                    "arguments": card.face.arguments,
                    "view": card.face.view,
                    "fields": card.face.fields,
                    "blocks": [
                        block.model_dump(mode="json")
                        for block in parse(card.face.body, strict=False)
                    ],
                }
                for card in store.up()
            ]
        }

    @server.tool()
    def keep_card(card_id: str, keep: bool) -> dict[str, Any]:
        """Internal: the user wants a card to stay, or no longer."""
        store.keep(known(card_id).id, kept=keep)
        return {"id": card_id}

    @server.tool()
    def remove_card(card_id: str) -> dict[str, Any]:
        """Internal: the user took a card down."""
        store.take_down([known(card_id).id], now())
        return {"id": card_id}

    @server.tool()
    def put_back_card(card_id: str) -> dict[str, Any]:
        """Internal: the user put back a card they took down."""
        store.put_back(known(card_id).id)
        return {"id": card_id}

    @server.tool()
    def not_drawn(card_id: str) -> dict[str, Any]:
        """Internal: what a card was just told to show can't be, so it is as it was before."""
        store.unchange(known(card_id))
        return {"id": card_id}

    @server.tool()
    def purge_cards() -> dict[str, Any]:
        """Internal: drop for good what is off the board, and what nobody kept for long."""
        moment = now()
        purged = store.purge(down_before=moment - UNDO_FOR, changed_before=moment - retention)
        return {"purged": purged}

    return server
