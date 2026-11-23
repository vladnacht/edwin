"""The web control plane: setup wizard API, live state for the globe, and the voice worker's lifecycle."""

import asyncio
import logging
import time
from collections import deque
from contextlib import asynccontextmanager
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import autostart, extensions, integrations, lessons, permissions, resources, settings_store
from ..config import settings
from ..identity import TAGLINES
from ..paths import ROOT, WEB_DIST
from . import checks
from .worker import Worker

log = logging.getLogger("jarvis.web")

# Settings the web setup may write; anything else is refused.
EDITABLE = {
    "ASSISTANT_NAME", "OWNER_NAME", "OWNER_TITLE", "TIMEZONE", "CLAP_THRESHOLD",
    "CLAUDE_API_KEY", "CLAUDE_AUTH", "JARVIS_MODEL", "JARVIS_MODEL_ENGINEER", "JARVIS_MODEL_STRATEGIST", "JARVIS_MODEL_NAVIGATOR",
    "JARVIS_EFFORT", "OPENAI_API_KEY", "GEMINI_API_KEY", "BRAIN", "LOCAL_MODEL_URL", "LOCAL_MODEL", "LOCAL_MODEL_KEY",
    "ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID", "ELEVENLABS_VOICE_ID_FR", "ELEVENLABS_VOICE_ID_EN", "ELEVENLABS_MODEL",
    "HEARING", "WHISPER_MODEL", "WHISPER_QUICK_MODEL", "FASTER_WHISPER_MODEL", "FASTER_WHISPER_QUICK_MODEL", "HF_TOKEN",
    "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET",
    "NOTION_CLIENT_ID", "NOTION_CLIENT_SECRET", "VOICE_ENERGY", "IMESSAGE_ENABLED", "IMESSAGE_CHAT_ID", "BRIEFING_TIME", "OWNER_HANDLES",
    "ALERTS_DEPLOYS", "ALERTS_MAIL", "ALERTS_MEETINGS", "ALERTS_CALLS", "PREFERRED_CHANNEL", "RESOURCE_BUDGET_MB", "STANDBY_AFTER",
    "DISCORD_ENABLED", "DISCORD_BOT_TOKEN", "DISCORD_OWNER_ID", "DISCORD_GUILD_ID", "DISCORD_VOICE_CHANNEL_ID",
}
PUBLIC = EDITABLE - settings_store.SECRET_KEYS

worker = Worker(settings.port)
sockets: set[WebSocket] = set()
live = {"status": "offline", "text": "", "level": 0.0}
transcript: deque[dict] = deque(maxlen=40)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.setup_completed:
        worker.start()
    yield
    worker.stop()


app = FastAPI(title="K.A.I.R.O.S.", lifespan=lifespan)

OWN_NAMES = {"localhost", "127.0.0.1", "::1"}


@app.middleware("http")
async def own_page_only(request: Request, call_next):
    """He is driven from his own page, on this machine. A request that changes something is refused when another
    site's page sends it (its Origin) or when it reaches him under another name (its Host): since extensions,
    such a request can make him run a command on this Mac."""
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if request.url.hostname not in OWN_NAMES or (origin and urlsplit(origin).hostname not in OWN_NAMES):
            return JSONResponse({"ok": False, "detail": "Demande refusée : elle ne vient pas de la page de l'assistant."}, status_code=403)
    return await call_next(request)


# ---------- state & live events ----------

def _short_model(name: str) -> str:
    return name.replace("claude-", "").replace("-", " ").title()


def who_thinks() -> dict:
    """The model behind the conversation and behind each specialist: Claude's, or the one local model for all."""
    if settings.brain == "local":
        return dict.fromkeys(("brain", "engineer", "strategist", "navigator"), settings.local_model or "modèle local à choisir")
    return {"brain": _short_model(settings.model), "engineer": _short_model(settings.model_engineer),
            "strategist": _short_model(settings.model_strategist), "navigator": _short_model(settings.model_navigator)}


_permissions_cache: tuple[float, list] | None = None


