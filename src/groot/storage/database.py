"""SQLite connection and schema migrations.

Migrations are append-only: add a new entry to MIGRATIONS, never edit one that
has shipped. PRAGMA user_version records how many have run.
"""

import sqlite3
from pathlib import Path

MIGRATIONS: tuple[str, ...] = (
    # 1: request log. No message bodies, questions or answers are stored.
    """
    CREATE TABLE request_log (
        id                 TEXT PRIMARY KEY,
        created_at         TEXT NOT NULL,
        client             TEXT NOT NULL,
        event_type         TEXT NOT NULL,
        provider           TEXT NOT NULL,
        model              TEXT NOT NULL,
        outcome            TEXT NOT NULL,
        tools_called       TEXT NOT NULL,
        input_tokens       INTEGER NOT NULL,
        output_tokens      INTEGER NOT NULL,
        cache_read_tokens  INTEGER NOT NULL,
        cache_write_tokens INTEGER NOT NULL,
        latency_ms         INTEGER NOT NULL,
        only_here          INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX request_log_created_at ON request_log (created_at);
    """,
    # 2: writes proposed by the model, waiting for your confirmation.
    """
    CREATE TABLE pending_actions (
        id          TEXT PRIMARY KEY,
        created_at  TEXT NOT NULL,
        request_id  TEXT NOT NULL,
        tool        TEXT NOT NULL,
        arguments   TEXT NOT NULL,
        permission  TEXT NOT NULL,
        tainted     INTEGER NOT NULL,
        status      TEXT NOT NULL,
        decided_at  TEXT,
        result      TEXT
    );
    CREATE INDEX pending_actions_status ON pending_actions (status, created_at);
    """,
    # 3: proactive messages. Mail-derived rows hold ids, never content.
    """
    CREATE TABLE alerted_messages (
        message_id  TEXT PRIMARY KEY,
        alerted_at  TEXT NOT NULL
    );
    CREATE TABLE briefings (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at          TEXT NOT NULL,
        local_date          TEXT NOT NULL,
        events              INTEGER NOT NULL,
        rulebook_surfaced   INTEGER NOT NULL,
        judged_surfaced     INTEGER NOT NULL,
        sent                INTEGER NOT NULL
    );
    """,
    # 4: whether a question carried the user's screen. A flag, never its contents.
    """
    ALTER TABLE request_log ADD COLUMN screen INTEGER NOT NULL DEFAULT 0;
    """,
    # 5: the "only here" flag is gone.
    """
    ALTER TABLE request_log DROP COLUMN only_here;
    """,
    # 6: whether a question followed up on the one before. A flag, never the text.
    """
    ALTER TABLE request_log ADD COLUMN followup INTEGER NOT NULL DEFAULT 0;
    """,
    # 7: writes that ran without asking, by kind and id, for `groot history`. Never text.
    """
    CREATE TABLE write_log (
        id          TEXT PRIMARY KEY,
        created_at  TEXT NOT NULL,
        request_id  TEXT NOT NULL,
        tool        TEXT NOT NULL,
        permission  TEXT NOT NULL,
        ref         TEXT
    );
    CREATE INDEX write_log_created ON write_log (created_at);
    """,
    # 8: where each request's time went, by stage name (model, a tool's name,
    # voice:transcribe...). Milliseconds and counts, never text.
    """
    CREATE TABLE request_timing (
        request_id  TEXT NOT NULL,
        stage       TEXT NOT NULL,
        ms          INTEGER NOT NULL,
        count       INTEGER NOT NULL,
        PRIMARY KEY (request_id, stage)
    );
    """,
    # 9: what a heads-up or the briefing already told you, so it is said once.
    # Keys are ids and dates, never text.
    """
    CREATE TABLE told (
        key          TEXT PRIMARY KEY,
        told_at      TEXT NOT NULL,
        in_briefing  INTEGER NOT NULL
    );
    CREATE INDEX told_told_at ON told (told_at);
    """,
    # 10: NULL marks questions before image and cold-start measurement.
    """
    ALTER TABLE request_log ADD COLUMN images INTEGER;
    ALTER TABLE request_log ADD COLUMN cold_input INTEGER;
    CREATE TABLE preparation (
        created_at TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
        input_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,
        output_tokens INTEGER
    );
    CREATE INDEX preparation_time ON preparation(created_at);
    """,
)


def connect(path: Path | None) -> sqlite3.Connection:
    """Open (and migrate) the database. `None` gives a throwaway in-memory one."""
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path or ":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    (version,) = conn.execute("PRAGMA user_version").fetchone()
    for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
        # Early dashboard installations used version 9 for token counters.
        # They need the heads-up table instead of a second copy of the counters.
        if number == 10 and conn.execute("PRAGMA table_info(preparation)").fetchone():
            script = MIGRATIONS[8]
        with conn:
            conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
