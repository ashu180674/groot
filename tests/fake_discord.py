"""A stand-in for Discord's servers on this machine: the few REST routes and the gateway
the bot uses. The real client library talks to it, so tests cover what goes over the wire
without ever reaching Discord."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import discord
import pytest
import yarl
from aiohttp import WSMsgType, web

BOT, OWNER, STRANGER, CHAT = 7, 42, 66, 99
TOKEN = "secret-bot-token"


def user(user_id: int) -> dict[str, Any]:
    return {
        "id": str(user_id),
        "username": f"user{user_id}",
        "discriminator": "0",
        "global_name": None,
        "avatar": None,
        "bot": user_id == BOT,
    }


def answer(data: object, status: int = 200) -> web.Response:
    """JSON as Discord sends it: the library takes no charset in its type."""
    return web.Response(
        body=json.dumps(data).encode(), status=status, content_type="application/json"
    )


@dataclass
class FakeDiscord:
    """`missed` is what the chat holds that the bot has not seen; `refuse` gives the status
    for a path that is refused."""

    team: bool = False
    missed: list[dict[str, Any]] = field(default_factory=list)
    refuse: dict[str, int] = field(default_factory=dict)
    # What reached Discord.
    posts: list[dict[str, Any]] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    edits: list[dict[str, Any]] = field(default_factory=list)
    replies: list[dict[str, Any]] = field(default_factory=list)
    commands: list[dict[str, Any]] = field(default_factory=list)
    typing: int = 0
    intents: int = 0
    after: str | None = None
    _next_id: int = 1000
    _socket: web.WebSocketResponse | None = None
    _sequence: int = 0
    _changed: asyncio.Condition = field(default_factory=asyncio.Condition)

    @property
    def said(self) -> list[str]:
        return [post["content"] for post in self.posts]

    async def until(self, met: Callable[[], bool]) -> None:
        async with asyncio.timeout(5), self._changed:
            await self._changed.wait_for(met)

    async def _note(self) -> None:
        async with self._changed:
            self._changed.notify_all()

    def message(
        self,
        author: int,
        content: str,
        *,
        answers: dict[str, Any] | None = None,
        kind: str = "",
    ) -> dict[str, Any]:
        self._next_id += 1
        found: dict[str, Any] = {
            # Newer than any id made from today's clock.
            "id": str(discord.utils.time_snowflake(discord.utils.utcnow()) + (self._next_id << 32)),
            "channel_id": str(CHAT),
            "author": user(author),
            "content": content,
            "timestamp": "2026-12-25T08:35:00+00:00",
            "edited_timestamp": None,
            "tts": False,
            "mention_everyone": False,
            "mentions": [],
            "mention_roles": [],
            "attachments": [],
            "embeds": [],
            "pinned": False,
            "type": 0,
            "components": [],
        }
        if answers is not None:
            found["type"] = 19
            found["message_reference"] = {"message_id": answers["id"], "channel_id": str(CHAT)}
            found["referenced_message"] = answers
        if kind == "server":
            found["guild_id"] = "5"
        return found

    async def dispatch(self, event: str, data: dict[str, Any]) -> None:
        assert self._socket is not None
        self._sequence += 1
        await self._socket.send_json({"op": 0, "t": event, "s": self._sequence, "d": data})

    async def hears(self, author: int, content: str, **more: Any) -> dict[str, Any]:
        """Somebody writes in the bot's private chat."""
        message = self.message(author, content, **more)
        await self.dispatch("MESSAGE_CREATE", message)
        return message

    async def presses(self, who: int, custom_id: str, message: dict[str, Any]) -> None:
        await self._interacts(
            who, 3, {"component_type": 2, "custom_id": custom_id}, message=message
        )

    async def commands_bot(self, who: int, name: str) -> None:
        command = {"id": "300", "name": name, "type": 1}
        await self._interacts(who, 2, command)

    async def _interacts(self, who: int, kind: int, data: dict[str, Any], **more: Any) -> None:
        self._next_id += 1
        await self.dispatch(
            "INTERACTION_CREATE",
            {
                "id": str(self._next_id),
                "application_id": str(BOT),
                "type": kind,
                "token": "interaction-token",
                "version": 1,
                "attachment_size_limit": 1,
                "channel": {"id": str(CHAT), "type": 1, "recipients": [user(who)]},
                "channel_id": str(CHAT),
                "user": user(who),
                "locale": "en-US",
                "entitlements": [],
                "authorizing_integration_owners": {},
                "context": 1,
                "data": data,
                **more,
            },
        )

    async def drop(self) -> None:
        """The connection ends for good: the bot must sign in again."""
        assert self._socket is not None
        await self._socket.close(code=4009)

    # What the bot asks.

    @web.middleware
    async def _guard(self, request: web.Request, handler: Any) -> web.StreamResponse:
        path = request.path.removeprefix("/api/v10")
        if (status := self.refuse.get(path)) is not None:
            return answer({"message": "no", "code": 0}, status=status)
        response: web.StreamResponse = await handler(request)
        return response

    async def _me(self, _: web.Request) -> web.Response:
        return answer(user(BOT))

    async def _application(self, _: web.Request) -> web.Response:
        team: dict[str, Any] = {
            "id": "5",
            "name": "Us",
            "icon": None,
            "owner_user_id": str(OWNER),
            "members": [],
        }
        return answer(
            {
                "id": str(BOT),
                "name": "groot",
                "description": "",
                "icon": None,
                "bot_public": False,
                "bot_require_code_grant": False,
                "owner": user(OWNER),
                "verify_key": "",
                "flags": 0,
                "team": team if self.team else None,
            }
        )

    async def _sync(self, request: web.Request) -> web.Response:
        self.commands = await request.json()
        return answer([])

    async def _open_chat(self, _: web.Request) -> web.Response:
        return answer({"id": str(CHAT), "type": 1, "recipients": [user(OWNER)]})

    async def _post(self, request: web.Request) -> web.Response:
        if request.content_type == "application/json":
            payload = await request.json()
        else:
            form = await request.post()
            payload = json.loads(str(form.get("payload_json", "{}")))
            part = form["files[0]"]
            assert isinstance(part, web.FileField)
            self.files.append(part.file.read().decode())
        message = self.message(BOT, payload.get("content") or "")
        if "nonce" in payload:
            message["nonce"] = payload["nonce"]
        self.posts.append(payload | {"content": message["content"], "id": message["id"]})
        if self._socket is not None:
            await self.dispatch("MESSAGE_CREATE", message)
        await self._note()
        return answer(message)

    async def _history(self, request: web.Request) -> web.Response:
        self.after = request.query.get("after")
        page, self.missed = self.missed, []
        # Discord gives the newest first.
        return answer(page[::-1])

    async def _type(self, _: web.Request) -> web.Response:
        self.typing += 1
        await self._note()
        return web.Response(status=204)

    async def _callback(self, request: web.Request) -> web.Response:
        payload = await request.json()
        (self.edits if payload["type"] == 7 else self.replies).append(payload["data"])
        await self._note()
        return answer({"interaction": {"id": "1", "type": 3}})

    async def _gateway(self, request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.send_json({"op": 10, "d": {"heartbeat_interval": 45_000}})
        async for frame in socket:
            if frame.type is not WSMsgType.TEXT:
                break
            sent = json.loads(frame.data)
            if sent["op"] == 1:
                await socket.send_json({"op": 11})
            elif sent["op"] == 6:
                # It can't carry on where it was: sign in again.
                await socket.send_json({"op": 9, "d": False})
            elif sent["op"] == 2:
                self.intents = sent["d"]["intents"]
                self._socket = socket
                await self.dispatch(
                    "READY",
                    {
                        "v": 10,
                        "user": user(BOT),
                        "guilds": [],
                        "session_id": "s",
                        "resume_gateway_url": str(request.url.with_scheme("ws").with_path("/")),
                        "application": {"id": str(BOT), "flags": 0},
                    },
                )
                await self._note()
        return socket

    @property
    def online(self) -> bool:
        return self._socket is not None

    @asynccontextmanager
    async def serving(self, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
        app = web.Application(middlewares=[self._guard])
        api = "/api/v10"
        app.add_routes(
            [
                web.get("/", self._gateway),
                web.get(f"{api}/users/@me", self._me),
                web.get(f"{api}/oauth2/applications/@me", self._application),
                web.put(f"{api}/applications/{BOT}/commands", self._sync),
                web.post(f"{api}/users/@me/channels", self._open_chat),
                web.post(f"{api}/channels/{CHAT}/messages", self._post),
                web.get(f"{api}/channels/{CHAT}/messages", self._history),
                web.post(f"{api}/channels/{CHAT}/typing", self._type),
                web.post(f"{api}/interactions/{{id}}/{{token}}/callback", self._callback),
            ]
        )
        runner = web.AppRunner(app, shutdown_timeout=0.1)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        host, port = runner.addresses[0][:2]
        monkeypatch.setattr("discord.http.Route.BASE", f"http://{host}:{port}{api}")
        monkeypatch.setattr(
            "discord.gateway.DiscordWebSocket.DEFAULT_GATEWAY", yarl.URL(f"ws://{host}:{port}/")
        )

        async def at_once(self: discord.Client, shard_id: int | None, *, initial: bool) -> None:
            """The library waits 5 seconds before it signs in again."""

        monkeypatch.setattr("discord.Client.before_identify_hook", at_once)
        try:
            yield
        finally:
            await runner.cleanup()
