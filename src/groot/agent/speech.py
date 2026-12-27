"""A reply sent to a voice client a sentence at a time while the model writes it.

The voice client starts speaking the first sentence instead of waiting for the
whole reply. A mark is never sent. A reply marked silent, because the user asked
not to hear it, is only shown. A reply the model marks quiet after
a step on the Mac may stay unspoken, so it is held back and the client decides
with the whole reply in hand, as before; anywhere else the mark can't keep a
reply quiet, so it streams like any other. A reply with another request queued
behind it is held back too: the client stops listening for corrections once it
speaks, and the next task still needs them. A reply cut off half way is written
again from the start by the adapter: what was said of it is not said twice.
"""

import re
from collections.abc import Callable
from unicodedata import category

from groot.agent.prompt import EXPAND, NOT_FOR_ME, QUIET_MARK, SILENT_MARK

# Receives one sentence (or line) of the reply, in order.
Say = Callable[[str], None]


def _marked(*marks: str) -> re.Pattern[str]:
    """The marks and what the model puts after them ("[quiet]: Opened.")."""
    either = "|".join(re.escape(mark) for mark in marks)
    return re.compile(rf"(?:{either})[\s:;,.\-\u2013\u2014]*", re.IGNORECASE)


QUIET = _marked(QUIET_MARK)
SILENT = _marked(SILENT_MARK)
MARKS = _marked(QUIET_MARK, SILENT_MARK)

# Marks, joiners and skin tones that go with a picture to make one emoji.
_WITH_EMOJI = frozenset({"Mn", "Cf", "Sk"})


def reaction_in(text: str) -> str:
    """The one emoji the model put after saying words weren't meant for it, or "".
    Anything else there is dropped: Groot has nothing to say to other people's talk."""
    _, _, after = text.lower().partition(NOT_FOR_ME)
    emoji = after.strip()
    pictures = [part for part in emoji.split("\u200d") if part]
    whole = pictures and all(
        category(part[0]) == "So" and all(category(c) in _WITH_EMOJI for c in part[1:])
        for part in pictures
    )
    return emoji if whole else ""


# A sentence ends at . ! ? followed by space, or at a line break. Only once the
# space has come is it certain: "3.5" and "e.g." without one stay together.
_BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n+")


class SpokenReply:
    """Collects one model turn's text as it streams and sends each sentence
    once it is complete. `may_stay_quiet` says whether a quiet mark could keep
    this reply unspoken (see `_keep_quiet` in the loop), and `held()`, asked
    before the first sentence goes, whether it must wait for the whole result.
    `overhearing` says it may turn out that nobody spoke to Groot: then nothing
    is said."""

    def __init__(
        self,
        say: Say,
        *,
        may_stay_quiet: bool,
        held: Callable[[], bool] = lambda: False,
        overhearing: bool = False,
    ) -> None:
        self._say = say
        self._may_stay_quiet = may_stay_quiet
        self._held = held
        self._overhearing = overhearing
        self._said: list[str] = []
        self._parts: list[str] = []
        self._pending: list[str] = []
        self._quiet = False

    def feed(self, delta: str) -> None:
        """Only scan the new text and the character just before it. A sentence
        boundary can straddle two deltas, as in "Hello." followed by " "."""
        if not delta or self._quiet:
            return
        self._parts.append(delta)
        if self._overhearing:
            # The model can put the marker after a complete sentence.
            return
        previous = self._pending[-1][-1:] if self._pending else ""
        end = 0
        for match in _BOUNDARY.finditer(previous + delta, len(previous)):
            end = match.end() - len(previous)
        if not end:
            self._pending.append(delta)
            return
        self._pending.append(delta[:end])
        self._send("".join(self._pending))
        self._pending = [delta[end:]] if end < len(delta) else []

    def finish(self, text: str) -> bool:
        """Send what remains once the loop has accepted the final answer."""
        if self._quiet or (self._overhearing and NOT_FOR_ME in text.lower()):
            return False
        written = "".join(self._parts).strip()
        if not written or not text.strip().endswith(written):
            # An adapter that didn't stream, or a retry after a lost connection.
            return self._go_on(text)
        self._send(written if self._overhearing else "".join(self._pending))
        return bool(self._said)

    def _go_on(self, text: str) -> bool:
        """The reply was cut off after some of it was said, and `text` is it
        written again: says what follows the part already said. False when
        nothing was said, or the words are others, so all of it must be."""
        if not self._said:
            return False
        sentences = _sentences(MARKS.sub("", text))
        if self._said[0] not in sentences:
            return False
        rest = sentences[sentences.index(self._said[0]) :]
        same = 0
        for before, now in zip(self._said, rest, strict=False):
            if before != now:
                break
            same += 1
        for sentence in rest[same:]:
            self._say(sentence)
        return True

    def _send(self, text: str) -> None:
        if not self._said:
            text = text.lstrip()
            mark = MARKS.match(text)
            unheard = SILENT.match(text) or (mark and self._may_stay_quiet)
            if text.strip() == EXPAND or self._held() or unheard:
                self._quiet = True
                return
            if mark:
                text = text[mark.end() :]
        for sentence in _sentences(text):
            self._said.append(sentence)
            self._say(sentence)


def _sentences(text: str) -> list[str]:
    return [sentence.strip() for sentence in _BOUNDARY.split(text) if sentence.strip()]
