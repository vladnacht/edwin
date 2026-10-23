"""Live checks of each service, with the settings currently saved. Used by the web setup."""

import asyncio
import base64
import json
import shutil
import subprocess
import time
import urllib.request

from ..config import settings
from ..paths import DATA


def _ok(detail: str, **extra) -> dict:
    return {"ok": True, "detail": detail, **extra}


def _fail(e: Exception | str) -> dict:
    if isinstance(e, str):
        return {"ok": False, "detail": e}
    body = getattr(e, "body", None)
    detail = (body.get("detail", body) if isinstance(body, dict) else None) or str(e)
    if isinstance(detail, dict):
        detail = detail.get("message") or json.dumps(detail)
    return {"ok": False, "detail": f"{type(e).__name__}: {detail}"[:300]}


async def claude(auth: str) -> dict:
    from ..brain import Brain

    if auth == "key" and not settings.claude_api_key:
        return _fail("Aucune clé API enregistrée.")
    brain = Brain(auth=auth)
    try:
        started = time.monotonic()
        reply = await asyncio.wait_for(brain.ask("Réponds uniquement par le mot OK.", "texte"), 90)
    except Exception as e:
        return _fail(e)
    finally:
        await brain.close()
    if reply.startswith("Je n'arrive"):
        return _fail(reply)
    return _ok(f"Réponse en {time.monotonic() - started:.1f} s : « {reply[:60]} »")


_claude_status_cache: tuple[float, dict] | None = None


async def claude_status(fresh: bool = False) -> dict:
    """Whether the Claude Code login (subscription) is usable on this machine (cached for a minute)."""
    global _claude_status_cache
    if not fresh and _claude_status_cache and time.monotonic() - _claude_status_cache[0] < 60:
        return _claude_status_cache[1]
    if not shutil.which("claude"):
        result = {"loggedIn": False, "detail": "Claude Code n'est pas installé."}
    else:
        try:
            r = await asyncio.to_thread(subprocess.run, ["claude", "auth", "status"], capture_output=True, text=True, timeout=20)
            data = json.loads(r.stdout or "{}")
            result = {"loggedIn": bool(data.get("loggedIn")), "detail": data.get("authMethod", "")}
        except Exception as e:
            result = {"loggedIn": False, "detail": str(e)[:200]}
    _claude_status_cache = (time.monotonic(), result)
    return result


