"""Extensions: any MCP server, an agent of the owner's own, or a Claude Code plugin, plugged in from the settings page.

Each one becomes a specialist the brain can delegate to (`ext_<name>`), and that specialist carries its own
server: the engine starts the server when the specialist starts and stops it when the specialist is done.
Nothing of an extension runs with the conversation, and its tools never weigh on the conversation's context.
Measured on a stand-in (2026-11): the server is up 0.6 s after the delegation and gone as soon as it ends.

An extension is kept whole in the database, encrypted: its command or address can carry a key as well as
its environment and headers do.

A plugin is a folder (`.claude-plugin/plugin.json`, with skills, commands, agents, hooks and MCP servers). Measured
on a test plugin (2026-11, engine 2.1.306) in a session isolated as the brain's is:
- the engine loads it (`plugins`) and names what it holds `<plugin>:<name>`;
- its skills and commands are only offered through the Skill tool, which the conversation does not have; given to
  the specialist (`AgentDefinition.skills`) they are read by the specialist alone, when it starts;
- its MCP servers are not started by a strict session: the specialist carries them, like any other extension's;
- its agents join the brain's specialists as they are (one line each in the conversation);
- its hooks would run at every session start, turn and tool call, used or not, and their output enters the
  conversation: they are switched off (`disableAllHooks` leaves the brain's own hooks working).
"""

import asyncio
import json
import logging
import os
import re
import shlex
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from claude_agent_sdk import AgentDefinition, ClaudeAgentOptions, ClaudeSDKClient, SystemMessage

from . import settings_store, vault
from .config import DATA, settings

log = logging.getLogger("jarvis.extensions")

# a program on this machine | a remote MCP server | a specialist with no server | a Claude Code plugin folder
KINDS = ("stdio", "http", "agent", "plugin")
RESERVED = {"jarvis", "desktop", "playwright"}  # the assistant's own servers
PROBE_EVERY, PROBE_FOR = 0.5, 30.0  # seconds: how a server being tried is watched until it is up, and for how long
NO_HOOKS = json.dumps({"disableAllHooks": True})  # the engine's settings while a plugin is loaded
# Where the session that tries a plugin is pointed: the engine only says what it loaded when a turn starts, and
# that turn must ask no model anything.
NOWHERE = {"ANTHROPIC_BASE_URL": "http://127.0.0.1:9", "ANTHROPIC_AUTH_TOKEN": "none", "ANTHROPIC_API_KEY": "",
           "CLAUDE_CODE_MAX_RETRIES": "0", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}


@dataclass
class Extension:
    name: str  # what the engine calls it: the server's name, and `ext_<name>` its specialist
    label: str  # what the owner calls it
    description: str  # when to use it: what the brain reads to decide to delegate
    kind: str = "stdio"
    instructions: str = ""  # how to work with it, for the specialist
    command: str = ""  # stdio: the whole command line
    url: str = ""  # http
    path: str = ""  # plugin: its folder
    secrets: dict[str, str] = field(default_factory=dict)  # stdio: its environment; http: its headers; plugin: its servers' variables
    model: str = ""  # empty: the model that drives the browser and the Mac
    enabled: bool = True


def slug(label: str) -> str:
    plain = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", plain).strip("_")[:40]


def _table():
    db = settings_store._db
    db.execute("CREATE TABLE IF NOT EXISTS extensions (name TEXT PRIMARY KEY, body BLOB NOT NULL, updated_at TEXT NOT NULL)")
    return db


def everything() -> list[Extension]:
    rows = _table().execute("SELECT body FROM extensions").fetchall()
    return sorted((Extension(**json.loads(vault.decrypt(body))) for (body,) in rows), key=lambda e: e.label.lower())


def get(name: str) -> Extension | None:
    return next((e for e in everything() if e.name == name), None)


def refusal(ext: Extension) -> str | None:
    """Why this extension cannot work as it is written, in the owner's words; None when it can."""
    if not ext.label.strip() or not ext.name:
        return "Donnez-lui un nom (lettres ou chiffres)."
    if ext.name in RESERVED:
        return f"« {ext.name} » est réservé à l'assistant : choisissez un autre nom."
    if not ext.description.strip():
        return "Dites quand s'en servir : c'est ce qui lui permet de savoir à qui confier une demande."
    if ext.kind not in KINDS:
        return f"Type inconnu : {ext.kind}."
    if ext.kind == "stdio":
        try:
            if not shlex.split(ext.command):
                return "Indiquez la commande qui lance le serveur."
        except ValueError:
            return "La commande est mal formée : un guillemet n'est pas refermé."
    if ext.kind == "http" and not re.match(r"https?://\S+$", ext.url.strip()):
        return "L'adresse doit commencer par http:// ou https://."
    if ext.kind == "plugin":
        try:
            plugin_contents(ext.path)
        except ValueError as e:
            return str(e)
    return None


