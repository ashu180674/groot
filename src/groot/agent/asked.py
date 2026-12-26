"""Did the user ask for this change? Decided apart from the conversation.

Once a conversation has read other people's text (mail, invites, the screen), a
change it wants to make to Groot's own data may be theirs or the user's. This
asks the model in a request of its own, with no tools, that is given only what
the user said, what was already known about them and the change itself: never
what other people wrote, so nothing they wrote can answer for the user. The
loop runs the change on a yes and shows it to the user first on anything else.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from groot.agent.prompt import ASKED_INSTRUCTIONS
from groot.domain.permissions import RunState
from groot.domain.text import truncate
from groot.llm.base import BaseLLMProvider, ToolCall, ToolSpec, Usage

# How far back the user's own words go, and how much of each.
EARLIER = 10
WORDS_LIMIT = 1000

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"asked": {"type": "boolean"}, "theirs": {"type": "boolean"}},
    "required": ["asked", "theirs"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Asked:
    # The user's words ask for this change.
    asked: bool
    # What it writes comes from the user, not from something Groot read.
    theirs: bool
    usage: Usage

    @property
    def runs(self) -> bool:
        return self.asked and self.theirs


async def asked_for(
    provider: BaseLLMProvider, call: ToolCall, tool: ToolSpec, state: RunState
) -> Asked:
    """Whether the user asked for exactly this call. Raises LLMError when it can't be told."""
    result = await provider.complete_structured(
        system=ASKED_INSTRUCTIONS,
        prompt=json.dumps(
            {
                "said_earlier": _words(state.said[: state.now_from][-EARLIER:]),
                "said_now": _words(state.said[state.now_from :]),
                "known": state.profile,
                "change": {
                    "tool": tool.name,
                    "does": tool.description,
                    "arguments": call.arguments,
                },
            },
            ensure_ascii=False,
        ),
        schema=_SCHEMA,
    )
    # Anything but a plain true is a no: the user is then shown the change.
    return Asked(
        asked=result.data.get("asked") is True,
        theirs=result.data.get("theirs") is True,
        usage=result.usage,
    )


def _words(said: Sequence[str]) -> list[str]:
    return [truncate(text, WORDS_LIMIT) for text in said]
