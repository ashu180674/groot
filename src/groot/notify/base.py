"""Notifiers deliver to one fixed recipient per channel you select.

The model never gets a notifier as a tool. Jobs call it with finished text,
which is stripped of links first, and channels turn previews off as well.
"""

import asyncio
import logging
from abc import ABC, abstractmethod
from functools import cached_property
from typing import ClassVar

from groot.domain.text import strip_links, truncate
from groot.errors import NotifyError

TITLE_LIMIT = 120


class Notifier(ABC):
    name: str
    # Leaves room for the title within the channel's own message limit.
    body_limit: ClassVar[int] = 3500

    async def send(self, title: str, body: str) -> None:
        await self._deliver(
            truncate(strip_links(title), TITLE_LIMIT),
            truncate(strip_links(body), self.body_limit),
        )

    async def announce(self, text: str) -> None:
        """Say a short message aloud, where the channel can (a reminder on a Mac).

        Channels that cannot speak do nothing: the message was already sent.
        """
        async with self._one_voice:
            await self._speak(truncate(strip_links(text), self.body_limit))

    @cached_property
    def _one_voice(self) -> asyncio.Lock:
        """Jobs run side by side; what they say comes one after the other."""
        return asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return True

    @abstractmethod
    async def _deliver(self, title: str, body: str) -> None: ...

    async def _speak(self, text: str) -> None:
        return None


class MultiNotifier(Notifier):
    """Jobs record delivery once per item, so retry only if every channel failed."""

    def __init__(self, channels: list[Notifier], *, require_all: bool = False) -> None:
        self.channels = channels
        self.name = ", ".join(channel.name for channel in channels)
        self.require_all = require_all

    async def _deliver(self, title: str, body: str) -> None:
        async def attempt(channel: Notifier) -> str | None:
            try:
                await channel.send(title, body)
            except NotifyError:
                return channel.name
            return None

        results = await asyncio.gather(*(attempt(channel) for channel in self.channels))
        failed = [name for name in results if name is not None]
        if failed:
            message = f"Notification delivery failed on {', '.join(failed)}"
            if self.require_all or len(failed) == len(self.channels):
                raise NotifyError(message)
            logging.getLogger(__name__).warning(message)

    async def _speak(self, text: str) -> None:
        for channel in self.channels:
            await channel.announce(text)


class NullNotifier(Notifier):
    """No channel configured: jobs still run and are recorded as not sent."""

    name = "none"

    @property
    def enabled(self) -> bool:
        return False

    async def _deliver(self, title: str, body: str) -> None:
        return None
