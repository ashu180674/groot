"""The workspaces and the files in them, as you see and change them: Settings →
Workspace and `groot workspace`.

These are the user's own clicks. Adding a file and deleting anything for good
are internal tools, so the model can't.
"""

import asyncio
import secrets
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from groot.domain.board.markup import parse
from groot.errors import ToolError
from groot.servers.files import KEY_FILES
from groot.tools.hub import SEPARATOR, ToolHub, in_its_words

FILE_BYTES = 25_000_000
# What one page of the board's Notebook shows at most: a long file goes on after it.
SHOWN_CHARS = 100_000
SHOWN_ENTRIES = 200
NAME_BYTES = 200


class Workspaces:
    def __init__(self, hub: ToolHub, files: Path) -> None:
        self._hub = hub
        self._files = files

    @property
    def on(self) -> bool:
        return self._hub.lookup(_own("overview")) is not None

    async def listing(self) -> list[dict[str, Any]]:
        """Every workspace with its documents: titles and summaries, never the text."""
        if not self.on:
            raise ToolError("the workspace server is off: turn it on in Settings → MCP Servers")
        spaces: list[dict[str, Any]] = (await self._hub.call_internal_json(_own("overview"), {}))[
            "spaces"
        ]
        return spaces

    async def show(self, ref: str) -> dict[str, Any]:
        """One entry to look at: its text ready to draw, a document's sections with
        theirs, and its items. `more` says something was left out."""
        with _plainly():
            entry = await self._entry(ref)
            inside = [] if entry["kind"] != "document" else await self._inside(ref)
            sections = [e for e in inside if e["kind"] == "section"]
            return entry | {
                "sections": [await self._entry(section["id"]) for section in sections],
                "items": [e for e in inside if e["kind"] == "item"],
            }

    async def search(self, words: str) -> list[dict[str, Any]]:
        """The entries with all of `words` in them, the best first."""
        with _plainly():
            found = await self._hub.call_user_json(_own("find"), {"query": words, "limit": 25})
        entries: list[dict[str, Any]] = found["entries"]
        return entries

    async def _entry(self, ref: str) -> dict[str, Any]:
        text, offset = "", 0
        while True:
            entry = await self._hub.call_user_json(
                _own("read"), {"ref": ref, "offset": offset, "limit": 16_000}
            )
            text += entry.pop("body") or ""
            following = entry.pop("next_offset", None)
            if following is None or len(text) >= SHOWN_CHARS:
                break
            offset = following
        blocks = parse(text, strict=False)
        return entry | {
            "blocks": [block.model_dump(mode="json") for block in blocks],
            "more": following is not None,
        }

    async def _inside(self, document: str) -> list[dict[str, Any]]:
        """What a document holds, in the order it was written."""
        found: list[dict[str, Any]] = []
        offset: int | None = 0
        while offset is not None and len(found) < SHOWN_ENTRIES:
            page = await self._hub.call_user_json(
                _own("find"), {"document": document, "limit": 25, "offset": offset}
            )
            found += page["entries"]
            offset = page.get("next_offset")
        return sorted(found, key=lambda entry: str(entry["created"]))

    async def create(self, title: str, summary: str = "") -> dict[str, Any]:
        with _plainly():
            return await self._hub.call_user_json(
                _own("edit"), {"kind": "space", "title": title, "summary": summary}
            )

    async def add_file(self, space: str, name: str, data: bytes) -> dict[str, Any]:
        """Keep a copy of a file in a workspace. One of the same name is replaced."""
        if (
            not name.strip()
            or name.startswith(".")
            or any(c in "/\\" or not c.isprintable() for c in name)
            or len(name.encode()) > NAME_BYTES
        ):
            raise ToolError("that file name can't be used: rename the file and add it again")
        if Path(name).suffix.lower() in KEY_FILES:
            raise ToolError("Groot doesn't keep key files")
        if not data:
            raise ToolError("the file is empty")
        if len(data) > FILE_BYTES:
            raise ToolError(f"the file is over {FILE_BYTES // 1_000_000} MB")
        folder = secrets.token_hex(6)
        await asyncio.to_thread(self._write, folder, name, data)
        try:
            with _plainly():
                return await self._hub.call_internal_json(
                    _own("add_file"), {"space": space, "folder": folder, "name": name}
                )
        except ToolError:
            await asyncio.to_thread(shutil.rmtree, self._files / folder, ignore_errors=True)
            raise

    async def remove(self, ref: str) -> None:
        """Delete a document, or a workspace with everything in it, for good."""
        with _plainly():
            await self._hub.call_internal_json(_own("remove"), {"ref": ref})

    def _write(self, folder: str, name: str, data: bytes) -> None:
        self._files.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self._files / folder).mkdir(mode=0o700)
        path = self._files / folder / name
        path.touch(mode=0o600)
        path.write_bytes(data)


@contextmanager
def _plainly() -> Iterator[None]:
    """A refusal in the server's own words, without the tool names around them."""
    try:
        yield
    except ToolError as exc:
        raise ToolError(in_its_words(str(exc))) from exc


def _own(tool: str) -> str:
    return f"workspace{SEPARATOR}{tool}"
