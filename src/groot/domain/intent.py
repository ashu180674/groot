"""What something said means for the work in hand, decided in code, without a model.

A few questions are answered here, all from the words alone:

- **Is the speaker done?** `pause_scale` shortens the pause that ends a turn
  when what was said is plainly complete ("stop", "scroll down."), and
  lengthens it when it plainly isn't ("open the", "and um"). Groot then acts
  as soon as the intent is clear instead of always waiting the full pause.
- **Is it meant for Groot?** `addressed` tells a new command ("open Slack")
  from talk around the user, for an armed conversation, where a new command
  said while a task runs replaces it.
- **Where should it run?** `wants_background` hears "in the background",
  `background_word` a stop, pause or resume meant for the task there, and
  `picks_up` a request to go on with a task that was cut off.
- **What does it do to a task that is running?** `classify` sorts an utterance
  into stopping, pausing, resuming, correcting, queueing after, ending the
  session, filler, or a plain request. Only the first few change a running
  task; filler and, while a task runs, anything not clearly addressed to
  Groot is background speech and is ignored.

Only words and fixed phrases: the result can make Groot stop or wait, never
approve or run anything. Approval stays with the helper and the action store.
"""

import re
from enum import StrEnum


class Intent(StrEnum):
    STOP = "stop"
    PAUSE = "pause"
    RESUME = "resume"
    CORRECTION = "correction"
    # Do this once the current task is done ("then open my calendar").
    QUEUE = "queue"
    # Done with Groot for now: stop any task and end the session.
    END = "end"
    # "um", "okay", "thanks": nothing to act on.
    FILLER = "filler"
    REQUEST = "request"


# The pause may shrink to this fraction for a complete command, or grow to
# this multiple for a sentence that is clearly unfinished.
FASTEST = 0.35
COMPLETE = 0.6
UNFINISHED = 1.6
# Never end a turn sooner than this, however sure: recognizers report the
# last word a little late.
SHORTEST_PAUSE = 0.3

# Steering phrases count only in a short utterance: "stop" inside a long
# sentence is talk about stopping, not a call to stop.
STEER_WORDS = 5
# A correction is short too: "no, the other one", "actually make it blue".
# Longer talk that starts with "no" or "sorry" is someone talking, not a steer.
CORRECTION_WORDS = 8
# A new command said over a running task, longer than this, is talk around the user.
SWITCH_WORDS = 15
# Someone who has said more than this is telling something, and stops to think
# between sentences: a full stop there doesn't mean they are done.
LONG_WORDS = 15

