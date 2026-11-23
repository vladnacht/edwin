"""Jarvis's own tools, served to Claude through an in-process MCP server named "jarvis"."""

import asyncio
import functools
import tempfile
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from claude_agent_sdk import create_sdk_mcp_server, tool

from . import memory, store
from .config import settings

SERVER_NAME = "jarvis"

# Set by the voice worker: (text, with_voice) -> status message, delivered to the active channels (see outbox.py).
outbox: Callable[[str, bool], Awaitable[str]] | None = None

# Set by the voice worker when Discord is on: (text) -> status message; the call itself runs in the background.
caller: Callable[[str], str] | None = None

# Set by the stop_assistant tool; the running mode exits after the current reply.
stop_requested = False

# Set by the end_conversation tool; a live call hangs up after the current reply.
conversation_over = False


def _ok(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _err(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "is_error": True}


async def _run(*cmd: str, timeout: float = 60) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        return 1, f"timed out after {timeout:.0f}s"
    return proc.returncode, out.decode(errors="replace").strip()


@tool("remember", "Store a lasting fact about the owner (preference, name, habit).",
      {"fact": Annotated[str, "The fact, as one short sentence"]})
async def remember(args):
    memory.remember(args["fact"])
    return _ok("Saved.")


@tool("forget", "Delete stored facts that contain the given words.",
      {"query": Annotated[str, "Words identifying the fact(s) to delete"]})
async def forget(args):
    removed = memory.forget(args["query"])
    return _ok(f"Removed: {removed}" if removed else "No matching fact.")


@tool("set_reminder", "Schedule a reminder that will be delivered to the owner at the given time.",
      {"when": Annotated[str, "Local date-time, ISO 8601, e.g. 2026-10-21T15:30"],
       "text": Annotated[str, "What to remind the owner about"]})
async def set_reminder(args):
    tz = ZoneInfo(settings.timezone)
    try:
        when = datetime.fromisoformat(args["when"])
    except ValueError:
        return _err("Invalid date-time; use ISO 8601 like 2026-10-21T15:30.")
    if when.tzinfo is None:
        when = when.replace(tzinfo=tz)
    if when <= datetime.now(tz):
        return _err("That time is already past.")
    rid = store.add_reminder(when, args["text"])
    return _ok(f"Reminder #{rid} set for {when.astimezone(tz):%Y-%m-%d %H:%M}.")


@tool("list_reminders", "List pending reminders.", {})
async def list_reminders(args):
    tz = ZoneInfo(settings.timezone)
    rows = store.pending()
    if not rows:
        return _ok("No pending reminders.")
    return _ok("\n".join(
        f"#{r['id']} {datetime.fromisoformat(r['due_at']).astimezone(tz):%Y-%m-%d %H:%M} — {r['text']}"
        for r in rows
    ))


@tool("cancel_reminder", "Cancel a pending reminder by its number.", {"id": int})
async def cancel_reminder(args):
    return _ok("Cancelled.") if store.mark_done(args["id"]) else _err("No pending reminder with that number.")


@tool("message_owner", "Send a message to the owner's phone (iMessage and/or Discord, per his preference), optionally with a voice note in your voice.",
      {"type": "object",
       "properties": {"text": {"type": "string", "description": "Message text"},
                      "voice": {"type": "boolean", "description": "Also attach a spoken voice note"}},
       "required": ["text"]})
async def message_owner(args):
    if outbox is None:
        return _err("Neither iMessage nor Discord is set up yet, so I cannot reach the owner's phone.")
    try:
        return _ok(await outbox(args["text"], bool(args.get("voice", False))))
    except Exception as e:
        return _err(str(e))


@tool("call_owner", "Call the owner on Discord: his phone gets a notification with the link of the voice channel of his private "
      "server, you wait about a minute there; when he joins you tell him the message, then the two of you talk live (you "
      "hear him, he hears you: channel `appel discord`); if he does not come, the message is left as text and audio. "
      "ONLY for something he must know now (a genuine emergency, a message that cannot wait) or when the owner "
      "explicitly asks to be called; otherwise use message_owner.",
      {"text": Annotated[str, "What to tell him, written to be spoken (short, no links or symbols)"]})
async def call_owner(args):
    if caller is None:
        return _err("Discord is not set up, so I cannot call the owner.")
    return _ok(caller(args["text"]))


@tool("open_app", "Open (or bring to front) a macOS application by name.", {"name": str})
async def open_app(args):
    code, out = await _run("open", "-a", args["name"])
    return _ok("Opened.") if code == 0 else _err(out or "Could not open it.")


@tool("open_url", "Open an http(s) URL in the default browser on the Mac.", {"url": str})
async def open_url(args):
    url = args["url"]
    if not url.startswith(("http://", "https://")):
        return _err("Only http(s) URLs are allowed.")
    code, out = await _run("open", url)
    return _ok("Opened.") if code == 0 else _err(out or "Could not open it.")


@tool("list_shortcuts", "List the owner's Apple Shortcuts by name.", {})
async def list_shortcuts(args):
    code, out = await _run("shortcuts", "list")
    return _ok(out or "No shortcuts.") if code == 0 else _err(out)


@tool("run_shortcut", "Run one of the owner's Apple Shortcuts, optionally with text input; returns its output.",
      {"type": "object",
       "properties": {"name": {"type": "string", "description": "Exact shortcut name"},
                      "input": {"type": "string", "description": "Optional text input"}},
       "required": ["name"]})
async def run_shortcut(args):
    with tempfile.TemporaryDirectory() as tmp:
        cmd = ["shortcuts", "run", args["name"], "-o", f"{tmp}/out.txt"]
        if args.get("input"):
            Path(f"{tmp}/in.txt").write_text(args["input"])
            cmd += ["-i", f"{tmp}/in.txt"]
        code, out = await _run(*cmd, timeout=120)
        result = Path(f"{tmp}/out.txt")
        output = result.read_text(errors="replace").strip() if result.exists() else ""
    return _ok(output or "Done.") if code == 0 else _err(out or "The shortcut failed.")


@tool("stop_assistant", "Turn yourself off on the Mac (stop listening) when the owner asks, e.g. before going out.", {})
async def stop_assistant(args):
    global stop_requested
    stop_requested = True
    return _ok("You will turn off right after this reply. Say a brief goodbye.")


@tool("end_conversation", "The owner is closing the conversation (« merci, à tout à l'heure », « c'est tout, bonne journée », "
      "« talk to you later »): say a short goodbye and call this. On a Discord call, you hang up right after your reply; "
      "at the Mac, you go back to standby (only listening for your name) until he calls you again.", {})
async def end_conversation(args):
    global conversation_over
    conversation_over = True
    return _ok("The conversation ends after this reply. If you have not said goodbye yet, say it in one short sentence; "
               "if you already have, add nothing at all.")


@tool("resource_usage", "What you are using on this machine right now: memory and CPU of each of your parts (voice and "
      "listening, your Claude session, the browser, a Discord call) against their budgets, and the machine's free memory. "
      "Use it when the owner asks what you consume, or before starting something heavy.", {})
async def resource_usage(args):
    from . import resources

    if resources.governor is None:
        return _err("The resource governor is not running in this mode.")
    await resources.governor.check()
    return _ok(resources.describe(resources.governor.report()))


@tool("start_mission", "Start a long piece of work in the background, in a session of its own, while you keep talking with the "
      "owner: research, reading, writing, analysis, code, anything your tools, specialists and extensions can do EXCEPT what "
      "needs the Mac's screen or the browser (those stay with you). Use it when the work would keep him waiting more than a "
      "minute, or when he asks for several things at once. It returns at once: tell him it is under way; you are told when "
      "it ends (and so is his phone). Two missions at most run together.",
      {"goal": Annotated[str, "The whole task, self-contained: what to do, with which details, and what to bring back"]})
async def start_mission(args):
    from . import missions

    if missions.manager is None:
        return _err("Missions are only available while the assistant is running (not in this mode).")
    started = missions.manager.start(args["goal"])
    if isinstance(started, str):
        return _err(started)
    return _ok(f"Mission {started.id} started in the background.")


@tool("list_missions", "The background missions: which are running, since when, and what the ended ones brought back.", {})
async def list_missions(args):
    from . import missions

    return _ok(missions.manager.describe() if missions.manager else "No mission yet.")


@tool("stop_mission", "Stop a background mission by its number (0 stops them all), when the owner asks.", {"id": int})
async def stop_mission(args):
    from . import missions

    manager, wanted = missions.manager, int(args.get("id") or 0)
    if manager is None:
        return _err("No mission is running.")
    stopped = await manager.stop_all() if wanted == 0 else [m for m in [await manager.stop(wanted)] if m]
    if not stopped:
        return _err(f"No running mission has the number {wanted}." if wanted else "No mission is running.")
    return _ok(" ".join(f"Mission {m.id} stopped." for m in stopped))


@tool("learn_correction", "The owner corrects a FACT you stated (« non, c'est… », « tu te trompes, … »). Note the correction: it is "
      "then verified on the Internet in the background, and once confirmed you remember it and the local model is trained on "
      "it. Do not argue and do not simply agree: call this, then tell him you are checking and will remember it. Not for a "
      "preference or a fact about him (that is `remember`).",
      {"question": Annotated[str, "The question as it was asked, self-contained"],
       "wrong_answer": Annotated[str, "What you had answered"],
       "right_answer": Annotated[str, "What the owner says the right answer is"]})
async def learn_correction(args):
    from . import lessons, missions

    if not lessons.enabled():
        return _err("Learning from corrections only exists with a local model as the brain.")
    lesson = lessons.add(args["question"], args["wrong_answer"], args["right_answer"])
    started = missions.manager.start(lessons.verification_goal(lesson)) if missions.manager else None
    if isinstance(started, missions.Mission):
        return _ok(f"Noted as lesson {lesson.id}; its verification is under way (mission {started.id}).")
    return _ok(f"Noted as lesson {lesson.id}. Its verification could not start now"
               + (f" ({started})" if started else "") + "; it stays pending until it is verified.")


@tool("conclude_lesson", "Save what the verification of a lesson found: the verdict, the reason, the sources and, when confirmed, "
      "the examples the local model will be trained on. It answers with what is missing when it is not enough.",
      {"type": "object",
       "properties": {"id": {"type": "integer", "description": "The lesson's number"},
                      "verdict": {"type": "string", "enum": ["confirmed", "contested"]},
                      "justification": {"type": "string", "description": "Why the answer is right, or what the sources say, in the owner's language"},
                      "sources": {"type": "array", "items": {"type": "string"}, "description": "Addresses of the pages read"},
                      "examples": {"type": "array", "description": "Only when confirmed: the question asked in other ways, each with the right answer and its reason",
                                   "items": {"type": "object", "properties": {"question": {"type": "string"}, "answer": {"type": "string"}},
                                             "required": ["question", "answer"]}}},
       "required": ["id", "verdict", "justification", "sources"]})
async def conclude_lesson(args):
    from . import lessons

    saved = lessons.conclude(int(args["id"]), args["verdict"], args.get("justification", ""), list(args.get("sources") or []),
                             list(args.get("examples") or []))
    if isinstance(saved, str):
        return _err(saved)
    return _ok(f"Lesson {saved.id} saved as {saved.state}" + (f", with {len(saved.examples)} examples." if saved.examples else "."))


@tool("web_search", "Search the web: titles, addresses and extracts of the first results. Read a result with WebFetch.",
      {"query": Annotated[str, "What to look for, in the language of the pages wanted"]})
async def web_search(args):
    from . import websearch

    try:
        found = await websearch.search(args["query"])
    except Exception as e:
        return _err(f"The search did not go through: {type(e).__name__}: {e}"[:300])
    return _ok("\n\n".join(f"{r.title}\n{r.url}\n{r.extract}" for r in found) or "No result.")


from . import tools_github, tools_google  # noqa: E402  (they only need the SDK and integrations)

ALL_TOOLS = [*tools_google.TOOLS, *tools_github.TOOLS, stop_assistant, end_conversation, resource_usage, remember, forget, set_reminder, list_reminders, cancel_reminder, message_owner, call_owner, start_mission, list_missions, stop_mission, learn_correction, conclude_lesson, web_search,
             open_app, open_url, list_shortcuts, run_shortcut]

# A background mission works alone: it starts no mission of its own, and what ends a conversation, turns the
# assistant off or rings the owner's phone stays with the conversation.
NOT_IN_A_MISSION = {"start_mission", "list_missions", "stop_mission", "stop_assistant", "end_conversation", "call_owner",
                    "learn_correction"}
# Learning from corrections, and the web search that goes with it, only exist with a local model as the brain
# (Claude is not trained, and searches the web with the engine's own tool).
LOCAL_ONLY = {"learn_correction", "conclude_lesson", "web_search"}


@functools.cache
def kit(mission: bool = False, local: bool = False) -> tuple[Any, list[str]]:
    """The assistant's own tools for one kind of session: their MCP server, and their names as the engine knows them."""
    offered = [t for t in ALL_TOOLS if (local or t.name not in LOCAL_ONLY) and not (mission and t.name in NOT_IN_A_MISSION)]
    return create_sdk_mcp_server(SERVER_NAME, tools=offered), [f"mcp__{SERVER_NAME}__{t.name}" for t in offered]


server, tool_names = kit()
