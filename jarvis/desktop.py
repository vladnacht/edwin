"""Control of the Mac itself — the screen, mouse and keyboard — for native applications.

Browsers are better driven through Playwright (see brain.py); this is for everything else:
the assistant looks at a screenshot, clicks, types, presses keys, and looks again.
Needs macOS permissions for the process that runs the assistant: Accessibility (input) and
Screen Recording (screenshots).
"""

import asyncio
import base64
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Annotated, Any

from claude_agent_sdk import create_sdk_mcp_server, tool

SERVER_NAME = "desktop"
MAX_IMAGE_WIDTH = 1400  # the model reads coordinates off this image; clicks are scaled back to the screen

try:
    import Quartz  # pyobjc-framework-Quartz, macOS only

    AVAILABLE = True
except Exception:  # not macOS, or the framework is missing
    Quartz = None
    AVAILABLE = False

_state = {"scale": 1.0, "source": None}  # scale: screen points per image pixel of the last screenshot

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


def _screen_points() -> tuple[int, int]:
    display = Quartz.CGMainDisplayID()
    return Quartz.CGDisplayPixelsWide(display), Quartz.CGDisplayPixelsHigh(display)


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


def _mouse(kind, x: float, y: float, button=None, clicks: int = 1) -> None:
    event = Quartz.CGEventCreateMouseEvent(_source(), kind, (x, y), button or Quartz.kCGMouseButtonLeft)
    Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, clicks)
    _post(event)


def _click(x: float, y: float, button: str = "left", count: int = 1) -> None:
    right = button == "right"
    down = Quartz.kCGEventRightMouseDown if right else Quartz.kCGEventLeftMouseDown
    up = Quartz.kCGEventRightMouseUp if right else Quartz.kCGEventLeftMouseUp
    btn = Quartz.kCGMouseButtonRight if right else Quartz.kCGMouseButtonLeft
    _mouse(Quartz.kCGEventMouseMoved, x, y)
    time.sleep(0.05)
    for n in range(1, count + 1):
        _mouse(down, x, y, btn, n)
        _mouse(up, x, y, btn, n)
        time.sleep(0.08)


def _flags(mods: list[str]) -> int:
    flags = 0
    for m in mods:
        flags |= {"command": Quartz.kCGEventFlagMaskCommand, "shift": Quartz.kCGEventFlagMaskShift,
                  "alternate": Quartz.kCGEventFlagMaskAlternate, "control": Quartz.kCGEventFlagMaskControl}[MODIFIERS[m]]
    return flags


def _press(combo: str) -> None:
    parts = [p.strip().lower() for p in combo.replace("-", "+").split("+") if p.strip()]
    mods = [p for p in parts if p in MODIFIERS]
    keys = [p for p in parts if p not in MODIFIERS]
    if len(keys) != 1 or keys[0] not in KEYCODES:
        raise ValueError(f"Touche inconnue dans « {combo} ». Exemples : enter, cmd+v, shift+tab, cmd+shift+4.")
    code = KEYCODES[keys[0]]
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


def _to_screen(x: float, y: float) -> tuple[float, float]:
    return x * _state["scale"], y * _state["scale"]


def _osascript(script: str) -> str:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "osascript failed")
    return r.stdout.strip()


# ---------------------------------------------------------------- tools

@tool("screenshot", "Take a screenshot of the whole screen. Coordinates for click/scroll are pixels of THIS image.", {})
async def screenshot(args):
    if (u := _unavailable()):
        return u
    width, height = _screen_points()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "screen.png"
        r = subprocess.run(["screencapture", "-x", "-t", "png", str(path)], capture_output=True, text=True)
        if r.returncode != 0 or not path.exists():
            return _err("Capture impossible : accordez « Enregistrement de l'écran » à l'application qui lance l'assistant "
                        "(Réglages Système → Confidentialité et sécurité).")
        target = min(width, MAX_IMAGE_WIDTH)
        _state["scale"] = width / target
        subprocess.run(["sips", "--resampleWidth", str(target), str(path)], capture_output=True)
        data = base64.b64encode(path.read_bytes()).decode()
    return {"content": [
        {"type": "text", "text": f"Écran {width}×{height} points ; image {target} px de large (échelle {_state['scale']:.2f})."},
        {"type": "image", "data": data, "mimeType": "image/png"},
    ]}


