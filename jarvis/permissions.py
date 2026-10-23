"""System permissions the assistant depends on, per operating system: checked for real, requested
from the right process, and each one knows which settings pane to open.

On macOS, permissions belong to the application that launches the assistant (Claude's terminal
panel → « Claude », the Terminal app → « Terminal »), so the probes must run from that process tree.
Started by launchd (`edwin install`), there is no application above the assistant: macOS then
attributes the permissions to the Python binary itself, and what was granted to Terminal or Claude
does not carry over (see responsible_app / responsible_binary).
"""

import os
import platform
import subprocess
import sys

SYSTEM = platform.system()  # Darwin | Windows | Linux

# ------------------------------------------------------------------ macOS probes

MAC_PANES = {
    "fulldisk": "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles",
    "messages": "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation",
    "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "automation": "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation",
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
}


def _mac_screen_recording(request: bool) -> bool:
    import Quartz

    if request and not Quartz.CGPreflightScreenCaptureAccess():
        Quartz.CGRequestScreenCaptureAccess()  # shows the system prompt / adds the app to the list
    return bool(Quartz.CGPreflightScreenCaptureAccess())


def _mac_accessibility(request: bool) -> bool:
    import objc
    from Foundation import NSDictionary

    bundle = objc.loadBundle("HIServices", globals(),
                             bundle_path="/System/Library/Frameworks/ApplicationServices.framework/Frameworks/HIServices.framework")
    functions: dict = {}
    objc.loadBundleFunctions(bundle, functions, [("AXIsProcessTrustedWithOptions", b"Z@")])
    options = NSDictionary.dictionaryWithObject_forKey_(bool(request), "AXTrustedCheckOptionPrompt")
    return bool(functions["AXIsProcessTrustedWithOptions"](options))


def _mac_full_disk() -> tuple[bool, str]:
    """Reading the Messages database is the real test: macOS blocks it without Full Disk Access."""
    import sqlite3
    from pathlib import Path

    db = Path.home() / "Library" / "Messages" / "chat.db"
    if not db.exists():
        return False, "Messages n'est pas configuré sur ce Mac"
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        con.execute("select count(*) from message").fetchone()
        con.close()
        return True, "base Messages lisible"
    except Exception:
        return False, "requis pour lire vos iMessages"


def _mac_messages_automation(request: bool) -> tuple[bool, str]:
    """Apple Events to Messages.app (sending). Only probed on request, since the probe itself shows the prompt."""
    if not request:
        return True, "demandé au premier envoi"
    r = subprocess.run(["osascript", "-e", 'tell application "Messages" to return version'], capture_output=True, text=True, timeout=20)
    if r.returncode == 0:
        return True, "autorisé"
    return False, "refusé (-1743)" if "-1743" in r.stderr else r.stderr.strip()[-120:] or "refusé"


def _mac_automation() -> tuple[bool, str]:
    """Apple Events to System Events (menus, windows, later Messages). The first call shows the prompt."""
    r = subprocess.run(["osascript", "-e", 'tell application "System Events" to count processes'],
                       capture_output=True, text=True, timeout=20)
    if r.returncode == 0:
        return True, "autorisé"
    err = r.stderr.strip()
    return False, "refusé (-1743)" if "-1743" in err else err[-120:] or "refusé"


# ------------------------------------------------------------------ shared probes

def _microphone() -> tuple[bool, str]:
    """Not a system query: we listen for a third of a second. A denied microphone yields exact digital silence."""
    if QUICK:
        return True, "vérifié au démarrage de l'assistant"
    try:
        import numpy as np
        import sounddevice as sd

        audio = sd.rec(int(0.3 * 16000), samplerate=16000, channels=1, dtype="int16")
        sd.wait()
        peak = int(np.abs(audio).max())
    except Exception as e:
        return False, f"micro indisponible : {e}"[:120]
    return (peak > 0), ("signal reçu" if peak > 0 else "silence absolu : permission micro probablement refusée")


def _entry(id: str, label: str, ok: bool, detail: str, how: str = "", pane: str = "") -> dict:
    return {"id": id, "label": label, "ok": ok, "detail": detail, "how": how, "pane": pane}


