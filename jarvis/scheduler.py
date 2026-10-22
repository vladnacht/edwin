"""Fires due reminders. Delivery is deterministic (no LLM call), so reminders work even if Claude is unreachable."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from . import store

log = logging.getLogger("jarvis.scheduler")


async def run(deliver: Callable[[str], Awaitable[None]], every: float = 15) -> None:
    while True:
        for reminder in store.due(datetime.now(UTC)):
            if store.mark_done(reminder["id"]):
                try:
                    await deliver(f"Rappel : {reminder['text']}")
                except Exception:
                    log.exception("Could not deliver reminder #%s", reminder["id"])
        await asyncio.sleep(every)
