"""Redaction for the conversation trace: what is stored is safe to keep on disk.

Applied before anything reaches `trace.db`, on the trace's own writer thread,
never on the path of an answer. It removes secrets (keys, tokens, passwords,
private keys, values under secret-looking names), card numbers, the local part
of email addresses and binary blobs (a screenshot's base64), and shortens long
text. It is a safety net, not a guarantee: the trace is still owner-only and
deleted after `trace_retention_days`.
"""

import re
from typing import Any

REDACTED = "[redacted]"
TEXT_LIMIT = 4000

# Names whose values are secrets whatever they hold.
_SECRET_WORDS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "passphrase",
        "secret",
        "token",
        "apikey",
        "authorization",
        "auth",
        "cookie",
        "credential",
        "credentials",
        "otp",
        "privatekey",
        "accesskey",
        "clientsecret",
        "sessionid",
        "signature",
    }
)

_KEY_PARTS = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL
        ),
        "[private key]",
    ),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE), "Bearer " + REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[token]"),
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}"), "[api key]"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "[api key]"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "[api key]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[api key]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "[api key]"),
    (re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}"), "[token]"),
    # "password: hunter2", "api_key=abc", "my password is x": keep the name, drop the value.
    (
        re.compile(
            r"(?i)\b(pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|access[_-]?key|"
            r"client[_-]?secret|otp)\b(\"?\s*[:=]\s*\"?|\s+is\s+)([^\s\"',;}]+)"
        ),
        r"\1\2" + REDACTED,
    ),
    # Base64 runs too long to be words: images and other binary data.
    (re.compile(r"[A-Za-z0-9+/]{200,}={0,2}"), "[binary data]"),
)

# The same for any secret name, quoted as in code: `cookie='a b'`, `{'x_token': "c"}`.
_NAMED = re.compile(
    rf"(?i)(?<![\w-])([\w-]{{0,40}}?(?:{'|'.join(sorted(_SECRET_WORDS))}|(?:api|access|private)[_-]key|"
    r"client[_-]secret)[\w-]{0,40})([\"']?\s*[:=]\s*)(?!Bearer |\[redacted)"
    r"(\"(?:\\.|[^\"\\\n])*\"?|'(?:\\.|[^'\\\n])*'?|[^\s\"',;})\]]+)"
)
_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_CARD = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")


def _luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


def _named(match: re.Match[str]) -> str:
    name, between, value = match.groups()
    if not is_secret_name(name):
        return match.group()
    quote = value[0] if value[0] in "\"'" else ""
    return f"{name}{between}{quote}{REDACTED}{quote}"


def _card(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group())
    return "[card number]" if _luhn(digits) else match.group()


def is_secret_name(name: str) -> bool:
    """`api_key`, `clientSecret`, `X-Auth-Token`: names whose values are never kept."""
    parts = [part.lower() for part in _KEY_PARTS.findall(name)]
    joined = "".join(parts)
    return any(part in _SECRET_WORDS for part in parts) or any(
        word in joined for word in ("apikey", "accesskey", "privatekey", "clientsecret")
    )


def holds_secret(text: str) -> bool:
    """Whether `text` has a key, token or password written out in it."""
    return any(pattern.search(text) for pattern, _ in _PATTERNS)


def redact_text(text: str, limit: int = TEXT_LIMIT, *, emails: bool = True) -> str:
    """`emails=False` leaves addresses whole, where the user needs them back."""
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    text = _NAMED.sub(_named, text)
    text = _CARD.sub(_card, text)
    if emails:
        text = _EMAIL.sub(r"\1***@\2", text)
    if len(text) > limit:
        text = f"{text[:limit]}… [{len(text) - limit} more characters]"
    return text


def redact(value: Any, limit: int = TEXT_LIMIT) -> Any:
    """A JSON-like value with every string redacted and secret-named values dropped."""
    if isinstance(value, str):
        return redact_text(value, limit)
    if isinstance(value, dict):
        return {
            str(key): REDACTED if is_secret_name(str(key)) else redact(item, limit)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact(item, limit) for item in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    return redact_text(str(value), limit)