# ------------------------------------------------------------------ per OS

def _status_mac(request: bool) -> list[dict]:
    out = []
    try:
        ok = _mac_screen_recording(request)
        out.append(_entry("screen", "Enregistrement de l'écran", ok,
                          "captures d'écran possibles" if ok else "requis pour que l'agent Ordinateur voie l'écran",
                          "Réglages Système → Confidentialité et sécurité → Enregistrement de l'écran : cochez l'application.", MAC_PANES["screen"]))
    except Exception as e:
        out.append(_entry("screen", "Enregistrement de l'écran", False, str(e)[:120], pane=MAC_PANES["screen"]))
    try:
        ok = _mac_accessibility(request)
        out.append(_entry("accessibility", "Accessibilité", ok,
                          "clavier et souris pilotables" if ok else "requis pour cliquer et taper dans les applications",
                          "Réglages Système → Confidentialité et sécurité → Accessibilité : cochez l'application (mot de passe demandé).", MAC_PANES["accessibility"]))
    except Exception as e:
        out.append(_entry("accessibility", "Accessibilité", False, str(e)[:120], pane=MAC_PANES["accessibility"]))
    ok, detail = _mac_automation()
    out.append(_entry("automation", "Automation (System Events)", ok, detail,
                      "Acceptez l'invite « souhaite contrôler System Events », ou cochez-la dans Automation.", MAC_PANES["automation"]))
    ok, detail = _microphone()
    out.append(_entry("microphone", "Microphone", ok, detail,
                      "Réglages Système → Confidentialité et sécurité → Microphone : cochez l'application.", MAC_PANES["microphone"]))
    ok, detail = _mac_full_disk()
    out.append(_entry("fulldisk", "Accès complet au disque (iMessage)", ok, detail,
                      "Réglages Système → Confidentialité et sécurité → Accès complet au disque : cochez l'application, puis relancez l'assistant.", MAC_PANES["fulldisk"]))
    ok, detail = _mac_messages_automation(request)
    out.append(_entry("messages", "Automation → Messages (iMessage)", ok, detail,
                      "Acceptez l'invite « souhaite contrôler Messages », ou cochez Messages sous Automation.", MAC_PANES["messages"]))
    return out


def _status_windows(request: bool) -> list[dict]:
    ok, detail = _microphone()
    return [
        _entry("microphone", "Microphone", ok, detail,
               "Paramètres → Confidentialité et sécurité → Microphone : autorisez les applications de bureau.", "ms-settings:privacy-microphone"),
        _entry("screen", "Capture d'écran", True, "aucune autorisation requise sous Windows"),
        _entry("input", "Clavier et souris", True, "aucune autorisation requise sous Windows"),
        _entry("hands", "Contrôle des applications", False,
               "le pilotage des applications natives n'est disponible que sur macOS pour l'instant ; le navigateur fonctionne",
               "À venir dans une prochaine version."),
    ]


def _status_linux(request: bool) -> list[dict]:
    ok, detail = _microphone()
    wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
    out = [_entry("microphone", "Microphone", ok, detail, "Vérifiez le périphérique d'entrée dans les réglages audio (PipeWire / PulseAudio).")]
    if wayland:
        out.append(_entry("screen", "Capture d'écran (Wayland)", False,
                          "sous Wayland la capture passe par le portail xdg-desktop-portal, qui demande l'accord à chaque fois",
                          "Installez xdg-desktop-portal pour votre bureau (GNOME/KDE) ; une session X11 évite la question."))
        out.append(_entry("input", "Clavier et souris (Wayland)", False,
                          "la simulation de saisie demande ydotool et l'appartenance au groupe « input »",
                          "sudo usermod -aG input $USER, puis reconnectez-vous."))
    else:
        out.append(_entry("screen", "Capture d'écran (X11)", True, "aucune autorisation requise"))
        out.append(_entry("input", "Clavier et souris (X11)", True, "aucune autorisation requise (xdotool)"))
    out.append(_entry("hands", "Contrôle des applications", False,
                      "le pilotage des applications natives n'est disponible que sur macOS pour l'instant ; le navigateur fonctionne",
                      "À venir dans une prochaine version."))
    return out


