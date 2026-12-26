"""The connection to Discord: your bot, talking to you in direct messages.

Groot connects out to Discord and keeps that open, so nothing on this machine can be
reached from outside. The bot listens to one person, whoever made it, in their private
chat with it. Everything else it is sent is dropped here, unanswered: other people,
servers, and presses of a button by anybody else.

What a message means is the `Listener`'s to decide (`core/chat.py`).
"""

import asyncio
import contextlib
import io
import logging
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import aiohttp
import discord
from discord import app_commands

from groot.errors import ChatError
from groot.integrations.discord.account import REFUSED_TOKEN, TEAM_OWNED, not_invited
from groot.integrations.discord.text import exactly, pieces, without_links

log = logging.getLogger(__name__)

# Discord allows 2000 characters a message. A write's details leave room for its heading.
MESSAGE_CHARS = 1900
DETAILS_CHARS = 1300
# Text that takes more messages than this comes as a file instead.
MOST_MESSAGES = 8
# Discord shows "typing" for ten seconds at a time.
TYPING_SECONDS = 8.0

RUN, CANCEL = "run", "cancel"

# What can go wrong between here and Discord.
_FAILURES = (discord.DiscordException, aiohttp.ClientError, OSError, TimeoutError)


class Listener(Protocol):
    """Who the bot passes on to what the user does in the chat."""

    async def heard(
        self, text: str, *, about: str | None = None, sent_at: datetime | None = None
    ) -> None: ...

    async def decide(self, action_id: str, *, run: bool) -> str: ...

    async def waiting(self) -> int: ...

    def forget(self) -> None: ...


class DiscordBot:
    def __init__(self, token: str, seen_path: Path, *, retry: float = 30.0) -> None:
        """`seen_path` keeps the id of the last message heard, so those written while
        Groot was away are found; `retry` is how long to wait before connecting again."""
        self._token = token
        self._seen_path = seen_path
        self._retry = retry
        self._client: _Client | None = None

    async def run(self, listener: Listener) -> None:
        """Stays connected for as long as it runs. Raises ChatError when trying again
        would change nothing: the token is wrong, or the bot isn't one person's."""
        # It says so for every bot without voice; this one has none on purpose.
        discord.VoiceClient.warn_nacl = discord.VoiceClient.warn_dave = False
        while True:
            client = _Client(listener, self.say, _Seen(self._seen_path))
            self._client = client
            try:
                async with client:
                    await client.start(self._token)
            except discord.LoginFailure:
                raise ChatError(REFUSED_TOKEN) from None
            except _FAILURES as exc:
                log.warning("not connected to Discord (%s); trying again", type(exc).__name__)
            finally:
                self._client = None
            await asyncio.sleep(self._retry)

    async def say(self, text: str) -> None:
        parts = [part for part in pieces(without_links(text), MESSAGE_CHARS) if part.strip()]
        if len(parts) > MOST_MESSAGES:
            await self._connected.send(parts[0])
            await self._connected.send("The whole answer is in this file.", file=text)
            return
        for part in parts:
            await self._connected.send(part)

    async def offer(
        self, action_id: str, *, title: str, notes: Sequence[str], details: str
    ) -> None:
        """Shows a write in full. The buttons come last, once all of it has arrived."""
        heading = "\n".join([f"**{title}**", *notes])
        blocks = [f"```\n{part}\n```" for part in pieces(exactly(details), DETAILS_CHARS)]
        if len(blocks) > MOST_MESSAGES:
            await self._connected.send(heading, file=details)
            blocks = [f"**{title}**: this runs exactly what is in the file."]
        else:
            blocks[0] = f"{heading}\n{blocks[0]}"
        for block in blocks[:-1]:
            await self._connected.send(block)
        await self._connected.send(blocks[-1], deciding=action_id)

    @property
    def _connected(self) -> "_Client":
        if self._client is None:
            raise ChatError("Groot is not connected to Discord")
        return self._client