_PUNCT = re.compile(r"[^\w\s']+")
_FILLER = frozenset(
    {
        "um",
        "uh",
        "umm",
        "uhh",
        "er",
        "erm",
        "hmm",
        "hm",
        "mm",
        "mhm",
        "ah",
        "oh",
        "okay",
        "ok",
        "yeah",
        "yep",
        "right",
        "cool",
        "nice",
        "great",
        "thanks",
        "thank",
        "you",
        "alright",
        "so",
        "well",
        "huh",
        "uh-huh",
    }
)
_STOP = re.compile(
    r"^(?:(?:okay|ok|no|hey|groot)\s+)*(?:stop(?:\s+(?:it|that|now|there|please))?|cancel"
    r"(?:\s+(?:it|that|this))?|abort|never\s?mind|forget\s+(?:it|that)|don't\s+do\s+(?:it|that)"
    r"|that's\s+enough|enough)$"
)
_END = re.compile(
    r"^(?:(?:okay|ok|thanks|thank\s+you)\s+)*(?:that's\s+all|that\s+is\s+all|we're\s+done"
    r"|i'm\s+done|you're\s+done|you\s+can\s+stop(?:\s+now)?|stop\s+controlling(?:\s+my\s+mac)?"
    r"|end\s+(?:the\s+)?session|go\s+to\s+sleep|goodbye|bye(?:\s+groot)?|that's\s+it)"
    r"(?:\s+(?:thanks|thank\s+you|groot))*$"
)
_PAUSE = re.compile(
    r"^(?:(?:okay|ok|hey|groot)\s+)*(?:pause(?:\s+(?:it|that|for\s+a\s+(?:sec|second|moment)))?"
    r"|hold\s+on|hang\s+on|wait(?:\s+a\s+(?:sec|second|moment|minute))?|one\s+(?:sec|second|moment)"
    r"|give\s+me\s+a\s+(?:sec|second|moment|minute)|just\s+a\s+(?:sec|second|moment))$"
)
_RESUME = re.compile(
    r"^(?:(?:okay|ok|alright|right)\s+)*(?:resume|continue|go\s+on|carry\s+on|keep\s+going"
    r"|go\s+ahead|you\s+can\s+continue|okay\s+go|go)(?:\s+(?:now|please))?$"
)
_CORRECTION = re.compile(
    r"^(?:no|nope|not\s+that|not\s+this|actually|i\s+meant|i\s+mean|instead|sorry|wait"
    r"|wrong|the\s+other\s+one|make\s+it|change\s+it|rather|oops|scratch\s+that|undo\s+that)\b"
)
_QUEUE = re.compile(
    r"^(?:and\s+)?(?:then|after\s+that|afterwards|next|when\s+you're\s+done|once\s+you're\s+done"
    r"|when\s+you\s+finish|once\s+that's\s+done|later)\b"
)
# The same words in what was said, before normalising: punctuation may follow.
_QUEUE_SAID = re.compile(
    r"^\s*(?:and[\s,]+)?(?:then|after\s+that|afterwards|next|when\s+you['\u2019]re\s+done"
    r"|once\s+you['\u2019]re\s+done|when\s+you\s+finish|once\s+that['\u2019]s\s+done|later)\b[\s,]*",
    re.IGNORECASE,
)
# After "then", these start a story someone is telling, not a request.
_NARRATING = frozenset(
    {
        "i",
        "he",
        "she",
        "they",
        "we",
        "you",
        "it",
        "there",
        "the",
        "his",
        "her",
        "their",
        "our",
        "that",
        "this",
        "was",
        "is",
    }
)
# How a request to do something on the Mac usually starts: a sentence that
# starts so and doesn't trail off is complete the moment the words stop.
COMMAND_VERBS = frozenset(
    {
        "open",
        "close",
        "launch",
        "start",
        "quit",
        "play",
        "pause",
        "resume",
        "stop",
        "show",
        "hide",
        "find",
        "search",
        "google",
        "look",
        "go",
        "switch",
        "scroll",
        "click",
        "press",
        "type",
        "write",
        "email",
        "message",
        "text",
        "tell",
        "remind",
        "schedule",
        "print",
        "translate",
        "summarize",
        "summarise",
        "select",
        "copy",
        "paste",
        "cut",
        "delete",
        "undo",
        "redo",
        "save",
        "send",
        "submit",
        "reply",
        "forward",
        "move",
        "drag",
        "zoom",
        "mute",
        "unmute",
        "turn",
        "set",
        "make",
        "create",
        "add",
        "remove",
        "rename",
        "draw",
        "highlight",
        "point",
        "take",
        "read",
        "check",
        "bring",
        "minimize",
        "maximize",
        "next",
        "previous",
        "back",
        "skip",
        "use",
        "put",
        "pick",
        "choose",
        "download",
        "upload",
        "share",
        "book",
        "call",
        "join",
        "fill",
        "edit",
        "change",
        "sort",
        "filter",
        "refresh",
        "reload",
        "watch",
        "listen",
    }
)
# Starts of a sentence meant for Groot even without a verb first.
_ASKING = (
    "can you",
    "could you",
    "would you",
    "please",
    "let's",
    "lets",
    "i want",
    "i need",
    "i'd like",
    "show me",
    "help me",
    "tell me",
)
# A turn that ends on one of these words is still going ("open the", "and").
_DANGLING = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "to",
        "of",
        "in",
        "on",
        "at",
        "for",
        "with",
        "from",
        "into",
        "onto",
        "about",
        "my",
        "your",
        "this",
        "that",
        "then",
        "so",
        "um",
        "uh",
        "like",
        "is",
        "are",
        "can",
        "could",
        "would",
        "please",
        "also",
        "because",
        "if",
    }
)
# Of those, the ones a whole sentence can end on: "close that.", "turn it on."
_MAY_END = frozenset(
    {"this", "that", "please", "in", "on", "at", "for", "with", "from", "about", "to", "of"}
)