QUICK = False  # skip the microphone probe (it records for 0.3 s and can stall while the assistant holds the mic)


def status(request: bool = False) -> list[dict]:
    """Each permission with ok/detail/how/pane. `request` also triggers the system prompts (macOS)."""
    if SYSTEM == "Darwin":
        return _status_mac(request)
    if SYSTEM == "Windows":
        return _status_windows(request)
    return _status_linux(request)


def open_pane(permission_id: str) -> bool:
    """Open the settings pane for one permission (macOS / Windows deep links)."""
    pane = next((p["pane"] for p in status() if p["id"] == permission_id and p.get("pane")), "")
    if not pane:
        return False
    if SYSTEM == "Darwin":
        subprocess.Popen(["open", pane])
    elif SYSTEM == "Windows":
        os.startfile(pane)  # type: ignore[attr-defined]
    return True


def launched_by_launchd() -> bool:
    """launchd started the assistant (the LaunchAgent of `edwin install`): no application sits above it."""
    if os.environ.get("EDWIN_LAUNCHD") == "1":
        return True
    if SYSTEM != "Darwin":
        return False
    try:
        top = subprocess.run(["ps", "-o", "comm=", "-p", str(_top_ancestor())], capture_output=True, text=True).stdout
        return "python" in top.lower()
    except Exception:
        return False


def responsible_binary() -> str:
    """The executable macOS lists when launchd runs the assistant: the uv environment's real Python."""
    return os.path.realpath(sys.executable)


def reveal_binary() -> None:
    """Show that executable in the Finder, to drop it on a permission list (Full Disk Access has no prompt)."""
    if SYSTEM == "Darwin":
        subprocess.Popen(["open", "-R", responsible_binary()])


def responsible_app() -> str:
    """Best guess of the application the OS will list in its settings for these permissions."""
    if SYSTEM != "Darwin":
        return {"Windows": "Python / le Terminal", "Linux": "la session utilisateur"}.get(SYSTEM, "l'application")
    if launched_by_launchd():
        return "Python (launchd)"
    try:
        parent = subprocess.run(["ps", "-o", "comm=", "-p", str(_top_ancestor())], capture_output=True, text=True).stdout.strip()
    except Exception:
        parent = ""
    low = parent.lower()
    if "claude" in low:
        return "Claude"
    if "terminal" in low:
        return "Terminal"
    if "iterm" in low:
        return "iTerm"
    return parent.rsplit("/", 1)[-1] or "l'application qui lance l'assistant"


def _top_ancestor() -> int:
    pid = os.getpid()
    for _ in range(12):
        ppid = int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout.strip() or 1)
        comm = subprocess.run(["ps", "-o", "comm=", "-p", str(ppid)], capture_output=True, text=True).stdout.strip().lower()
        if ppid <= 1 or "launchd" in comm:
            return pid
        if any(k in comm for k in ("claude", "terminal", "iterm")):
            return ppid
        pid = ppid
    return pid


def main(argv: list[str]) -> None:
    global QUICK
    request = "--request" in argv
    QUICK = "--quick" in argv
    if "--json" in argv:  # for the web server, which runs the probes in a subprocess to stay light
        import json

        print(json.dumps({"os": SYSTEM, "app": responsible_app(), "binary": responsible_binary(),
                          "launchd": launched_by_launchd(), "permissions": status(request=request)}))
        return
    print(f"Système : {SYSTEM} — application à autoriser : {responsible_app()}"
          + (f" ({responsible_binary()})" if launched_by_launchd() else "") + "\n")
    for p in status(request=request):
        print(f"{'✅' if p['ok'] else '❌'} {p['label']}: {p['detail']}")
        if not p["ok"] and p.get("how"):
            print(f"   → {p['how']}")
    if request and SYSTEM == "Darwin":
        print("\nLes demandes ont été déclenchées : activez ce qui manque dans Réglages Système, puis relancez cette commande.")


if __name__ == "__main__":
    main(sys.argv[1:])