class _Seen:
    """The last message heard, kept by its id: they grow with time."""

    def __init__(self, path: Path) -> None:
        self._path = path
        try:
            self.last = int(path.read_text())
        except (OSError, ValueError):
            # The first time: what was written before isn't for Groot.
            self._keep(discord.utils.time_snowflake(discord.utils.utcnow()))

    def is_new(self, message_id: int) -> bool:
        """Whether it wasn't heard yet. From now on it was, even if answering it fails:
        a message that takes Groot down must not do so again."""
        if message_id <= self.last:
            return False
        self._keep(message_id)
        return True

    def _keep(self, message_id: int) -> None:
        self.last = message_id
        try:
            self._path.write_text(str(message_id))
        except OSError as exc:
            log.warning("cannot keep which Discord message was last (%s)", exc.strerror)


class _Say(Protocol):
    async def __call__(self, text: str) -> None: ...


class _Client(discord.Client):
    def __init__(self, listener: Listener, say: _Say, seen: _Seen) -> None:
        # Direct messages come with their text without the privileged "message content".
        intents = discord.Intents.none()
        intents.guilds = intents.dm_messages = True
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self._listener = listener
        self._say = say
        self._seen = seen
        self._owner: discord.User | None = None
        self._chat: discord.DMChannel | None = None
        # One message at a time is looked at; answering them overlaps.
        self._order = asyncio.Lock()
        # The notification right above what the user writes next, if there is one.
        self._notification: discord.Message | None = None
        # What is being answered now.
        self._going: set[asyncio.Task[Any]] = set()

    @contextmanager
    def _at_work(self) -> Iterator[None]:
        """Around everything done for the user: it ends with the connection."""
        task = asyncio.current_task()
        assert task is not None
        self._going.add(task)
        try:
            yield
        finally:
            self._going.discard(task)

    async def close(self) -> None:
        going = tuple(self._going)
        for task in going:
            task.cancel()
        await asyncio.gather(*going, return_exceptions=True)
        await super().close()

    # Sending

    async def send(
        self, text: str, *, file: str | None = None, deciding: str | None = None
    ) -> None:
        """One message to the owner. `file` goes with it whole; `deciding` puts the buttons
        for that write under it."""
        more: dict[str, Any] = {}
        if file is not None:
            more["file"] = discord.File(io.BytesIO(file.encode()), "groot.txt")
        if deciding is not None:
            more["view"] = _buttons(deciding)
        try:
            chat = await self._open_chat()
            await chat.send(text, suppress_embeds=True, **more)
        except discord.Forbidden:
            raise ChatError(not_invited(str(self.application_id))) from None
        except discord.HTTPException as exc:
            raise ChatError(f"Discord refused the message ({exc.status})") from None
        except _FAILURES:
            raise ChatError("could not reach Discord") from None

    async def _open_chat(self) -> discord.DMChannel:
        if self._chat is None:
            if self._owner is None:
                raise ChatError("Groot is not connected to Discord")
            self._chat = await self._owner.create_dm()
        return self._chat

    @asynccontextmanager
    async def _typing(self) -> AsyncIterator[None]:
        """Shows that Groot is at it. Only a nicety: when it fails, the work goes on."""

        async def keep() -> None:
            while True:
                with contextlib.suppress(ChatError, *_FAILURES):
                    await (await self._open_chat()).typing()
                await asyncio.sleep(TYPING_SECONDS)

        showing = asyncio.create_task(keep())
        try:
            yield
        finally:
            showing.cancel()

    # Hearing

    async def setup_hook(self) -> None:
        application = self.application
        if application is None or application.team is not None:
            raise ChatError(TEAM_OWNED)
        self._owner = application.owner
        try:
            await _commands(self, self._listener).sync()
        except _FAILURES as exc:
            # The chat works without them: "stop" and "new question" can be written.
            log.warning("Discord didn't take the commands (%s)", type(exc).__name__)

    def is_owner(self, user: discord.abc.User) -> bool:
        return self._owner is not None and user.id == self._owner.id

    async def on_connect(self) -> None:
        """Also after a longer break: what was written meanwhile is answered, in turn."""
        log.info("connected to Discord")
        with self._at_work():
            await self._catch_up()

    async def _catch_up(self) -> None:
        async with self._order:
            try:
                chat = await self._open_chat()
                since = discord.Object(self._seen.last)
                missed = [
                    message
                    async for message in chat.history(after=since, oldest_first=True, limit=None)
                    if self.is_owner(message.author) and self._seen.is_new(message.id)
                ]
            except _FAILURES as exc:
                log.warning("could not look for missed messages (%s)", type(exc).__name__)
                return
        for message in missed:
            await self._hear(message, sent_at=message.created_at)

    async def on_message(self, message: discord.Message) -> None:
        if not isinstance(message.channel, discord.DMChannel):
            return
        if message.author == self.user:
            # What is sent from here carries a nonce, and a command's reply says so: the
            # rest came from a job (`notify/discord.py`).
            told = message.nonce is None and message.interaction_metadata is None
            self._notification = message if told else None
            return
        if not self.is_owner(message.author):
            return
        async with self._order:
            if not self._seen.is_new(message.id):
                return
            above, self._notification = self._notification, None
        with self._at_work():
            await self._hear(message, above=above)

    async def _hear(
        self,
        message: discord.Message,
        *,
        above: discord.Message | None = None,
        sent_at: datetime | None = None,
    ) -> None:
        text = message.content.strip()
        if not text:
            await self._say("I can only read text here, so I couldn't open that.")
            return
        # What they chose to reply to, or else the notification right above.
        chosen = message.reference.resolved if message.reference else None
        if isinstance(chosen, discord.Message):
            above = chosen if chosen.author == self.user else None
        async with self._typing():
            await self._listener.heard(
                text, about=above.content if above else None, sent_at=sent_at
            )

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        """A press of Run or Cancel, also on what was offered before Groot restarted."""
        if interaction.type is not discord.InteractionType.component:
            return
        data: Mapping[str, object] = interaction.data or {}
        verb, _, action_id = str(data.get("custom_id", "")).partition(":")
        shown = interaction.message
        if not self.is_owner(interaction.user) or verb not in (RUN, CANCEL) or shown is None:
            return
        mark = "Run" if verb == RUN else "Cancelled"
        # First, so nobody can press twice. When Discord doesn't take it, the user is
        # told that the press failed, and so it must do nothing.
        await interaction.response.edit_message(content=f"{shown.content}\n→ {mark}", view=None)
        with self._at_work():
            async with self._typing():
                await self._say(await self._listener.decide(action_id, run=verb == RUN))