def normal(text: str) -> str:
    """Lower case, straight apostrophes, no punctuation, single spaces."""
    return " ".join(_PUNCT.sub(" ", text.replace("\u2019", "'").lower()).split())


def classify(text: str) -> Intent:
    """What `text` does to a task in hand. Only short utterances steer."""
    said = normal(text)
    words = said.split()
    if not words:
        return Intent.FILLER
    if all(word in _FILLER for word in words):
        return Intent.FILLER
    short = len(words) <= STEER_WORDS
    if short and _END.match(said):
        return Intent.END
    if short and _STOP.match(said):
        return Intent.STOP
    if short and _PAUSE.match(said):
        return Intent.PAUSE
    if short and _RESUME.match(said):
        return Intent.RESUME
    if (queued := _QUEUE.match(said)) and _asks(said[queued.end() :]):
        return Intent.QUEUE
    if len(words) <= CORRECTION_WORDS and _CORRECTION.match(said):
        return Intent.CORRECTION
    return Intent.REQUEST


def _asks(rest: str) -> bool:
    """Whether what follows "then" asks for something ("open my calendar")
    rather than tells a story ("mom called", "week we should go")."""
    said = rest.strip()
    words = said.split()
    return bool(words) and words[0] not in _NARRATING and _commands(said)


def _commands(said: str) -> bool:
    """Whether normalised words are put as a request: a command verb first,
    or "can you", "please", "show me"..."""
    words = said.split()
    return bool(words) and (words[0] in COMMAND_VERBS or said.startswith(_ASKING))


# "Let's go for lunch", "I need a coffee": people say these to each other all the
# time. "I want you to" is said to someone who does things for you.
_WISHING = re.compile(r"^(?:let's|lets|i want|i need|i'd like)\b(?! you to\b)")


def addressed(text: str) -> bool:
    """Whether a request said while a task runs sounds meant for Groot (a new
    command) rather than talk around the user ("he said he'd call", "what do
    you want for dinner"). Used only in an armed conversation, where a new
    command replaces the task: short, and put as a request."""
    said = normal(text)
    words = said.split()
    if not words or len(words) > SWITCH_WORDS or _WISHING.match(said):
        return False
    return _commands(said)


# How an answer to a card starts, besides the words that steer a task.
_ANSWERING = frozenset(
    {"yes", "yeah", "yep", "yup", "sure", "no", "nope", "nah", "but", "wait", "haan", "nahi"}
)
# Longer than this is someone talking, not answering.
ANSWER_WORDS = 25
# What may come before the verb of an instruction: "can you make it shorter".
_LEADING = re.compile(
    r"^(?:(?:please|just|also|hey|groot|(?:can|could|would)\s+you|don't|do\s+not|never"
    r"|i\s+want\s+you\s+to|i'd\s+like\s+you\s+to)\s+)+"
)
_WANTING_IT = re.compile(r"^i\s+(?:want\s+(?:it|that|this)|(?:already\s+)?(?:told|asked)\s+you)\b")
# Naming someone the card names is an answer only in a short remark, and not in
# a question put to someone else ("did you send the invoice to Bob yet").
NAMING_WORDS = 10
_ASKING_SOMEONE = re.compile(
    r"^(?:did|do|does|have|has|are|were|is|was)\s+(?:you|he|she|they|we)\b"
)
_QUOTED = re.compile(r"“[^”]*”|\"[^\"]*\"|(?<!\w)['\u2018].*?['\u2019](?!\w)")
# A capitalised word that isn't the start of a sentence.
_NAME = re.compile(r"(?<=[^.?!\s] )[^\W\d_][\w-]+")