@tool("click", "Click at image coordinates from the last screenshot.",
      {"type": "object",
       "properties": {"x": {"type": "number"}, "y": {"type": "number"},
                      "button": {"type": "string", "enum": ["left", "right"], "description": "default left"},
                      "double": {"type": "boolean", "description": "double-click"}},
       "required": ["x", "y"]})
async def click(args):
    if (u := _unavailable()):
        return u
    x, y = _to_screen(float(args["x"]), float(args["y"]))
    await asyncio.to_thread(_click, x, y, args.get("button", "left"), 2 if args.get("double") else 1)
    return _ok(f"Clic en ({x:.0f}, {y:.0f}).")


@tool("type_text", "Type text into the focused field (any language, accents included).", {"text": str})
async def type_text(args):
    if (u := _unavailable()):
        return u
    await asyncio.to_thread(_type, args["text"])
    return _ok(f"{len(args['text'])} caractères tapés.")


@tool("press_keys", "Press a key or shortcut: enter, tab, escape, cmd+v, cmd+enter, shift+tab, cmd+shift+4…",
      {"keys": Annotated[str, "e.g. 'enter' or 'cmd+l'"]})
async def press_keys(args):
    if (u := _unavailable()):
        return u
    try:
        await asyncio.to_thread(_press, args["keys"])
    except ValueError as e:
        return _err(str(e))
    return _ok(f"Touche(s) « {args['keys']} » envoyée(s).")


@tool("scroll", "Scroll at image coordinates; positive lines scroll down, negative up.",
      {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}, "lines": {"type": "integer"}},
       "required": ["x", "y", "lines"]})
async def scroll(args):
    if (u := _unavailable()):
        return u
    x, y = _to_screen(float(args["x"]), float(args["y"]))

    def do() -> None:
        _mouse(Quartz.kCGEventMouseMoved, x, y)
        event = Quartz.CGEventCreateScrollWheelEvent(_source(), Quartz.kCGScrollEventUnitLine, 1, -int(args["lines"]))
        _post(event)

    await asyncio.to_thread(do)
    return _ok("Défilement effectué.")


@tool("drag", "Drag from one point to another (image coordinates).",
      {"type": "object", "properties": {"x1": {"type": "number"}, "y1": {"type": "number"}, "x2": {"type": "number"}, "y2": {"type": "number"}},
       "required": ["x1", "y1", "x2", "y2"]})
async def drag(args):
    if (u := _unavailable()):
        return u
    x1, y1 = _to_screen(float(args["x1"]), float(args["y1"]))
    x2, y2 = _to_screen(float(args["x2"]), float(args["y2"]))

    def do() -> None:
        _mouse(Quartz.kCGEventMouseMoved, x1, y1)
        _mouse(Quartz.kCGEventLeftMouseDown, x1, y1)
        for i in range(1, 11):
            _mouse(Quartz.kCGEventLeftMouseDragged, x1 + (x2 - x1) * i / 10, y1 + (y2 - y1) * i / 10)
            time.sleep(0.02)
        _mouse(Quartz.kCGEventLeftMouseUp, x2, y2)

    await asyncio.to_thread(do)
    return _ok("Glissement effectué.")


@tool("frontmost", "Name of the frontmost application and the title of its front window.", {})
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


@tool("activate", "Bring an application to the front (launching it if needed), e.g. 'Gemini', 'Notes', 'Google Chrome'.", {"name": str})
async def activate(args):
    r = await asyncio.to_thread(subprocess.run, ["open", "-a", args["name"]], capture_output=True, text=True)
    if r.returncode != 0:
        return _err(r.stderr.strip() or "Application introuvable.")
    await asyncio.sleep(1.0)
    return _ok(f"{args['name']} au premier plan.")


ALL_TOOLS = [screenshot, click, type_text, press_keys, scroll, drag, frontmost, activate]
server = create_sdk_mcp_server(SERVER_NAME, tools=ALL_TOOLS)
tool_names = [f"mcp__{SERVER_NAME}__{t.name}" for t in ALL_TOOLS]
