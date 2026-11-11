"""What a window is made of, read through macOS accessibility: buttons, fields, links, menus and their text.

A screenshot shows pixels; this gives the names. The assistant lists the elements of a window, clicks one by
its number, reads the text of a whole window without scrolling it, and picks a menu item by its path.
Electron and Chromium applications only publish their tree once asked: `front_app` asks.
Needs the Accessibility permission, like the mouse and the keyboard.
"""

import time
from dataclasses import dataclass, field
from typing import Any

try:
    import ApplicationServices as AS  # pyobjc-framework-ApplicationServices, macOS only
    from AppKit import NSRunningApplication, NSWorkspace

    AVAILABLE = True
except Exception:  # not macOS, or the framework is missing
    AS = NSWorkspace = NSRunningApplication = None
    AVAILABLE = False

ATTRIBUTES = ["AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue", "AXPlaceholderValue", "AXPosition", "AXSize",
              "AXEnabled", "AXFocused", "AXChildren"]
MAX_NODES = 4000  # a busy Electron window has 1 500; past this the walk stops rather than stall
MAX_LISTED = 150
TIMEOUT = 2.0  # seconds an application may take to answer before it is treated as not answering

# What a person can act on, and what only carries text.
CONTROLS = {"AXButton", "AXLink", "AXTextField", "AXTextArea", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton",
            "AXComboBox", "AXSlider", "AXTab", "AXTabButton", "AXMenuItem", "AXMenuBarItem", "AXDisclosureTriangle", "AXIncrementor",
            "AXSearchField", "AXSwitch", "AXToggle", "AXCell", "AXRow", "AXImage", "AXHeading", "AXStaticText"}
NEEDS_LABEL = {"AXImage", "AXHeading", "AXStaticText", "AXCell", "AXRow"}  # noise without a name
READ_ONLY = {"AXImage", "AXHeading", "AXStaticText"}  # shown on request only: `ui_read` is the way to read
SPARSE = 15  # fewer elements than this in a window: its application is not publishing its content
SETTLE = 2.5  # seconds an application gets, the first time, to build the tree it was just asked for
BUDGET = 6.0  # seconds a walk may take (a native table of hundreds of rows answers slowly)
TEXT = {"AXStaticText", "AXTextArea", "AXTextField", "AXHeading", "AXLink"}
FIELDS = {"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"}


@dataclass
class Node:
    role: str
    label: str = ""
    value: str = ""
    frame: tuple[float, float, float, float] | None = None  # x, y, width, height in screen points
    enabled: bool = True
    focused: bool = False
    depth: int = 0
    element: Any = field(default=None, repr=False, compare=False)

    @property
    def center(self) -> tuple[float, float] | None:
        if not self.frame or self.frame[2] <= 0 or self.frame[3] <= 0:
            return None
        return self.frame[0] + self.frame[2] / 2, self.frame[1] + self.frame[3] / 2


# ---------------------------------------------------------------- pure helpers (tested without macOS)

def _one_line(text: str, limit: int = 80) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def listed(node: Node) -> bool:
    """Worth a line in the list: something to act on, or text that says something."""
    if node.role not in CONTROLS:
        return False
    return bool(node.label or node.value) or node.role not in NEEDS_LABEL


def visible(node: Node, window: tuple[float, float, float, float] | None) -> bool:
    """On screen inside its window: only those can be clicked."""
    if node.center is None:
        return False
    if window is None:
        return True
    x, y = node.center
    return window[0] <= x <= window[0] + window[2] and window[1] <= y <= window[1] + window[3]


def describe(number: int, node: Node) -> str:
    parts = [f"[{number}] {node.role.removeprefix('AX')}"]
    if node.label:
        parts.append(f"« {_one_line(node.label)} »")
    if node.value and node.value != node.label:
        parts.append(f"= {_one_line(node.value, 60)}")
    if node.focused and node.role in FIELDS:
        parts.append("(curseur ici)")
    if not node.enabled:
        parts.append("(désactivé)")
    return " ".join(parts)


def matches(node: Node, query: str) -> bool:
    words = query.lower().split()
    hay = f"{node.role.removeprefix('AX')} {node.label} {node.value}".lower()
    return all(w in hay for w in words)


def select(nodes: list[Node], window: tuple[float, float, float, float] | None, query: str = "",
           limit: int = MAX_LISTED) -> tuple[list[Node], int]:
    """The elements to show, in reading order, and how many were left out by the limit.
    Without a query only what can be acted on is listed; plain text and images come when asked for by name."""
    kept = [n for n in nodes if listed(n) and visible(n, window)
            and (matches(n, query) if query else n.role not in READ_ONLY)]
    return kept[:limit], max(0, len(kept) - limit)


