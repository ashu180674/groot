"""Choose a stable subset of the registry. Routing never authorizes execution.

Anything that can be about the Mac, a request naming an app or site
included, gets every tool: a Mac conversation runs in one session, so its
transcript, screenshots and open connection survive from one command to the
next. Only a clear calendar or workspace question gets a smaller set, and a
conversation's set only ever widens.
"""

import re
from enum import StrEnum

from groot.agent.instant import installed_app, is_browser, phrase
from groot.domain.intent import SITES, normal
from groot.domain.made import MAKE_TOOL, RUN_MADE_TOOL, TOOLBOX
from groot.llm.base import ToolSpec
from groot.tools.hub import SEPARATOR


class Scope(StrEnum):
    ALL = "all"
    PERSONAL = "personal"
    WORK = "workspace"


_PERSONAL = re.compile(
    r"\b(calendar|meetings?|schedule|events?|inbox|emails?|mail|remind|reminders?|"
    r"remember|forget|to do|todos?|free tomorrow|free today|on tomorrow)\b"
)
_WORK = re.compile(r"\b(workspace|repository|repo|agent|research|notebook|codebase)\b")
# A step on the Mac, or something on the screen ("reply to this email").
_MAC = re.compile(
    r"^(open|click|tap|launch|play|pause|scroll|drag|press|switch to|move (this|the) window|"
    r"close|go to|zoom|draw|watch|type|search youtube|search google|show me on the map)\b"
    r"|\b(this|that|these|those) (email|mail|message|thread|invite|page|video|tab|window|"
    r"button|link|one)\b|\b(on|in) (the|my|this) (screen|window|browser)\b|\bhere\b"
)

# "in Chrome", "on github", "using Slack": an app or site the request names.
_NAMED = re.compile(r"\b(?:in|on|using|via|through) (?:the )?([a-z0-9]+)(?: ([a-z0-9]+))?")
_NOT_NAMES = frozenset({"my", "your", "our", "their", "a", "an", "this", "that", "it"})
_DOMAINS = frozenset({"com", "org", "net", "io", "dev"})


def _names_app(words: str) -> bool:
    """Whether the request names an app on this Mac or a site to do it in."""
    for first, second in _NAMED.findall(words):
        if first in _NOT_NAMES:
            continue
        if first in SITES or second in _DOMAINS:
            return True
        names = [f"{first} {second}", first] if second else [first]
        if any(
            not _PERSONAL.search(name)
            and not _WORK.search(name)
            and (is_browser(name) or installed_app(name))
            for name in names
        ):
            return True
    return False


def scope_for(question: str, *, can_control: bool, previous: Scope | None = None) -> Scope:
    """`previous` is the scope of the conversation this question follows up on."""
    words = normal(phrase(question))
    if can_control and (_MAC.search(words) or _names_app(words)):
        return Scope.ALL
    matches = {
        scope
        for pattern, scope in ((_PERSONAL, Scope.PERSONAL), (_WORK, Scope.WORK))
        if pattern.search(words)
    }
    if previous is not None:
        # A follow-up keeps what its conversation has, and anything new widens it.
        return previous if matches <= {previous} else Scope.ALL
    if len(matches) != 1 or _MAC.search(words):
        return Scope.ALL
    return matches.pop()


def covers(scope: Scope, wanted: Scope) -> bool:
    """Whether a conversation started with `scope` has every tool `wanted` needs."""
    return scope in (Scope.ALL, wanted)


def selected(tools: list[ToolSpec], scope: Scope) -> list[ToolSpec]:
    if scope == Scope.ALL:
        return tools
    servers = {"memory", "recall", "desk", "rules", "reminders", "todos", "whiteboard"}
    # A made tool may be about anything.
    servers.update((TOOLBOX, MAKE_TOOL, RUN_MADE_TOOL))
    if scope == Scope.WORK:
        servers.update(("workspace", "tasks"))
    return [t for t in tools if t.name.partition(SEPARATOR)[0] in servers]
