"""Select learned facts for focused prompts without editing the profile.

The choice depends only on the scope, never on the question: the system prompt
then stays the same from one question to the next, and so does the provider's
prompt cache.
"""

from groot.agent.routing import Scope
from groot.memory.profile import fact_of, learned_lines
from groot.storage.journal import topic_words

# Keep durable preferences and facts that matter across a category of requests.
_COMMON = {"prefers", "prefer", "always", "never", "language", "timezone", "name"}
_TOPICS = {
    Scope.PERSONAL: {"meetings", "meeting", "hours", "calendar", "mail", "manager", "team"},
    Scope.WORK: {"project", "agent", "repository", "workspace"},
}


def relevant_profile(profile: str, scope: Scope) -> str:
    if scope == Scope.ALL:
        return profile
    lines = profile.splitlines()
    facts = set(learned_lines(lines))
    wanted = _COMMON | _TOPICS[scope]
    return "\n".join(
        line
        for index, line in enumerate(lines)
        if index not in facts or wanted.intersection(topic_words(fact_of(line)))
    )
