"""Instant commands: scrolling, tabs, clicking and typing by name, done without the model.

A question that is exactly one of these phrases, and nothing more, becomes one
or two steps of the computer server, run through the loop's usual checks.
Anything longer ("scroll down to the comments", "go back to the inbox") is a
task for the model, so a phrase only matches as a whole:

    scroll up|down [a little | a lot | more | N times]
    page up|down, scroll to the top|bottom
    next tab, previous tab
    go back, go forward, reload, new tab, tab 1-9     (a web browser only)
    move this to the other | main | second screen, move it to display N
    click Reply, press play, tap the settings icon
    type hello world, type milk in the search box and press enter
    again, more, keep going, a little more            (within 15 s of the last one)

A click by name lands only when exactly one control on the task app's front
window has that label, and typing needs a focused (or named) field: otherwise
the helper does nothing and the question goes to the model. So does anything
that needs a look at the screen ("click the second link") or isn't plainly the
words to type ("type a reply to Ariel").

A direct question can also ask for the local time or date, or:

    open | switch to | go to <app or site>      (Chrome, Notes, YouTube, github.com)
    search YouTube for <x>, google <x>, search the web for <x>

In an armed conversation (⌥⇧/) these also run without the model:

    show <place> on the map, directions to <place>, pictures of <x>
    press enter | escape | tab | space | delete | an arrow
    close this tab (a web browser only), zoom in, zoom out

An app name that isn't an app ("open the second link") hands the question to
the model, as does anything these don't match exactly.

Groot's own name, "please" and "can you" around the phrase are ignored, as is
the final full stop a dictated sentence ends with.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus

REPEAT_SECONDS = 15.0
SCROLL_LINES = {"a little": 3, "a bit": 3, "a little bit": 3, "": 8, "more": 8, "a lot": 20}
MAX_LINES = 25


@dataclass(frozen=True)
class Step:
    """One computer-server tool call."""

    tool: str
    arguments: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Instant:
    steps: tuple[Step, ...]
    done: str  # what the user sees afterwards, such as "Scrolled down."
    # Keys that mean something else outside a browser (cmd+[ outdents code,
    # cmd+r replies in Mail): these run only when the app in front is one.
    browser_only: bool = False
    # When the first step did nothing because it wasn't clear what was meant
    # (no such app, two buttons with that name), the question goes to the model.
    fallback: bool = False

    def describe(self) -> str:
        """The steps, for the model: "open_url url=https://www.youtube.com"."""
        return "; ".join(
            " ".join([step.tool, *(f"{k}={v}" for k, v in step.arguments.items())])
            for step in self.steps
        )


_POLITE_START = re.compile(
    r"^(?:(?:hey\s+)?groot\b[\s,]*|please\s+|(?:can|could|would)\s+you\s+)+", re.IGNORECASE
)
_POLITE_END = re.compile(r"[\s,]+(?:please|groot)$", re.IGNORECASE)
_SCROLL = re.compile(
    r"^scroll\s+(up|down)"
    r"(?:\s+(a\s+little(?:\s+bit)?|a\s+bit|a\s+lot|more|(\d{1,2})\s+times))?$"
)
_PAGE = re.compile(r"^(?:page|scroll\s+(?:one\s+|a\s+)?page)\s+(up|down)$")
_EDGE = re.compile(r"^(?:scroll|go|jump)\s+(?:to\s+)?the\s+(top|bottom)(?:\s+of\s+the\s+page)?$")
_TAB = re.compile(r"^(?:go\s+to\s+|switch\s+to\s+)?(?:the\s+)?(next|previous)\s+tab$")
_TAB_NUMBER = re.compile(r"^(?:go\s+to\s+|switch\s+to\s+)?tab\s+(?:number\s+)?([1-9])$")
_BACK = re.compile(r"^(?:go\s+)?back(?:\s+a\s+page)?$")
_FORWARD = re.compile(r"^go\s+forward(?:\s+a\s+page)?$")
_RELOAD = re.compile(r"^(?:reload|refresh)(?:\s+(?:the|this)\s+page)?$")
_NEW_TAB = re.compile(r"^(?:open\s+)?(?:a\s+)?new\s+tab$")
_MOVE = re.compile(
    r"^(?:move|send|put)\s+(?:this|it|this\s+window|the\s+window|this\s+app)\s+to\s+(?:the\s+)?"
    r"(?:(other|next|main|primary|first|second|third)\s+(?:screen|display|monitor)"
    r"|(?:screen|display|monitor)\s+(?:number\s+)?([1-9]))$"
)
_DISPLAYS: dict[str, int | str] = {
    "other": "next",
    "next": "next",
    "main": 1,
    "primary": 1,
    "first": 1,
    "second": 2,
    "third": 3,
}
_REPEAT = re.compile(
    r"^(?:(again|once\s+more|one\s+more\s+time|more|keep\s+going|keep\s+scrolling)"
    r"|((?:a\s+)?little\s+(?:bit\s+)?more))$"
)


def _key(key: str, *modifiers: str) -> Step:
    return Step("press_key", {"key": key, "modifiers": list(modifiers)})


def _scroll(direction: str, lines: int) -> Step:
    # No point: the helper scrolls the middle of the task app's front window.
    return Step("scroll", {"direction": direction, "amount": lines})


def _said(text: str) -> str:
    """The question without what comes before the command: "please", "Groot"."""
    return _POLITE_START.sub("", " ".join(text.replace("\u2019", "'").split()))


def _command(text: str) -> str:
    """The question as a bare command, without politeness or a final stop."""
    return _POLITE_END.sub("", _said(text).rstrip(" .!")).strip(" ,.!")


def phrase(text: str) -> str:
    """The question as a bare command, in lower case."""
    return _command(text).lower()


def match(text: str) -> Instant | None:
    """The instant command `text` is, or None when it is a question for the model."""
    said = phrase(text)
    if m := _SCROLL.match(said):
        direction, how, times = m.groups()
        lines = (
            min(MAX_LINES, int(times) * 3) if times else SCROLL_LINES[" ".join((how or "").split())]
        )
        if lines < 1:
            return None
        return Instant((_scroll(direction, lines),), f"Scrolled {direction}.")
    if m := _PAGE.match(said):
        return Instant((_key(f"page_{m[1]}"),), f"Paged {m[1]}.")
    if m := _EDGE.match(said):
        return Instant((_key("up" if m[1] == "top" else "down", "command"),), f"At the {m[1]}.")
    if m := _TAB.match(said):
        held = ("control",) if m[1] == "next" else ("control", "shift")
        return Instant((_key("tab", *held),), f"Switched to the {m[1]} tab.")
    if m := _TAB_NUMBER.match(said):
        return Instant((_key(m[1], "command"),), f"Switched to tab {m[1]}.", browser_only=True)
    if _BACK.match(said):
        return Instant((_key("[", "command"),), "Went back.", browser_only=True)
    if _FORWARD.match(said):
        return Instant((_key("]", "command"),), "Went forward.", browser_only=True)
    if _RELOAD.match(said):
        return Instant((_key("r", "command"),), "Reloaded.", browser_only=True)
    if _NEW_TAB.match(said):
        return Instant((_key("t", "command"),), "Opened a new tab.", browser_only=True)
    if m := _MOVE.match(said):
        display = _DISPLAYS[m[1]] if m[1] else int(m[2])
        where = "the other display" if display == "next" else f"display {display}"
        return Instant((Step("move_window", {"display": display}),), f"Moved it to {where}.")
    return _click(_command(text)) or _type(_said(text))


_KINDS = r"(?:button|link|tab|icon|menu|option|checkbox|field|box)"
_CLICK = re.compile(
    rf"^(click|tap|press|hit)\s+(?:on\s+)?(?:the\s+)?(?:{_KINDS}\s+)?(.+?)(?:\s+{_KINDS})?$",
    re.IGNORECASE,
)
NAME_WORDS = 5
# "press enter", "hit command s": a key, not a control.
_KEY_WORD = re.compile(
    r"^(?:enter|return|esc|escape|tab|space|spacebar|delete|backspace|up|down|left|right|home"
    r"|end|page|arrow|command|cmd|control|ctrl|option|alt|shift|fn|caps|f\d{1,2}|\S)\b",
    re.IGNORECASE,
)
# Said about a control instead of its label ("the second link", "the red one"),
# or more than one step: someone has to look at the screen.
_NOT_A_LABEL = re.compile(
    rf"^{_KINDS}$|,|\?|\b(?:it|this|that|these|those|here|there|them|one|first|second|third"
    r"|fourth|fifth|last|other|same|red|green|blue|yellow|orange|purple|pink|black|white|gr[ae]y"
    r"|big|small|top|bottom|left|right|middle|center|centre|upper|lower|above|below|under|near"
    r"|beside|next\s+to|and|or|then|until|while|twice|times)\b",
    re.IGNORECASE,
)


def _click(said: str) -> Instant | None:
    m = _CLICK.match(said)
    if m is None:
        return None
    verb, name = m[1].lower(), m[2]
    if verb in ("press", "hit") and _KEY_WORD.match(name):
        return None
    if _NOT_A_LABEL.search(name) or len(name.split()) > NAME_WORDS:
        return None
    return Instant((Step("click", {"element": name}),), f"Clicked “{name}”.", fallback=True)


_TYPE = re.compile(r"^type\s*:?\s+(.+)$", re.IGNORECASE)
_THEN_RETURN = re.compile(
    r"[\s,]+and\s+(?:then\s+)?(?:press|hit)\s+(?:the\s+)?(?:enter|return)(?:\s+key)?[\s.!]*$",
    re.IGNORECASE,
)
_INTO_FIELD = re.compile(
    r"\s+in(?:to)?\s+the\s+(\S+(?:\s+\S+){0,3})\s+(?:field|box|bar)[\s.!]*$", re.IGNORECASE
)
_QUOTED = re.compile(r"^[\"“](.+)[\"”][.!]?$")
TYPED_WORDS = 40
# How a request for the model to write something starts: "type a reply", "type it again".
_NOT_LITERAL = re.compile(
    r"^(?:a|an|the|my|your|his|her|our|their|this|that|these|those|it|some|something|anything"
    r"|what|whatever|in|out|up|as|reply|email|message|letter|notes?|summary)\b",
    re.IGNORECASE,
)
# How words meant to be typed as they are often start, whatever follows.
_SPEECH = re.compile(
    r"^(?:i|we|hi|hey|hello|thanks|thank|yes|no|ok|okay|sorry|sure|see|let's|good)\b",
    re.IGNORECASE,
)
_ANOTHER_STEP = re.compile(
    r"\b(?:and|then)\s+(?:then\s+)?(?:press|hit|click|tap|send|submit|select|search|enter|open|go"
    r"|close|save|delete|scroll|move|copy|paste|type|add|make|tell)\b",
    re.IGNORECASE,
)
# "… in WhatsApp", "… to mom": where it goes, or part of the text?
_AIMED = re.compile(r"\b(?:in|into|inside|on|onto|to)\s+\S+(?:\s+\S+)?$", re.IGNORECASE)
# "notes for the meeting", "list of animals": something to write, not the words.
_DESCRIBED = re.compile(r"\b(?:for|about|of|from|as|like|with|in|into|on|using)\b", re.IGNORECASE)


def _type(said: str) -> Instant | None:
    m = _TYPE.match(said)
    if m is None:
        return None
    rest, field_name = m[1], None
    submits = _THEN_RETURN.search(rest) is not None
    rest = _THEN_RETURN.sub("", rest)
    if into := _INTO_FIELD.search(rest):
        rest, field_name = rest[: into.start()], into[1]
    text = quoted[1] if (quoted := _QUOTED.match(rest)) else _literal(rest)
    if text is None:
        return None
    typed: dict[str, object] = {"text": text}
    if field_name is not None:
        typed["field"] = field_name
    steps = (Step("type_text", typed),)
    if submits:
        return Instant((*steps, _key("return")), "Typed it and pressed return.", fallback=True)
    return Instant(steps, "Typed it.", fallback=True)


def _literal(text: str) -> str | None:
    """`text` when it is plainly the words to type, or None when it may be a
    description of them, or more than typing."""
    words = len(text.split())
    if words > TYPED_WORDS or "?" in text or _NOT_LITERAL.match(text):
        return None
    if _POLITE_END.search(text.rstrip(" .!")) or _ANOTHER_STEP.search(text):
        return None
    if _AIMED.search(text.rstrip(" .!")):
        return None
    if _DESCRIBED.search(text) and not _SPEECH.match(text):
        return None
    # Dictation ends everything with a full stop: a few words rarely want it.
    return (text.rstrip(".") if words <= 3 else text).strip() or None


# Sites people open by name, as an address: not apps on the Mac.
SITES = {
    "youtube": "https://www.youtube.com",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
    "google docs": "https://docs.google.com",
    "google drive": "https://drive.google.com",
    "google calendar": "https://calendar.google.com",
    "google maps": "https://www.google.com/maps",
    "github": "https://github.com",
    "reddit": "https://www.reddit.com",
    "linkedin": "https://www.linkedin.com",
    "wikipedia": "https://www.wikipedia.org",
    "netflix": "https://www.netflix.com",
    "twitter": "https://x.com",
    "chatgpt": "https://chatgpt.com",
    "whatsapp web": "https://web.whatsapp.com",
}
_OPEN = re.compile(r"^(open|launch|start|switch\s+to|go\s+to|bring\s+up)\s+(.+)$")
# "open the second link", "open my notes on budgets": for the model.
_NOT_A_NAME = frozenset(
    {
        "the",
        "a",
        "an",
        "this",
        "that",
        "my",
        "it",
        "new",
        "another",
        "last",
        "first",
        "second",
        "next",
        "previous",
        "all",
        "up",
        "file",
        "link",
        "tab",
        "window",
        "folder",
    }
)
_APP_NAME = re.compile(r"^[a-z0-9][a-z0-9 &.+-]{0,40}$")
_DOMAIN = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/\S*)?$")
_YOUTUBE = re.compile(
    r"^(?:search\s+(?:on\s+)?youtube\s+for|youtube\s+search\s+for|"
    r"(?:search|look)\s+(?:for\s+)?(?=.+\s+on\s+youtube$))\s*(.+?)(?:\s+on\s+youtube)?$"
)
_GOOGLE = re.compile(
    r"^(?:google|search\s+google\s+for|search\s+the\s+web\s+for|look\s+up\s+online)\s+(.+)$"
)
_MAP = re.compile(
    r"^(?:show\s+(?:me\s+)?|find\s+)?(.+?)\s+on\s+(?:the\s+)?(?:map|maps|google\s+maps)$"
)
_DIRECTIONS = re.compile(r"^(?:directions|navigate|route)\s+to\s+(.+)$")
_IMAGES = re.compile(r"^(?:show\s+(?:me\s+)?)?(?:pictures|photos|images)\s+of\s+(.+)$")
_PRESS = re.compile(
    r"^(?:press|hit)\s+(enter|return|escape|esc|tab|space|delete|backspace|up|down|left|right"
    r"|home|end)(?:\s+key)?$"
)
_KEYS = {"enter": "return", "esc": "escape", "backspace": "delete"}
_CLOSE_TAB = re.compile(r"^close\s+(?:this\s+|the\s+)?tab$")
_ZOOM = re.compile(r"^zoom\s+(in|out)$")


def _url(address: str, done: str) -> Instant:
    return Instant((Step("open_url", {"url": address}),), done)


def clock_answer(text: str, now: datetime) -> str | None:
    """Format the same service clock already included with every question."""
    said = phrase(text).rstrip("?")
    if said in {"what time is it", "what's the time", "what is the time", "current time"}:
        return now.strftime("%H:%M")
    if said in {
        "what's today's date",
        "what is today's date",
        "what day is it today",
        "today's date",
    }:
        return now.strftime("%A, %d %B %Y")
    return None


def navigation(text: str) -> Instant | None:
    """A single direct open/search, including outside an armed conversation."""
    said = phrase(text)
    if search := re.fullmatch(r"open (youtube|google) and (?:then )?search for (.+)", said):
        said = f"search {search[1]} for {search[2]}"
        text = said
    if re.search(r"\b(?:and|then|also|after|before|while|followed by)\b|[,;?]", said):
        return None
    if _OPEN.match(said) or _YOUTUBE.match(said) or _GOOGLE.match(said):
        return match_session(text)
    return None


def match_session(text: str) -> Instant | None:
    """All navigation and key commands available in an armed conversation."""
    said = phrase(text)
    if m := _YOUTUBE.match(said):
        query = m[1].strip()
        return _url(
            f"https://www.youtube.com/results?search_query={quote_plus(query)}",
            f"Searching YouTube for {query}.",
        )
    if m := _GOOGLE.match(said):
        return _url(f"https://www.google.com/search?q={quote_plus(m[1])}", f"Searching for {m[1]}.")
    if m := _MAP.match(said):
        return _url(
            f"https://www.google.com/maps/search/{quote_plus(m[1])}", f"Showing {m[1]} on the map."
        )
    if m := _DIRECTIONS.match(said):
        return _url(
            f"https://www.google.com/maps/dir/?api=1&destination={quote_plus(m[1])}",
            f"Directions to {m[1]}.",
        )
    if m := _IMAGES.match(said):
        return _url(
            f"https://www.google.com/search?tbm=isch&q={quote_plus(m[1])}", f"Pictures of {m[1]}."
        )
    if m := _PRESS.match(said):
        key = _KEYS.get(m[1], m[1])
        return Instant((_key(key),), f"Pressed {key}.")
    if _CLOSE_TAB.match(said):
        return Instant((_key("w", "command"),), "Closed the tab.", browser_only=True)
    if m := _ZOOM.match(said):
        return Instant((_key("=" if m[1] == "in" else "-", "command"),), f"Zoomed {m[1]}.")
    if m := _OPEN.match(said):
        return _open(m[2].strip())
    return None


def _open(name: str) -> Instant | None:
    if name in SITES:
        return _url(SITES[name], f"Opened {_named(name)}.")
    if _DOMAIN.match(name):
        return _url(f"https://{name}", f"Opened {name}.")
    if not _APP_NAME.match(name) or name.split()[0] in _NOT_A_NAME or len(name.split()) > 4:
        return None
    app = installed_app(name)
    if app is None:
        # Not an app here by that name: "go to top", "start over". The model decides.
        return None
    return Instant((Step("open_app", {"name": app}),), f"Opened {app}.", fallback=True)


def _named(name: str) -> str:
    """ "youtube" -> "Youtube" for the reply."""
    return name[:1].upper() + name[1:]


# Where apps live on a Mac. Read on each command: a few folder listings.
APP_FOLDERS: Sequence[Path] = (
    Path("/Applications"),
    Path("/Applications/Utilities"),
    Path("/System/Applications"),
    Path("/System/Applications/Utilities"),
    Path("/System/Library/CoreServices"),
    Path.home() / "Applications",
)


def installed_app(said: str) -> str | None:
    """The app on this Mac a spoken name means, by whole words: "chrome" is
    Google Chrome and "code" Visual Studio Code, but "top" is not Grammarly
    Desktop. None when no app matches, or several do equally."""
    wanted = said.lower().strip()
    squeezed = wanted.replace(" ", "")
    exact: list[str] = []
    partial: list[str] = []
    for folder in APP_FOLDERS:
        try:
            names = [p.stem for p in folder.iterdir() if p.suffix == ".app"]
        except OSError:
            continue
        for app in names:
            lower = app.lower()
            if lower == wanted or lower.replace(" ", "") == squeezed:
                exact.append(app)
            elif lower.endswith(f" {wanted}") or lower.startswith(f"{wanted} "):
                partial.append(app)
    found = exact or partial
    return found[0] if len(set(found)) == 1 else None


def repeat(text: str, last: Instant | None, *, since: float) -> Instant | None:
    """ "Again" or "a little more" right after an instant command: the same once
    more (a scroll, half as far), or None when that isn't what was said."""
    m = _REPEAT.match(phrase(text))
    if m is None or last is None or not 0 <= since <= REPEAT_SECONDS:
        return None
    if any(step.tool == "type_text" for step in last.steps):
        # The same words twice is rarely what "again" means.
        return None
    if not m[2]:
        return last
    steps = tuple(
        replace(step, arguments={**step.arguments, "amount": max(1, int(str(amount)) // 2)})
        if step.tool == "scroll" and (amount := step.arguments.get("amount")) is not None
        else step
        for step in last.steps
    )
    return replace(last, steps=steps)


# Browsers as macOS names them; a family matches its editions ("Google Chrome
# Canary", "Firefox Developer Edition", "Safari Technology Preview").
_BROWSERS = re.compile(
    r"^(?:safari|google chrome|chromium|firefox|microsoft edge|brave browser|arc|opera|"
    r"vivaldi|orion|zen|dia|comet|duckduckgo|librewolf|waterfox|floorp|tor browser)\b",
    re.IGNORECASE,
)


def is_browser(app: str) -> bool:
    return _BROWSERS.match(app.strip()) is not None