def answers(text: str, asked: str) -> bool:
    """Whether words said while a card asks `asked` sound like an answer to it
    ("change Friday to Monday", "Ariel is away") rather than talk around the
    user. A plain yes or no is read by the helper, whatever this says."""
    said = normal(text)
    words = said.split()
    if not words or len(words) > ANSWER_WORDS:
        return False
    intent = classify(text)
    if intent is Intent.FILLER:
        return False
    if steers(intent) or words[0] in _ANSWERING or _WANTING_IT.match(said):
        return True
    told = _LEADING.sub("", said).split()
    if told and told[0] in COMMAND_VERBS:
        return True
    if len(words) > NAMING_WORDS or _ASKING_SOMEONE.match(said):
        return False
    return not _names(asked).isdisjoint(words)


def _names(asked: str) -> set[str]:
    """Who and what a card names itself, not in the text it quotes."""
    own = " ".join(_QUOTED.sub(" ", asked).split())
    return {word.lower() for word in _NAME.findall(own) if word[0].isupper()}


# How the rest of a sentence starts when the user paused in the middle of it
# ("open the Jira board ... and assign it to me").
_CONTINUING = frozenset(
    {"and", "with", "to", "for", "in", "on", "at", "from", "but", "so", "because", "plus"}
)


# The speaker talking about themselves (in English, or Hindi in Latin letters)
# or about how they want things done.
_ABOUT_ME = frozenset(
    [
        "i",
        "i'm",
        "i've",
        "i'd",
        "i'll",
        "me",
        "my",
        "mine",
        "myself",
        "we",
        "we're",
        "our",
        "ours",
        "us",
        "main",
        "mera",
        "meri",
        "mere",
        "mujhe",
        "hum",
        "humara",
        "hamara",
        "apna",
    ]
)
_WISHES = re.compile(
    r"\b(?:always|never|prefer|usually|every\s+time|next\s+time|from\s+now\s+on|remember"
    r"|don't\s+(?:ever|want|like)|call\s+me|by\s+default)\b"
)
TELLING_WORDS = 4
_ASKS_FIRST = frozenset(
    {"what", "what's", "when", "where", "which", "who", "why", "how", "is", "are", "do", "does"}
)


def tells_something(text: str) -> bool:
    """Whether a remark may hold a lasting fact about the user, or a wish about
    how things are done, rather than only ask for something. Decides what is
    worth a model's time (core/jobs/learn.py), so it errs towards yes."""
    said = normal(text)
    words = said.split()
    if len(words) < TELLING_WORDS:
        return False
    if _WISHES.search(said):
        return True
    if _commands(said) or words[0] in _ASKS_FIRST:
        return False
    return bool(_ABOUT_ME.intersection(words))


# Words a fact may add or leave out without saying anything else: "Ariel is my
# manager" is "Ariel is their manager".
_SMALL_WORDS = frozenset(
    {"a", "an", "the", "i", "i'm", "i've", "me", "my", "mine", "am", "is", "are", "be", "that"}
    | {"user", "user's", "users", "they", "they're", "their", "theirs", "them", "to"}
)
# Words that pass on what someone else says.
_REPORTING = frozenset(
    {"says", "said", "told", "tells", "claims", "claimed", "thinks", "wants", "wrote", "writes"}
)
_DENYING = frozenset(
    {"not", "no", "never", "don't", "doesn't", "didn't", "isn't", "aren't", "wasn't", "won't"}
    | {"can't", "cannot", "nobody", "without", "neither", "nor"}
)


def in_own_words(fact: str, said: str) -> bool:
    """Whether `fact` only repeats what the user said: the same words, in the
    same order, with nothing between them left out, and not in a question or in
    what they say someone else told them. Strict, as it decides what may be
    remembered after reading other people's text."""
    words = normal(said).split()
    if not words or words[0] in _ASKS_FIRST or "?" in said or _REPORTING.intersection(words):
        return False
    kept = [word for word in normal(fact).split() if word not in _SMALL_WORDS]
    if len(kept) < 2 or (_DENYING.intersection(words) - set(kept)):
        return False
    spoken = [word for word in words if word not in _SMALL_WORDS]
    return any(
        spoken[start : start + len(kept)] == kept for start in range(len(spoken) - len(kept) + 1)
    )


