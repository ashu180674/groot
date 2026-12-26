"""Indexed notebook entries, revision history and the runs that produce reports."""

import json
import re
import secrets
import shutil
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from groot.domain.text import truncate
from groot.errors import ToolError

Kind = Literal["space", "document", "section", "item"]
View = Literal["open", "blocked", "ready", "overdue", "all"]
Label = Annotated[str, Field(min_length=1, max_length=120, pattern=r"\S")]
PARENT = {"document": "space", "section": "document", "item": "document"}
CLOSED = ("done", "cancelled", "archived")
BODY_LIMIT = 500_000


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Kind
    title: Label
    container: str | None = None
    summary: str = Field(default="", max_length=320)
    body: str = Field(default="", max_length=BODY_LIMIT)
    type: Label = "note"
    status: Label = "open"
    tags: list[Label] = Field(default_factory=list, max_length=20)
    due: date | None = None
    links: list[str] = Field(default_factory=list, max_length=32)
    parent: str | None = None
    dependencies: list[str] = Field(default_factory=list, max_length=32)


SCHEMA = """
BEGIN;
CREATE TABLE entries (
    rowid INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
    container TEXT REFERENCES entries(id),
    title TEXT NOT NULL, summary TEXT NOT NULL, body TEXT NOT NULL,
    type TEXT NOT NULL, status TEXT NOT NULL, tags TEXT NOT NULL, due TEXT,
    links TEXT NOT NULL, parent TEXT REFERENCES entries(id), dependencies TEXT NOT NULL,
    created TEXT NOT NULL, updated TEXT NOT NULL, revision INTEGER NOT NULL
);
CREATE INDEX children ON entries(container, kind);
CREATE INDEX recent_children ON entries(container, updated DESC);
CREATE INDEX browse ON entries(kind, updated DESC);
CREATE INDEX deadlines ON entries(kind, status, due);
CREATE UNIQUE INDEX space_titles ON entries(title COLLATE NOCASE) WHERE kind='space';
CREATE UNIQUE INDEX section_titles ON entries(container, title COLLATE NOCASE) WHERE kind='section';
CREATE TABLE history (
    id TEXT NOT NULL, revision INTEGER NOT NULL, snapshot TEXT NOT NULL,
    PRIMARY KEY (id, revision)
);
CREATE VIRTUAL TABLE search USING fts5(title, summary, body, tags, content='entries');
CREATE TRIGGER add_search AFTER INSERT ON entries BEGIN
    INSERT INTO search(rowid,title,summary,body,tags)
    VALUES(new.rowid,new.title,new.summary,new.body,new.tags);
END;
CREATE TRIGGER update_search AFTER UPDATE ON entries BEGIN
    INSERT INTO search(search,rowid,title,summary,body,tags)
    VALUES('delete',old.rowid,old.title,old.summary,old.body,old.tags);
    INSERT INTO search(rowid,title,summary,body,tags)
    VALUES(new.rowid,new.title,new.summary,new.body,new.tags);
END;
CREATE TABLE runs (
    id TEXT PRIMARY KEY, agent TEXT NOT NULL, title TEXT NOT NULL,
    space TEXT NOT NULL REFERENCES entries(id), state TEXT NOT NULL,
    started TEXT NOT NULL, ended TEXT, report TEXT REFERENCES entries(id), error TEXT
);
CREATE INDEX recent_runs ON runs(started DESC);
PRAGMA user_version=1;
COMMIT;
"""
# Append-only: each sets the version it brings the database to.
MIGRATIONS = (
    SCHEMA,
    # What a run was given, to start it again; which run it takes up; the server
    # process working on it; and whether the user has been told how it ended.
    """
BEGIN;
ALTER TABLE runs ADD COLUMN inputs TEXT;
ALTER TABLE runs ADD COLUMN resumes TEXT;
ALTER TABLE runs ADD COLUMN owner INTEGER;
ALTER TABLE runs ADD COLUMN told INTEGER NOT NULL DEFAULT 0;
UPDATE runs SET told=1 WHERE state!='running';
PRAGMA user_version=2;
COMMIT;
""",
    # The user's own files: the document each one is, and where its copy is kept.
    """
BEGIN;
CREATE TABLE files (
    entry TEXT PRIMARY KEY REFERENCES entries(id),
    folder TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL
);
CREATE TRIGGER remove_search AFTER DELETE ON entries BEGIN
    INSERT INTO search(search,rowid,title,summary,body,tags)
    VALUES('delete',old.rowid,old.title,old.summary,old.body,old.tags);
END;
PRAGMA user_version=3;
COMMIT;
""",
)

