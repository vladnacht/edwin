"""Shared test setup: nothing here touches the real data folder, the Keychain, the microphone or macOS.

The suite must run on any machine (the CI is Linux), so the OS-bound pieces are replaced before the
package is imported: the data folder points to a temporary one, `sounddevice` (which needs PortAudio) is
a stub, and the vault gets an in-memory key instead of the Keychain.
"""

import sqlite3
import sys
import tempfile
import types
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

import jarvis.paths as paths

# `jarvis.config` and the stores open `data/jarvis.db` (and read `.env`) as soon as they are imported.
_SCRATCH = Path(tempfile.mkdtemp(prefix="jarvis-tests-"))
paths.DATA = _SCRATCH
paths.ROOT = _SCRATCH

# `sounddevice` raises at import time when PortAudio is missing (a bare Linux runner).
sys.modules["sounddevice"] = types.ModuleType("sounddevice")

from jarvis import desktop, settings_store, vault  # noqa: E402  (after the redirections above)
from jarvis.config import settings  # noqa: E402


@pytest.fixture
def name_edwin(monkeypatch):
    """The assistant's name as the default configuration has it, whatever the developer's own settings."""
    monkeypatch.setattr(settings, "assistant_name", "Edwin")


@pytest.fixture
def vault_key(monkeypatch) -> bytes:
    """An in-memory encryption key, so the Keychain and the key file are never used."""
    key = Fernet.generate_key()
    monkeypatch.setattr(vault, "_fernet", Fernet(key))
    return key


@pytest.fixture
def settings_db(monkeypatch, vault_key):
    """A throwaway settings database with the real schema (secrets are encrypted with the in-memory key)."""
    schema = settings_store._db.execute("SELECT sql FROM sqlite_master WHERE name = 'settings'").fetchone()[0]
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.execute(schema)
    monkeypatch.setattr(settings_store, "_db", db)
    yield db
    db.close()


class FakeQuartz:
    """Just enough of Quartz to record the keyboard and mouse events the desktop module would post."""

    kCGEventFlagMaskCommand = 1 << 0
    kCGEventFlagMaskShift = 1 << 1
    kCGEventFlagMaskAlternate = 1 << 2
    kCGEventFlagMaskControl = 1 << 3
    kCGEventSourceStateHIDSystemState = "hid"
    kCGSessionEventTap = "session"
    kCGEventMouseMoved, kCGEventLeftMouseDown, kCGEventLeftMouseUp = "moved", "left-down", "left-up"
    kCGEventRightMouseDown, kCGEventRightMouseUp, kCGEventLeftMouseDragged = "right-down", "right-up", "dragged"
    kCGMouseButtonLeft, kCGMouseButtonRight = "left", "right"
    kCGMouseEventClickState = "click-state"
    kCGScrollEventUnitLine = "lines"

    def __init__(self) -> None:
        self.posted: list[dict] = []
        self.sources_created = 0
        self.pointer = (0.0, 0.0)  # where the pointer is: mouse events move it, as on a real Mac

    def CGEventCreateMouseEvent(self, source, kind, point, button):
        return {"source": source, "kind": kind, "at": tuple(point), "button": button, "flags": 0}

    def CGEventSetIntegerValueField(self, event, field, value):
        event[field] = value

    def CGEventCreateScrollWheelEvent(self, source, units, wheels, *amounts):
        return {"source": source, "kind": "scroll", "units": units, "wheels": list(amounts[:wheels]), "at": None, "flags": 0}

    def CGEventSetLocation(self, event, point):
        event["at"] = tuple(point)

    def CGEventCreate(self, source):
        return {"kind": "probe"}

    def CGEventGetLocation(self, event):
        return types.SimpleNamespace(x=self.pointer[0], y=self.pointer[1])

    def of(self, *kinds: str) -> list[dict]:
        """The events of these kinds, in the order they were posted."""
        return [e for e in self.posted if e.get("kind") in kinds]

    def CGEventSourceCreate(self, state):
        self.sources_created += 1
        return f"source:{state}"

    def CGEventCreateKeyboardEvent(self, source, keycode, is_down):
        return {"source": source, "keycode": keycode, "down": is_down, "flags": 0, "text": None}

    def CGEventSetFlags(self, event, flags):
        event["flags"] = flags

    def CGEventKeyboardSetUnicodeString(self, event, length, text):
        event["text"], event["length"] = text, length

    def CGEventPost(self, tap, event):
        self.posted.append({**event, "tap": tap})
        if event.get("kind") in ("moved", "dragged", "left-down", "left-up", "right-down", "right-up"):
            self.pointer = event["at"]


@pytest.fixture
def quartz(monkeypatch) -> FakeQuartz:
    fake = FakeQuartz()
    monkeypatch.setattr(desktop, "Quartz", fake)
    monkeypatch.setattr(desktop, "AVAILABLE", True)
    monkeypatch.setitem(desktop._state, "source", None)
    monkeypatch.setitem(desktop._state, "scale", 1.0)
    monkeypatch.setitem(desktop._state, "origin", (0.0, 0.0))
    monkeypatch.setattr(desktop, "time", types.SimpleNamespace(sleep=lambda _s: None))  # no real pauses between events
    return fake
