"""Text as Discord shows it: cut to its limit, and with no address it could fetch.

A chat app may open the links in a message by itself, to show a preview. An answer can
repeat what a stranger wrote, and an address can carry a secret away, so none is ever
sent as a link: answers show it as code without its `https://`, which a person can
still copy, and a write's details show it exactly, with a zero-width space inside.
"""

import re

_BREAK = "\u200b"
_MASKED = re.compile(r"!?\[([^\]]*)\]\(\s*<?(https?://[^\s)>]*)[^)]*\)", re.IGNORECASE)
_ADDRESS = re.compile(r"<?(?:https?://)+([^\s`<>()]*)>?", re.IGNORECASE)
_SCHEME = re.compile(r"(https?:)(//)", re.IGNORECASE)


def without_links(text: str) -> str:
    """An answer whose addresses are readable, but not links."""
    text = _MASKED.sub(r"\1 (\2)", text)
    return _ADDRESS.sub(r"`\1`", text)


def exactly(text: str) -> str:
    """What a write holds, for a code block: it looks as it is, and can't end the block."""
    text = _SCHEME.sub(rf"\1{_BREAK}\2", text)
    return text.replace("``", f"`{_BREAK}`")


def pieces(text: str, limit: int) -> list[str]:
    """`text` in parts of at most `limit` characters, cut between lines, else words."""
    parts = []
    while len(text) > limit:
        line, word = text.rfind("\n", 1, limit + 1), text.rfind(" ", 1, limit + 1)
        cut = next((at for at in (line, word) if at > 0), limit)
        parts.append(text[:cut])
        text = text[cut + 1 :] if cut == line else text[cut:]
    return [*parts, text]