def text_of(nodes: list[Node]) -> str:
    """Every piece of text of a window, in reading order, without the repeats a tree produces
    (a link and the static text inside it carry the same words)."""
    lines: list[str] = []
    for n in nodes:
        if n.role not in TEXT:
            continue
        piece = (n.value if n.role in FIELDS else n.label or n.value).strip()
        if piece and (not lines or lines[-1] != piece):
            lines.append(piece)
    return "\n".join(lines)


def excerpt(text: str, limit: int, from_end: bool) -> str:
    if len(text) <= limit:
        return text
    return ("[…début coupé…]\n" + text[-limit:]) if from_end else (text[:limit] + "\n[…suite coupée…]")


def menu_path(path: str) -> list[str]:
    return [p.strip() for p in path.replace("→", ">").replace("›", ">").split(">") if p.strip()]


def same_title(a: str, b: str) -> bool:
    """Menu titles as people write them: case, the ellipsis and its three-dot spelling do not matter."""
    def clean(s: str) -> str:
        return s.replace("...", "…").rstrip("… ").strip().lower()
    return clean(a) == clean(b)


# ---------------------------------------------------------------- reading the tree (macOS)

_first_asked: dict[int, float] = {}  # process id → when its accessibility tree was first asked for

def _text(value: Any) -> str:
    """Text and numbers as text (a checked box reads « 1 »); anything else (errors, elements, lists) as nothing."""
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value) if isinstance(value, (str, int, float)) else ""


def _point(value: Any, kind: Any) -> tuple[float, float] | None:
    if value is None or isinstance(value, (str, int, float, bool)):
        return None
    try:
        ok, v = AS.AXValueGetValue(value, kind, None)
    except Exception:
        return None
    if not ok:
        return None
    return (v.x, v.y) if hasattr(v, "x") else (v.width, v.height)


def attribute(element: Any, name: str) -> Any:
    err, value = AS.AXUIElementCopyAttributeValue(element, name, None)
    return None if err else value


def _children(value: Any) -> list:
    if value is None or isinstance(value, (str, int, float, bool)):
        return []
    try:
        return list(value)
    except TypeError:  # an AXValue holding an error instead of a list
        return []


def read(element: Any, depth: int = 0) -> tuple[Node, list] | None:
    """One element and its children, in a single round trip to the application."""
    err, v = AS.AXUIElementCopyMultipleAttributeValues(element, ATTRIBUTES, 0, None)
    if err or v is None:
        return None
    role, _subrole, title, description, value, placeholder, position, size, enabled, focused, kids = v
    if not isinstance(role, str):
        return None
    origin, extent = _point(position, AS.kAXValueCGPointType), _point(size, AS.kAXValueCGSizeType)
    text = _text(value)
    holds_value = role in FIELDS or isinstance(value, (bool, int, float))  # a field's content, a box's state, a slider's level
    node = Node(
        role=str(role),
        label=_text(title) or _text(description) or ("" if holds_value else text) or _text(placeholder),
        value=text if holds_value else "",
        frame=(*origin, *extent) if origin and extent else None,
        enabled=enabled is not False,
        focused=focused is True,
        depth=depth,
        element=element,
    )
    return node, _children(kids)


def walk(root: Any, limit: int = MAX_NODES, budget: float = BUDGET) -> list[Node]:
    """Every element under `root`, depth first: the order a person reads the window in."""
    nodes: list[Node] = []
    stack = [(root, 0)]
    deadline = time.monotonic() + budget
    while stack and len(nodes) < limit and time.monotonic() < deadline:
        element, depth = stack.pop()
        got = read(element, depth)
        if got is None:
            continue
        node, kids = got
        nodes.append(node)
        stack.extend((k, depth + 1) for k in reversed(kids))
    return nodes


def _running(name: str = ""):
    """The application called `name` (any spelling of its visible name), or the frontmost one."""
    workspace = NSWorkspace.sharedWorkspace()
    if not name:
        return workspace.frontmostApplication()
    wanted = name.lower().removesuffix(".app")
    apps = [a for a in workspace.runningApplications() if a.localizedName()]
    for test in (lambda n: n == wanted, lambda n: wanted in n):
        for app in apps:
            if test(str(app.localizedName()).lower()):
                return app
    return None


