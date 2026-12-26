"""Permission levels and the policy the agent loop enforces before every tool call.

A tool's level is set in config/servers.toml when its server is registered,
never by the server itself, so a new tool cannot quietly gain power.
"""

from dataclasses import dataclass, field
from enum import StrEnum


class PermissionLevel(StrEnum):
    READ = "read"
    # Changes only Groot's own data on this machine: nobody else sees it, it
    # reaches no outside system, and one call undoes it (a reminder). Runs
    # without asking, like a read.
    PRIVATE_WRITE = "private_write"
    # Typed by the client into the field the user had focused on their Mac.
    # Never submits, never presses a key, so the user sees it before sending.
    # Runs without asking, even after untrusted content (the user's decision).
    LOCAL_INPUT = "local_input"
    # Clicks, keys and typing on the user's Mac, done by the helper while they
    # watch a task they asked for, and only when the client says it can act.
    # Runs without asking, even after untrusted content: every screen is other
    # people's text. The helper is the guard: it refuses terminals, password
    # managers and password fields, asks before Send/Buy/Delete-style clicks,
    # and Esc stops the task.
    LOCAL_CONTROL = "local_control"
    REVERSIBLE_WRITE = "reversible_write"
    IRREVERSIBLE_WRITE = "irreversible_write"
    PHYSICAL = "physical"


class Decision(StrEnum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    # Allowed if the user asked for it in their own words, else confirmed.
    IF_ASKED = "if_asked"


_NO_CONFIRMATION = frozenset(
    {
        PermissionLevel.READ,
        PermissionLevel.PRIVATE_WRITE,
        PermissionLevel.LOCAL_INPUT,
        PermissionLevel.LOCAL_CONTROL,
    }
)


@dataclass
class RunState:
    """What the current run has been exposed to."""

    read_untrusted: bool = False
    # What the user said in this conversation, in their own words.
    said: list[str] = field(default_factory=list)
    # Where in `said` the request being answered starts.
    now_from: int = 0
    # What was known about the user when the conversation opened (profile.md).
    profile: str = ""


def decide(
    level: PermissionLevel,
    run: RunState,
    *,
    asked_only: bool = False,
    confirm_after_untrusted: bool = False,
) -> Decision:
    """Decide whether a tool call may run now.

    `asked_only` marks servers whose changes must come from the user, never
    from what other people wrote, such as memory. Having read other people's
    text is no reason to refuse the user: it only means their own words, or
    their yes to the exact change, must be behind it.

    `confirm_after_untrusted` marks servers whose changes are too hard to judge
    from the user's words, such as a script Groot wrote: after other people's
    text, only a yes to the exact change will do.
    """
    if level not in _NO_CONFIRMATION:
        # Writes others can see, and every physical action.
        return Decision.CONFIRM
    if run.read_untrusted and level is not PermissionLevel.READ:
        if confirm_after_untrusted:
            return Decision.CONFIRM
        if asked_only:
            return Decision.IF_ASKED
    return Decision.ALLOW
