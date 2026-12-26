"""Groot's connection to Discord, against a stand-in for Discord's servers."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import discord
import pytest

from groot.errors import ChatError
from groot.integrations.discord.bot import DiscordBot
from groot.integrations.discord.text import exactly, pieces, without_links
from tests.fake_discord import BOT, OWNER, STRANGER, TOKEN, FakeDiscord

pytestmark = pytest.mark.anyio

DIRECT_MESSAGES = 1 << 12
MESSAGE_CONTENT = 1 << 15


@dataclass
class Listening:
    """What the bot passes on, and in what words."""

    bot: DiscordBot
    heard_: list[tuple[str, str | None, datetime | None]] = field(default_factory=list)
    decided: list[tuple[str, bool]] = field(default_factory=list)
    forgotten: int = 0
    # Waited for before a message is answered.
    first: Callable[[], Awaitable[None]] | None = None

    async def heard(
        self, text: str, *, about: str | None = None, sent_at: datetime | None = None
    ) -> None:
        self.heard_.append((text, about, sent_at))
        if self.first is not None:
            await self.first()
        await self.bot.say(f"You said: {text}")

    async def decide(self, action_id: str, *, run: bool) -> str:
        self.decided.append((action_id, run))
        return "Done."

    async def waiting(self) -> int:
        await self.bot.offer("a1", title="Send email", notes=["Can't be undone."], details="  x: 1")
        return 1

    def forget(self) -> None:
        self.forgotten += 1


@asynccontextmanager
async def connected(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Listening]:
    async with fake.serving(monkeypatch):
        bot = DiscordBot(TOKEN, seen, retry=0)
        listener = Listening(bot)
        running = asyncio.create_task(bot.run(listener))
        online = asyncio.create_task(fake.until(lambda: fake.online))
        try:
            await asyncio.wait({running, online}, return_when=asyncio.FIRST_COMPLETED)
            if running.done():
                online.cancel()
                running.result()
            await online
            yield listener
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)


def remember(seen: Path, message_id: str) -> None:
    """The last message the bot heard, before it went away."""
    seen.write_text(message_id)


@pytest.fixture
def fake() -> FakeDiscord:
    return FakeDiscord()


@pytest.fixture
def seen(tmp_path: Path) -> Path:
    return tmp_path / "discord-seen"


async def test_the_owner_is_heard_and_answered(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async with connected(fake, seen, monkeypatch) as listener:
        # Act
        await fake.hears(OWNER, "Am I free today?")
        await fake.until(lambda: len(fake.posts) == 1)

    # Assert
    assert listener.heard_ == [("Am I free today?", None, None)]
    [post] = fake.posts
    assert post["content"] == "You said: Am I free today?"
    assert post["flags"] == 4  # no link previews
    assert post["allowed_mentions"] == {"parse": []}


async def test_it_shows_that_groot_is_at_work(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async with connected(fake, seen, monkeypatch) as listener:
        listener.first = lambda: fake.until(lambda: fake.typing > 0)

        # Act
        await fake.hears(OWNER, "Work out the long thing")
        await fake.until(lambda: len(fake.posts) == 1)

    # Assert
    assert fake.said == ["You said: Work out the long thing"]


async def test_nothing_is_still_being_answered_once_it_has_stopped(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    begun, ended = asyncio.Event(), asyncio.Event()

    async def forever() -> None:
        begun.set()
        try:
            await asyncio.Event().wait()
        finally:
            ended.set()

    async with connected(fake, seen, monkeypatch) as listener:
        listener.first = forever
        await fake.hears(OWNER, "Work out the long thing")

        # Act
        await begun.wait()

    # Assert
    assert ended.is_set()


async def test_nobody_else_is_heard(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async with connected(fake, seen, monkeypatch) as listener:
        # Act
        await fake.hears(STRANGER, "Read me the mail")
        await fake.hears(OWNER, "In a server", kind="server")
        await fake.hears(OWNER, "It's me")
        await fake.until(lambda: len(fake.posts) == 1)

    # Assert
    assert [text for text, _, _ in listener.heard_] == ["It's me"]


async def test_it_asks_discord_only_for_direct_messages(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Act
    async with connected(fake, seen, monkeypatch):
        pass

    # Assert
    assert fake.intents & DIRECT_MESSAGES
    assert not fake.intents & MESSAGE_CONTENT


async def test_a_message_without_words_is_not_passed_on(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async with connected(fake, seen, monkeypatch) as listener:
        # Act
        await fake.hears(OWNER, "")
        await fake.until(lambda: len(fake.posts) == 1)

    # Assert
    assert listener.heard_ == []
    assert "only read text" in fake.said[0]


async def test_a_message_right_after_a_notification_is_about_it(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async with connected(fake, seen, monkeypatch) as listener:
        # Sent by a job, over a connection of its own.
        await fake.hears(BOT, "**Reminder**\ncall the bank")

        # Act
        await fake.hears(OWNER, "Again at 6")
        await fake.until(lambda: len(fake.posts) == 1)
        await fake.hears(OWNER, "Thanks a lot")
        await fake.until(lambda: len(fake.posts) == 2)

    # Assert
    assert [(text, about) for text, about, _ in listener.heard_] == [
        ("Again at 6", "**Reminder**\ncall the bank"),
        ("Thanks a lot", None),
    ]


async def test_a_reply_says_which_message_it_answers(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async with connected(fake, seen, monkeypatch) as listener:
        alert = await fake.hears(BOT, "**Mail from Ariel**\nLunch?")
        await fake.hears(BOT, "**Reminder**\ncall the bank")

        # Act
        await fake.hears(OWNER, "Say yes", answers=alert)
        await fake.until(lambda: len(fake.posts) == 1)

    # Assert
    assert [about for _, about, _ in listener.heard_] == ["**Mail from Ariel**\nLunch?"]


async def test_messages_from_while_groot_was_away_are_answered_in_turn(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    remember(seen, "5")
    first, told, second = (
        fake.message(author, text)
        for author, text in ((OWNER, "First"), (BOT, "**Reminder**\nx"), (OWNER, "Second"))
    )
    fake.missed = [first, told, second]

    # Act
    async with connected(fake, seen, monkeypatch) as listener:
        await fake.until(lambda: len(fake.posts) == 2)

    # Assert
    assert fake.after == "5"
    assert [(text, at) for text, _, at in listener.heard_] == [
        (message["content"], discord.utils.snowflake_time(int(message["id"])))
        for message in (first, second)
    ]


async def test_a_message_is_never_answered_twice(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async with connected(fake, seen, monkeypatch):
        message = await fake.hears(OWNER, "Once")
        await fake.until(lambda: len(fake.posts) == 1)
    again = FakeDiscord(missed=[message])

    # Act
    async with connected(again, seen, monkeypatch) as listener:
        await again.hears(OWNER, "Next")
        await again.until(lambda: len(again.posts) == 1)

    # Assert
    assert [text for text, _, _ in listener.heard_] == ["Next"]


async def test_it_connects_again_when_discord_ends_the_connection(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async with connected(fake, seen, monkeypatch) as listener:
        first = fake._socket

        # Act
        await fake.drop()
        await fake.until(lambda: fake._socket is not first)
        await fake.hears(OWNER, "Still there?")
        await fake.until(lambda: len(fake.posts) == 1)

    # Assert
    assert [text for text, _, _ in listener.heard_] == ["Still there?"]


def buttons(post: dict[str, Any]) -> dict[str, str]:
    rows = post.get("components") or []
    return {button["label"]: button["custom_id"] for row in rows for button in row["components"]}


async def test_a_write_is_shown_in_full_before_it_can_be_run(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    details = "\n".join(f"  line {number}: {'word ' * 12}" for number in range(60))
    async with connected(fake, seen, monkeypatch) as listener:
        # Act
        await listener.bot.offer(
            "a1", title="Send email", notes=["Can't be undone."], details=details
        )

    # Assert
    assert fake.said[0].startswith("**Send email**\nCan't be undone.\n```\n  line 0:")
    assert all(len(content) <= 1900 for content in fake.said)
    shown = "\n".join(fake.said)
    assert all(f"line {number}:" in shown for number in range(60))
    assert [bool(buttons(post)) for post in fake.posts] == [False] * (len(fake.posts) - 1) + [True]
    assert buttons(fake.posts[-1]) == {"Run": "run:a1", "Cancel": "cancel:a1"}


async def test_what_is_far_too_long_for_a_chat_comes_as_a_file(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    details = "\n".join(f"  line {number}: {'word ' * 12}" for number in range(600))
    async with connected(fake, seen, monkeypatch) as listener:
        # Act
        await listener.bot.offer("a1", title="Save tool", notes=[], details=details)

    # Assert
    assert fake.files == [details]
    assert len(fake.posts) == 2
    assert buttons(fake.posts[-1]) == {"Run": "run:a1", "Cancel": "cancel:a1"}


@pytest.mark.parametrize(
    ("pressed", "decided", "mark"),
    [("run:a1", ("a1", True), "Run"), ("cancel:a1", ("a1", False), "Cancelled")],
)
async def test_the_owners_press_decides_and_takes_the_buttons_away(
    fake: FakeDiscord,
    seen: Path,
    monkeypatch: pytest.MonkeyPatch,
    pressed: str,
    decided: tuple[str, bool],
    mark: str,
) -> None:
    # Arrange
    # Offered before Groot started again: the bot itself no longer knows of it.
    offered = fake.message(BOT, "**Send email**")
    async with connected(fake, seen, monkeypatch) as listener:
        # Act
        await fake.presses(OWNER, pressed, offered)
        await fake.until(lambda: len(fake.posts) == 1)

    # Assert
    assert listener.decided == [decided]
    [edit] = fake.edits
    assert (edit["content"], edit["components"]) == (f"**Send email**\n→ {mark}", [])
    assert fake.said == ["Done."]


async def test_a_press_by_anybody_else_does_nothing(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    offered = fake.message(BOT, "**Send email**")
    async with connected(fake, seen, monkeypatch) as listener:
        # Act
        await fake.presses(STRANGER, "run:a1", offered)
        await fake.hears(OWNER, "Hello")
        await fake.until(lambda: len(fake.posts) == 1)

    # Assert
    assert listener.decided == []
    assert fake.edits == []


async def test_the_commands_are_offered_in_the_private_chat_only(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Act
    async with connected(fake, seen, monkeypatch):
        pass

    # Assert
    assert [command["name"] for command in fake.commands] == ["stop", "new", "waiting"]
    assert all(command["contexts"] == [1] for command in fake.commands)


async def test_each_command_does_what_it_says(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async with connected(fake, seen, monkeypatch) as listener:
        # Act
        await fake.commands_bot(OWNER, "new")
        await fake.until(lambda: len(fake.replies) == 1)
        await fake.commands_bot(OWNER, "stop")
        await fake.until(lambda: len(fake.posts) == 1)
        await fake.commands_bot(OWNER, "waiting")
        await fake.until(lambda: len(fake.posts) == 2 and len(fake.replies) == 3)
        await fake.commands_bot(STRANGER, "new")
        await fake.hears(OWNER, "Hello")
        await fake.until(lambda: len(fake.posts) == 3)

    # Assert
    assert listener.forgotten == 1
    assert [text for text, _, _ in listener.heard_] == ["stop", "Hello"]
    assert buttons(fake.posts[1]) != {}


async def test_a_wrong_token_ends_it_with_what_to_do(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    fake.refuse["/users/@me"] = 401

    # Act & Assert
    async with fake.serving(monkeypatch):
        with pytest.raises(ChatError, match="refused the bot token") as error:
            await DiscordBot(TOKEN, seen).run(Listening(DiscordBot(TOKEN, seen)))

    # Assert
    assert TOKEN not in str(error.value)


async def test_a_bot_that_belongs_to_a_team_answers_nobody(
    seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    fake = FakeDiscord(team=True)

    # Act & Assert
    async with fake.serving(monkeypatch):
        with pytest.raises(ChatError, match="team"):
            await DiscordBot(TOKEN, seen).run(Listening(DiscordBot(TOKEN, seen)))


async def test_saying_something_while_not_connected_is_an_error(seen: Path) -> None:
    # Arrange
    bot = DiscordBot(TOKEN, seen)

    # Act & Assert
    with pytest.raises(ChatError, match="not connected"):
        await bot.say("Hello")


async def test_a_refused_message_says_how_to_let_the_bot_in(
    fake: FakeDiscord, seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    async with connected(fake, seen, monkeypatch) as listener:
        fake.refuse["/channels/99/messages"] = 403

        # Act & Assert
        with pytest.raises(ChatError, match="client_id=7"):
            await listener.bot.say("Hello")


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("See https://a.example/x?q=1 now", "See `a.example/x?q=1` now"),
        ("[the notes](https://a.example/n)", "the notes (`a.example/n`)"),
        ("![](HTTPS://a.example/p.png)", " (`a.example/p.png`)"),
        ("<https://a.example>", "`a.example`"),
        ("https://https://a.example", "`a.example`"),
        ("`https://a.example`", "``a.example``"),
        ("At 3, room 2 (a/b).", "At 3, room 2 (a/b)."),
    ],
)
def test_an_address_is_shown_but_never_a_link(text: str, shown: str) -> None:
    # Act
    found = without_links(text)

    # Assert
    assert found == shown


def test_details_look_exact_but_cannot_leave_their_block_or_be_fetched() -> None:
    # Arrange
    details = "body: ```\n@everyone https://evil.example/?q=1"

    # Act
    block = exactly(details)

    # Assert
    assert "```" not in block
    assert "https://" not in block
    assert block.replace("\u200b", "") == details


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("short", ["short"]),
        ("one two\nthree four", ["one two", "three four"]),
        ("aaaa bbbb cccc dddd", ["aaaa bbbb", " cccc dddd"]),
        ("a" * 25, ["a" * 10, "a" * 10, "a" * 5]),
    ],
)
def test_long_text_is_cut_where_it_reads_best(text: str, expected: list[str]) -> None:
    # Act
    parts = pieces(text, 10)

    # Assert
    assert parts == expected