def continues(text: str) -> bool:
    """Whether `text` reads as the end of the sentence said just before it."""
    words = normal(text).split()
    return len(words) >= 2 and words[0] in _CONTINUING


# Words that point at something on the screen.
_ON_SCREEN = frozenset(
    {
        "this",
        "that",
        "these",
        "those",
        "here",
        "there",
        "it",
        "screen",
        "tab",
        "tabs",
        "window",
        "windows",
        "page",
        "button",
        "link",
        "links",
        "field",
        "box",
        "menu",
        "video",
        "song",
        "image",
        "picture",
        "text",
        "app",
        "chat",
        "message",
        "email",
        "first",
        "second",
        "third",
        "last",
        "next",
        "top",
        "bottom",
        "left",
        "right",
    }
)
# Groot's own records need no screen, and once one has been read each change to
# them has to be checked first (agent/asked.py).
_OWN_RECORDS = frozenset(
    {"remember", "forget", "remind", "reminder", "reminders", "todo", "todos", "profile"}
)
# Its whiteboard, and never the board of some app: "open my Jira board".
_OWN_BOARD = re.compile(
    r"\b(?:whiteboard|(?:on|off|from|to|clear|open|close|show|hide) (?:me )?(?:the|your) board)\b"
)


# A request that names a site and starts by going there begins on another screen
# than the one in front now.
_GOES_TO = frozenset({"open", "play", "search", "find", "watch", "listen", "put", "start", "show"})
SITES = frozenset(
    {"youtube", "spotify", "netflix", "google", "wikipedia", "reddit", "github", "amazon"}
)


def about_own_records(text: str) -> bool:
    """Whether a request is about Groot's own memory, reminders, to-dos or whiteboard."""
    return only_own_records(text) or _OWN_BOARD.search(normal(text)) is not None


def only_own_records(text: str) -> bool:
    """The same, when it can be about nothing in an app: "the board" may be Trello's."""
    said = normal(text)
    return "to do" in said or bool((_OWN_RECORDS | {"whiteboard"}).intersection(said.split()))


def looks_at_screen(text: str) -> bool:
    """Whether a request to act on the Mac starts from what is on the screen
    ("close the other tabs", "click play"), so the model is better off seeing
    it at once than asking for a screenshot first. "Play lo-fi on YouTube"
    starts somewhere else: the screen now is no help."""
    words = normal(text).split()
    if not words or about_own_records(text):
        return False
    if _ON_SCREEN.intersection(words):
        return True
    if words[0] in _GOES_TO and SITES.intersection(words):
        return False
    return words[0] in COMMAND_VERBS


_BEHIND = r"in\s+(?:the\s+)?background"
# What a sentence may open with before it says anything, with any name after
# "hey": Groot's own is often heard as another.
_OPENING = (
    rf"(?:hey[\s,]+\w+[\s,]+(?={_BEHIND}\b)"
    r"|(?:okay|ok|hey|groot|please|so|and|now|then|well|alright)[\s,]+)"
)
_WAKE = re.compile(rf"^{_OPENING}+")
_BEHIND_FIRST = re.compile(rf"^(?:do\s+(?:it|this|that)\s+)?{_BEHIND}\s+(?=\S)")
# "Open Notes in the background and press New Note".
_BEHIND_BETWEEN = re.compile(
    rf"^(?P<first>.+?)\s+{_BEHIND}\s+(?:and\s+then|and|then)\s+(?P<next>.+)$"
)
_BEHIND_LAST = re.compile(rf"\s+{_BEHIND}(?:\s+please)?$")
_IN_FRONT = re.compile(r"\s+(?:in\s+(?:the\s+)?(?:front|foreground)|here)(?:\s+please)?$")
# What has a background of its own: "play music in the background", "find the
# photo with the dog in the background".
_HAS_BACKGROUND = frozenset(
    {
        "photo",
        "photos",
        "picture",
        "pictures",
        "image",
        "images",
        "video",
        "videos",
        "wallpaper",
        "music",
        "song",
        "songs",
        "playlist",
        "radio",
        "noise",
        "color",
        "colour",
    }
)
_THE_TASK = (
    r"(?:(?:the|my|that|your)\s+)?(?:(?:last|previous|unfinished|stopped|interrupted|earlier)\s+)?"
    r"(?:background\s+)?(?:task|job|work)"
)
_BACKGROUND_WORDS = {
    Intent.STOP: re.compile(r"^(?:stop|cancel|abort|end)\s+(?:(?:the|my|that)\s+)?background\b"),
    Intent.PAUSE: re.compile(r"^(?:pause|hold)\s+(?:(?:the|my|that)\s+)?background\b"),
    Intent.RESUME: re.compile(
        r"^(?:resume|continue|unpause)\s+(?:(?:the|my|that)\s+)?background\b"
    ),
}
_PICK_UP = re.compile(
    rf"^(?:(?:can|could)\s+you\s+)?(?:(?:resume|continue|finish|pick\s+up|carry\s+on\s+with"
    rf"|go\s+on\s+with|go\s+back\s+to)\s+{_THE_TASK}"
    r"|(?:pick\s+up|continue|carry\s+on|resume|start)\s+(?:from\s+)?where\s+(?:you|we|i)"
    r"\s+(?:left\s+off|stopped))(?:\s+(?:please|now))?$"
)


