"""Settings saved from the web setup, in SQLite. Secrets are encrypted with the vault."""

import sqlite3
from datetime import UTC, datetime

from . import vault
from .paths import DATA

SECRET_KEYS = {"CLAUDE_API_KEY", "ELEVENLABS_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "HF_TOKEN",
               "GOOGLE_CLIENT_SECRET", "GITHUB_CLIENT_SECRET", "NOTION_CLIENT_SECRET",
               "DISCORD_BOT_TOKEN", "LOCAL_MODEL_KEY"}

_db = sqlite3.connect(DATA / "jarvis.db", check_same_thread=False)
_db.execute(
    """CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value BLOB NOT NULL,
        secret INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    )"""
)
_db.commit()


def get_all() -> dict[str, str]:
    rows = _db.execute("SELECT key, value, secret FROM settings").fetchall()
    return {k: (vault.decrypt(v) if s else bytes(v).decode()) for k, v, s in rows}


def set_many(values: dict[str, str]) -> None:
    now = datetime.now(UTC).isoformat()
    for key, value in values.items():
        secret = key in SECRET_KEYS
        blob = vault.encrypt(value) if secret else value.encode()
        _db.execute(
            "INSERT INTO settings (key, value, secret, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, secret = excluded.secret, updated_at = excluded.updated_at",
            (key, blob, int(secret), now),
        )
    _db.commit()


def delete(key: str) -> None:
    _db.execute("DELETE FROM settings WHERE key = ?", (key,))
    _db.commit()


def is_empty() -> bool:
    return _db.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0