async def permission_status(request: bool = False) -> list[dict]:
    """Cached for a minute: the probes take a moment (the microphone one listens for 0.3 s)."""
    global _permissions_cache
    import time
    if not request and _permissions_cache and time.monotonic() - _permissions_cache[0] < 60:
        return _permissions_cache[1]
    # In a subprocess: the probes pull in Quartz, sounddevice and numpy, which the server itself never needs.
    import json
    import subprocess
    import sys

    def probe() -> list[dict]:
        args = [sys.executable, "-m", "jarvis.permissions", "--json", *(["--request"] if request else ["--quick"])]
        r = subprocess.run(args, capture_output=True, text=True, timeout=60, cwd=ROOT)
        return json.loads(r.stdout.strip().splitlines()[-1])["permissions"] if r.returncode == 0 and r.stdout.strip() else \
            [{"id": "probe", "label": "Vérification", "ok": False, "detail": (r.stderr or "échec")[-160:]}]

    try:
        result = await asyncio.to_thread(probe)
    except Exception as e:  # a stuck probe (busy microphone, system dialog) must not take the page down
        log.warning("permission probe failed: %s", e)
        return _permissions_cache[1] if _permissions_cache else []
    _permissions_cache = (time.monotonic(), result)
    return result


def basics() -> dict:
    """What the home page needs to draw itself, known at once (no probe, no network)."""
    return {"configured": settings.setup_completed, "worker": worker.status(), "assistant": settings.assistant_name,
            "owner_title": settings.owner_title, **live, "transcript": list(transcript),
            "tagline": TAGLINES.get(settings.assistant_name.upper(), "")}


async def snapshot() -> dict:
    imessage = await checks.imessage_status()
    discord = await checks.discord_summary()
    perms = await permission_status()
    return {**basics(),
            "permissions": perms, "responsible_app": permissions.responsible_app(), "os": permissions.SYSTEM,
            "integrations": [{"id": i["id"], "label": i["label"], "configured": i["configured"], "connected": i["connected"],
                              "account": i["account"]} for i in integrations.status()]
                            + [{"id": "imessage", "label": "iMessage", "configured": imessage["configured"],
                                "connected": imessage["connected"], "account": imessage["account"]},
                               {"id": "discord", "label": "Discord", "configured": discord["configured"],
                                "connected": discord["connected"], "account": discord["account"]}],
            "system": {**who_thinks(),
                       "browser": "Playwright · Chrome, à la demande" if (ROOT / "node_modules" / ".bin" / "mcp-server-playwright").exists() else "non installé",
                       "hearing": checks.hearing_info().get("detail", "—"), "voice": settings.tts_model.replace("eleven_", "").replace("_", " ")}}


async def broadcast(message: dict) -> None:
    for ws in list(sockets):
        try:
            await ws.send_json(message)
        except Exception:
            sockets.discard(ws)


@app.get("/api/state")
async def state() -> dict:
    return await snapshot()


class Event(BaseModel):
    kind: str
    text: str | None = None
    value: float | None = None
    reply: str | None = None
    # lip cues of the voice (kind "voice", see voice/lips.py): frames from `f0`, the first heard at `at`
    stream: int | None = None
    f0: int | None = None
    at: float | None = None
    env: list[int] | None = None
    hiss: list[int] | None = None
    marks: list[tuple[str, list[float]]] | None = None
    stop: float | None = None


CUE_FIELDS = {"stream", "f0", "at", "env", "hiss", "marks", "stop"}


@app.post("/internal/event")
async def event(ev: Event) -> dict:
    if ev.kind == "voice":
        # Relayed with the server's clock: the page places the cues by difference, whatever its own clock says.
        await broadcast({"kind": "voice", **ev.model_dump(include=CUE_FIELDS, exclude_none=True), "now": time.time()})
        return {"ok": True}
    if ev.kind == "level":
        live["level"] = ev.value or 0.0
    elif ev.kind in ("idle", "listening", "hearing", "thinking", "answering", "speaking"):
        live["status"] = ev.kind
        if ev.text is not None:
            live["text"] = ev.text
        if ev.kind == "thinking" and ev.text:
            transcript.append({"role": "user", "text": ev.text})
        if ev.kind == "idle":
            live["text"] = ""
            live["level"] = 0.0
            if ev.reply:
                transcript.append({"role": "assistant", "text": ev.reply})
    await broadcast({"kind": ev.kind, "text": ev.text, "value": ev.value, "reply": ev.reply, "status": live["status"]})
    return {"ok": True}