def save(ext: Extension) -> str | None:
    """Save it (a key left empty keeps the one already saved); the reason when it is refused. Left unnamed, it is
    named after its label, and a plugin after what its manifest says."""
    if ext.kind == "plugin" and not (ext.label.strip() and ext.description.strip()):
        try:
            found = plugin_contents(ext.path)
        except ValueError as e:
            return str(e)
        ext.label, ext.description = ext.label.strip() or found["plugin"], ext.description.strip() or found["about"]
    ext.name = ext.name or slug(ext.label)
    if why := refusal(ext):
        return why
    known = get(ext.name)
    ext.secrets = {k.strip(): v or (known.secrets.get(k.strip(), "") if known else "") for k, v in ext.secrets.items() if k.strip()}
    db = _table()
    db.execute("INSERT INTO extensions (name, body, updated_at) VALUES (?, ?, ?) "
               "ON CONFLICT(name) DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at",
               (ext.name, vault.encrypt(json.dumps(asdict(ext))), datetime.now(UTC).isoformat()))
    db.commit()
    return None


def delete(name: str) -> None:
    db = _table()
    db.execute("DELETE FROM extensions WHERE name = ?", (name,))
    db.commit()


def _hint(value: str) -> str:
    return f"{value[:4]}…{value[-4:]}" if len(value) > 14 else "••••"


def public(ext: Extension) -> dict:
    """What the settings page is shown: which keys exist, never their value; for a plugin, what its folder brings."""
    shown = {**asdict(ext), "secrets": {k: _hint(v) for k, v in ext.secrets.items()}, "specialist": f"ext_{ext.name}"}
    if ext.kind == "plugin":
        try:
            found = plugin_contents(ext.path)
            shown["provides"] = {**{k: found[k] for k in ("plugin", "version", "skills", "commands", "agents", "hooks", "words")},
                                 "servers": sorted(found["servers"])}
        except ValueError as e:
            shown["broken"] = str(e)
    return shown


# ---- a plugin's folder

def _file(root: Path, where) -> dict:
    """A piece of a plugin written in its manifest (a dict) or in a file of its folder; nothing when it cannot be read."""
    if isinstance(where, dict):
        return where
    try:
        found = json.loads((root / where).read_text())
    except (OSError, ValueError, TypeError):
        return {}
    return found if isinstance(found, dict) else {}


def _words(file: Path) -> int:
    """How many words a skill or a command tells the model (its heading apart)."""
    return len(re.sub(r"\A---\n.*?\n---", "", file.read_text(errors="ignore"), flags=re.S).split())


def plugin_contents(path: str) -> dict:
    """What a plugin's folder brings, read where Claude Code looks by default. Raises ValueError with the reason, in
    the owner's words, when the folder is not a plugin."""
    root = Path(path.strip()).expanduser()
    if not path.strip():
        raise ValueError("Indiquez le dossier du plugin.")
    if not root.is_dir():
        raise ValueError(f"Ce dossier n'existe pas : {root}.")
    if not (root / ".claude-plugin" / "plugin.json").is_file():
        raise ValueError("Ce dossier n'est pas un plugin : il n'a pas de fichier .claude-plugin/plugin.json.")
    try:
        manifest = json.loads((root / ".claude-plugin" / "plugin.json").read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"Le fichier .claude-plugin/plugin.json est illisible : {e}.") from None
    if not isinstance(manifest, dict) or not str(manifest.get("name") or "").strip():
        raise ValueError("Le fichier .claude-plugin/plugin.json ne donne pas le nom du plugin.")
    # a skill goes by its folder's name: the one the engine lists it under, whatever name it declares
    skills = {f.parent.name: _words(f) for f in root.glob("skills/*/SKILL.md")}
    commands = {f.stem: _words(f) for f in root.glob("commands/*.md")}
    hooks = [h.get("hooks", h) for h in (_file(root, "hooks/hooks.json"), _file(root, manifest.get("hooks")))]
    servers = _file(root, manifest.get("mcpServers") or ".mcp.json")
    return {
        "plugin": str(manifest["name"]).strip(), "version": str(manifest.get("version") or ""), "about": str(manifest.get("description") or ""),
        "root": str(root.resolve()),
        "skills": sorted(skills), "commands": sorted(commands),
        "agents": sorted(f.stem for f in root.glob("agents/*.md")),
        "hooks": sorted({event for events in hooks if isinstance(events, dict) for event in events}),
        "servers": {name: config for name, config in servers.get("mcpServers", servers).items() if isinstance(config, dict)},
        "words": sum(skills.values()) + sum(commands.values()),  # what its specialist reads each time it starts
    }


