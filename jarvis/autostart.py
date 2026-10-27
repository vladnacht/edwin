"""Start Edwin at login: a macOS LaunchAgent that runs `python -m jarvis serve --no-browser`.

`edwin install` writes ~/Library/LaunchAgents/com.edwin.assistant.plist and loads it; `edwin uninstall`
removes it. The « Lancer Edwin à l'ouverture de session » switch on the page calls the same functions.

launchd runs the uv environment's interpreter directly, so macOS attributes the permissions (screen
recording, accessibility, microphone, full disk access) to that Python binary, not to the application
that used to launch the assistant (Terminal, Claude): see permissions.responsible_app and the README.
"""

import os
import plistlib
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from .paths import DATA, ROOT

LABEL = "com.edwin.assistant"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOGS = DATA / "logs"
ENV_FLAG = "EDWIN_LAUNCHD"  # in the agent's environment, inherited by the server, its worker and the permission probes


def available() -> bool:
    return sys.platform == "darwin"


def under_launchd() -> bool:
    """True in a process the LaunchAgent started (the server, its worker and their probes)."""
    return os.environ.get(ENV_FLAG) == "1"


def python() -> str:
    """The uv environment's interpreter (.venv/bin/python): launchd must run this one, not the system
    Python, so that the project's packages are found."""
    return sys.executable


def binary() -> str:
    """The real executable behind the interpreter: the name macOS shows in its permission lists."""
    return os.path.realpath(python())


def port_in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _service() -> str:
    return f"{_domain()}/{LABEL}"


def _path() -> str:
    """launchd starts with a bare PATH: add where node (Playwright), uv and Homebrew tools (imsg) live."""
    dirs = [str(Path(python()).parent)]
    for exe in ("node", "uv", "brew", "imsg"):
        found = shutil.which(exe)
        if found:
            dirs.append(str(Path(found).parent))
    dirs += ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    return ":".join(dict.fromkeys(dirs))


def definition() -> dict:
    return {
        "Label": LABEL,
        "ProgramArguments": [python(), "-m", "jarvis", "serve", "--no-browser"],
        "WorkingDirectory": str(ROOT),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},  # back after a crash, not after a deliberate exit
        "ThrottleInterval": 30,
        "ProcessType": "Interactive",
        "StandardOutPath": str(LOGS / "launchd.out.log"),
        "StandardErrorPath": str(LOGS / "launchd.err.log"),
        "EnvironmentVariables": {
            "PATH": _path(),
            ENV_FLAG: "1",
            "LANG": os.environ.get("LANG") or "en_US.UTF-8",
            "PYTHONUNBUFFERED": "1",
        },
    }


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=30)


def loaded() -> bool:
    return available() and _launchctl("print", _service()).returncode == 0


def status() -> dict:
    return {"available": available(), "installed": PLIST.exists(), "loaded": loaded(), "launchd": under_launchd(),
            "plist": str(PLIST), "python": python(), "binary": binary()}


def install() -> str:
    """Write the LaunchAgent and load it (which starts it). Returns a one-line summary."""
    if not available():
        raise RuntimeError("Le démarrage automatique n'existe que sur macOS.")
    LOGS.mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with PLIST.open("wb") as f:
        plistlib.dump(definition(), f, sort_keys=False)
    if under_launchd():  # from the page of the instance launchd runs: the definition is refreshed, nothing to restart
        return "Déjà actif : Edwin tourne sous launchd et se relancera à l'ouverture de session."
    if loaded():
        _launchctl("bootout", _service())  # reload with the fresh definition
    _launchctl("enable", _service())  # undo an earlier `launchctl disable`
    r = _launchctl("bootstrap", _domain(), str(PLIST))
    if r.returncode != 0:
        raise RuntimeError(f"launchctl bootstrap a échoué : {(r.stderr or r.stdout).strip() or r.returncode}")
    return "Installé : Edwin se lance maintenant et à chaque ouverture de session."


def uninstall() -> str:
    """Remove the LaunchAgent. From the instance launchd runs, the server keeps going until it is stopped."""
    existed = PLIST.exists()
    PLIST.unlink(missing_ok=True)
    if under_launchd():
        return "Retiré : Edwin ne se lancera plus à l'ouverture de session ; l'instance en cours continue."
    if loaded():
        _launchctl("bootout", _service())
    return "Retiré : Edwin ne se lancera plus à l'ouverture de session." if existed else "Aucun démarrage automatique n'était installé."
