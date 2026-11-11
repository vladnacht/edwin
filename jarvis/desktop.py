"""Control of the Mac itself, the way a person uses it: every screen, the mouse, the keyboard, the windows.

Browsers are better driven through Playwright (see brain.py); this is for everything else. The assistant
looks (a screenshot of any screen, a magnified detail, or the named elements of a window read through
accessibility, see ax.py), acts (move, click, drag, scroll, type, shortcuts, menus, clipboard) and looks
again. Every action is written to data/logs/desktop.jsonl.
Needs macOS permissions for the process that runs the assistant: Accessibility (input, reading windows)
and Screen Recording (screenshots, window titles).
"""

import asyncio
import base64
import json
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from claude_agent_sdk import create_sdk_mcp_server, tool

from . import ax
from .paths import DATA

SERVER_NAME = "desktop"
MAX_IMAGE_WIDTH = 1400  # the model reads coordinates off this image; clicks are scaled back to the screen
JOURNAL = DATA / "logs" / "desktop.jsonl"
SCROLL_STEP = 3  # lines per wheel event: a long scroll is sent as a person's finger sends it, in small strokes
GLIDE_STEPS = 6  # pointer positions between where it is and where it goes
CLIPBOARD_LIMIT = 10_000
READ_LIMIT = 6_000

try:
    import Quartz  # pyobjc-framework-Quartz, macOS only

    AVAILABLE = True
except Exception:  # not macOS, or the framework is missing
    Quartz = None
    AVAILABLE = False

# scale: screen points per image pixel of the last screenshot; origin: where that screenshot's screen starts
_state: dict[str, Any] = {"scale": 1.0, "origin": (0.0, 0.0), "screen": None, "source": None}
_refs: dict[int, Any] = {}  # numbers given by the last ui_elements → accessibility elements

KEYCODES = {
    "return": 36, "enter": 76, "tab": 48, "space": 49, "backspace": 51, "delete": 117, "escape": 53, "esc": 53,
    "left": 123, "right": 124, "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    **{c: k for c, k in zip("asdfhgzxcv bqweryt123465=97-80]ou[ip\nlj'k;\\,/nm.", [
        0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 49, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31,
        32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47]) if c.strip()},
    "`": 50,
}
MODIFIERS = {"cmd": "command", "command": "command", "shift": "shift", "alt": "alternate", "option": "alternate", "ctrl": "control", "control": "control"}




def _ok(text: str, **extra: Any) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], **extra}


def _err(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "is_error": True}


def _unavailable() -> dict[str, Any] | None:
    if not AVAILABLE:
        return _err("Le contrôle de l'ordinateur n'est disponible que sur macOS avec pyobjc-framework-Quartz.")
    return None


def _journal(name: str, args: dict, result: dict) -> None:
    """One line per action, so the owner can read afterwards what was done on his Mac."""
    said = next((c["text"] for c in result.get("content", []) if c.get("type") == "text"), "")
    entry = {"at": datetime.now().isoformat(timespec="seconds"), "tool": name,
             "args": {k: (v[:200] if isinstance(v, str) else v) for k, v in (args or {}).items()},
             "ok": not result.get("is_error", False), "result": said[:200]}
    try:
        JOURNAL.parent.mkdir(parents=True, exist_ok=True)
        with JOURNAL.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass  # a full disk must not stop the hands


def action(name: str, description: str, schema: Any, mac_only: bool = True):
    """A tool that answers cleanly off macOS, turns an exception into an explanation, and is journalled."""
    def wrap(fn):
        async def handler(args):
            result = _unavailable() if mac_only else None
            if result is None:
                try:
                    result = await fn(args)
                except Exception as e:
                    result = _err(f"{name} a échoué : {e}")
            _journal(name, args, result)
            return result
        return tool(name, description, schema)(handler)
    return wrap


# ---------------------------------------------------------------- screens

def number_screens(screens: list[dict]) -> list[dict]:
    """Screen 1 is the main one (menu bar), the others follow from left to right."""
    ordered = sorted(screens, key=lambda s: (not s["main"], s["x"], s["y"]))
    return [{**s, "number": i} for i, s in enumerate(ordered, 1)]


