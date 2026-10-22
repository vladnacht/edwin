"""Live checks of each service, with the settings currently saved. Used by the web setup."""

import asyncio
import base64
import json
import shutil
import subprocess
import time
import urllib.request

from elevenlabs.client import AsyncElevenLabs
from huggingface_hub import snapshot_download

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
    from ..voice import hearing

    try:
        name = hearing.backend()
    except RuntimeError as e:
        return {"backend": "none", "detail": str(e)}
    labels = {"mlx": "Whisper local (Apple Silicon)", "faster": "Whisper local (processeur / carte graphique)",
              "elevenlabs": "ElevenLabs Scribe (cloud)"}
    return {"backend": name, "detail": labels.get(name, name), "local": hearing.is_local()}


def whisper_status() -> dict:
    """ready: the model is on disk. downloading: a download is in progress."""
    try:
        path = snapshot_download(settings.whisper_model, local_files_only=True)
        ready = any(p.suffix in (".npz", ".safetensors") for p in __import__("pathlib").Path(path).iterdir())
    except Exception:
        ready = False
    return {"model": settings.whisper_model, "ready": ready, "downloading": _download_task is not None and not _download_task.done()}


_download_task: asyncio.Task | None = None


async def whisper_download() -> dict:
    global _download_task
    if whisper_status()["ready"]:
        return _ok("Déjà téléchargé.")
    if _download_task is None or _download_task.done():
        _download_task = asyncio.create_task(asyncio.to_thread(snapshot_download, settings.whisper_model))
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
    """Can this machine reach the Messages account of the assistant (ssh to the `jarvis` user, imsg installed)?"""
    global _imessage_cache
    if not fresh and _imessage_cache and time.monotonic() - _imessage_cache[0] < 60:
        return _imessage_cache[1]
    target = settings.imessage_ssh_target
    handles = ", ".join(settings.owner_handles)
    if not target:
        result = {"configured": False, "connected": False, "detail": "Cible SSH non renseignée.", "account": ""}
    else:
        def probe() -> tuple[int, str]:
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", target, "imsg --version"],
                               capture_output=True, text=True, timeout=12)
            return r.returncode, (r.stdout or r.stderr).strip()
        try:
            code, out = await asyncio.to_thread(probe)
        except Exception as e:
            code, out = 1, str(e)
        if code == 0:
            result = {"configured": True, "connected": bool(handles), "account": handles,
                      "detail": f"imsg {out.splitlines()[0] if out else ''} via {target}" + ("" if handles else " — ajoutez votre numéro")}
        else:
            hint = "SSH refusé : clé non installée ou Connexion à distance désactivée" if "denied" in out.lower() or "refused" in out.lower() \
                else "imsg introuvable sur le compte de l'assistant" if "not found" in out.lower() else out[-160:]
            result = {"configured": True, "connected": False, "account": "", "detail": hint or "Injoignable"}
    _imessage_cache = (time.monotonic(), result)
    return result


CHECKS = {
    "claude_key": lambda: claude("key"),
    "claude_subscription": lambda: claude("subscription"),
    "elevenlabs": elevenlabs,
    "whisper": whisper,
    "huggingface": huggingface,
}
