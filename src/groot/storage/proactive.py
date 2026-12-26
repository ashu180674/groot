"""Records of what Groot sent on its own: mail alerts, briefings and heads-ups."""

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime


@dataclass(frozen=True)
class BriefingRecord:
    created_at: datetime
    local_date: date
    events: int
    rulebook_surfaced: int
    judged_surfaced: int
    sent: bool


class ProactiveLog:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def already_alerted(self, message_ids: list[str]) -> set[str]:
        if not message_ids:
            return set()
        marks = ",".join("?" * len(message_ids))
        rows = self._conn.execute(
            f"SELECT message_id FROM alerted_messages WHERE message_id IN ({marks})",
            message_ids,
        ).fetchall()
        return {r["message_id"] for r in rows}

    def mark_alerted(self, message_id: str, now: datetime) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO alerted_messages (message_id, alerted_at) VALUES (?, ?)",
                (message_id, now.isoformat()),
            )

    def record_briefing(self, record: BriefingRecord) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO briefings (created_at, local_date, events, rulebook_surfaced, "
                "judged_surfaced, sent) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    record.created_at.isoformat(),
                    record.local_date.isoformat(),
                    record.events,
                    record.rulebook_surfaced,
                    record.judged_surfaced,
                    int(record.sent),
                ),
            )

    def last_briefing_at(self) -> datetime | None:
        row = self._conn.execute(
            "SELECT created_at FROM briefings WHERE sent = 1 ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        return datetime.fromisoformat(row["created_at"]) if row else None

    def told(self, keys: list[str]) -> set[str]:
        """Which of these a heads-up or a briefing already told you."""
        rows = self._conn.execute(
            "SELECT key FROM told WHERE key IN (SELECT value FROM json_each(?))",
            (json.dumps(keys),),
        ).fetchall()
        return {r["key"] for r in rows}

    def mark_told(self, keys: list[str], now: datetime, *, in_briefing: bool = False) -> None:
        with self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO told (key, told_at, in_briefing) VALUES (?, ?, ?)",
                [(key, _utc(now), int(in_briefing)) for key in keys],
            )

    def heads_ups_since(self, moment: datetime) -> list[datetime]:
        """When each heads-up went out, oldest first. Briefings are not among them."""
        rows = self._conn.execute(
            "SELECT DISTINCT told_at FROM told WHERE in_briefing = 0 AND told_at >= ? "
            "ORDER BY told_at",
            (_utc(moment),),
        ).fetchall()
        return [datetime.fromisoformat(r["told_at"]) for r in rows]

    def purge_told(self, before: datetime) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM told WHERE told_at < ?", (_utc(before),))

    def purge_mail_derived(self, before: datetime) -> int:
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM alerted_messages WHERE alerted_at < ?", (before.isoformat(),)
            )
        return cursor.rowcount


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()
