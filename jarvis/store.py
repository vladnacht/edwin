"""SQLite persistence for reminders (data/jarvis.db). Times are stored as UTC ISO strings."""

import sqlite3
from datetime import UTC, datetime

from .config import DATA

_db = sqlite3.connect(DATA / "jarvis.db", check_same_thread=False)
_db.row_factory = sqlite3.Row
_db.execute(
    """CREATE TABLE IF NOT EXISTS reminders (
        id INTEGER PRIMARY KEY,
        due_at TEXT NOT NULL,
        text TEXT NOT NULL,
        done INTEGER NOT NULL DEFAULT 0
    )"""
)
_db.commit()


def add_reminder(due_at: datetime, text: str) -> int:
    cur = _db.execute(
        "INSERT INTO reminders (due_at, text) VALUES (?, ?)",
        (due_at.astimezone(UTC).isoformat(), text),
    )
    _db.commit()
    return cur.lastrowid


def pending() -> list[sqlite3.Row]:
    return _db.execute("SELECT * FROM reminders WHERE done = 0 ORDER BY due_at").fetchall()


def due(now: datetime) -> list[sqlite3.Row]:
    return _db.execute(
        "SELECT * FROM reminders WHERE done = 0 AND due_at <= ? ORDER BY due_at",
        (now.astimezone(UTC).isoformat(),),
    ).fetchall()


def mark_done(reminder_id: int) -> bool:
    cur = _db.execute("UPDATE reminders SET done = 1 WHERE id = ? AND done = 0", (reminder_id,))
    _db.commit()
    return cur.rowcount > 0
