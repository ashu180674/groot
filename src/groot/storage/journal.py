"""The journal: what the user asked and what Groot answered, for later questions.

A conversation ends (the user stops listening, or time passes), but the day goes
on. Each finished exchange is kept here as two short lines, so the next
conversation can start knowing about it (`core/recap.py`), the model can look
further back (`servers/recall`) and lasting facts can be learned from the user's
own words (`core/jobs/learn.py`).

It lives in its own owner-only `journal.db`. Everything is redacted
(`domain/redact.py`) and cut short before it is stored, and rows are deleted
after `journal_days`. `tainted` marks an answer from a run that had read other
people's text (mail, invites, the screen): it may repeat some of it.
"""

import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from pathlib import Path

from groot.domain.redact import redact_text
from groot.domain.text import truncate

SAID_LIMIT = 300
ANSWERED_LIMIT = 600
# The shortest run of letters looked for without regard to spaces.
JOINED_CHARS = 6

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at        REAL NOT NULL,
    said      TEXT NOT NULL,
    answered  TEXT NOT NULL,
    tainted   INTEGER NOT NULL,
    remember  INTEGER NOT NULL,
    learned   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS entries_at ON entries (at);
CREATE INDEX IF NOT EXISTS entries_unlearned ON entries (id) WHERE learned = 0;
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(
    said, answered, content='entries', content_rowid='id', tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS add_search AFTER INSERT ON entries BEGIN
    INSERT INTO search(rowid, said, answered) VALUES (new.id, new.said, new.answered);
END;
CREATE TRIGGER IF NOT EXISTS delete_search AFTER DELETE ON entries BEGIN
    INSERT INTO search(search, rowid, said, answered)
    VALUES ('delete', old.id, old.said, old.answered);
END;
"""

_WORD = re.compile(r"\w+")
# Words that say nothing about what a question is about.
_COMMON = frozenset(
    [
        "a",
        "about",
        "again",
        "all",
        "already",
        "also",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "before",
        "being",
        "both",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "doing",
        "done",
        "down",
        "earlier",
        "for",
        "from",
        "get",
        "go",
        "going",
        "got",
        "had",
        "has",
        "have",
        "he",
        "her",
        "here",
        "him",
        "his",
        "how",
        "i",
        "if",
        "im",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "know",
        "last",
        "let",
        "lets",
        "like",
        "me",
        "mine",
        "more",
        "my",
        "new",
        "no",
        "not",
        "now",
        "of",
        "ok",
        "okay",
        "on",
        "one",
        "or",
        "our",
        "out",
        "please",
        "same",
        "she",
        "should",
        "so",
        "some",
        "still",
        "tell",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "thing",
        "things",
        "thingy",
        "this",
        "those",
        "to",
        "today",
        "too",
        "two",
        "up",
        "us",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "work",
        "working",
        "would",
        "yes",
        "yesterday",
        "yet",
        "you",
        "your",
    ]
)


@dataclass(frozen=True)
class Entry:
    id: int
    at: datetime
    said: str
    answered: str
    tainted: bool
    # The user asked for this to be remembered, and the run could not.
    remember: bool


def topic_words(text: str, *, without: Iterable[str] = ()) -> list[str]:
    """The words in `text` worth searching for, each once, in order."""
    skipped = _COMMON.union(without)
    words = _WORD.findall(text.lower())
    return list(dict.fromkeys(w for w in words if len(w) > 1 and w not in skipped))


class Journal:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=2000")
        # What is deleted is overwritten, not only unlinked from its page.
        self._conn.execute("PRAGMA secure_delete=ON")
        self._conn.executescript(_SCHEMA)

    def add(
        self, at: datetime, said: str, answered: str, *, tainted: bool, remember: bool = False
    ) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO entries (at, said, answered, tainted, remember) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    at.timestamp(),
                    _line(said, SAID_LIMIT),
                    _line(answered, ANSWERED_LIMIT),
                    tainted,
                    remember,
                ),
            )

    def since(self, start: datetime, until: datetime | None = None) -> list[Entry]:
        """Everything from `start` (up to `until`), oldest first."""
        end = until.timestamp() if until is not None else float("inf")
        return self._entries(
            start,
            "SELECT * FROM entries WHERE at >= ? AND at < ? ORDER BY at, id",
            (start.timestamp(), end),
        )

    def search(self, text: str, limit: int = 10) -> list[Entry]:
        """The exchanges closest to the words in `text`, best first; none when
        it has no words worth searching for."""
        words = topic_words(text)
        if not words:
            return []
        return self._entries(
            None,
            "SELECT entries.* FROM search JOIN entries ON entries.id = search.rowid "
            "WHERE search MATCH ? ORDER BY bm25(search), entries.at DESC LIMIT ?",
            # Quoted, so no word is taken for search syntax.
            (" OR ".join(f'"{word}"' for word in words), limit),
        )

    def search_joined(self, text: str, limit: int = 10) -> list[Entry]:
        """The exchanges holding a word of `text`, or two in a row, however the words
        are spaced ("rule set" for "ruleset", and the other way round), latest first."""
        words = topic_words(text)
        joined = [*words, *("".join(pair) for pair in pairwise(words))]
        # A short run of letters turns up across the words of anything.
        wanted = [run for run in joined if len(run) >= JOINED_CHARS]
        if not wanted:
            return []
        spaceless = "instr(replace(lower(said || '|' || answered), ' ', ''), ?) > 0"
        return self._entries(
            None,
            f"SELECT * FROM entries WHERE {' OR '.join([spaceless] * len(wanted))} "
            "ORDER BY at DESC LIMIT ?",
            (*wanted, limit),
        )

    def unlearned(self) -> list[Entry]:
        """What the user said that nothing has been learned from yet, oldest first."""
        return self._entries(None, "SELECT * FROM entries WHERE learned = 0 ORDER BY id", ())

    def mark_learned(self, entries: Iterable[Entry]) -> None:
        with self._conn:
            self._conn.executemany(
                "UPDATE entries SET learned = 1 WHERE id = ?", [(e.id,) for e in entries]
            )

    def purge(self, before: datetime) -> int:
        with self._conn:
            cursor = self._conn.execute("DELETE FROM entries WHERE at < ?", (before.timestamp(),))
        return cursor.rowcount

    def clear(self) -> None:
        """Deletes everything, the search index's own copy of the words too."""
        with self._conn:
            self._conn.execute("DELETE FROM entries")
            self._conn.execute("INSERT INTO search(search) VALUES ('delete-all')")
        self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()

    def extent(self) -> tuple[int, float | None]:
        """How many exchanges are kept, and when the oldest was."""
        row = self._conn.execute("SELECT COUNT(*), MIN(at) FROM entries").fetchone()
        return row[0], row[1]

    def close(self) -> None:
        self._conn.close()

    def _entries(
        self, start: datetime | None, query: str, values: tuple[str | float, ...]
    ) -> list[Entry]:
        zone = start.tzinfo if start is not None else None
        return [
            Entry(
                id=row["id"],
                at=datetime.fromtimestamp(row["at"], zone).astimezone(zone),
                said=row["said"],
                answered=row["answered"],
                tainted=bool(row["tainted"]),
                remember=bool(row["remember"]),
            )
            for row in self._conn.execute(query, values)
        ]


def _line(text: str, limit: int) -> str:
    return truncate(redact_text(" ".join(text.split())), limit)