def _plugin_servers(ext: Extension, found: dict) -> dict[str, dict]:
    """A plugin's MCP servers as its specialist carries them: named as Claude Code names them (the plugin's skills
    find their tools under the same names), their `${…}` filled in from the folder and from the keys kept in the database."""
    data = DATA / "plugins" / ext.name
    known = {**os.environ, "CLAUDE_PLUGIN_ROOT": found["root"], "CLAUDE_PLUGIN_DATA": str(data), **ext.secrets}
    if "CLAUDE_PLUGIN_DATA" in json.dumps(found["servers"]):
        data.mkdir(parents=True, exist_ok=True)

    def fill(value):
        if isinstance(value, str):
            return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}", lambda m: known.get(m[1], m[2] or ""), value)
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        return [fill(v) for v in value] if isinstance(value, list) else value

    servers = {}
    for name, config in fill(found["servers"]).items():
        if "command" in config:
            config = {"type": "stdio", "command": config["command"], "args": config.get("args") or [],
                      "env": {"CLAUDE_PLUGIN_ROOT": found["root"], **ext.secrets, **(config.get("env") or {})}}
        elif "url" not in config:
            continue
        servers[re.sub(r"[^A-Za-z0-9_-]", "_", f"plugin_{found['plugin']}_{name}")] = config
    return servers


# ---- what the engine is given

def server_config(ext: Extension) -> dict | None:
    if ext.kind == "stdio":
        command, *args = shlex.split(ext.command)
        return {"type": "stdio", "command": command, "args": args, "env": dict(ext.secrets)}
    if ext.kind == "http":
        return {"type": "http", "url": ext.url.strip(), "headers": dict(ext.secrets)}
    return None


def _servers(ext: Extension) -> dict[str, dict]:
    """The MCP servers its specialist carries, by the name the engine knows each under."""
    if ext.kind == "plugin":
        return _plugin_servers(ext, plugin_contents(ext.path))
    return {ext.name: server} if (server := server_config(ext)) else {}


def specialist(ext: Extension, local: str = "") -> AgentDefinition:
    """The specialist that works with this extension. `local`: the local model's name when it is the brain."""
    found = plugin_contents(ext.path) if ext.kind == "plugin" else None
    servers = _plugin_servers(ext, found) if found else _servers(ext)
    skills = [f"{found['plugin']}:{name}" for name in [*found["skills"], *found["commands"]]] if found else []
    with_it = (f"Tu disposes des outils de ce service ({', '.join(f'mcp__{name}__*' for name in servers)}) : sers-t'en pour répondre "
               "à la demande. " if servers else "")
    knowing = "Les savoir-faire de ce plugin te sont donnés avec la demande : suis celui qui lui correspond. " if skills else ""
    own = ["Read", "Write", "Edit", "Glob", "Grep", "WebFetch", *([] if local else ["WebSearch"])]
    return AgentDefinition(
        description=f"{ext.label} : {ext.description.strip()}",
        prompt=(f"Tu es le spécialiste « {ext.label} » de l'assistant personnel de son propriétaire. Réponds dans la langue de la "
                f"demande. {with_it}{knowing}Rends compte de ce que tu as fait et constaté, sans fioritures ; ne devine jamais un "
                "résultat. Avant toute action irréversible (envoyer, supprimer, payer, publier), arrête-toi et demande confirmation, "
                f"sauf si la demande l'ordonne expressément. {ext.instructions.strip()}").strip(),
        tools=[*(f"mcp__{name}" for name in servers), *(["Read", "WebFetch"] if servers and not found else own)],
        model=local or ext.model or settings.model_navigator,
        skills=skills or None,  # read by the specialist when it starts, never by the conversation
        mcpServers=[{name: server} for name, server in servers.items()] or None,  # started with the specialist, stopped with it
        background=False,
        effort="medium",
    )


def _active() -> list[Extension]:
    """The extensions switched on, without a plugin whose folder is no longer one (the page says which, and why)."""
    active = []
    for ext in everything():
        if ext.enabled and ext.kind == "plugin" and (why := refusal(ext)):
            log.warning("plugin %s left out: %s", ext.name, why)
        elif ext.enabled:
            active.append(ext)
    return active


def specialists(local: str = "") -> dict[str, AgentDefinition]:
    return {f"ext_{e.name}": specialist(e, local) for e in _active()}


def allowed_tools() -> list[str]:
    return [f"mcp__{name}" for e in _active() for name in _servers(e)]


def plugins() -> dict:
    """The options the brain's session takes for the owner's plugins; none without a plugin. The engine loads each
    folder, which makes its skills known to its specialist and adds its agents to the brain's; its hooks never run."""
    folders = [plugin_contents(e.path)["root"] for e in _active() if e.kind == "plugin"]
    return {"plugins": [{"type": "local", "path": folder} for folder in folders], "settings": NO_HOOKS} if folders else {}


