"""Missions: long pieces of work carried out in the background while the conversation goes on.

A mission is a session of its own (its own Claude Agent SDK session, started for it and closed when it ends),
run beside the conversation's: the owner keeps talking with the assistant, is told when a mission ends, and can
stop one at any time. A mission has the assistant's tools, specialists and extensions, but neither the Mac's
screen nor the browser: there is one pointer, one keyboard and one browser profile, and they stay with the
conversation. Two run at most: each is one more session in memory, and when memory is short the newest one
gives way first.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

log = logging.getLogger("jarvis.missions")

MAX_RUNNING = 2  # beside the conversation: each is one more session (about 260 MB at rest)
KEPT = 20  # ended missions he still remembers
PROMPT = "[mission en arrière-plan n° {id}] {goal}"


class Session(Protocol):
    async def ask(self, text: str, channel: str) -> str: ...
    async def close(self) -> None: ...


@dataclass
class Mission:
    id: int
    goal: str
    state: str = "running"  # running | done | failed | stopped
    result: str = ""
    started: float = field(default_factory=time.monotonic)
    ended: float | None = None
    task: asyncio.Task | None = field(default=None, repr=False, compare=False)

    @property
    def seconds(self) -> int:
        return round((self.ended or time.monotonic()) - self.started)


Report = Callable[[Mission], Awaitable[None]]


class Missions:
    def __init__(self, make_session: Callable[[], Session], report: Report | None = None, limit: int = MAX_RUNNING) -> None:
        self._make, self._report, self.limit = make_session, report, limit
        self.all: list[Mission] = []
        self.notes: list[str] = []  # what ended since the conversation's last turn, told with its next message
        self._count = 0

    def running(self) -> list[Mission]:
        return [m for m in self.all if m.state == "running"]

    def start(self, goal: str) -> Mission | str:
        """Start a mission now; or the reason why not, for him to tell the owner."""
        if len(self.running()) >= self.limit:
            return (f"Deux missions tournent déjà ({', '.join(str(m.id) for m in self.running())}) : c'est le maximum à la fois. "
                    "Attendez qu'une se termine, ou arrêtez-en une.") if self.limit == 2 else f"{self.limit} missions tournent déjà."
        self._count += 1
        mission = Mission(self._count, goal.strip())
        self.all = [*self.all[-(KEPT - 1):], mission]
        mission.task = asyncio.create_task(self._run(mission))
        return mission

    async def _run(self, mission: Mission) -> None:
        session = self._make()
        try:
            mission.result = await session.ask(PROMPT.format(id=mission.id, goal=mission.goal), "mission")
            mission.state = "done"
        except asyncio.CancelledError:
            mission.state = "stopped"
        except Exception as e:
            log.exception("mission %s failed", mission.id)
            mission.state, mission.result = "failed", f"{type(e).__name__}: {e}"[:300]
        finally:
            mission.ended = time.monotonic()
            try:
                await asyncio.shield(session.close())
            except (asyncio.CancelledError, Exception):
                pass
        if mission.state == "stopped":
            return
        self.notes.append(f"mission {mission.id} (« {mission.goal} ») {mission.state} after {mission.seconds} s: {mission.result}")
        if self._report:
            try:
                await self._report(mission)
            except Exception as e:
                log.warning("could not report mission %s: %s", mission.id, e)

    async def stop(self, mission_id: int) -> Mission | None:
        """Stop one mission (asked by the owner: nothing more is reported). None when there is no such running one."""
        mission = next((m for m in self.running() if m.id == mission_id), None)
        if mission and mission.task:
            mission.task.cancel()
            await asyncio.gather(mission.task, return_exceptions=True)
        return mission

    async def stop_all(self) -> list[Mission]:
        return [m for m in [await self.stop(m.id) for m in self.running()] if m]

    async def shed(self) -> bool:
        """Memory is short: the newest mission gives way, and the conversation is told why. False when none runs."""
        if not (running := self.running()):
            return False
        mission = await self.stop(running[-1].id)
        self.notes.append(f"mission {mission.id} (« {mission.goal} ») arrêtée pour tenir le budget mémoire ; elle peut être relancée plus tard.")
        return True

    def take_notes(self) -> list[str]:
        notes, self.notes = self.notes, []
        return notes

    def describe(self) -> str:
        """Every mission he remembers, for him to answer « où en sont les missions ? »."""
        if not self.all:
            return "No mission yet."
        return "\n".join(f"{m.id} · {m.state} · {m.seconds} s · {m.goal}" + (f"\n    → {m.result[:600]}" if m.result else "") for m in self.all)


# Set by the voice worker; None in the modes that have no background (the text mode, the checks).
manager: Missions | None = None