@app.websocket("/ws")
async def ws(socket: WebSocket) -> None:
    await socket.accept()
    sockets.add(socket)
    # The basics at once, so the home page shows immediately; the checks that take seconds after a start
    # (system permissions, iMessage, Discord) follow when they are done.
    try:
        await socket.send_json({"kind": "snapshot", **basics()})
        await socket.send_json({"kind": "snapshot", **(await snapshot())})
        while True:
            await socket.receive_text()
    except (WebSocketDisconnect, RuntimeError):  # the page went away, possibly while the checks were running
        sockets.discard(socket)


# ---------- setup ----------

def _hint(value: str) -> str:
    return f"{value[:7]}…{value[-4:]}" if len(value) > 14 else "•" * len(value)


@app.get("/api/setup")
async def get_setup() -> dict:
    saved = {**settings_store.get_all()}
    values = {k: v for k, v in saved.items() if k in PUBLIC}
    # Developer .env values show up too, so an existing installation is pre-filled.
    for key in PUBLIC:
        values.setdefault(key, _env_value(key))
    secrets = {k: {"set": bool(saved.get(k)), "hint": _hint(saved.get(k, ""))} for k in settings_store.SECRET_KEYS}
    return {"values": values, "secrets": secrets, "configured": settings.setup_completed,
            "claude": await checks.claude_status(), "whisper": checks.whisper_status(),
            "hearing": checks.hearing_info()}


def _env_value(key: str) -> str:
    from dotenv import dotenv_values

    from ..paths import ROOT
    return (dotenv_values(ROOT / ".env").get(key) or "").strip()


class SetupValues(BaseModel):
    values: dict[str, str]


@app.post("/api/setup")
async def save_setup(body: SetupValues) -> dict:
    refused = sorted(set(body.values) - EDITABLE)
    if refused:
        return {"ok": False, "detail": f"Réglages inconnus : {', '.join(refused)}"}
    settings_store.set_many({k: v.strip() for k, v in body.values.items()})
    settings.reload()
    if any(k.startswith("DISCORD_") for k in body.values):
        checks._discord_reset()
    return {"ok": True}


@app.post("/api/setup/complete")
async def complete_setup() -> dict:
    settings_store.set_many({"SETUP_COMPLETED": "true"})
    settings.reload()
    started = worker.start()
    return {"ok": True, "worker_started": started}


@app.post("/api/test/{service}")
async def test(service: str) -> dict:
    check = checks.CHECKS.get(service)
    if check is None:
        return {"ok": False, "detail": f"Service inconnu : {service}"}
    try:
        return await check()
    except Exception as e:  # a failing check must never take the server down
        log.exception("check %s failed", service)
        return {"ok": False, "detail": f"{type(e).__name__}: {e}"[:300]}


@app.get("/api/voices")
async def voices(q: str = "") -> dict:
    return await checks.list_voices(q)


# ---------- what he learnt from corrections (a local brain only) ----------

@app.get("/api/lessons")
async def lessons_list() -> dict:
    return {"enabled": lessons.enabled(), "untrained": len(lessons.untrained()),
            "lessons": [{"id": x.id, "question": x.question, "wrong": x.wrong, "right": x.right, "state": x.state, "why": x.why,
                         "sources": x.sources, "examples": len(x.examples), "trained": bool(x.trained)}
                        for x in reversed(lessons.everything())]}


@app.delete("/api/lessons/{lesson_id}")
async def lessons_delete(lesson_id: int) -> dict:
    lessons.delete(lesson_id)
    return {"ok": True}


