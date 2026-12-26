"""Linux notifications: a desktop banner, and for reminders a chime and a voice.

The banner is `notify-send` (libnotify) and needs a desktop session. A machine
without one (a Raspberry Pi with only a speaker) can't show it, so select
Telegram or Discord as well there: they carry the text and this one reads
reminders aloud. Only for a Groot on this machine.
"""

import html
import shutil

from groot.errors import NotifyError
from groot.notify.base import Notifier
from groot.notify.process import run
from groot.notify.speech import Reader

BANNER_TIMEOUT_SECONDS = 10


class LinuxNotifier(Notifier):
    name = "linux"

    def __init__(self, reader: Reader) -> None:
        self._reader = reader

    async def _deliver(self, title: str, body: str) -> None:
        command = shutil.which("notify-send")
        if command is None:
            raise NotifyError("Linux notifications need notify-send: install libnotify-bin")
        # Desktops render markup in the body, and it can hold other people's text.
        shown = html.escape(body, quote=False)
        await run(
            [command, "--app-name=Groot", "--", title or "Groot", shown],
            what="Linux notification",
            seconds=BANNER_TIMEOUT_SECONDS,
        )

    async def _speak(self, text: str) -> None:
        await self._reader.chime()
        await self._reader.read(text)
