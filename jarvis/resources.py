"""Resource discipline: what each part of the assistant uses, what it may use, and what happens past that.

The assistant is a small tree of processes: the worker itself (voice, and the speech models it holds), the
Claude session, the browser a specialist drives, the carrier of a Discord call. Every few seconds the
governor measures the real memory of each part and compares it with its budget. A budget is a ceiling with a
tenth of tolerance: at the budget the part is asked to trim (drop caches, unload what is idle); past
budget × 1.1 it is stopped, and comes back the next time it is needed. The same rule applies to the whole.

Nothing here is a language model: a limit has to hold within seconds, on any machine, and cost nothing.
macOS, Linux and Windows (psutil); on macOS the figure is the physical footprint, which also counts what the
GPU holds for the speech models and that plain RSS misses.
"""

import asyncio
import ctypes
import json
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import psutil

from .config import settings
from .paths import DATA

log = logging.getLogger("jarvis.resources")

MB = 1024 * 1024
TOLERANCE = 1.1  # a part may go a tenth over its budget, never more
EVERY = 5.0  # seconds between two measures (one costs about 20 ms: a look at the process table)
NEAR, CLOSE_WATCH = 0.8, 0.5  # past eight tenths of a ceiling, measure twice a second: the tolerance is only a tenth
PERSIST = 2.0  # past a ceiling at every measure for this long before anything is done: a model loading or a
# transcription peaks for under a second, and stopping it for that only made it load again, and peak again
COOLDOWN = 30.0  # a part that was asked to trim is not asked again before this long
SETTLE = 10.0  # after stopping something, the time its memory takes to be given back: nothing more is stopped meanwhile
SAMPLE_EVERY = 600.0  # a line in the journal this often even when nothing happens, to tune budgets later
JOURNAL = DATA / "logs" / "resources.jsonl"

# Ceilings in MB, by part. Measured on the real thing (see README): the worker with only the small speech
# model is about 800, with the full one about 1 200; a Claude session at rest 260; a browser page 300 to 900.
BUDGETS = {"assistant": 1400, "cerveau": 450, "navigateur": 1024, "appel": 250, "serveur": 200}
LABELS = {"assistant": "Voix et écoute", "cerveau": "Cerveau", "navigateur": "Navigateur", "appel": "Appel Discord",
          "serveur": "Interface"}
QUIET = ("assistant",)  # stopped without a word to the brain: the speech models come back by themselves in a second
ENDED_BY_SIGNAL = ("navigateur", "appel")  # parts that are separate programs: without a gentler way, they are terminated
SHED_ORDER = ("navigateur", "assistant", "cerveau")  # when the whole is over: what goes first


def budget_of(part: str, sessions: int = 1) -> int:
    """A part's ceiling in MB. The brain's is per session: the conversation's, and one for each background mission."""
    return BUDGETS.get(part, 0) * (max(sessions, 1) if part == "cerveau" else 1)


def overall_budget(ram_mb: float) -> int:
    """The ceiling for the whole assistant: the owner's figure, else three tenths of the machine's memory,
    never under 1.5 GB (below, speech recognition does not fit) nor over 6 GB (more would be waste)."""
    if settings.resource_budget_mb > 0:
        return settings.resource_budget_mb
    return int(min(max(ram_mb * 0.3, 1536), 6144))


# ---- measuring

class _RusageV2(ctypes.Structure):  # <sys/resource.h>, rusage_info_v2
    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16), *[(name, ctypes.c_uint64) for name in (
        "ri_user_time", "ri_system_time", "ri_pkg_idle_wkups", "ri_interrupt_wkups", "ri_pageins", "ri_wired_size",
        "ri_resident_size", "ri_phys_footprint", "ri_proc_start_abstime", "ri_proc_exit_abstime",
        "ri_child_user_time", "ri_child_system_time", "ri_child_pkg_idle_wkups", "ri_child_interrupt_wkups",
        "ri_child_pageins", "ri_child_elapsed_abstime", "ri_diskio_bytesread", "ri_diskio_byteswritten")]]


_libproc = None


def memory_of(process: psutil.Process) -> int:
    """Bytes of memory one process really costs the machine."""
    global _libproc
    if sys.platform == "darwin":
        try:
            if _libproc is None:
                _libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
            info = _RusageV2()
            if _libproc.proc_pid_rusage(process.pid, 2, ctypes.byref(info)) == 0 and info.ri_phys_footprint:
                return int(info.ri_phys_footprint)
        except OSError:
            pass
    try:
        return int(process.memory_full_info().uss)  # private memory: what would be freed if it stopped
    except (psutil.AccessDenied, AttributeError):
        return int(process.memory_info().rss)


