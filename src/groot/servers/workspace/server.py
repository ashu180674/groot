"""MCP surface for the private notebook and its background workers."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from groot.domain import backlog
from groot.domain.text import truncate
from groot.domain.workspace import Attached, WorkspaceRef
from groot.errors import ToolError as Refused
from groot.llm.agent_cli import Agent
from groot.servers.workspace.agents import Runs
from groot.servers.workspace.documents import text_of
from groot.servers.workspace.store import Kind, Label, Notebook, View

Offset = Annotated[int, Field(ge=0, le=10_000_000)]
Page = Annotated[int, Field(ge=1, le=25)]
# Reading a file that takes longer gives up on its text, never on the file.
READ_SECONDS = 60


@contextmanager
def saying_why() -> Iterator[None]:
    """A refusal reaches the caller in words; the SDK hides any other error's."""
    try:
        yield
    except Refused as exc:
        raise ToolError(str(exc)) from exc


START_RUN = """\
Propose a potentially billable background run. The agent sees nothing else than what you
give it here: not the notebook, this conversation, the screen, a repository or a pull
request, and it can't ask. So give it everything the brief relies on: `entries`, the
notebook entries, sections or reports to work from, each by id with its current title
(only that entry's own text is sent, whole), and `files`. {files} At most 256 KB in all.
Set web for public search only. No repository edits, returns a report or patch in the
given space id. Name the goal, evidence, constraints and deliverable. To take up a run
that was cut off, pass its id as resumes with the inputs that runs(run_id) gives,
unchanged: it starts again from the beginning."""
FILES_ON = "Files are UTF-8, named relative to directory under GROOT_AGENT_ROOT."
FILES_OFF = "Files are off until the user sets GROOT_AGENT_ROOT to a folder in Settings."