def _buttons(action_id: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for label, verb, style in (
        ("Run", RUN, discord.ButtonStyle.success),
        ("Cancel", CANCEL, discord.ButtonStyle.secondary),
    ):
        view.add_item(discord.ui.Button(label=label, style=style, custom_id=f"{verb}:{action_id}"))
    # Presses are heard in `on_interaction`, which needs no memory of what was offered.
    view.stop()
    return view


class _Commands(app_commands.CommandTree[_Client]):
    async def interaction_check(self, interaction: discord.Interaction[_Client], /) -> bool:
        return self.client.is_owner(interaction.user)


def _commands(client: _Client, listener: Listener) -> _Commands:
    """What Discord offers after a "/", in the private chat only."""
    tree = _Commands(client)
    in_private = app_commands.allowed_contexts(guilds=False, dms=True, private_channels=False)

    @tree.command(name="stop", description="Stop what Groot is working on")
    @in_private
    async def stop(interaction: discord.Interaction[_Client]) -> None:
        await interaction.response.send_message("Okay.")
        await listener.heard("stop")

    @tree.command(name="new", description="Start a new conversation")
    @in_private
    async def new(interaction: discord.Interaction[_Client]) -> None:
        listener.forget()
        await interaction.response.send_message("Your next message starts a new conversation.")

    @tree.command(name="waiting", description="Show what waits for your OK")
    @in_private
    async def waiting(interaction: discord.Interaction[_Client]) -> None:
        await interaction.response.send_message("Looking…")
        if not await listener.waiting():
            await client.send("Nothing waits for your OK.")

    return tree