# ---- the local model's server
#
# With a local model as the brain, the model lives in another program (LM Studio, Ollama), started by the owner.
# It is measured and shown, beside the budget: it is not his to trim or stop, and it is far larger than he is.

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
_listeners: dict[int, int] = {}  # port → pid of the program found listening on it


def _listens(process: psutil.Process, port: int) -> bool:
    try:
        return any(c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port for c in process.net_connections(kind="tcp"))
    except (psutil.Error, OSError):
        return False  # another user's program, or gone


def listening_on(port: int) -> psutil.Process | None:
    """The program of this user that listens on a local port (about 15 ms the first time, then remembered)."""
    known = _listeners.get(port)
    if known and psutil.pid_exists(known) and _listens(process := psutil.Process(known), port):
        return process
    _listeners.pop(port, None)
    for process in psutil.process_iter():
        if _listens(process, port):
            _listeners[port] = process.pid
            return process
    return None


def local_server_mb(url: str) -> int | None:
    """Memory of the local model's server: the program listening at this address and the ones it started. None
    when it runs on another machine or is not running."""
    address = urlsplit(url if "://" in url else f"http://{url}")
    if address.hostname not in LOCAL_HOSTS or not address.port or not (server := listening_on(address.port)):
        return None
    total = 0
    try:
        for process in (server, *server.children(recursive=True)):
            try:
                total += memory_of(process)
            except psutil.Error:
                pass
    except psutil.Error:
        return None
    return round(total / MB)


def part_of(name: str, argv: list[str], parent: str) -> str:
    """Which part of the assistant a process belongs to. A child stays in its parent's part unless it is
    recognisably the start of another one. Only the program and its first arguments are read: the rest of a
    command line names other programs (the Claude session is given the browser bridge's as an option)."""
    program = os.path.basename(argv[0]).lower() if argv else name.lower()
    head = " ".join(argv[:4]).lower()
    if parent == "serveur" and "jarvis voice" in head:
        return "assistant"
    if "discord_voice.mjs" in head:
        return "appel"
    if name.lower().startswith("claude") or program.startswith("claude"):
        return "cerveau"
    if "playwright" in head or "chrom" in name.lower() or "chrom" in program:
        return "navigateur"
    return parent


@dataclass
class Part:
    name: str
    mb: float = 0.0
    cpu: float = 0.0  # percent of one core since the previous measure
    processes: int = 0
    budget: int = 0

    @property
    def state(self) -> str:
        if self.budget and self.mb >= self.budget * TOLERANCE:
            return "over"
        return "tight" if self.budget and self.mb >= self.budget else "ok"


class Meter:
    """Measures a process tree, part by part. Keeps what it learnt about each process between two measures
    (CPU is a rate, and a process does not change part), so that a measure is one look at the process table."""

    def __init__(self, root_pid: int | None = None, root_part: str = "assistant") -> None:
        self.root_pid, self.root_part = root_pid or os.getpid(), root_part
        self._known: dict[int, tuple[psutil.Process, str]] = {}  # pid → (handle, part)
        self._sessions: set[int] = set()  # pids that start a brain session (a `claude` whose parent is not one)

    def tree(self) -> list[tuple[psutil.Process, str, bool]]:
        """Every live process of the assistant with its part, and whether it is seen for the first time."""
        try:
            root = psutil.Process(self.root_pid)
            family = {p.pid: p for p in root.children(recursive=True)}  # the one scan of the process table
        except psutil.Error:
            return []
        family[root.pid] = root
        known, found = {}, []

        def place(process: psutil.Process) -> str:
            if process.pid in known:
                return known[process.pid][1]
            before = self._known.get(process.pid)
            if before and before[0].create_time() == process.create_time():  # not a reused pid
                known[process.pid] = before
                found.append((*before, False))
                return before[1]
            if process.pid == self.root_pid:
                part = self.root_part
            else:
                parent = family.get(process.ppid())
                above = place(parent) if parent else self.root_part
                part = part_of(process.name(), process.cmdline(), above)
                if part == "cerveau" and above != "cerveau":
                    self._sessions.add(process.pid)
            known[process.pid] = (process, part)
            found.append((process, part, True))
            return part

        for process in family.values():
            try:
                place(process)
            except psutil.Error:
                continue  # it ended while being looked at
        self._known = known
        self._sessions &= set(known)
        return found

    def measure(self) -> dict[str, Part]:
        parts: dict[str, Part] = {}
        for process, part, new in self.tree():
            try:
                memory, cpu = memory_of(process), process.cpu_percent(None)  # the first call only starts the clock
            except psutil.Error:
                continue
            entry = parts.setdefault(part, Part(part, budget=BUDGETS.get(part, 0)))
            entry.mb += memory / MB
            entry.cpu += 0.0 if new else cpu
            entry.processes += 1
        if "cerveau" in parts:
            parts["cerveau"].budget = budget_of("cerveau", len(self._sessions))
        return parts

    def processes(self, part: str) -> list[psutil.Process]:
        """The live processes of one part."""
        return [process for process, its_part, _ in self.tree() if its_part == part]