# ---------- extensions ----------

class ExtensionBody(BaseModel):
    name: str = ""  # empty for a new one: made from its label
    label: str = ""
    description: str = ""
    kind: str = "stdio"
    instructions: str = ""
    command: str = ""
    url: str = ""
    path: str = ""
    secrets: dict[str, str] = {}
    model: str = ""
    enabled: bool = True


@app.get("/api/extensions")
async def extensions_list() -> dict:
    return {"extensions": [extensions.public(e) for e in extensions.everything()]}


@app.post("/api/extensions")
async def extensions_save(body: ExtensionBody) -> dict:
    ext = extensions.Extension(**body.model_dump())
    if why := extensions.save(ext):
        return {"ok": False, "detail": why}
    return {"ok": True, "name": ext.name}


@app.delete("/api/extensions/{name}")
async def extensions_delete(name: str) -> dict:
    extensions.delete(name)
    return {"ok": True}


@app.post("/api/extensions/{name}/test")
async def extensions_test(name: str) -> dict:
    ext = extensions.get(name)
    return await extensions.probe(ext) if ext else {"ok": False, "detail": "Extension inconnue."}


@app.get("/api/local/models")
async def local_models(url: str = "") -> dict:
    """The models of the local server at this address (the saved one when empty)."""
    return await checks.local_models(url)


@app.post("/api/claude/login")
async def claude_login() -> dict:
    return await checks.claude_login()


@app.get("/api/claude/status")
async def claude_status() -> dict:
    return await checks.claude_status()


@app.get("/api/whisper/status")
async def whisper_status() -> dict:
    return checks.whisper_status()


@app.post("/api/whisper/download")
async def whisper_download() -> dict:
    return await checks.whisper_download()


# ---------- integrations (OAuth) ----------

@app.get("/api/integrations")
async def integrations_list() -> dict:
    return {"providers": integrations.status()}


@app.get("/oauth/{provider}/start")
async def oauth_start(provider: str):
    if provider not in integrations.PROVIDERS:
        return RedirectResponse("/?view=setup&tab=connexions&error=" + quote("Service inconnu."))
    try:
        return RedirectResponse(integrations.start_url(provider))
    except integrations.NotConfigured as e:
        return RedirectResponse("/?view=setup&tab=connexions&error=" + quote(str(e)))


@app.get("/oauth/{provider}/callback")
async def oauth_callback(provider: str, code: str = "", state: str = "", error: str = ""):
    if provider not in integrations.PROVIDERS:
        return RedirectResponse("/?view=setup&tab=connexions&error=" + quote("Service inconnu."))
    if error or not code:
        return RedirectResponse("/?view=setup&tab=connexions&error=" + quote(error or "Connexion annulée."))
    try:
        await integrations.finish(provider, code, state)
    except Exception as e:
        log.exception("OAuth %s failed", provider)
        return RedirectResponse("/?view=setup&tab=connexions&error=" + quote(f"{integrations.PROVIDERS[provider]['label']} : {e}"[:200]))
    return RedirectResponse(f"/?view=setup&tab=connexions&connected={provider}")


def _who() -> dict:
    """The application (or, under launchd, the Python binary) macOS attributes the permissions to."""
    return {"os": permissions.SYSTEM, "app": permissions.responsible_app(), "binary": permissions.responsible_binary(),
            "launchd": permissions.launched_by_launchd()}


@app.get("/api/permissions")
async def permissions_get() -> dict:
    return {**_who(), "permissions": await permission_status()}


@app.post("/api/permissions/request")
async def permissions_request() -> dict:
    """Triggers the system prompts for whatever is missing, then reports the fresh state."""
    return {**_who(), "permissions": await permission_status(request=True)}


@app.post("/api/permissions/open/{permission_id}")
async def permissions_open(permission_id: str) -> dict:
    """Opens the settings pane where the user grants that permission."""
    return {"ok": await asyncio.to_thread(permissions.open_pane, permission_id)}