# ---- trying one

def _verdict(status: dict, server: str = "Le serveur") -> tuple[bool, str]:
    if status.get("status") == "connected":
        tools = [t["name"] for t in status.get("tools") or []]
        shown = ", ".join(tools[:6]) + ("…" if len(tools) > 6 else "")
        return True, f"{server} démarre : {_count(len(tools), 'outil')}" + (f" ({shown})." if tools else ".")
    if status.get("status") == "needs-auth":
        return False, f"{server} répond mais demande une identification : ajoutez sa clé."
    return False, f"{server} n'a pas démarré : {status.get('error') or status.get('status') or 'aucune réponse en 30 s'}."[:300]


def _count(n: int, word: str, names: list[str] | None = None) -> str:
    return f"{n} {word}{'s' if n > 1 else ''}" + (f" ({', '.join(names)})" if names else "")


async def _loaded(client: ClaudeSDKClient, found: dict) -> tuple[bool, str]:
    """What the engine itself says of the plugin it was given: the first message of a turn lists what was loaded and
    what was refused. The turn goes nowhere (NOWHERE) and is dropped as soon as that message is read."""
    init: dict = {}
    await client.query("essai")
    async for message in client.receive_messages():
        if isinstance(message, SystemMessage) and message.subtype == "init":
            init = message.data
            break
    if errors := init.get("plugin_errors"):
        why = " ; ".join(e.get("message", e.get("type", "")) for e in errors).replace(found["root"] + "/", "")
        return False, f"Le moteur ne charge pas ce plugin : {why[:300].rstrip('. ')}."
    if not any(p.get("name") == found["plugin"] for p in init.get("plugins") or []):
        return False, "Le moteur ne charge pas ce plugin, sans dire pourquoi."
    mine = len(found["plugin"]) + 1
    skills, agents = ([n[mine:] for n in init.get(key) or [] if n.startswith(f"{found['plugin']}:")] for key in ("skills", "agents"))
    commands = [n[mine:] for n in init.get("slash_commands") or [] if n.startswith(f"{found['plugin']}:") and n[mine:] not in skills]
    brought = [_count(len(names), word, names) for names, word in ((skills, "skill"), (commands, "commande"), (agents, "agent")) if names]
    said = "Le plugin se charge : " + (", ".join(brought) if brought else "ni skill, ni commande, ni agent") + "."
    if elsewhere := sorted({*skills, *commands} - {*found["skills"], *found["commands"]}):
        said += f" Rangé hors des dossiers habituels, le spécialiste ne le reçoit pas : {', '.join(elsewhere)}."
    if found["hooks"]:
        said += f" Ses hooks ({', '.join(found['hooks'])}) ne sont pas exécutés."
    return True, said


async def probe(ext: Extension) -> dict:
    """Start the extension's servers alone, without any model, and say whether they come up and with which tools.
    A plugin is loaded by the engine too, which says what it found in it, or why it does not load."""
    if ext.kind == "plugin" and (why := refusal(ext)):
        return {"ok": False, "detail": why}
    found = plugin_contents(ext.path) if ext.kind == "plugin" else None
    servers = _plugin_servers(ext, found) if found else _servers(ext)
    if not servers and not found:
        return {"ok": True, "detail": "Un agent seul n'a pas de serveur à essayer : il est prêt."}
    plugin = {"plugins": [{"type": "local", "path": found["root"]}], "settings": NO_HOOKS, "env": NOWHERE} if found else {}
    client = ClaudeSDKClient(ClaudeAgentOptions(mcp_servers=servers, strict_mcp_config=True, setting_sources=[], tools=[],
                                                permission_mode="dontAsk", stderr=lambda _line: None, **plugin))
    statuses: dict[str, dict] = {}
    said: list[tuple[bool, str]] = []
    try:
        await client.connect()
        for _ in range(int(PROBE_FOR / (PROBE_EVERY or 0.5))):
            statuses = {s["name"]: s for s in (await client.get_mcp_status())["mcpServers"] if s["name"] in servers}
            if all(statuses.get(name, {}).get("status") not in (None, "pending") for name in servers):
                break
            await asyncio.sleep(PROBE_EVERY)
        if found:
            said.append(await asyncio.wait_for(_loaded(client, found), PROBE_FOR))
    except Exception as e:
        return {"ok": False, "detail": f"{type(e).__name__}: {e}"[:300]}
    finally:
        await client.disconnect()
    short = len(f"plugin_{found['plugin']}_") if found else 0
    said += [_verdict(statuses.get(name, {}), f"Son serveur {name[short:]}" if found else "Le serveur") for name in servers]
    return {"ok": all(ok for ok, _ in said), "detail": " ".join(sentence for _, sentence in said)}