def worker_meter() -> Meter:
    """The worker's view: from the web server that started it when there is one (so that both count the same
    processes), else from itself."""
    server = int(os.environ.get("EDWIN_SERVER_PID") or 0)
    if server and psutil.pid_exists(server):
        return Meter(server, "serveur")
    return Meter()


def machine() -> dict:
    memory = psutil.virtual_memory()
    return {"ram_mb": round(memory.total / MB), "available_mb": round(memory.available / MB),
            "cores": psutil.cpu_count(logical=True) or 1}


def summary(parts: dict[str, Part], extra: dict | None = None) -> dict:
    """What the interface and the brain are shown."""
    host = machine()
    total = sum(p.mb for p in parts.values())
    local = local_server_mb(settings.local_model_url) if settings.brain == "local" else None
    return {
        "total_mb": round(total), "budget_mb": overall_budget(host["ram_mb"]), "cpu": round(sum(p.cpu for p in parts.values()), 1),
        "machine": host,
        "parts": [{"id": p.name, "label": LABELS.get(p.name, p.name), "mb": round(p.mb), "budget_mb": p.budget,
                   "cpu": round(p.cpu, 1), "processes": p.processes, "state": p.state}
                  for p in sorted(parts.values(), key=lambda p: -p.mb)],
        **({} if local is None else {"local_model_mb": local}),
        **(extra or {}),
    }


def describe(report: dict) -> str:
    """The same figures in a few lines, for the brain to answer « combien consommez-vous ? »."""
    lines = [f"Total: {report['total_mb']} MB of a {report['budget_mb']} MB budget, {report['cpu']} % of one CPU core "
             f"(machine: {report['machine']['ram_mb']} MB of memory, {report['machine']['available_mb']} MB available, "
             f"{report['machine']['cores']} cores)."]
    for p in report["parts"]:
        budget = f" of {p['budget_mb']}" if p["budget_mb"] else ""
        lines.append(f"- {p['label']}: {p['mb']} MB{budget}, {p['cpu']} % CPU" + (" — over its budget" if p["state"] == "over" else ""))
    if "local_model_mb" in report:
        lines.append(f"Local model server: {report['local_model_mb']} MB, outside the budget (it belongs to LM Studio or Ollama, "
                     "which the owner starts and stops himself).")
    for key, label in (("loaded", "Speech models loaded"), ("mode", "Mode")):
        if report.get(key):
            lines.append(f"{label}: {report[key]}")
    return "\n".join(lines)


# ---- governing

Action = Callable[[], Awaitable[object]]


@dataclass
class _Handlers:
    trim: Action | None = None
    stop: Action | None = None
    trimmed_at: float = field(default=-1e9)
    stopped_at: float = field(default=-1e9)


