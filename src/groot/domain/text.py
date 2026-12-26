"""Text hygiene for anything written by other people or sent off the machine."""

import re

_URL = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_MARKDOWN_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_SPACE = re.compile(r"[ \t]+")
_EMAIL = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")


def strip_links(text: str) -> str:
    """Remove URLs and markdown links/images, keeping link text.

    Untrusted text loses its links before the model sees it, and outgoing
    notifications lose theirs so no client fetches a preview.
    """
    text = _MARKDOWN_LINK.sub(r"\1", text)
    text = _URL.sub("[link removed]", text)
    return _SPACE.sub(" ", text).strip()


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def same_words(one: str, other: str) -> bool:
    """Whether two titles read the same, whatever their case and spacing."""
    return _plain(one) == _plain(other)


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def is_email(value: str) -> bool:
    """A plain address like ariel@example.com: no name, brackets or lists."""
    return bool(_EMAIL.match(value))