async def claude_login() -> dict:
    """Run the Claude Code browser login; returns once the browser flow has completed."""
    if not shutil.which("claude"):
        return _fail("Claude Code n'est pas installé : https://claude.com/claude-code")
    try:
        r = await asyncio.to_thread(subprocess.run, ["claude", "auth", "login"], capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return _fail("La connexion n'a pas abouti dans les 5 minutes.")
    out = (r.stdout + r.stderr).strip()
    await claude_status(fresh=True)
    return _ok("Connecté.") if "successful" in out.lower() or r.returncode == 0 else _fail(out[-300:] or "Échec de la connexion.")


async def elevenlabs() -> dict:
    from elevenlabs.client import AsyncElevenLabs

    from ..voice import tts

    if not settings.elevenlabs_api_key:
        return _fail("Aucune clé ElevenLabs enregistrée.")
    if not tts.voice_for("fr"):
        return _fail("Aucune voix choisie.")
    try:
        client = AsyncElevenLabs(api_key=settings.elevenlabs_api_key)
        sub = await client.user.subscription.get()
        title_fr, title_en = settings.owner_title, {"monsieur": "Sir", "madame": "Madam"}.get(settings.owner_title.lower(), settings.owner_title)
        clips = [{"lang": "fr", "audio_b64": base64.b64encode(await tts.synthesize(
            f"Bonjour {title_fr}. Ma voix française est prête, à votre service.", language="fr")).decode()}]
        if tts.voice_for("en") != tts.voice_for("fr"):
            clips.append({"lang": "en", "audio_b64": base64.b64encode(await tts.synthesize(
                f"Good evening, {title_en}. My English voice is ready as well.", language="en")).decode()})
    except Exception as e:
        return _fail(e)
    quota = f"{sub.character_count:,} / {sub.character_limit:,} caractères utilisés ce mois ({sub.tier})"
    return _ok(quota, audio_b64=clips[0]["audio_b64"], mime="audio/mpeg", clips=clips)


async def list_voices(query: str = "") -> dict:
    from elevenlabs.client import AsyncElevenLabs

    if not settings.elevenlabs_api_key:
        return _fail("Aucune clé ElevenLabs enregistrée.")
    client = AsyncElevenLabs(api_key=settings.elevenlabs_api_key)
    try:
        if query:
            shared = await client.voices.get_shared(search=query, page_size=12)
            voices = [{"voice_id": v.voice_id, "name": v.name, "preview_url": v.preview_url,
                       "meta": " · ".join(x for x in (v.language, v.accent, v.gender) if x), "library": True}
                      for v in shared.voices]
        else:
            mine = await client.voices.get_all()
            voices = [{"voice_id": v.voice_id, "name": v.name, "preview_url": v.preview_url,
                       "meta": " · ".join((v.labels or {}).values()), "library": False}
                      for v in mine.voices]
    except Exception as e:
        return _fail(e)
    return _ok(f"{len(voices)} voix", voices=voices)


def hearing_info() -> dict:
    """Which hearing engine this machine would use — decided without loading any model."""
    import importlib.util
    import platform

    pref = settings.hearing
    if pref == "auto":
        if platform.system() == "Darwin" and platform.machine() == "arm64" and importlib.util.find_spec("mlx_whisper"):
            pref = "mlx"
        elif importlib.util.find_spec("faster_whisper"):
            pref = "faster"
        elif settings.elevenlabs_api_key:
            pref = "elevenlabs"
        else:
            return {"backend": "none", "detail": "Aucun moteur d'écoute : installez mlx-whisper (Apple Silicon) ou faster-whisper, ou renseignez une clé ElevenLabs."}
    labels = {"mlx": "Whisper local (Apple Silicon)", "faster": "Whisper local (processeur / carte graphique)",
              "elevenlabs": "ElevenLabs Scribe (cloud)"}
    return {"backend": pref, "detail": labels.get(pref, pref), "local": pref in ("mlx", "faster")}


def whisper_status() -> dict:
    """ready: the model is on disk. downloading: a download is in progress."""
    from pathlib import Path

    from huggingface_hub import snapshot_download

    def present(repo: str) -> bool:
        try:
            path = snapshot_download(repo, local_files_only=True)
            return any(p.suffix in (".npz", ".safetensors") for p in Path(path).iterdir())
        except Exception:
            return False

    return {"model": settings.whisper_model, "quick_model": settings.whisper_quick_model,
            "ready": present(settings.whisper_model) and present(settings.whisper_quick_model),
            "downloading": _download_task is not None and not _download_task.done()}


_download_task: asyncio.Task | None = None


async def whisper_download() -> dict:
    from huggingface_hub import snapshot_download

    global _download_task
    if whisper_status()["ready"]:
        return _ok("Déjà téléchargé.")
    if _download_task is None or _download_task.done():
        def fetch_both() -> None:
            snapshot_download(settings.whisper_model)
            snapshot_download(settings.whisper_quick_model)
        _download_task = asyncio.create_task(asyncio.to_thread(fetch_both))
    return _ok("Téléchargement lancé.")


async def whisper() -> dict:
    """Transcribe a spoken sample with the local model (uses the macOS `say` voice)."""
    from ..voice import hearing

    info = hearing_info()
    if info["backend"] == "none":
        return _fail(info["detail"])
    if info["backend"] == "mlx" and not whisper_status()["ready"]:
        return _fail("Le modèle n'est pas encore téléchargé.")
    if not shutil.which("say"):
        return _ok("Modèle présent (test audio disponible sur macOS seulement).")
    import wave

    import numpy as np

    out = DATA / "check"
    out.mkdir(exist_ok=True)
    text = f"{settings.assistant_name}, quelle heure est-il ?"
    aiff, wav = out / "setup.aiff", out / "setup.wav"
    subprocess.run(["say", "-v", "Thomas (French (France))", text, "-o", str(aiff)], check=False)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff), str(wav)], check=True)
    with wave.open(str(wav)) as w:
        samples = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    started = time.monotonic()
    heard, lang = await hearing.transcribe(samples)
    seconds = time.monotonic() - started
    if not hearing.addresses_me(heard):
        return _fail(f"Entendu « {heard} » : le prénom n'a pas été reconnu.")
    return _ok(f"{info['detail']} : entendu « {heard} » ({lang}) en {seconds:.2f} s, prénom reconnu.")