class Governor:
    """Measures every `EVERY` seconds and keeps each part, and the whole, under its ceiling."""

    def __init__(self, meter: Meter | None = None, budget_mb: int | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.meter = meter or Meter()
        self.budget_mb = budget_mb or overall_budget(machine()["ram_mb"])
        self.parts: dict[str, Part] = {}
        self.notes: list[str] = []  # what was stopped, for the brain to tell the owner on his next turn
        self._handlers: dict[str, _Handlers] = {}
        self._clock = clock
        self._sampled_at = -1e9
        self._shed_at = -1e9
        self._past_since: dict[str, float] = {}  # since when each part ("*" for the whole) is past its ceiling
        self.extra: Callable[[], dict] = dict

    def manage(self, part: str, trim: Action | None = None, stop: Action | None = None) -> None:
        """How a part gives memory back: `trim` keeps it working (caches, idle models), `stop` ends it until
        it is needed again. Without `stop`, its processes are terminated."""
        self._handlers[part] = _Handlers(trim, stop)

    def report(self) -> dict:
        return {**summary(self.parts or self.meter.measure(), self.extra()), "budget_mb": self.budget_mb}

    def take_notes(self) -> list[str]:
        notes, self.notes = self.notes, []
        return notes

    async def check(self) -> list[str]:
        """One round: measure, then act on what is over. Returns what was done (also journalled)."""
        self.parts = await asyncio.to_thread(self.meter.measure)
        done: list[str] = []
        for name in set(self._past_since) - set(self.parts) - {"*"}:
            del self._past_since[name]
        for part in self.parts.values():
            if not self._lasting(part.name, part.state != "ok"):
                continue
            if part.state == "over":
                done += await self._act(part, "stop", f"{part.mb:.0f} MB pour un budget de {part.budget}")
            elif part.state == "tight":
                done += await self._act(part, "trim", f"{part.mb:.0f} MB, au budget de {part.budget}")
        total = sum(p.mb for p in self.parts.values())
        if self._lasting("*", total >= self.budget_mb):
            kind = "stop" if total >= self.budget_mb * TOLERANCE else "trim"
            why = f"l'ensemble est à {total:.0f} MB pour un budget de {self.budget_mb}"
            settling = self._clock() - self._shed_at < SETTLE
            for name in () if settling else SHED_ORDER:  # one part at a time, and time for it to come down
                if name in self.parts and (acted := await self._act(self.parts[name], kind, why)):
                    self._shed_at = self._clock()
                    done += acted
                    break
        now = self._clock()
        if done or now - self._sampled_at >= SAMPLE_EVERY:
            self._sampled_at = now
            _journal({"total_mb": round(total), "budget_mb": self.budget_mb, "done": done,
                      "parts": {p.name: round(p.mb) for p in self.parts.values()}})
        return done

    def _lasting(self, key: str, past: bool) -> bool:
        """True once `key` has been past its ceiling at every measure for `PERSIST` seconds."""
        if not past:
            self._past_since.pop(key, None)
            return False
        return self._clock() - self._past_since.setdefault(key, self._clock()) >= PERSIST

    async def _act(self, part: Part, kind: str, why: str) -> list[str]:
        handlers = self._handlers.setdefault(part.name, _Handlers())
        now = self._clock()
        stamp, wait = ("trimmed_at", COOLDOWN) if kind == "trim" else ("stopped_at", SETTLE)  # a trim never delays a stop
        if now - getattr(handlers, stamp) < wait:
            return []
        action = handlers.trim if kind == "trim" else handlers.stop
        if action is None and kind == "stop" and part.name in ENDED_BY_SIGNAL:
            action = lambda: self._terminate(part.name)  # noqa: E731
        if action is None:
            return []
        setattr(handlers, stamp, now)
        try:
            if await action() is False:  # the part declined (busy): try again at the next round
                setattr(handlers, stamp, -1e9)
                return []
        except Exception as e:
            log.warning("could not %s %s: %s", kind, part.name, e)
            return []
        label = LABELS.get(part.name, part.name)
        log.warning("%s %s: %s", "stopped" if kind == "stop" else "trimmed", part.name, why)
        if kind == "stop" and part.name not in QUIET:
            self.notes.append(f"{label} arrêté pour tenir le budget mémoire ({why}) ; il repart à la prochaine demande.")
        return [f"{kind} {part.name} ({why})"]

    async def _terminate(self, part: str) -> None:
        for process in await asyncio.to_thread(self.meter.processes, part):
            try:
                process.terminate()
            except psutil.Error:
                pass

    def near_a_ceiling(self) -> bool:
        total = sum(p.mb for p in self.parts.values())
        return total >= self.budget_mb * NEAR or any(p.budget and p.mb >= p.budget * NEAR for p in self.parts.values())

    async def run(self, every: float = EVERY) -> None:
        while True:
            try:
                await self.check()
            except Exception:
                log.exception("resource check failed")
            await asyncio.sleep(CLOSE_WATCH if self.near_a_ceiling() else every)  # watched closely where it matters


def _journal(entry: dict) -> None:
    try:
        JOURNAL.parent.mkdir(parents=True, exist_ok=True)
        with JOURNAL.open("a") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), **entry}, ensure_ascii=False) + "\n")
    except OSError as e:
        log.debug("resource journal: %s", e)


governor: Governor | None = None  # the running worker's, when there is one
