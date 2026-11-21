"""Fire-and-forget events from the voice worker to the web server (which animates the globe).

If no server is running (plain `kairos voice`), events are silently dropped.
"""

import asyncio
import logging
import os
import time

import httpx

log = logging.getLogger("jarvis.events")

PORT = int(os.environ.get("KAIROS_PORT", "8787"))
_client: httpx.AsyncClient | None = None
_paused_until = 0.0
_last_level = 0.0
_last_text = 0.0
_last_text_kind = ""


async def emit(kind: str, **data) -> None:
    global _client, _paused_until
    if time.monotonic() < _paused_until:
        return
    if _client is None:
        _client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT}", timeout=0.8)
    try:
        await _client.post("/internal/event", json={"kind": kind, "t": time.time(), **data})
    except Exception:
        _paused_until = time.monotonic() + 15  # no server listening: stop trying for a while


def fire(kind: str, **data) -> None:
    try:
        asyncio.get_running_loop().create_task(emit(kind, **data))
    except RuntimeError:
        pass


_ordered: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None
_in_flight: set[asyncio.Task] = set()


def voice(**cue) -> None:
    """Lip cues for the face (see voice/lips.py). Sent one after the other, in order: each refers to the ones
    before, and fire-and-forget posts may overtake each other on separate connections."""
    global _ordered
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _ordered is None or _ordered[0] is not loop:
        _ordered = (loop, asyncio.Lock())
    lock = _ordered[1]

    async def send() -> None:
        async with lock:  # an asyncio lock serves its waiters first come, first served
            await emit("voice", **cue)

    task = loop.create_task(send())
    _in_flight.add(task)
    task.add_done_callback(_in_flight.discard)


def level(value: float) -> None:
    """Audio level 0–1, rate-limited to 12 per second (each one is an HTTP request)."""
    global _last_level
    now = time.monotonic()
    if now - _last_level >= 0.08:
        _last_level = now
        fire("level", value=round(min(max(value, 0.0), 1.0), 3))


def text(kind: str, value: str) -> None:
    """Streaming text (what is heard / what is being answered), rate-limited to 5 per second."""
    global _last_text, _last_text_kind
    now = time.monotonic()
    if kind != _last_text_kind or now - _last_text >= 0.2:
        _last_text, _last_text_kind = now, kind
        fire(kind, text=value)