# How a question or a remark starts ("what is running in the background", "he
# left the TV on in the background"), where a request starts with what to do.
_TELLS = re.compile(
    r"^(?:wh\w+|how|is|are|was|were|am|do|does|did|has|have|had|can|could|will|would|should"
    r"|might|may|i|you|he|she|it|we|they|there|here|this|that|these|those|the|an?|my|your"
    r"|his|her|its|our|their|some\w*|every\w*|no(?:body|thing)|and|but|or|so|because|if)\b"
)


# Spoken requests come with talk around them: "Do one thing. In the background,
# open Chrome". After a pause, the words open a request as they do at the start.
_BEHIND_AFTER_PAUSE = re.compile(rf"[,.;:!?]\s*(?:and\s+|then\s+)?{_BEHIND}[\s,:]+(?=\S)", re.I)
# A sentence that only says where: "Make sure it's in the background."
_ONLY_WHERE = (
    r"(?:(?:please|just|and|but|again)[\s,]+)*(?:(?:make|be)\s+sure|ensure|keep|do|run|leave)"
    r"\s+(?:that\s+)?(?:it|this|that|everything)(?:'s|\s+(?:is|stays|runs|happens))?"
    rf"(?:\s+all)?\s+{_BEHIND}(?:[\s,]+(?:please|only))?"
)
_ONLY_WHERE_SAID = re.compile(rf"(?:^|(?<=[.!?]))\s*{_ONLY_WHERE}[.!?]*(?=\s|$)", re.I)
_SENTENCES = re.compile(r"(?<=[.!?])\s+")
_BEHIND_OPENS = re.compile(rf"{_OPENING}*{_BEHIND}[\s,:]+(?=\S)", re.I)


def _after_pause(text: str) -> str | None:
    """The request that "in the background" opens later in what was said, or None."""
    for found in _BEHIND_AFTER_PAUSE.finditer(text):
        rest = text[found.end() :]
        if _commands(_WAKE.sub("", normal(rest))):
            return rest
    # At the start of a sentence they open whatever follows, however it is put:
    # "Now, in the background, first close that tab".
    for sentence in _SENTENCES.finditer(text):
        rest = text[sentence.end() :]
        opened = _BEHIND_OPENS.match(rest)
        if opened and _TELLS.match(normal(rest[opened.end() :])) is None:
            return rest[opened.end() :]
    return None


def _in_a_sentence(text: str) -> bool:
    """Whether one of several sentences asks for the background."""
    sentences = _SENTENCES.split(text.strip())
    if len(sentences) < 2:
        return False
    if _ONLY_WHERE_SAID.search(text):
        return True
    own = _HAS_BACKGROUND.intersection(normal(text).split())
    said = [_WAKE.sub("", normal(sentence)) for sentence in sentences]
    return not own and any(_BEHIND_LAST.search(one) and _commands(one) for one in said)