@app.post("/api/permissions/reveal")
async def permissions_reveal() -> dict:
    """Shows the Python binary in the Finder: under launchd it is what gets dropped on a permission list."""
    await asyncio.to_thread(permissions.reveal_binary)
    return {"ok": True}


# ---------- start at login (launchd) ----------

@app.get("/api/autostart")
async def autostart_get() -> dict:
    return await asyncio.to_thread(autostart.status)


@app.post("/api/autostart/enable")
async def autostart_enable() -> dict:
    try:
        detail = await asyncio.to_thread(autostart.install)
    except Exception as e:
        return {"ok": False, "detail": str(e)[:300], **await asyncio.to_thread(autostart.status)}
    if not autostart.under_launchd():  # this instance holds the port: launchd's copy waits for it to stop
        detail = "Installé : Edwin se lancera à chaque ouverture de session. Cette instance continue ; launchd prend le relais dès qu'elle s'arrête."
    return {"ok": True, "detail": detail, **await asyncio.to_thread(autostart.status)}


@app.post("/api/autostart/disable")
async def autostart_disable() -> dict:
    try:
        detail = await asyncio.to_thread(autostart.uninstall)
    except Exception as e:
        return {"ok": False, "detail": str(e)[:300], **await asyncio.to_thread(autostart.status)}
    return {"ok": True, "detail": detail, **await asyncio.to_thread(autostart.status)}


@app.get("/api/imessage/status")
async def imessage_status(fresh: bool = False) -> dict:
    return await checks.imessage_status(fresh=fresh)


@app.post("/api/imessage/install")
async def imessage_install() -> dict:
    return await checks.imessage_install()


@app.post("/api/imessage/detect")
async def imessage_detect() -> dict:
    return await checks.imessage_detect()


@app.post("/api/imessage/test")
async def imessage_test() -> dict:
    return await checks.imessage_test()


@app.get("/api/discord/status")
async def discord_status(fresh: bool = False) -> dict:
    return await checks.discord_status(fresh=fresh)


@app.post("/api/discord/test")
async def discord_test() -> dict:
    return await checks.discord_test()


@app.post("/api/discord/call")
async def discord_call() -> dict:
    return await checks.discord_call()


@app.post("/api/integrations/{provider}/disconnect")
async def integrations_disconnect(provider: str) -> dict:
    if provider not in integrations.PROVIDERS:
        return {"ok": False, "detail": "Service inconnu."}
    await integrations.disconnect(provider)
    return {"ok": True}


# ---------- resources ----------

_meter: resources.Meter | None = None


def _resources() -> dict:
    global _meter
    if _meter is None:
        _meter = resources.Meter(root_part="serveur")
    parts = _meter.measure()
    awake = "cerveau" in parts
    return resources.summary(parts, {"mode": "stopped" if not worker.alive() else "awake" if awake else "standby"})


@app.get("/api/resources")
async def resources_now() -> dict:
    """Memory and CPU of each part of the assistant against its budget, measured now."""
    return await asyncio.to_thread(_resources)


# ---------- worker ----------

@app.post("/api/worker/start")
async def worker_start() -> dict:
    if not settings.setup_completed:
        return {"ok": False, "detail": "Terminez d'abord la configuration."}
    return {"ok": True, "started": worker.start(), "worker": worker.status()}


@app.post("/api/worker/stop")
async def worker_stop() -> dict:
    stopped = await asyncio.to_thread(worker.stop)
    live.update(status="offline", text="", level=0.0)
    await broadcast({"kind": "idle", "status": "offline"})
    return {"ok": True, "stopped": stopped, "worker": worker.status()}


# ---------- the web app itself ----------

if WEB_DIST.exists():
    app.mount("/", StaticFiles(directory=WEB_DIST, html=True), name="web")
else:
    @app.get("/", response_class=HTMLResponse)
    async def missing_frontend() -> str:
        return "<h1>K.A.I.R.O.S.</h1><p>L'interface n'est pas compilée : <code>cd web && npm install && npm run build</code></p>"