def front_app(name: str = "") -> tuple[str, Any]:
    """The application's name and accessibility element, its tree switched on (Electron, Chromium)."""
    app = _running(name)
    if app is None:
        raise LookupError(f"Aucune application ouverte ne s'appelle « {name} »." if name else "Aucune application au premier plan.")
    element = AS.AXUIElementCreateApplication(app.processIdentifier())
    AS.AXUIElementSetMessagingTimeout(element, TIMEOUT)
    for switch in ("AXManualAccessibility", "AXEnhancedUserInterface"):
        AS.AXUIElementSetAttributeValue(element, switch, True)  # Electron takes the first; native applications need neither
    # Chrome refuses both and still builds its tree on the first question, so every application gets the moment once.
    _first_asked.setdefault(app.processIdentifier(), time.monotonic())
    return str(app.localizedName()), element


def settle_delay(first_asked: float | None, now: float, settle: float = SETTLE) -> float:
    """How long to wait before reading an application whose tree was first asked for at `first_asked`."""
    return 0.0 if first_asked is None else max(0.0, settle - (now - first_asked))


def walk_window(window: Any) -> list[Node]:
    """The window's elements. A Chromium or Electron window builds its tree when first asked and needs about
    two seconds for it (measured: 16 elements at once, the page's own after 1.5 s): wait them out, once."""
    _err, pid = AS.AXUIElementGetPid(window, None)
    wait = settle_delay(_first_asked.get(pid), time.monotonic())
    if wait:
        time.sleep(wait)
    return walk(window)


def is_front(name: str) -> bool:
    app = _running(name)
    return bool(app is not None and app.isActive())


def frame_of(element: Any) -> tuple[float, float, float, float] | None:
    origin = _point(attribute(element, "AXPosition"), AS.kAXValueCGPointType)
    extent = _point(attribute(element, "AXSize"), AS.kAXValueCGSizeType)
    return (*origin, *extent) if origin and extent else None


def window_of(app: Any, title: str = "") -> Any:
    """The application's front window, or the one whose title contains `title`."""
    if title:
        for w in _children(attribute(app, "AXWindows")):
            if title.lower() in _text(attribute(w, "AXTitle")).lower():
                return w
        return None
    return attribute(app, "AXFocusedWindow") or attribute(app, "AXMainWindow") or next(iter(_children(attribute(app, "AXWindows"))), None)


def front_window_frame() -> tuple[float, float, float, float] | None:
    """Where the window the owner is looking at sits, to choose which screen to capture."""
    if not AVAILABLE:
        return None
    try:
        _name, app = front_app()
        window = window_of(app)
        return frame_of(window) if window is not None else None
    except Exception:
        return None


def raise_window(app: Any, title: str) -> str | None:
    """Bring the window whose title contains `title` in front of the application's others; its full title."""
    window = window_of(app, title)
    if window is None:
        return None
    AS.AXUIElementPerformAction(window, "AXRaise")
    AS.AXUIElementSetAttributeValue(window, "AXMain", True)
    return _text(attribute(window, "AXTitle"))


def press(element: Any) -> bool:
    return AS.AXUIElementPerformAction(element, "AXPress") == 0


def reveal(element: Any) -> None:
    """Scroll the element into view when its application knows how (lists, web content)."""
    AS.AXUIElementPerformAction(element, "AXScrollToVisible")


def element_at(x: float, y: float) -> Node | None:
    """What is under a point of the screen, as the application names it."""
    err, element = AS.AXUIElementCopyElementAtPosition(AS.AXUIElementCreateSystemWide(), float(x), float(y), None)
    if err or element is None:
        return None
    got = read(element)
    return got[0] if got else None


def _menu_items(holder: Any) -> list:
    """The items inside a menu bar item or a submenu item: each holds one AXMenu, whose children they are."""
    kids = _children(attribute(holder, "AXChildren"))
    if len(kids) == 1 and attribute(kids[0], "AXRole") == "AXMenu":
        return _children(attribute(kids[0], "AXChildren"))
    return []


def choose_menu(app: Any, path: list[str]) -> tuple[str, list[str]]:
    """Follow a menu path and press its last item. Returns what happened — "done", "submenu" (the path
    stops on a menu: nothing is pressed, so nothing is left open on screen), "disabled" or "missing" —
    and the titles available where it stopped."""
    level = attribute(app, "AXMenuBar")
    if level is None:
        return "missing", []
    titles: list[str] = []
    for i, wanted in enumerate(path):
        items = _menu_items(level) if i else _children(attribute(level, "AXChildren"))
        titles = [t for t in (_text(attribute(it, "AXTitle")) for it in items) if t]
        found = next((it for it in items if same_title(_text(attribute(it, "AXTitle")), wanted)), None)
        if found is None:
            return "missing", titles
        level = found
    inside = _menu_items(level)
    if inside or not path:
        return "submenu", [t for t in (_text(attribute(it, "AXTitle")) for it in inside) if t] or titles
    if attribute(level, "AXEnabled") is False:
        return "disabled", titles
    return ("done" if press(level) else "missing"), titles
