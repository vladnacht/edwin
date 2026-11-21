"""Extensions: any MCP server, or an agent of the owner's own, plugged in from the settings page.

Each one becomes a specialist the brain can delegate to (`ext_<name>`), and that specialist carries its own
server: the engine starts the server when the specialist starts and stops it when the specialist is done.
Nothing of an extension runs with the conversation, and its tools never weigh on the conversation's context.
Measured on a stand-in (2026-11): the server is up 0.6 s after the delegation and gone as soon as it ends.

An extension is kept whole in the database, encrypted: its command or address can carry a key as well as
its environment and headers do.
"""

import asyncio
import json
import re
import shlex
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from claude_agent_sdk import AgentDefinition, ClaudeAgentOptions, ClaudeSDKClient

from . import settings_store, vault
from .config import settings

KINDS = ("stdio", "http", "agent")  # a program on this machine | a remote MCP server | a specialist with no server
RESERVED = {"jarvis", "desktop", "playwright"}  # the assistant's own servers
PROBE_EVERY, PROBE_FOR = 0.5, 30.0  # seconds: how a server being tried is watched until it is up, and for how long


@dataclass
class Extension:
    name: str  # what the engine calls it: the server's name, and `ext_<name>` its specialist
    label: str  # what the owner calls it
    description: str  # when to use it: what the brain reads to decide to delegate
    kind: str = "stdio"
    instructions: str = ""  # how to work with it, for the specialist
    command: str = ""  # stdio: the whole command line
    url: str = ""  # http
    secrets: dict[str, str] = field(default_factory=dict)  # stdio: its environment; http: its headers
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
    return None


def save(ext: Extension) -> str | None:
    """Save it (a key left empty keeps the one already saved); the reason when it is refused."""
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
    """What the settings page is shown: which keys exist, never their value."""
    return {**asdict(ext), "secrets": {k: _hint(v) for k, v in ext.secrets.items()}, "specialist": f"ext_{ext.name}"}


# ---- what the engine is given

def server_config(ext: Extension) -> dict | None:
    if ext.kind == "stdio":
        command, *args = shlex.split(ext.command)
        return {"type": "stdio", "command": command, "args": args, "env": dict(ext.secrets)}
    if ext.kind == "http":
        return {"type": "http", "url": ext.url.strip(), "headers": dict(ext.secrets)}
    return None


def specialist(ext: Extension, local: str = "") -> AgentDefinition:
    """The specialist that works with this extension. `local`: the local model's name when it is the brain."""
    server = server_config(ext)
    with_it = (f"Tu disposes des outils de ce service (mcp__{ext.name}__*) : sers-t'en pour répondre à la demande. " if server else "")
    own = ["Read", "Write", "Edit", "Glob", "Grep", "WebFetch", *([] if local else ["WebSearch"])]
    return AgentDefinition(
        description=f"{ext.label} : {ext.description.strip()}",
        prompt=(f"Tu es le spécialiste « {ext.label} » de l'assistant personnel de son propriétaire. Réponds dans la langue de la "
                f"demande. {with_it}Rends compte de ce que tu as fait et constaté, sans fioritures ; ne devine jamais un résultat. "
                "Avant toute action irréversible (envoyer, supprimer, payer, publier), arrête-toi et demande confirmation, sauf si "
                f"la demande l'ordonne expressément. {ext.instructions.strip()}").strip(),
        tools=[f"mcp__{ext.name}", "Read", "WebFetch"] if server else own,
        model=local or ext.model or settings.model_navigator,
        mcpServers=[{ext.name: server}] if server else None,  # started with the specialist, stopped with it
        background=False,
        effort="medium",
    )


def specialists(local: str = "") -> dict[str, AgentDefinition]:
    return {f"ext_{e.name}": specialist(e, local) for e in everything() if e.enabled}


def allowed_tools() -> list[str]:
    return [f"mcp__{e.name}" for e in everything() if e.enabled and e.kind != "agent"]


# ---- trying one

async def probe(ext: Extension) -> dict:
    """Start the extension's server alone, without any model, and say whether it comes up and with which tools."""
    server = server_config(ext)
    if server is None:
        return {"ok": True, "detail": "Un agent seul n'a pas de serveur à essayer : il est prêt."}
    client = ClaudeSDKClient(ClaudeAgentOptions(mcp_servers={ext.name: server}, strict_mcp_config=True, setting_sources=[],
                                                tools=[], permission_mode="dontAsk", stderr=lambda _line: None))
    status: dict = {}
    try:
        await client.connect()
        for _ in range(int(PROBE_FOR / (PROBE_EVERY or 0.5))):
            status = next((s for s in (await client.get_mcp_status())["mcpServers"] if s["name"] == ext.name), {})
            if status.get("status") not in (None, "pending"):
                break
            await asyncio.sleep(PROBE_EVERY)
    except Exception as e:
        return {"ok": False, "detail": f"{type(e).__name__}: {e}"[:300]}
    finally:
        await client.disconnect()
    if status.get("status") == "connected":
        tools = [t["name"] for t in status.get("tools") or []]
        shown = ", ".join(tools[:6]) + ("…" if len(tools) > 6 else "")
        return {"ok": True, "detail": f"Le serveur démarre : {len(tools)} outil{'s' if len(tools) > 1 else ''}" + (f" ({shown})." if tools else ".")}
    if status.get("status") == "needs-auth":
        return {"ok": False, "detail": "Le serveur répond mais demande une identification : ajoutez sa clé."}
    return {"ok": False, "detail": f"Le serveur n'a pas démarré : {status.get('error') or status.get('status') or 'aucune réponse en 30 s'}."[:300]}
