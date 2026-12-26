"""Words that wake Groot or put it to sleep."""

import re
from difflib import SequenceMatcher

_NOT_WORD = re.compile(r"[^\w\s]+")


def words(text: str) -> list[str]:
    """Lower-case words, apostrophes dropped: "That's all!" is ["thats", "all"]."""
    return _NOT_WORD.sub(" ", text.lower().replace("'", "").replace("\u2019", "")).split()


def tokens(text: str) -> list[tuple[re.Match[str], str]]:
    """Each word where it stands in the text, with its form from `words`, so a
    part of the text can be cut out keeping its punctuation and casing. A
    recognizer can join punctuation to either word ("Groot,what's...")."""
    return [
        (token, token.group().lower().replace("'", "").replace("\u2019", ""))
        for token in re.finditer(r"[\w'\u2019]+", text)
    ]


def phrases(setting: str) -> list[list[str]]:
    """A comma-separated phrases setting, each phrase as its words."""
    return [said for said in (words(part) for part in setting.split(",")) if said]


def contains(text: str, wanted: list[list[str]]) -> bool:
    """Whether any of the phrases was said, as whole words, anywhere in the text."""
    spaced = f" {' '.join(words(text))} "
    return any(f" {' '.join(phrase)} " in spaced for phrase in wanted)


def occurrences(said: list[str], phrase: list[str]) -> int:
    """How many times the phrase appears, as whole words, in words from `words`."""
    return sum(said[at : at + len(phrase)] == phrase for at in range(len(said) - len(phrase) + 1))


def is_only(text: str, wanted: list[list[str]]) -> bool:
    """Whether the text is just one of the phrases, and nothing else."""
    said = words(text)
    return bool(said) and said in wanted


def after_wake(text: str, wake: list[list[str]]) -> str:
    """The question in "Hey Groot, what's on tomorrow?": everything after the
    name it opens with, however often that is said, so a question that mentions
    Groot ("Groot, open the Groot repo") stays whole. Talk before the name was
    meant for someone else: then it is what follows the last call. The question
    stream hears a moment before the wake was noticed, so it often begins with
    part of the phrase ("groot, what's on...")."""
    found = tokens(text)
    said = [word for _, word in found]
    end = _opening(said, wake)
    if not end:
        # "Hey Groot" calls it; "Groot" alone may only be talk about it.
        calls = [phrase for phrase in wake if len(phrase) > 1]
        end = _last(said, calls) or _last(said, wake)
    if not end:
        # Preroll may start partway through the wake phrase. Never forward
        # unverified words from before the wake detector fired.
        for phrase in wake:
            for offset in range(1, len(phrase)):
                tail = phrase[offset:]
                if said[: len(tail)] == tail:
                    end = max(end, len(tail))
    return _from(text, found, end) if end else ""


def after_last_wake(text: str, wake: list[list[str]]) -> str:
    """What follows the last wake phrase, or "" without one: the call that
    counts when someone repeats it ("Groot, stop! Groot, stop!")."""
    found = tokens(text)
    end = _last([word for _, word in found], wake)
    return _from(text, found, end) if end else ""


def only_wake(text: str, wake: list[list[str]]) -> bool:
    """Whether Groot was only called by its name, however often: some
    recognizers write "Hey Groot" as "Hey Groot, Groot"."""
    said = words(text)
    return bool(said) and _opening(said, wake) == len(said)


# How alike a word must be to the name to be the name misheard ("group", "bro"),
# rather than the first word of the question.
_ALIKE = 0.4


def with_wake(final: str, partial: str, wake: list[list[str]]) -> str:
    """`final` with the name put back where `partial` had it.

    A recognizer can hear the name and then revise it: "Hey Groot" becomes "Hey
    bro, what's on?". The words come only from `final`, and only when both agree
    on what was said before the name and, as far as `partial` had got, after it:
    otherwise there is no telling where the question starts, and `final` is
    returned as it is."""
    found = tokens(final)
    said = [word for _, word in found]
    if _last(said, wake):
        return final
    heard = words(partial)
    end = _opening(heard, wake) or _last(heard, wake)
    if not end or said[: end - 1] != heard[: end - 1]:
        return final
    name, at, after = heard[end - 1], end - 1, heard[end:]
    if at >= len(said):
        return final
    word = found[at][0]
    misheard = SequenceMatcher(None, name, said[at]).ratio() >= _ALIKE
    if (after or misheard) and _agree(after, said[end:]):
        return f"{final[: word.start()]}{name.title()}{final[word.end() :]}"
    if not misheard and _agree(after, said[at:]):
        # The name was dropped, so this word belongs to the question.
        return f"{final[: word.start()]}{name.title()} {final[word.start() :]}"
    return final


def _agree(partial: list[str], final: list[str]) -> bool:
    """Whether `final` starts with the words of `partial`, whose last one may
    still have been forming ("e-" before "email")."""
    if not partial:
        return True
    *settled, forming = partial
    rest = final[len(settled) :]
    return final[: len(settled)] == settled and bool(rest) and rest[0].startswith(forming)


def _opening(said: list[str], wake: list[list[str]]) -> int:
    """How many of the words it opens with are wake phrases, one after another."""
    end = 0
    while length := max((len(p) for p in wake if said[end : end + len(p)] == p), default=0):
        end += length
    return end


def _last(said: list[str], wanted: list[list[str]]) -> int:
    """Where the last of the phrases ends, or 0 without one."""
    ends = (
        at + len(phrase)
        for phrase in wanted
        for at in range(len(said) - len(phrase) + 1)
        if said[at : at + len(phrase)] == phrase
    )
    return max(ends, default=0)


def _from(text: str, found: list[tuple[re.Match[str], str]], at: int) -> str:
    return text[found[at][0].start() :].strip() if at < len(found) else ""
