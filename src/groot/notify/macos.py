"""macOS notifications: a banner on this Mac, and for reminders a chime and a voice.

The banner, the chime and the system voice are built-in commands (`osascript`,
`afplay`, `say`). Text travels as script arguments or on stdin, never inside a
script or as an option, so nothing in a reminder can change what runs. Only for
a Groot on your Mac.
"""

from groot.notify.base import Notifier
from groot.notify.process import run
from groot.notify.speech import SPEECH_TIMEOUT_SECONDS, Reader

OSASCRIPT = "/usr/bin/osascript"
AFPLAY = "/usr/bin/afplay"
SAY = "/usr/bin/say"
SCRIPT = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
CHIME = "/System/Library/Sounds/Glass.aiff"
BANNER_TIMEOUT_SECONDS = 10


class MacNotifier(Notifier):
    name = "macos"

    def __init__(self, *, voice: str = "", reader: Reader | None = None) -> None:
        """`voice` is a `say` voice; a `reader` reads instead of `say`."""
        self._voice = voice
        self._reader = reader

    async def _deliver(self, title: str, body: str) -> None:
        await run(
            [OSASCRIPT, "-e", SCRIPT, title or "Groot", body],
            what="macOS notification",
            seconds=BANNER_TIMEOUT_SECONDS,
        )

    async def _speak(self, text: str) -> None:
        await run([AFPLAY, CHIME], what="the chime", seconds=BANNER_TIMEOUT_SECONDS)
        if self._reader is not None:
            await self._reader.read(text)
            return
        voice = ["-v", self._voice] if self._voice else []
        await run(
            [SAY, *voice],
            stdin=text,
            what="speaking the reminder",
            seconds=SPEECH_TIMEOUT_SECONDS,
        )
