"""Fires due reminders. Delivery is deterministic (no LLM call), so reminders work even if Claude is unreachable."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from . import store
from .config import settings

log = logging.getLogger("jarvis.scheduler")


async def run(deliver: Callable[[str], Awaitable[None]], briefing: Callable[[], Awaitable[None]] | None = None,
              every: float = 15) -> None:
    """Fires due reminders, and the weekday morning briefing at `settings.briefing_time`."""
    briefed_on: str | None = None
    while True:
        for reminder in store.due(datetime.now(UTC)):
            if store.mark_done(reminder["id"]):
                try:
                    await deliver(f"Rappel : {reminder['text']}")
                except Exception:
                    log.exception("Could not deliver reminder #%s", reminder["id"])
        if briefing and settings.briefing_time:
            now = datetime.now(ZoneInfo(settings.timezone))
            today = now.strftime("%Y-%m-%d")
            minutes = now.hour * 60 + now.minute
            try:
                h, m = settings.briefing_time.split(":")
                target = int(h) * 60 + int(m)
            except ValueError:
                target = -1
            if now.weekday() < 5 and target <= minutes < target + 30 and briefed_on != today:
                briefed_on = today
                try:
                    await briefing()
                except Exception:
                    log.exception("Morning briefing failed")
        await asyncio.sleep(every)