async def huggingface() -> dict:
    if not settings.hf_token:
        return _ok("Pas de jeton (optionnel).")

    def whoami() -> str:
        req = urllib.request.Request("https://huggingface.co/api/whoami-v2", headers={"Authorization": f"Bearer {settings.hf_token}"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r).get("name", "?")

    try:
        return _ok(f"Compte « {await asyncio.to_thread(whoami)} »")
    except Exception as e:
        return _fail(e)


_imessage_cache: tuple[float, dict] | None = None


async def imessage_status(fresh: bool = False) -> dict:
    """iMessage through the owner's own Messages account: tool installed, database readable, self-thread detected."""
    global _imessage_cache
    if not fresh and _imessage_cache and time.monotonic() - _imessage_cache[0] < 60:
        return _imessage_cache[1]
    from ..channels import imessage
    from ..permissions import _mac_full_disk

    installed = imessage.available()
    disk_ok, disk_detail = await asyncio.to_thread(_mac_full_disk) if shutil.which("osascript") else (False, "macOS uniquement")
    handles = ", ".join(settings.owner_handles)
    chat = settings.imessage_chat_id
    steps = [
        {"id": "tool", "label": "Outil imsg", "ok": installed, "detail": "installé" if installed else "brew install steipete/tap/imsg"},
        {"id": "disk", "label": "Accès complet au disque", "ok": disk_ok, "detail": disk_detail},
        {"id": "chat", "label": "Votre fil « à moi-même »", "ok": bool(chat), "detail": f"fil n° {chat} ({handles})" if chat else
         ("renseignez votre numéro ou e-mail, puis « Détecter »" if not handles else "non détecté : envoyez-vous un message, puis « Détecter »")},
    ]
    connected = installed and disk_ok and bool(chat) and settings.imessage_enabled
    result = {"configured": installed and disk_ok, "connected": connected, "account": handles if connected else "",
              "detail": "prêt" if connected else next((f"{s['label']} : {s['detail']}" for s in steps if not s["ok"]), "activez le canal"),
              "steps": steps, "installing": _imsg_install is not None and not _imsg_install.done()}
    _imessage_cache = (time.monotonic(), result)
    return result


_imsg_install: asyncio.Task | None = None


async def imessage_install() -> dict:
    """Install the imsg tool with Homebrew, in the background."""
    global _imsg_install
    from ..channels import imessage

    if imessage.available():
        return _ok("Déjà installé.")
    if not shutil.which("brew"):
        return _fail("Homebrew est nécessaire : https://brew.sh")
    if _imsg_install is None or _imsg_install.done():
        _imsg_install = asyncio.create_task(asyncio.to_thread(
            subprocess.run, ["brew", "install", "steipete/tap/imsg"], capture_output=True, text=True, timeout=900))
    return _ok("Installation lancée (une à deux minutes).")


async def imessage_detect() -> dict:
    """Find the owner's « to myself » thread from their handles and remember its id."""
    from .. import settings_store
    from ..channels import imessage

    if not settings.owner_handles:
        return _fail("Renseignez d'abord votre numéro ou votre adresse Apple ID.")
    try:
        chat = await asyncio.to_thread(imessage.find_self_chat, settings.owner_handles)
    except Exception as e:
        return _fail(e)
    if not chat:
        return _fail("Aucun fil trouvé avec cet identifiant : envoyez-vous un message depuis l'iPhone, puis réessayez.")
    settings_store.set_many({"IMESSAGE_CHAT_ID": str(chat["id"]), "IMESSAGE_ENABLED": "true"})
    settings.reload()
    global _imessage_cache
    _imessage_cache = None
    return _ok(f"Fil n° {chat['id']} ({chat.get('service', 'iMessage')}) : {', '.join(chat.get('participants') or [])}")


async def imessage_test() -> dict:
    from ..channels import imessage

    if not settings.imessage_chat_id:
        return _fail("Détectez d'abord votre fil.")
    try:
        await imessage.send(f"Bonjour {settings.owner_title or ''}, ici {settings.assistant_name}. La liaison iMessage fonctionne.".replace("  ", " "),
                            settings.imessage_chat_id)
    except Exception as e:
        return _fail(e)
    return _ok("Message envoyé : regardez votre iPhone (si macOS demande l'autorisation « Messages », acceptez puis réessayez).")


CHECKS = {
    "claude_key": lambda: claude("key"),
    "claude_subscription": lambda: claude("subscription"),
    "elevenlabs": elevenlabs,
    "whisper": whisper,
    "huggingface": huggingface,
}
