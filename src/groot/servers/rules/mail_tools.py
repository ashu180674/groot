"""Mail tools: the user's mail, filtered through your rulebook.

`mail_digest` is what the model sees. `mail_scan` and `mail_lookup` are for
Groot's own jobs (briefings, alerts, the labelling eval) and are registered as
internal tools, so the model never gets them.
"""

from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from groot.domain.mail import MailSource, TriagedMail, Verdict
from groot.servers.rules.rulebook.mail import load_mail_rulebook
from groot.servers.timeutil import parse_local

MAX_LOOKBACK = timedelta(days=14)
MAX_MESSAGES = 50
MAX_LOOKUP = 100


def register_mail_tools(
    server: MCPServer, source: MailSource, rulebook_path: Path, tz: ZoneInfo
) -> None:
    async def triaged_since(since: str) -> list[TriagedMail]:
        moment = parse_local(since, tz)
        if datetime.now(tz) - moment > MAX_LOOKBACK:
            raise ToolError("since may be at most 14 days ago")
        messages = await source.search(moment, MAX_MESSAGES)
        return load_mail_rulebook(rulebook_path).classify_all(messages)

    @server.tool()
    async def mail_digest(since: str) -> dict[str, Any]:
        """List the user's Gmail since a local date-time, newest first, after their rulebook.

        This is Groot's Gmail access: use it whenever they ask to read, check or
        find mail ("my latest email", "did Sam write back", "what came in
        that matters since this morning"), however they name it (Gmail, inbox,
        the Gmail MCP). Each message has its sender, subject and a short preview,
        never the full text: if the answer isn't in the preview, say so.
        `since` is a local ISO 8601 date-time with no offset: two days ago for the
        latest mail, 13 days ago to look for something, never more than 14.
        Each message has a verdict: "surface" and "alert" always matter to the
        user; "judge" means you decide whether it matters. Messages the rulebook
        drops are not included, only counted.
        """
        triaged = await triaged_since(since)
        kept = [t for t in triaged if t.verdict is not Verdict.IGNORE]
        hidden = Counter(t.rule or "rule" for t in triaged if t.verdict is Verdict.IGNORE)
        response: dict[str, Any] = {"messages": [t.for_model() for t in kept]}
        if hidden:
            response["hidden_by_rules"] = dict(hidden)
        return response

    @server.tool()
    async def mail_scan(since: str) -> dict[str, Any]:
        """Internal: every forwarded message since a time, with verdict and rule."""
        return {"messages": [_internal(t) for t in await triaged_since(since)]}

    @server.tool()
    async def mail_lookup(message_ids: list[str]) -> dict[str, Any]:
        """Internal: specific messages by id, with verdict and rule."""
        if len(message_ids) > MAX_LOOKUP:
            raise ToolError(f"at most {MAX_LOOKUP} ids per call")
        rulebook = load_mail_rulebook(rulebook_path)
        messages = await source.get(message_ids)
        return {"messages": [_internal(t) for t in rulebook.classify_all(messages)]}


def _internal(triaged: TriagedMail) -> dict[str, Any]:
    return {**triaged.for_model(), "rule": triaged.rule}
