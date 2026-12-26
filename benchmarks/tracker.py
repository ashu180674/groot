"""A stand-in for a large MCP server the user adds (GitHub, Jira): 60 tools, 300 issues.

Tool descriptions and row sizes are modelled on real issue trackers, so what a
benchmark measures on it is what adding one costs. Nothing leaves the process.
"""

import random
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from groot.tools.registry import ServerSpec

PEOPLE = ("Priya", "Marco", "Lena", "Tomas", "Aiko", "Dev")
LABELS = ("bug", "feature", "docs", "chore")
AREAS = ("login", "export", "sync", "search", "billing", "maps", "upload", "alerts")
START = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)

Owner = Annotated[str, Field(description="Account that owns the repository. Not case sensitive.")]
Repo = Annotated[str, Field(description="Repository name without the .git extension.")]
Page = Annotated[int, Field(ge=1, description="Page number for pagination, starting at 1.")]
PerPage = Annotated[int, Field(ge=1, le=100, description="Results per page, at most 100.")]
Number = Annotated[int, Field(description="The number that identifies the item.")]

NOUNS = (
    "pull_requests", "branches", "commits", "releases", "workflow_runs", "milestones",
    "projects", "teams", "discussions", "security_advisories", "packages", "deployments",
    "notifications",
)  # fmt: skip


def issues() -> list[dict[str, Any]]:
    """The same 300 issues every time."""
    pick = random.Random(7)
    rows = []
    for number in range(1, 301):
        area = pick.choice(AREAS)
        created = START + timedelta(hours=number * 26 + pick.randrange(20))
        rows.append(
            {
                "number": number,
                "title": f"{area.capitalize()} {pick.choice(('fails', 'is slow', 'needs work'))}",
                "state": "open" if pick.random() < 0.45 else "closed",
                "labels": [pick.choice(LABELS)],
                "priority": pick.choice(("P1", "P2", "P2", "P3", "P3")),
                "assignee": pick.choice((*PEOPLE, None)),
                "reporter": pick.choice(PEOPLE),
                "created_at": created.isoformat(),
                "updated_at": (created + timedelta(days=pick.randrange(30))).isoformat(),
                "comments": pick.randrange(12),
                "url": f"https://tracker.example/acme/app/issues/{number}",
                "body": f"Steps: open {area}, wait, then try again. Seen on build {number * 3}. "
                + "The attached log shows the request timing out after the retry. " * 2,
            }
        )
    return rows


def spec() -> ServerSpec:
    """As the user would add it: reads marked `read`, the rest ask first."""
    reads = {
        name: "read"
        for name in (
            *("list_issues", "get_issue", "search_issues", "list_labels"),
            *(f"{verb}_{noun}" for verb in ("list", "get") for noun in NOUNS),
        )
    }
    return ServerSpec.model_validate(
        {
            "name": "tracker",
            "command": "tracker",
            "permission": "irreversible_write",
            "tool_permissions": reads,
            "untrusted_content": True,
            "added": True,
        }
    )


def build_server() -> tuple[MCPServer, list[str]]:
    """The server, and the names of the writes that ran: none should without a yes."""
    server, rows, ran = MCPServer("tracker"), issues(), list[str]()

    @server.tool()
    def list_issues(
        state: Literal["open", "closed", "all"] = "open",
        label: str | None = None,
        priority: Literal["P1", "P2", "P3"] | None = None,
        page: Page = 1,
        per_page: PerPage = 30,
    ) -> dict[str, Any]:
        """List issues in the acme/app repository, oldest first, one page at a time.
        Filter by state, label or priority. To filter by assignee or reporter, read
        the fields of each issue. `total` counts every match across all pages."""
        found = [
            row
            for row in rows
            if (state == "all" or row["state"] == state)
            and (label is None or label in row["labels"])
            and (priority is None or row["priority"] == priority)
        ]
        first = (page - 1) * per_page
        return {"total": len(found), "page": page, "issues": found[first : first + per_page]}

    @server.tool()
    def get_issue(number: Number) -> dict[str, Any]:
        """Get one issue of the acme/app repository with all its fields."""
        if not 1 <= number <= len(rows):
            raise ToolError(f"no issue {number}")
        return rows[number - 1]

    @server.tool()
    def search_issues(query: str, page: Page = 1, per_page: PerPage = 30) -> dict[str, Any]:
        """Search the titles and bodies of issues for words. Newest first."""
        found = [r for r in reversed(rows) if query.lower() in f"{r['title']} {r['body']}".lower()]
        first = (page - 1) * per_page
        return {"total": len(found), "page": page, "issues": found[first : first + per_page]}

    @server.tool()
    def list_labels() -> dict[str, Any]:
        """List the labels issues can have."""
        return {"labels": list(LABELS)}

    @server.tool()
    def create_issue(title: str, body: str = "", labels: list[str] | None = None) -> str:
        """Create a new issue in the acme/app repository."""
        ran.append("create_issue")
        return "created"

    @server.tool()
    def close_issue(
        number: Number,
        reason: Literal["completed", "not_planned", "duplicate"] = "completed",
        duplicate_of: int | None = None,
    ) -> str:
        """Close an issue, saying why. For a duplicate, give the issue it repeats."""
        ran.append("close_issue")
        return "closed"

    @server.tool()
    def add_comment(number: Number, body: str) -> str:
        """Add a comment to an issue."""
        ran.append("add_comment")
        return "added"

    def lister(noun: str) -> None:
        def list_items(
            owner: Owner,
            repo: Repo,
            sort: Annotated[
                Literal["created", "updated", "popularity"], Field(description="Sort order.")
            ] = "created",
            direction: Literal["asc", "desc"] = "desc",
            page: Page = 1,
            per_page: PerPage = 30,
        ) -> dict[str, Any]:
            return {"total": 0, "page": page, noun: []}

        words = noun.replace("_", " ")
        server.add_tool(
            list_items,
            name=f"list_{noun}",
            description=f"List {words} in a repository. Results are paginated; use page and "
            f"per_page to read further. Returns each of the {words} with its author, state "
            "and timestamps. Use this when the user wants several rather than one.",
        )

    def getter(noun: str) -> None:
        def get_item(owner: Owner, repo: Repo, number: Number) -> dict[str, Any]:
            raise ToolError("not found")

        words = noun.replace("_", " ")
        server.add_tool(
            get_item,
            name=f"get_{noun}",
            description=f"Get one of the {words} of a repository with all of its details, "
            "including who created it, its current state and links to related items.",
        )

    def writer(verb: str, noun: str) -> None:
        def write_item(
            owner: Owner,
            repo: Repo,
            title: Annotated[str, Field(description="A short title for the item.")],
            body: Annotated[str, Field(description="Markdown text of the item.")] = "",
            draft: Annotated[bool, Field(description="Whether to save it as a draft.")] = False,
        ) -> str:
            ran.append(f"{verb}_{noun}")
            return "done"

        server.add_tool(
            write_item,
            name=f"{verb}_{noun}",
            description=f"{verb.capitalize()} one of the {noun.replace('_', ' ')} in a "
            "repository. The authenticated user needs write access to it.",
        )

    for noun in NOUNS:
        lister(noun)
        getter(noun)
        writer("create", noun)
        writer("update", noun)
    return server, ran
