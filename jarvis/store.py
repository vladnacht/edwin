"""SQLite persistence for reminders and sent alerts (data/jarvis.db). Times are stored as UTC ISO strings."""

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
_db.execute(
    """CREATE TABLE IF NOT EXISTS alerts (
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        sent_at TEXT NOT NULL,
        PRIMARY KEY (kind, key)
    )"""
)
_db.execute("CREATE TABLE IF NOT EXISTS watch_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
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


# ---------- proactive alerts (jarvis/watch.py): what was already sent, so nothing is sent twice ----------

def alert_sent(kind: str, key: str) -> bool:
    return _db.execute("SELECT 1 FROM alerts WHERE kind = ? AND key = ?", (kind, key)).fetchone() is not None


def mark_alert(kind: str, key: str, now: datetime | None = None) -> None:
    _db.execute("INSERT OR IGNORE INTO alerts (kind, key, sent_at) VALUES (?, ?, ?)",
                (kind, key, (now or datetime.now(UTC)).astimezone(UTC).isoformat()))
    _db.commit()


def prune_alerts(before: datetime) -> None:
    _db.execute("DELETE FROM alerts WHERE sent_at < ?", (before.astimezone(UTC).isoformat(),))
    _db.commit()


def watch_get(key: str) -> str | None:
    row = _db.execute("SELECT value FROM watch_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def watch_set(key: str, value: str) -> None:
    _db.execute("INSERT INTO watch_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
    _db.commit()