# "Can't you open Chrome in the background?" asks for it.
_NOT_ABLE = re.compile(r"^(?:can't|couldn't|won't)\s+you\s+(?:please\s+|just\s+)?")


def wants_background(text: str) -> bool:
    """Whether the user asked for this to be done in the background, in so many
    words. Never guessed: a task that stays behind other windows can do less."""
    text = text.replace("\u2019", "'")
    if _after_pause(text) is not None or _in_a_sentence(text):
        return True
    said = _WAKE.sub("", normal(text))
    if _BEHIND_FIRST.match(said):
        return True
    if between := _BEHIND_BETWEEN.match(said):
        first, following = between["first"], between["next"]
        own = _HAS_BACKGROUND.intersection(first.split())
        return not own and _commands(first) and _commands(following)
    asked = _NOT_ABLE.sub("", _BEHIND_LAST.sub("", said))
    if _BEHIND_LAST.search(said) is None or _HAS_BACKGROUND.intersection(asked.split()):
        return False
    return _commands(asked) or _TELLS.match(asked) is None


# The same words as the user said them, with their commas and capitals.
_BEHIND_SAID = re.compile(
    rf"^{_OPENING}*(?:do\s+(?:it|this|that)\s+)?{_BEHIND}[\s,:]+(?=\S)"
    rf"|[\s,]+{_BEHIND}(?=[\s,]+(?:and|then)\b)"
    rf"|[\s,]+{_BEHIND}(?:[\s,]+please)?[\s.!?]*$",
    re.IGNORECASE,
)


def without_background(text: str) -> str:
    """What is to be done, without saying where: a background task's title."""
    text = _ONLY_WHERE_SAID.sub("", text.replace("\u2019", "'")).strip()
    asked = _BEHIND_SAID.sub("", _after_pause(text) or text)
    return asked[:1].upper() + asked[1:]


# Asks to see it: "show me the tab", "switch to Chrome", "bring it to the front".
_TO_SEE = re.compile(
    r"^(?:(?:can|could)\s+you\s+)?(?:show\s+(?:me|it)|switch\s+to|bring|take\s+me|go\s+to\s+(?:the\s+)?"
    r"(?:window|app|front)|focus)\b|\b(?:to|in)\s+(?:the\s+)?(?:front|foreground)\b"
)
_ONWARD = re.compile(r"^(?:(?:just|also|next|after\s+that|again|first|go\s+(?:ahead\s+)?and)\s+)+")
# "I told you to do everything in the background", "always work in the background".
_INSISTS = re.compile(
    rf"\b(?:told\s+you|asked\s+you|want\s+you|you\s+should|always|everything|keep)\b.*\b{_BEHIND}\b"
)


# What people go on with in a window. "Tell me", "add" or "remind" is as often for
# Groot itself.
_IN_A_WINDOW = frozenset(
    {
        "open", "close", "play", "pause", "resume", "click", "press", "tap", "select", "choose",
        "pick", "scroll", "go", "search", "skip", "next", "previous", "back", "watch",
        "fill", "refresh", "reload", "mute", "unmute",
    }
)  # fmt: skip
_ABLE = re.compile(r"^(?:can|could|would|will|can't|couldn't)\s+you\s+(?:please\s+|just\s+)*")


# Words to pass on or put down, which may name a tab without being about one.
_FOR_SOMEONE = re.compile(r"^(?:tell\s+(?!me\b)|write|type|message|email|text|reply|mark|note)\b")


def goes_on_behind(text: str) -> bool:
    """Whether a request said right after a task in the background carries on with
    it there: something to do, and nothing about seeing it done."""
    said = normal(text)
    rest = said
    while (shorter := _ONWARD.sub("", _WAKE.sub("", rest))) != rest:
        rest = shorter
    if wants_front(text) or _TO_SEE.search(rest):
        return False
    first = _ABLE.sub("", rest).split()[:1]
    if _FOR_SOMEONE.match(rest):
        return False
    return bool(_IN_A_WINDOW.intersection(first)) or (_commands(rest) and needs_an_app(rest))