def screen_at(screens: list[dict], x: float, y: float) -> dict | None:
    return next((s for s in screens if s["x"] <= x < s["x"] + s["width"] and s["y"] <= y < s["y"] + s["height"]), None)


def displays() -> list[dict]:
    _err_code, ids, _count = Quartz.CGGetActiveDisplayList(16, None, None)
    main = Quartz.CGMainDisplayID()
    screens = []
    for d in ids or []:
        b = Quartz.CGDisplayBounds(d)
        screens.append({"x": b.origin.x, "y": b.origin.y, "width": b.size.width, "height": b.size.height, "main": d == main})
    return number_screens(screens)


def _screen_points() -> tuple[int, int]:
    display = Quartz.CGMainDisplayID()
    return Quartz.CGDisplayPixelsWide(display), Quartz.CGDisplayPixelsHigh(display)


def _capture(x: float, y: float, width: float, height: float, max_width: int = MAX_IMAGE_WIDTH) -> tuple[bytes, int] | None:
    """A PNG of a rectangle of the desktop (any screen, pointer included) and its width in pixels."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "screen.png"
        rect = f"{x:.0f},{y:.0f},{width:.0f},{height:.0f}"
        r = subprocess.run(["screencapture", "-x", "-C", "-t", "png", "-R", rect, str(path)], capture_output=True, text=True)
        if r.returncode != 0 or not path.exists():
            return None
        info = subprocess.run(["sips", "-g", "pixelWidth", str(path)], capture_output=True, text=True).stdout
        pixels = int(info.rsplit(":", 1)[-1].strip() or 0) if "pixelWidth" in info else int(width)
        if pixels > max_width:
            subprocess.run(["sips", "--resampleWidth", str(max_width), str(path)], capture_output=True)
            pixels = max_width
        return path.read_bytes(), pixels


def _to_screen(x: float, y: float) -> tuple[float, float]:
    ox, oy = _state["origin"]
    return ox + x * _state["scale"], oy + y * _state["scale"]


# ---------------------------------------------------------------- mouse and keyboard

def _source():
    # Events created without a source are dropped on macOS 27: menu shortcuts still work, but keystrokes
    # never reach the text view and clicks are ignored. A HID-system-state source makes them real input.
    if _state["source"] is None:
        _state["source"] = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    return _state["source"]


def _post(event) -> None:
    # The session tap: events posted at the HID tap are silently dropped for a process trusted
    # through its parent application (verified on macOS 27), the session tap delivers them.
    Quartz.CGEventPost(Quartz.kCGSessionEventTap, event)


def _flags(mods: list[str]) -> int:
    flags = 0
    for m in mods:
        flags |= {"command": Quartz.kCGEventFlagMaskCommand, "shift": Quartz.kCGEventFlagMaskShift,
                  "alternate": Quartz.kCGEventFlagMaskAlternate, "control": Quartz.kCGEventFlagMaskControl}[MODIFIERS[m]]
    return flags


def _modifiers(text: str | None) -> list[str]:
    """« cmd+shift » → the modifier names; anything that is not a modifier is refused."""
    mods = [p.strip().lower() for p in (text or "").replace("-", "+").split("+") if p.strip()]
    unknown = [m for m in mods if m not in MODIFIERS]
    if unknown:
        raise ValueError(f"Modificateur inconnu « {unknown[0]} ». Possibles : cmd, shift, alt, ctrl.")
    return mods


def _mouse(kind, x: float, y: float, button=None, clicks: int = 1, mods: list[str] | None = None) -> None:
    event = Quartz.CGEventCreateMouseEvent(_source(), kind, (x, y), button or Quartz.kCGMouseButtonLeft)
    Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, clicks)
    if mods:
        Quartz.CGEventSetFlags(event, _flags(mods))
    _post(event)


def _pointer() -> tuple[float, float]:
    where = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return where.x, where.y


def _move(x: float, y: float) -> None:
    """Glide the pointer to a point: applications that react to hovering need to see it arrive."""
    x0, y0 = _pointer()
    for i in range(1, GLIDE_STEPS + 1):
        _mouse(Quartz.kCGEventMouseMoved, x0 + (x - x0) * i / GLIDE_STEPS, y0 + (y - y0) * i / GLIDE_STEPS)
        time.sleep(0.008)
    time.sleep(0.05)


def _click(x: float, y: float, button: str = "left", count: int = 1, mods: list[str] | None = None) -> None:
    right = button == "right"
    down = Quartz.kCGEventRightMouseDown if right else Quartz.kCGEventLeftMouseDown
    up = Quartz.kCGEventRightMouseUp if right else Quartz.kCGEventLeftMouseUp
    btn = Quartz.kCGMouseButtonRight if right else Quartz.kCGMouseButtonLeft
    _move(x, y)
    for n in range(1, count + 1):
        _mouse(down, x, y, btn, n, mods)
        _mouse(up, x, y, btn, n, mods)
        time.sleep(0.08)


def _strokes(amount: int, step: int = SCROLL_STEP) -> list[int]:
    """A scroll of `amount` lines cut into wheel strokes of at most `step` lines, sign kept."""
    sign, left, out = (1 if amount > 0 else -1), abs(amount), []
    while left:
        out.append(sign * min(step, left))
        left -= min(step, left)
    return out


def _scroll(x: float, y: float, lines: int, columns: int = 0) -> None:
    """Scroll under a point. The wheel event carries the point itself: left to the pointer's position, it
    was created before the pointer had arrived and went to whatever was under the old position (measured on
    a Chromium window: 2 scrolls out of 6 arrived; with the point written in the event, 6 out of 6)."""
    _move(x, y)
    vertical, horizontal = _strokes(-lines), _strokes(-columns)  # the wheel counts up and left as positive
    for i in range(max(len(vertical), len(horizontal))):
        dv = vertical[i] if i < len(vertical) else 0
        dh = horizontal[i] if i < len(horizontal) else 0
        event = Quartz.CGEventCreateScrollWheelEvent(_source(), Quartz.kCGScrollEventUnitLine, 2, dv, dh)
        Quartz.CGEventSetLocation(event, (x, y))
        _post(event)
        time.sleep(0.02)


def _drag(x1: float, y1: float, x2: float, y2: float, duration: float = 0.5, mods: list[str] | None = None) -> None:
    steps = max(10, int(duration / 0.02))
    _move(x1, y1)
    _mouse(Quartz.kCGEventLeftMouseDown, x1, y1, mods=mods)
    time.sleep(0.12)  # held a moment before moving, or the application takes it for a click
    for i in range(1, steps + 1):
        _mouse(Quartz.kCGEventLeftMouseDragged, x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps, mods=mods)
        time.sleep(duration / steps)
    time.sleep(0.1)
    _mouse(Quartz.kCGEventLeftMouseUp, x2, y2, mods=mods)


def _press(combo: str, repeat: int = 1) -> None:
    parts = [p.strip().lower() for p in combo.replace("-", "+").split("+") if p.strip()]
    mods = [p for p in parts if p in MODIFIERS]
    keys = [p for p in parts if p not in MODIFIERS]
    if len(keys) != 1 or keys[0] not in KEYCODES:
        raise ValueError(f"Touche inconnue dans « {combo} ». Exemples : enter, cmd+v, shift+tab, cmd+shift+4.")
    code = KEYCODES[keys[0]]
    for _ in range(max(1, repeat)):
        for is_down in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(_source(), code, is_down)
            Quartz.CGEventSetFlags(event, _flags(mods))
            _post(event)
            time.sleep(0.03)


def _utf16_chunks(text: str, limit: int = 16):
    """Pieces of at most `limit` UTF-16 units (what one keyboard event carries reliably)."""
    chunk = ""
    for ch in text:
        if len((chunk + ch).encode("utf-16-le")) // 2 > limit:
            yield chunk
            chunk = ""
        chunk += ch
    if chunk:
        yield chunk


def _type(text: str) -> None:
    """Type any Unicode text (accents, emoji) without touching the clipboard."""
    for chunk in _utf16_chunks(text):
        units = len(chunk.encode("utf-16-le")) // 2
        for is_down in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(_source(), 0, is_down)
            Quartz.CGEventKeyboardSetUnicodeString(event, units, chunk)
            _post(event)
        time.sleep(0.02)



def _osascript(script: str) -> str:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "osascript failed")
    return r.stdout.strip()


def _under(x: float, y: float) -> str:
    """« sur Button « Envoyer » » when accessibility can name what is under the point, else nothing."""
    if not ax.AVAILABLE:
        return ""
    try:
        node = ax.element_at(x, y)
    except Exception:
        return ""
    if node is None:
        return ""
    name = f" « {ax._one_line(node.label or node.value, 50)} »" if (node.label or node.value) else ""
    return f" sur {node.role.removeprefix('AX')}{name}"


# ---------------------------------------------------------------- tools: looking

def _image(data: bytes, text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text},
                        {"type": "image", "data": base64.b64encode(data).decode(), "mimeType": "image/png"}]}


NO_CAPTURE = ("Capture impossible : accordez « Enregistrement de l'écran » à l'application qui lance l'assistant "
              "(Réglages Système → Confidentialité et sécurité).")


def _choose_screen(screens: list[dict], wanted: int | None) -> dict:
    """The screen asked for; otherwise the one holding the window in front; otherwise the last one looked at."""
    if wanted:
        found = next((s for s in screens if s["number"] == wanted), None)
        if found is None:
            raise ValueError(f"Il n'y a pas d'écran {wanted} : {len(screens)} écran(s), numérotés de 1 à {len(screens)}.")
        return found
    frame = ax.front_window_frame()
    if frame:
        found = screen_at(screens, frame[0] + frame[2] / 2, frame[1] + frame[3] / 2)
        if found:
            return found
    return next((s for s in screens if s["number"] == _state["screen"]), screens[0])


@action("screens", "List the screens (monitors) with their numbers and sizes, and say which one holds the pointer.", {})
async def screens(args):
    found = displays()
    px, py = _pointer()
    here = screen_at(found, px, py)
    lines = [f"Écran {s['number']}{' (principal)' if s['main'] else ''} : {s['width']:.0f}×{s['height']:.0f}"
             f"{' — le pointeur est ici' if here and here['number'] == s['number'] else ''}" for s in found]
    return _ok("\n".join(lines))


@action("screenshot", "Take a screenshot of one screen: by default the one showing the frontmost window; pass `screen` (see `screens`) "
        "for another. Coordinates for move/click/scroll/drag/zoom are pixels of THIS image.",
        {"type": "object", "properties": {"screen": {"type": "integer", "description": "screen number, 1 = main"}}})
async def screenshot(args):
    found = await asyncio.to_thread(displays)
    try:
        screen = _choose_screen(found, args.get("screen"))
    except ValueError as e:
        return _err(str(e))
    shot = await asyncio.to_thread(_capture, screen["x"], screen["y"], screen["width"], screen["height"])
    if shot is None:
        return _err(NO_CAPTURE)
    data, pixels = shot
    _state.update(scale=screen["width"] / pixels, origin=(screen["x"], screen["y"]), screen=screen["number"])
    others = f" ; {len(found) - 1} autre(s) écran(s), voir `screens`" if len(found) > 1 else ""
    return _image(data, f"Écran {screen['number']} sur {len(found)}, {screen['width']:.0f}×{screen['height']:.0f} points ; "
                        f"image {pixels} px de large (échelle {_state['scale']:.2f}){others}.")


@action("zoom", "Magnify a rectangle of the last screenshot to read small text or check a detail. The image returned is only for "
        "reading: coordinates for clicks stay those of the last screenshot.",
        {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"},
                                          "width": {"type": "number"}, "height": {"type": "number"}},
         "required": ["x", "y", "width", "height"]})
async def zoom(args):
    x, y = _to_screen(float(args["x"]), float(args["y"]))
    width, height = float(args["width"]) * _state["scale"], float(args["height"]) * _state["scale"]
    if width < 4 or height < 4:
        return _err("Rectangle trop petit : donnez une largeur et une hauteur en pixels de la capture.")
    shot = await asyncio.to_thread(_capture, x, y, width, height)
    if shot is None:
        return _err(NO_CAPTURE)
    return _image(shot[0], "Détail agrandi (pour lire seulement ; les coordonnées restent celles de la dernière capture).")


SYSTEM_OWNERS = {"WindowManager", "Window Server", "Dock", "Control Center", "Notification Center"}


def _window_list() -> list[dict]:
    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    out = []
    for w in Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []:
        b = w.get("kCGWindowBounds") or {}
        if w.get("kCGWindowLayer", 0) != 0 or b.get("Width", 0) < 200 or b.get("Height", 0) < 170 \
                or w.get("kCGWindowOwnerName") in SYSTEM_OWNERS:
            continue  # menu bar items, the Dock, tooltips, Stage Manager's thumbnails
        out.append({"app": str(w.get("kCGWindowOwnerName", "")), "title": str(w.get("kCGWindowName") or ""),
                    "x": b["X"], "y": b["Y"], "width": b["Width"], "height": b["Height"]})
    return out


def describe_windows(windows: list[dict], screens_: list[dict]) -> str:
    lines = []
    for w in windows:
        screen = screen_at(screens_, w["x"] + w["width"] / 2, w["y"] + w["height"] / 2)
        title = f" — « {w['title']} »" if w["title"] else ""
        where = f"écran {screen['number']}" if screen else "hors écran"
        lines.append(f"{w['app']}{title} · {where} · {w['width']:.0f}×{w['height']:.0f}")
    return "\n".join(lines) or "Aucune fenêtre visible."


@action("windows", "List the windows currently on screen, front to back: application, title, which screen, size.", {})
async def windows(args):
    return _ok(describe_windows(await asyncio.to_thread(_window_list), await asyncio.to_thread(displays)))


@action("frontmost", "Name of the frontmost application and the title of its front window.", {}, mac_only=False)
async def frontmost(args):
    try:
        out = await asyncio.to_thread(_osascript, '''
            tell application "System Events"
                set p to first application process whose frontmost is true
                set t to ""
                try
                    set t to name of front window of p
                end try
                return (name of p) & " — " & t
            end tell''')
    except Exception as e:
        return _err(f"Impossible de lire l'application au premier plan ({e}). Accordez « Accessibilité » à l'application qui lance l'assistant.")
    return _ok(out)


@action("activate", "Bring an application to the front (launching it if needed), e.g. 'Claude', 'Notes', 'Discord'. "
        "With `window`, also bring forward the window whose title contains that text.",
        {"type": "object", "properties": {"name": {"type": "string"}, "window": {"type": "string"}}, "required": ["name"]},
        mac_only=False)
async def activate(args):
    r = await asyncio.to_thread(subprocess.run, ["open", "-a", args["name"]], capture_output=True, text=True)
    if r.returncode != 0:
        return _err(r.stderr.strip() or "Application introuvable.")
    await asyncio.sleep(1.0)
    if args.get("window") and ax.AVAILABLE:
        _name, app = await asyncio.to_thread(ax.front_app, args["name"])
        title = await asyncio.to_thread(ax.raise_window, app, args["window"])
        if title is None:
            return _err(f"{args['name']} est au premier plan, mais aucune de ses fenêtres ne contient « {args['window']} » (voir `windows`).")
        return _ok(f"{args['name']} au premier plan, fenêtre « {title} ».")
    return _ok(f"{args['name']} au premier plan.")


# ---------------------------------------------------------------- tools: the named elements of a window

NO_AX = "La lecture des fenêtres demande macOS et la permission « Accessibilité » pour l'application qui lance l'assistant."
_TARGET = {"app": {"type": "string", "description": "application name; default: the frontmost one"},
           "window": {"type": "string", "description": "part of a window title; default: the front window"}}


def _window(args) -> tuple[str, Any, Any]:
    name, app = ax.front_app(args.get("app") or "")
    window = ax.window_of(app, args.get("window") or "")
    if window is None:
        raise LookupError(f"{name} n'a pas de fenêtre" + (f" dont le titre contient « {args['window']} »." if args.get("window") else " ouverte."))
    return name, app, window


def _nothing(name: str, count: int, what: str) -> str:
    """Why a window gave nothing, and what to do: Chromium and Electron windows only publish their content in front."""
    if count < ax.SPARSE and not ax.is_front(name):
        return f"{name} : {what}, car sa fenêtre n'est pas au premier plan. Faites `activate` sur {name}, puis recommencez."
    return f"{name} : {what} dans cette fenêtre. Passez par une capture d'écran (et `zoom`)."


@action("ui_elements", "List what the front window is made of (buttons, fields, links, tabs, text), each with a number to pass to "
        "`ui_click`. More reliable than reading a screenshot; `query` keeps only the lines containing those words "
        "(e.g. 'button send', 'textarea'). Works in native apps and in Electron apps such as Claude, Discord, Slack, VS Code.",
        {"type": "object", "properties": {**_TARGET, "query": {"type": "string"}}})
async def ui_elements(args):
    if not ax.AVAILABLE:
        return _err(NO_AX)

    def do() -> str:
        name, _app, window = _window(args)
        nodes = ax.walk_window(window)
        kept, more = ax.select(nodes, ax.frame_of(window), args.get("query") or "")
        _refs.clear()
        _refs.update({i: n.element for i, n in enumerate(kept, 1)})
        if not kept:
            return _nothing(name, len(nodes), f"aucun élément ne correspond à « {args['query']} »" if args.get("query") else "aucun élément lisible")
        tail = f"\n… et {more} autre(s) : précisez `query`." if more else ""
        return f"{name} — {len(kept)} élément(s) :\n" + "\n".join(ax.describe(i, n) for i, n in enumerate(kept, 1)) + tail

    return _ok(await asyncio.to_thread(do))


@action("ui_click", "Click an element by its number from the last `ui_elements` (it is scrolled into view first).",
        {"type": "object", "properties": {"ref": {"type": "integer"}, "button": {"type": "string", "enum": ["left", "right"]},
                                          "double": {"type": "boolean"}}, "required": ["ref"]})
async def ui_click(args):
    element = _refs.get(int(args["ref"]))
    if element is None:
        return _err(f"Pas d'élément {args['ref']} : les numéros viennent du dernier `ui_elements`, relancez-le.")

    def do() -> str:
        ax.reveal(element)
        time.sleep(0.15)  # the list scrolls it into place
        got = ax.read(element)
        if got is None:
            raise LookupError("cet élément n'existe plus : la fenêtre a changé, relancez `ui_elements`.")
        node = got[0]
        what = f"{node.role.removeprefix('AX')}" + (f" « {ax._one_line(node.label, 50)} »" if node.label else "")
        if node.center is None:  # nothing to aim at: let the application press it itself
            if not ax.press(element):
                raise LookupError(f"{what} n'a pas de position à l'écran et refuse d'être pressé.")
            return f"{what} pressé."
        _click(*node.center, args.get("button", "left"), 2 if args.get("double") else 1)
        return f"Clic sur {what} en ({node.center[0]:.0f}, {node.center[1]:.0f})."

    return _ok(await asyncio.to_thread(do))


@action("ui_read", "Read the text of a whole window without scrolling it (a conversation, a document, a page), in reading order. "
        "Long text is cut to `max_chars`, keeping the end (the latest messages) unless `from_start` is true.",
        {"type": "object", "properties": {**_TARGET, "max_chars": {"type": "integer"}, "from_start": {"type": "boolean"}}})
async def ui_read(args):
    if not ax.AVAILABLE:
        return _err(NO_AX)

    def do() -> str:
        name, _app, window = _window(args)
        nodes = ax.walk_window(window)
        text = ax.text_of(nodes)
        if not text:
            return _nothing(name, len(nodes), "aucun texte lisible")
        return ax.excerpt(text, int(args.get("max_chars") or READ_LIMIT), not args.get("from_start"))

    return _ok(await asyncio.to_thread(do))


@action("menu", "Choose an item of the application's menu bar by its path, e.g. 'File > Save As…' or 'Édition > Coller'. "
        "With a partial path, lists what is available there.",
        {"type": "object", "properties": {"path": {"type": "string"}, "app": _TARGET["app"]}, "required": ["path"]})
async def menu(args):
    if not ax.AVAILABLE:
        return _err(NO_AX)
    path = ax.menu_path(args["path"])

    def do() -> tuple[bool, str]:
        name, app = ax.front_app(args.get("app") or "")
        outcome, titles = ax.choose_menu(app, path)
        shown, here = " > ".join(path), ", ".join(titles) or "rien"
        if outcome == "done":
            return True, f"{name} : menu « {shown} » choisi."
        if outcome == "submenu":
            return True, f"{name} : « {shown} » est un menu ; il contient : {here}. Rien n'a été choisi."
        if outcome == "disabled":
            return False, f"{name} : « {shown} » est grisé pour le moment."
        return False, f"{name} : « {shown} » introuvable. Disponible à cet endroit : {here}."

    done, said = await asyncio.to_thread(do)
    return _ok(said) if done else _err(said)


# ---------------------------------------------------------------- tools: acting

_POINT = {"x": {"type": "number"}, "y": {"type": "number"}}
_MODS = {"type": "string", "description": "keys held meanwhile, e.g. 'cmd' or 'cmd+shift'"}


@action("move", "Move the pointer to image coordinates without clicking: hover to reveal a menu, a tooltip, hidden buttons.",
        {"type": "object", "properties": _POINT, "required": ["x", "y"]})
async def move(args):
    x, y = _to_screen(float(args["x"]), float(args["y"]))
    await asyncio.to_thread(_move, x, y)
    return _ok(f"Pointeur en ({x:.0f}, {y:.0f}){_under(x, y)}.")


@action("click", "Click at image coordinates from the last screenshot. `count` 2 = double-click (open, select a word), "
        "3 = triple-click (select a line); `modifiers` for cmd-click, shift-click.",
        {"type": "object",
         "properties": {**_POINT, "button": {"type": "string", "enum": ["left", "right"], "description": "default left"},
                        "double": {"type": "boolean", "description": "double-click"},
                        "count": {"type": "integer", "description": "1, 2 or 3"}, "modifiers": _MODS},
         "required": ["x", "y"]})
async def click(args):
    x, y = _to_screen(float(args["x"]), float(args["y"]))
    try:
        mods = _modifiers(args.get("modifiers"))
    except ValueError as e:
        return _err(str(e))
    count = min(3, max(1, int(args.get("count") or (2 if args.get("double") else 1))))
    target = await asyncio.to_thread(_under, x, y)
    await asyncio.to_thread(_click, x, y, args.get("button", "left"), count, mods)
    return _ok(f"Clic en ({x:.0f}, {y:.0f}){target}.")


@action("type_text", "Type text into the focused field (any language, accents included).", {"text": str})
async def type_text(args):
    await asyncio.to_thread(_type, args["text"])
    return _ok(f"{len(args['text'])} caractères tapés.")


@action("press_keys", "Press a key or shortcut: enter, tab, escape, cmd+v, cmd+enter, shift+tab, cmd+shift+4, pagedown… "
        "`repeat` presses it several times (e.g. down ×5).",
        {"type": "object", "properties": {"keys": {"type": "string", "description": "e.g. 'enter' or 'cmd+l'"},
                                          "repeat": {"type": "integer"}}, "required": ["keys"]})
async def press_keys(args):
    repeat = min(50, max(1, int(args.get("repeat") or 1)))
    try:
        await asyncio.to_thread(_press, args["keys"], repeat)
    except ValueError as e:
        return _err(str(e))
    return _ok(f"Touche(s) « {args['keys']} » envoyée(s)" + (f" {repeat} fois." if repeat > 1 else "."))


def _patch(x: float, y: float) -> bytes | None:
    """What the screen shows around a point, to tell whether a scroll moved anything."""
    shot = _capture(x - 150, y - 100, 300, 200, max_width=300)
    return shot[0] if shot else None


@action("scroll", "Scroll what is under image coordinates; positive `lines` scroll down, negative up; `columns` scroll sideways "
        "(positive = right). Says so when nothing moved (end of the page, or that area does not scroll).",
        {"type": "object", "properties": {**_POINT, "lines": {"type": "integer"}, "columns": {"type": "integer"}},
         "required": ["x", "y", "lines"]})
async def scroll(args):
    x, y = _to_screen(float(args["x"]), float(args["y"]))
    lines, columns = int(args["lines"]), int(args.get("columns") or 0)

    def do() -> bool | None:
        _move(x, y)
        before = _patch(x, y)
        _scroll(x, y, lines, columns)
        time.sleep(0.35)  # the application's own scrolling animation
        after = _patch(x, y)
        return None if before is None or after is None else before != after

    moved = await asyncio.to_thread(do)
    way = ("vers le bas" if lines > 0 else "vers le haut") if lines else ("vers la droite" if columns > 0 else "vers la gauche")
    said = f"Défilement de {abs(lines) or abs(columns)} ligne(s) {way} en ({x:.0f}, {y:.0f}){_under(x, y)}."
    if moved is False:
        said += " Rien n'a bougé à l'écran : fin du contenu, ou cette zone ne défile pas (visez le contenu lui-même)."
    return _ok(said)


@action("drag", "Press at one point, move to another and release (image coordinates): move a file or a window, select text, "
        "move a slider. `duration` in seconds (default 0.5; slower helps applications that track the movement).",
        {"type": "object", "properties": {"x1": {"type": "number"}, "y1": {"type": "number"}, "x2": {"type": "number"},
                                          "y2": {"type": "number"}, "duration": {"type": "number"}, "modifiers": _MODS},
         "required": ["x1", "y1", "x2", "y2"]})
async def drag(args):
    x1, y1 = _to_screen(float(args["x1"]), float(args["y1"]))
    x2, y2 = _to_screen(float(args["x2"]), float(args["y2"]))
    try:
        mods = _modifiers(args.get("modifiers"))
    except ValueError as e:
        return _err(str(e))
    await asyncio.to_thread(_drag, x1, y1, x2, y2, min(5.0, max(0.2, float(args.get("duration") or 0.5))), mods)
    return _ok(f"Glissement de ({x1:.0f}, {y1:.0f}) à ({x2:.0f}, {y2:.0f}).")


@action("clipboard_read", "Read the text currently in the clipboard (after a cmd+c).", {}, mac_only=False)
async def clipboard_read(args):
    r = await asyncio.to_thread(subprocess.run, ["pbpaste"], capture_output=True, text=True)
    text = r.stdout
    return _ok(text[:CLIPBOARD_LIMIT] + ("\n[…coupé…]" if len(text) > CLIPBOARD_LIMIT else "") if text else "Le presse-papiers ne contient pas de texte.")


@action("clipboard_write", "Put text in the clipboard, ready to paste with cmd+v (faster than typing a long text).", {"text": str},
        mac_only=False)
async def clipboard_write(args):
    await asyncio.to_thread(subprocess.run, ["pbcopy"], input=args["text"], text=True)
    return _ok(f"{len(args['text'])} caractères dans le presse-papiers.")


@action("wait", "Wait a moment (seconds, at most 10) for a page, a window or an animation to settle.",
        {"seconds": Annotated[float, "at most 10"]}, mac_only=False)
async def wait(args):
    seconds = min(10.0, max(0.0, float(args["seconds"])))
    await asyncio.sleep(seconds)
    return _ok(f"{seconds:g} s attendues.")


ALL_TOOLS = [screens, screenshot, zoom, windows, frontmost, activate, ui_elements, ui_click, ui_read, menu,
             move, click, type_text, press_keys, scroll, drag, clipboard_read, clipboard_write, wait]
server = create_sdk_mcp_server(SERVER_NAME, tools=ALL_TOOLS)
tool_names = [f"mcp__{SERVER_NAME}__{t.name}" for t in ALL_TOOLS]
