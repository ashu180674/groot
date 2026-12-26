"""Discord: direct messages from your own bot to you.

They go to whoever made the bot and to nobody else. Each is one plain request, so
notifications arrive even while Groot's connection for talking to you
(`integrations/discord/bot.py`) is down. Discord's servers see the text.
"""

from typing import Any

import httpx2

from groot.errors import NotifyError
from groot.integrations.discord.account import API_URL, REFUSED_TOKEN, TEAM_OWNED, not_invited
from groot.notify.base import Notifier

SUPPRESS_EMBEDS = 1 << 2  # no link previews


class DiscordNotifier(Notifier):
    name = "discord"
    body_limit = 1800  # Discord allows 2000 characters per message

    def __init__(
        self, bot_token: str, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        if not bot_token:
            raise NotifyError("set GROOT_DISCORD_BOT_TOKEN to your bot's token")
        # Discord asks every bot for a name of this form.
        self._headers = {
            "Authorization": f"Bot {bot_token}",
            "User-Agent": "DiscordBot (self-hosted, 1)",
        }
        self._transport = transport
        self._application_id = ""
        self._chat_id: str | None = None

    async def _deliver(self, title: str, body: str) -> None:
        payload = {
            "content": f"**{title}**\n{body}",
            "flags": SUPPRESS_EMBEDS,
            "allowed_mentions": {"parse": []},  # never ping anyone
        }
        try:
            async with httpx2.AsyncClient(
                timeout=20.0, headers=self._headers, transport=self._transport
            ) as http:
                if self._chat_id is None:
                    self._chat_id = await self._open_chat(http)
                await self._ask(http, "POST", f"/channels/{self._chat_id}/messages", payload)
        except httpx2.HTTPError:
            # The request holds the token, so the exception text is not repeated.
            raise NotifyError("could not reach Discord") from None

    async def _open_chat(self, http: httpx2.AsyncClient) -> str:
        """The bot's private chat with whoever made it."""
        application = await self._ask(http, "GET", "/oauth2/applications/@me")
        if application.get("team"):
            raise NotifyError(TEAM_OWNED)
        self._application_id = application["id"]
        owner = {"recipient_id": application["owner"]["id"]}
        chat_id: str = (await self._ask(http, "POST", "/users/@me/channels", owner))["id"]
        return chat_id

    async def _ask(
        self, http: httpx2.AsyncClient, method: str, path: str, payload: object = None
    ) -> dict[str, Any]:
        response = await http.request(method, f"{API_URL}{path}", json=payload)
        match response.status_code:
            case 401:
                raise NotifyError(REFUSED_TOKEN)
            case 403:
                raise NotifyError(not_invited(self._application_id))
            case status if response.is_error:
                raise NotifyError(f"Discord refused the message ({status})")
        answer: dict[str, Any] = response.json()
        return answer