def insists_on_background(text: str) -> bool:
    """Whether the user says how they want work done, rather than what to do."""
    said = normal(text)
    return _INSISTS.search(said) is not None and not _HAS_BACKGROUND.intersection(said.split())


# What can only be done in an app, whatever else the request names: "my profile" on a
# site is no record of Groot's, nor a pull request on GitHub the user's workspace.
_IN_AN_APP = re.compile(
    r"\b(?:click|press|tap|play|tabs?|browser|chrome|safari|edge|firefox|website|webpage|window)\b"
)


def needs_an_app(text: str) -> bool:
    return _IN_AN_APP.search(normal(text)) is not None


def wants_front(text: str) -> bool:
    """Whether the user asked for a task to go on in front ("finish it here")."""
    return _IN_FRONT.search(normal(text)) is not None


def background_word(text: str) -> Intent | None:
    """A stop, pause or resume that names the background task, or None."""
    said = _WAKE.sub("", normal(text))
    if len(said.split()) > STEER_WORDS:
        return None
    return next((i for i, words in _BACKGROUND_WORDS.items() if words.match(said)), None)


class PickUp(StrEnum):
    """How a request to go on with a cut-off task was put."""

    # "continue": means one only when no conversation is open to continue.
    BARE = "bare"
    # "resume the last task", "pick up where you left off".
    NAMED = "named"


def picks_up(text: str) -> PickUp | None:
    """Whether this asks to go on with a task that was cut off."""
    said = _IN_FRONT.sub("", _BEHIND_LAST.sub("", _WAKE.sub("", normal(text))))
    if _picks_up(said):
        return PickUp.NAMED
    # "Go ahead" and "go" answer a question, "keep going" repeats a scroll:
    # they don't ask for an old task.
    return PickUp.BARE if said in _GO_ON else None


_GO_ON = frozenset({"continue", "resume", "carry on", "go on", "you can continue"})


def _picks_up(said: str) -> bool:
    return _PICK_UP.match(said) is not None


def steers(intent: Intent) -> bool:
    """Whether an utterance with this intent changes a task that is running."""
    return intent in (
        Intent.STOP,
        Intent.PAUSE,
        Intent.RESUME,
        Intent.CORRECTION,
        Intent.QUEUE,
        Intent.END,
    )


_IN_BACKGROUND = re.compile(
    r"^(?:in|on) the background\b|\b(?:in|on) (?:the )?background(?: (?:please|for me|now))?$"
)


def in_the_background(text: str) -> bool:
    """Whether the user says not to wait for it: "sort my notes in the background"."""
    return _IN_BACKGROUND.search(normal(text)) is not None


def without_queue_words(text: str) -> str:
    """ "Then open my calendar" is "open my calendar", the rest as said (case,
    addresses and numbers kept)."""
    stripped = _QUEUE_SAID.sub("", text.strip(), count=1).strip(" ,.")
    return stripped or text.strip()


def pause_scale(partial: str) -> float:
    """How much of the usual end-of-turn pause to wait after these words.

    Short for a steering phrase, shorter for a command or a sentence the
    recognizer closed with a full stop or question mark, longer for one that
    dangles. Recognizers that hear a sentence at once close everything with a
    full stop, so alone it says little about a long or a dangling one.
    """
    stripped = partial.strip()
    words = normal(stripped).split()
    if not words:
        return 1.0
    # Before the trailing-word check: "hold on" ends on "on" but is complete.
    # Only stopping is cut this short: "wait..." and "that's it..." often go on.
    intent = classify(stripped)
    if intent is Intent.STOP:
        return FASTEST
    if intent in (Intent.PAUSE, Intent.RESUME, Intent.END):
        return COMPLETE
    closed = stripped.endswith((".", "?", "!"))
    if words[-1] in _DANGLING:
        return 1.0 if closed and words[-1] in _MAY_END else UNFINISHED
    if closed and (len(words) <= LONG_WORDS or not stripped.endswith(".")):
        return COMPLETE
    if len(words) >= 2 and words[0] in COMMAND_VERBS:
        # "open notes", "search youtube for lofi": recognizers seldom punctuate
        # partial words, so the verb says it is a command.
        return COMPLETE
    return 1.0