def build_server(book: Notebook, root: Path | None = None) -> MCPServer:
    workers = Runs(book, root)

    @asynccontextmanager
    async def lifespan(server: MCPServer) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await workers.close()

    server = MCPServer("workspace", lifespan=lifespan)

    @server.tool()
    def performance_backlog() -> dict[str, str]:
        """Read Groot's latest performance improvement candidates for human review."""
        snapshot = backlog.read_snapshot(backlog.BACKLOG)
        if snapshot is None:
            return {"status": "No snapshot. Run groot backlog first."}
        return {"snapshot": snapshot}

    @server.tool()
    async def find(
        kind: Kind | None = None,
        space: WorkspaceRef | None = None,
        document: WorkspaceRef | None = None,
        query: str | None = None,
        entry_type: str | None = None,
        status: str | None = None,
        tag: str | None = None,
        parent: WorkspaceRef | None = None,
        linked_to: WorkspaceRef | None = None,
        due_from: date | None = None,
        due_to: date | None = None,
        view: View = "all",
        limit: Page = 10,
        offset: Offset = 0,
    ) -> dict[str, Any]:
        """Browse summaries and ids. Start with kind=space for the index.
        Filter by space or document id, all query words, metadata or inclusive local
        YYYY-MM-DD due dates. Item views exclude done/cancelled/archived except all.
        Blocked means explicit blocked or unfinished dependencies. Follow next_offset.
        """
        with saying_why():
            return book.find(
                kind,
                space=space,
                document=document,
                query=query,
                entry_type=entry_type,
                status=status,
                tag=tag,
                parent=parent,
                linked_to=linked_to,
                due_from=due_from,
                due_to=due_to,
                view=view,
                limit=limit,
                offset=offset,
            )

    @server.tool()
    async def read(
        ref: WorkspaceRef, offset: Offset = 0, limit: Annotated[int, Field(ge=1, le=16000)] = 6000
    ) -> dict[str, Any]:
        """Read one entry by id, including one section or agent report. Page by character.
        A file the user added has its text as the body and its path on disk as file."""
        with saying_why():
            return book.read(ref, offset, limit)

    @server.tool()
    async def edit(
        ref: WorkspaceRef | None = None,
        kind: Kind | None = None,
        title: Label | None = None,
        container: WorkspaceRef | None = None,
        summary: str | None = None,
        body: str | None = None,
        append: str | None = None,
        entry_type: Label | None = None,
        status: Label | None = None,
        tags: list[Label] | None = None,
        due: date | None = None,
        links: list[WorkspaceRef] | None = None,
        parent: WorkspaceRef | None = None,
        dependencies: list[WorkspaceRef] | None = None,
        clear_due: bool = False,
        clear_parent: bool = False,
        expected_revision: int | None = None,
        restore: int | None = None,
    ) -> dict[str, Any]:
        """Save immediately. Create with kind and title, or patch only supplied fields by ref.
        container is the space id for documents, document id for sections/items.
        Use short summaries (320 chars), Markdown body OR append a log line. entry_type is
        free text. links are document ids, parent and dependencies are item ids. Lists replace.
        Use status done, cancelled or archived to close. Supply expected_revision to guard
        edits. Undo with ref and restore=<prior revision>. Archive unwanted creations.
        """
        with saying_why():
            fields = {
                "kind": kind,
                "title": title,
                "container": container,
                "summary": summary,
                "body": body,
                "type": entry_type,
                "status": status,
                "tags": tags,
                "due": due,
                "links": links,
                "parent": parent,
                "dependencies": dependencies,
            }
            changes: dict[str, Any] = {
                key: value for key, value in fields.items() if value is not None
            }
            if clear_due:
                changes["due"] = None
            if clear_parent:
                changes["parent"] = None
            return book.edit(
                changes, ref, append=append, restore=restore, expected_revision=expected_revision
            )

    @server.tool(description=START_RUN.format(files=FILES_ON if root else FILES_OFF))
    async def start_run(
        agent: Agent,
        title: Label,
        space: WorkspaceRef,
        brief: Annotated[str, Field(min_length=1, max_length=12000, pattern=r"\S")],
        web: bool = False,
        directory: str = ".",
        files: Annotated[list[str], Field(max_length=40)] | None = None,
        entries: Annotated[list[Attached], Field(max_length=40)] | None = None,
        resumes: WorkspaceRef | None = None,
    ) -> dict[str, str]:
        with saying_why():
            return await workers.start(
                agent, title, space, brief, web, directory, files or [], entries or [], resumes
            )

    @server.tool()
    async def runs(
        run_id: WorkspaceRef | None = None,
        space: WorkspaceRef | None = None,
        limit: Page = 10,
        offset: Offset = 0,
    ) -> dict[str, Any]:
        """List recent runs or check one by id. Use read(ref=report) for completed output.
        A running one says how many minutes it has taken of its limit. One that was cut
        off, asked for by id, comes with the inputs to start it again.
        """
        with saying_why():
            return workers.list(run_id, space, limit, offset)

    @server.tool()
    async def untold_runs() -> dict[str, Any]:
        """Internal: runs that ended since the user last heard about them."""
        return {"runs": workers.untold()}

    @server.tool()
    async def mark_runs_told(run_ids: list[str]) -> dict[str, Any]:
        """Internal: record that the user was told how these runs ended."""
        workers.mark_told(run_ids)
        return {"told": run_ids}

    @server.tool()
    async def overview() -> dict[str, Any]:
        """Internal: every space with its documents, for the user's own list."""
        return {"spaces": book.overview()}

    @server.tool()
    async def add_file(
        space: WorkspaceRef, folder: WorkspaceRef, name: Annotated[str, Field(pattern=r"^[^/]+$")]
    ) -> dict[str, Any]:
        """Internal: a file the user added, already copied into the files folder."""
        with saying_why():
            if book.files is None:
                raise Refused("Files are not kept here")
            book.require(space, "space")
            path = book.files / folder / name
            try:
                async with asyncio.timeout(READ_SECONDS):
                    text = await asyncio.to_thread(text_of, path)
                why, summary = "", truncate(" ".join(text.split()), 240)
            except (Refused, TimeoutError) as exc:
                why = str(exc) or "reading it took too long"
                text, summary = "", f"Kept, but its text can't be read: {why}."
            saved = book.add_file(
                space, folder, name, path.stat().st_size, text=text, summary=summary
            )
            return saved | {"unread": why}

    @server.tool()
    async def remove(ref: WorkspaceRef) -> dict[str, str]:
        """Internal: the user deleted a document or a space for good."""
        with saying_why():
            book.remove(ref)
            return {"removed": ref}

    @server.tool()
    async def cancel_run(run_id: WorkspaceRef) -> dict[str, str]:
        """Propose stopping an active run. Already incurred usage cannot be undone."""
        with saying_why():
            return await workers.cancel(run_id)

    return server