META = """entry.id, entry.kind, entry.title, entry.container, entry.summary,
          entry.type, entry.status, entry.tags, entry.due, entry.links, entry.parent,
          entry.dependencies, entry.created, entry.updated, entry.revision,
          (SELECT folder || '/' || name FROM files WHERE entry=entry.id) file"""
BLOCKED = """(entry.status='blocked' OR EXISTS (
    SELECT 1 FROM json_each(entry.dependencies) dep JOIN entries target ON target.id=dep.value
    WHERE target.status != 'done'))"""


def unpack(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    for key in ("tags", "links", "dependencies"):
        result[key] = json.loads(result[key])
    for key in ("blocked", "overdue"):
        if key in result:
            result[key] = bool(result[key])
    return result


class Notebook:
    def __init__(self, path: Path | None, tz: ZoneInfo, files: Path | None = None) -> None:
        """`files` is the folder with the copies of the files the user added."""
        self.tz = tz
        self.files = files
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.touch(mode=0o600)
        self.db = sqlite3.connect(path or ":memory:")
        self.db.row_factory = sqlite3.Row
        (version,) = self.db.execute("PRAGMA user_version").fetchone()
        for script in MIGRATIONS[version:]:
            self.db.executescript(script)
        self.db.execute("PRAGMA foreign_keys=ON")
        # What the user deletes is gone from the disk too.
        self.db.execute("PRAGMA secure_delete=ON")

    def now(self) -> str:
        return datetime.now(self.tz).isoformat()

    def require(self, ref: str, kind: str) -> None:
        if not self.db.execute(
            "SELECT 1 FROM entries WHERE id=? AND kind=?", (ref, kind)
        ).fetchone():
            raise ToolError(f"Expected an existing {kind} id")

    def _validate(self, ref: str, entry: Entry) -> None:
        if entry.kind == "space":
            if entry.container is not None:
                raise ToolError("Spaces have no container")
        else:
            self.require(entry.container or "", PARENT[entry.kind])
        for link in entry.links:
            self.require(link, "document")
        if not entry.parent and not entry.dependencies:
            return
        if entry.kind != "item":
            raise ToolError("Only items can have parents or dependencies")
        for target in [*entry.dependencies, entry.parent]:
            if target is None:
                continue
            self.require(target, "item")
            cycle = self.db.execute(
                """WITH RECURSIVE ancestors(id) AS (
                    SELECT ? UNION
                    SELECT parent FROM entries JOIN ancestors USING(id) WHERE parent IS NOT NULL
                    UNION
                    SELECT dep.value FROM entries node JOIN ancestors ON node.id=ancestors.id,
                    json_each(node.dependencies) dep
                ) SELECT 1 FROM ancestors WHERE id=?""",
                (target, ref),
            ).fetchone()
            if cycle:
                raise ToolError("Circular parent or dependency")

    def edit(
        self,
        changes: dict[str, Any],
        ref: str | None = None,
        *,
        append: str | None = None,
        restore: int | None = None,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return self._save(changes, ref, append, restore, expected_revision)

    def _save(
        self,
        changes: dict[str, Any],
        ref: str | None = None,
        append: str | None = None,
        restore: int | None = None,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {}
        revision = 1
        if ref is None:
            if restore is not None or expected_revision is not None:
                raise ToolError("Supply an id for a revision")
            ref = secrets.token_hex(6)
        else:
            row = self.db.execute("SELECT * FROM entries WHERE id=?", (ref,)).fetchone()
            if not row:
                raise ToolError("Unknown workspace id")
            if expected_revision is not None and row["revision"] != expected_revision:
                raise ToolError("Revision changed. Read again before editing")
            if "kind" in changes and changes["kind"] != row["kind"]:
                raise ToolError("Cannot change kind")
            revision = row["revision"] + 1
            previous = unpack(row)
            data = {key: previous[key] for key in Entry.model_fields}
            self.db.execute(
                "INSERT INTO history VALUES(?,?,?)", (ref, revision - 1, json.dumps(data))
            )
            if restore is not None:
                if changes or append is not None or restore >= revision - 1:
                    raise ToolError("Restore a previous revision alone")
                saved = self.db.execute(
                    "SELECT snapshot FROM history WHERE id=? AND revision=?", (ref, restore)
                ).fetchone()
                if not saved:
                    raise ToolError("Unknown revision")
                data = json.loads(saved[0])
        if append is not None:
            if "body" in changes or not append.strip():
                raise ToolError("Append nonempty text without body")
            data["body"] = (data["body"] + "\n" if data.get("body") else "") + append
        try:
            entry = Entry.model_validate(data | changes)
        except ValidationError as exc:
            raise ToolError("Check fields, lengths, kind, title and ISO dates") from exc
        self._validate(ref, entry)
        values = entry.model_dump(mode="json")
        for key in ("tags", "links", "dependencies"):
            values[key] = json.dumps(values[key], ensure_ascii=False)
        stamp = self.now()
        values.update(id=ref, updated=stamp, revision=revision)
        try:
            if revision == 1:
                values["created"] = stamp
                columns = ",".join(values)
                params = ",".join(":" + key for key in values)
                self.db.execute(f"INSERT INTO entries({columns}) VALUES({params})", values)
            else:
                fields = ",".join(f"{key}=:{key}" for key in values)
                self.db.execute(f"UPDATE entries SET {fields} WHERE id=:id", values)
        except sqlite3.IntegrityError as exc:
            raise ToolError("Space or section title already in use") from exc
        return {"id": ref, "revision": revision}

    def read(self, ref: str, offset: int, limit: int) -> dict[str, Any]:
        row = self.db.execute(
            f"""SELECT {META}, substr(body,?,?) body, length(body) size
                FROM entries entry WHERE entry.id=?""",
            (offset + 1, limit, ref),
        ).fetchone()
        if not row:
            raise ToolError("Unknown workspace id")
        result = self._with_path(unpack(row))
        if offset + limit < row["size"]:
            result["next_offset"] = offset + limit
        return result

    def find(
        self,
        kind: Kind | None = None,
        *,
        space: str | None = None,
        document: str | None = None,
        query: str | None = None,
        entry_type: str | None = None,
        status: str | None = None,
        tag: str | None = None,
        parent: str | None = None,
        linked_to: str | None = None,
        due_from: date | None = None,
        due_to: date | None = None,
        view: View = "all",
        limit: int = 10,
        offset: int = 0,
    ) -> dict[str, Any]:
        if view != "all" or parent:
            if kind and kind != "item":
                raise ToolError("Work views and parent filters apply to items")
            kind = "item"
        clauses = ["1"]
        params: dict[str, Any] = {"today": self.now()[:10], "limit": limit + 1, "offset": offset}
        for field, value in (
            ("kind", kind),
            ("type", entry_type),
            ("status", status),
            ("parent", parent),
            ("container", document),
        ):
            if value is not None:
                clauses.append(f"entry.{field}=:{field}")
                params[field] = value
        if document:
            self.require(document, "document")
        if space:
            self.require(space, "space")
            clauses.append("""(entry.container=:space OR entry.container IN
                            (SELECT id FROM entries WHERE container=:space))""")
            params["space"] = space
        if tag:
            clauses.append(":tag IN (SELECT value FROM json_each(entry.tags))")
            params["tag"] = tag
        if linked_to:
            clauses.append(":link IN (SELECT value FROM json_each(entry.links))")
            params["link"] = linked_to
        if due_from:
            clauses.append("entry.due>=:start")
            params["start"] = due_from.isoformat()
        if due_to:
            clauses.append("entry.due<=:end")
            params["end"] = due_to.isoformat()
        if view != "all":
            clauses.append(f"entry.status NOT IN {CLOSED}")
            if view == "overdue":
                clauses.append("entry.due<:today")
            if view in ("blocked", "ready"):
                clauses.append(BLOCKED if view == "blocked" else f"NOT {BLOCKED}")
        extra = ""
        join = ""
        order = "entry.updated DESC"
        if query is not None:
            terms = re.findall(r"[^\W_]+", query)
            if not 1 <= len(terms) <= 20:
                raise ToolError("Search for 1 to 20 words")
            params["terms"] = " AND ".join(f'"{term}"' for term in terms)
            clauses.append("search MATCH :terms")
            join = "JOIN search ON search.rowid=entry.rowid"
            extra = ", snippet(search,-1,'[',']','…',18) excerpt"
            order = "rank"
        if kind == "space":
            extra += """, (SELECT count(*) FROM entries WHERE container=entry.id) documents,
                (SELECT title FROM entries WHERE container=entry.id
                 ORDER BY updated DESC LIMIT 1) latest_document"""
        rows = self.db.execute(
            f"""SELECT {META}, (entry.status NOT IN {CLOSED} AND {BLOCKED}) blocked,
               (entry.status NOT IN {CLOSED} AND coalesce(entry.due<:today,0)) overdue
               {extra} FROM entries entry {join} WHERE {" AND ".join(clauses)}
               ORDER BY {order}, entry.id LIMIT :limit OFFSET :offset""",
            params,
        ).fetchall()
        results = [self._with_path(unpack(row)) for row in rows[:limit]]
        for result in results:
            if "excerpt" in result:
                result["excerpt"] = truncate(result["excerpt"], 300)
            for key in list(result):
                if result[key] in (None, "", [], False) and key not in ("documents",):
                    del result[key]
        page: dict[str, Any] = {"entries": results}
        if len(rows) > limit:
            page["next_offset"] = offset + limit
        return page

    def _with_path(self, entry: dict[str, Any]) -> dict[str, Any]:
        """The file as its full path, to attach it by; nothing for an entry without one."""
        file = entry.pop("file")
        if file and self.files:
            entry["file"] = str(self.files / file)
        return entry

    def overview(self) -> list[dict[str, Any]]:
        """Every space with its documents, the last changed first."""
        spaces = {
            row["id"]: dict(row) | {"documents": []}
            for row in self.db.execute(
                """SELECT id, title, summary, updated FROM entries entry
                   WHERE kind='space' ORDER BY title COLLATE NOCASE"""
            )
        }
        for row in self.db.execute(
            """SELECT id, container, title, type, status, summary, updated, size,
                      length(body) > 0 readable, folder || '/' || name file
               FROM entries entry LEFT JOIN files ON files.entry=entry.id
               WHERE kind='document' ORDER BY updated DESC"""
        ):
            document = self._with_path(dict(row) | {"readable": bool(row["readable"])})
            spaces[document.pop("container")]["documents"].append(document)
        return list(spaces.values())

    def add_file(
        self, space: str, folder: str, name: str, size: int, *, text: str, summary: str
    ) -> dict[str, Any]:
        """A document for a file already in `files`. In place of one of the same name."""
        title = truncate(name, 120)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            old = self.db.execute(
                """SELECT id, folder FROM entries JOIN files ON files.entry=entries.id
                   WHERE container=? AND name=?""",
                (space, name),
            ).fetchone()
            changes = {"summary": summary, "body": text, "status": "open"}
            if old:
                saved = self._save(changes, old["id"])
            else:
                saved = self._save(
                    changes
                    | {"kind": "document", "type": "file", "title": title, "container": space}
                )
            self.db.execute(
                "INSERT OR REPLACE INTO files VALUES(?,?,?,?)", (saved["id"], folder, name, size)
            )
        if old:
            self._remove_copy(old["folder"])
        return saved | {"replaced": old is not None}

    def remove(self, ref: str) -> None:
        """Delete a document or a space for good, with all in it, its history and its files."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT kind FROM entries WHERE id=?", (ref,)).fetchone()
            if not row or row["kind"] not in ("space", "document"):
                raise ToolError("Unknown workspace or document id")
            found = self.db.execute(
                """WITH RECURSIVE inside(id) AS (
                    SELECT ? UNION
                    SELECT entries.id FROM entries JOIN inside ON entries.container=inside.id
                ) SELECT id FROM inside""",
                (ref,),
            )
            gone = {"gone": json.dumps([inside["id"] for inside in found])}
            among = "(SELECT value FROM json_each(:gone))"
            if self.db.execute(
                f"SELECT 1 FROM runs WHERE state='running' AND space IN {among}", gone
            ).fetchone():
                raise ToolError("An agent is still working in it: stop that run first")
            folders = [
                file["folder"]
                for file in self.db.execute(
                    f"SELECT folder FROM files WHERE entry IN {among}", gone
                )
            ]
            for column in ("links", "dependencies"):
                self.db.execute(
                    f"""UPDATE entries SET {column}=(
                            SELECT json_group_array(value) FROM json_each(entries.{column})
                            WHERE value NOT IN {among})
                        WHERE EXISTS (SELECT 1 FROM json_each(entries.{column})
                                      WHERE value IN {among})""",
                    gone,
                )
            self.db.execute(f"UPDATE entries SET parent=NULL WHERE parent IN {among}", gone)
            self.db.execute(f"DELETE FROM runs WHERE space IN {among}", gone)
            self.db.execute(f"UPDATE runs SET report=NULL WHERE report IN {among}", gone)
            self.db.execute(f"DELETE FROM files WHERE entry IN {among}", gone)
            self.db.execute(f"DELETE FROM history WHERE id IN {among}", gone)
            self.db.execute(f"DELETE FROM entries WHERE id IN {among}", gone)
            # The index keeps deleted words until its parts are merged.
            self.db.execute("INSERT INTO search(search) VALUES('optimize')")
        for folder in folders:
            self._remove_copy(folder)

    def _remove_copy(self, folder: str) -> None:
        if self.files:
            shutil.rmtree(self.files / folder, ignore_errors=True)

    def finish(self, run_id: str, output: str) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            run = self.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            report = self._save(
                {
                    "kind": "document",
                    "title": run["title"],
                    "container": run["space"],
                    "type": "report",
                    "tags": [run["agent"], run_id],
                    "status": "done",
                    "summary": truncate(" ".join(output.split()), 240),
                    "body": output,
                }
            )
            self.db.execute(
                "UPDATE runs SET state='completed', ended=?, report=? WHERE id=?",
                (self.now(), report["id"], run_id),
            )
