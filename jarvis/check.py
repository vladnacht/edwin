"""`alfred check`: verify every provider (voice, local speech recognition, Claude, Hugging Face)."""

import asyncio
import json
import subprocess
import time
import urllib.request
import wave
from pathlib import Path

import numpy as np
from elevenlabs.client import AsyncElevenLabs

from .brain import Brain
from .config import DATA, settings
from .voice import hearing, tts

SAMPLES = {
    "fr": f"Bonjour, je suis {settings.assistant_name}. Tous les systèmes sont opérationnels.",
    "en": f"Hello, I am {settings.assistant_name}. All systems are online.",
}
SYSTEM_VOICES = {"fr": "Jacques", "en": "Daniel"}  # built-in macOS voices, so STT is tested on its own
OUT_DIR = DATA / "check"


def report(ok: bool, name: str, detail: str) -> bool:
    print(f"{'✅' if ok else '❌'} {name}: {detail}")
    return ok


async def check_elevenlabs() -> None:
    try:
        voice = await AsyncElevenLabs(api_key=settings.elevenlabs_api_key).voices.get(settings.voice_id)
        report(True, "ElevenLabs voice", f"{voice.name} ({settings.voice_id})")
    except Exception:  # a public-library voice works for speech without being in "My Voices"
        report(True, "ElevenLabs voice", f"{settings.voice_id} (public library voice, not in your voices)")
    for lang, text in SAMPLES.items():
        path = OUT_DIR / f"{lang}.mp3"
        path.write_bytes(await tts.synthesize(text, language=lang))
        report(True, f"ElevenLabs TTS ({lang})", "playing…")
        subprocess.run(["afplay", str(path)], check=False)
    await tts.say("Et en direct, depuis le haut-parleur.", "fr")
    report(True, "ElevenLabs live stream", "played (did you hear it?)")


def spoken(lang: str, text: str, name: str) -> Path:
    """Have a built-in macOS voice say `text`; return it as a 16 kHz mono WAV."""
    aiff, wav = OUT_DIR / f"{name}.aiff", OUT_DIR / f"{name}.wav"
    subprocess.run(["say", "-v", SYSTEM_VOICES[lang], text, "-o", str(aiff)], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff), str(wav)], check=True)
    return wav


async def check_local_whisper() -> None:
    started = time.monotonic()
    await hearing.warm_up(full=True)
    report(True, "Local Whisper model", f"loaded in {time.monotonic() - started:.1f}s ({settings.whisper_model})")
    name = settings.assistant_name
    for lang, text in {"fr": f"{name}, quelle heure est-il ?", "en": f"What's the weather in Paris, {name}?"}.items():
        with wave.open(str(spoken(lang, text, f"call_{lang}"))) as w:
            samples = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        started = time.monotonic()
        heard, detected = await hearing.transcribe(samples)
        report(hearing.addresses_me(heard) and detected == lang, f"Local Whisper ({lang})",
               f'"{heard}" in {time.monotonic() - started:.2f}s, language {detected}, name detected: {hearing.addresses_me(heard)}')


async def check_claude(auth: str) -> None:
    if auth == "key" and not settings.claude_api_key:
        report(False, "Claude (API key)", "CLAUDE_API_KEY is empty")
        return
    brain = Brain(auth=auth)
    try:
        reply = await brain.ask("Réponds uniquement par le mot OK.", "texte")
    finally:
        await brain.close()
    label = "Claude (API key)" if auth == "key" else "Claude (Max login)"
    report("OK" in reply.upper() and not reply.startswith("Je n'arrive"), label, reply[:120])


async def check_local_model() -> None:
    from .web import checks

    result = await checks.local_model_check()
    report(result["ok"], f"Local model ({settings.local_model or 'none chosen'})", result["detail"])


def check_huggingface() -> None:
    req = urllib.request.Request(
        "https://huggingface.co/api/whoami-v2", headers={"Authorization": f"Bearer {settings.hf_token}"}
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        report(True, "Hugging Face", json.load(r).get("name", "?"))


async def step(name: str, coro):
    """Run one check; report a failure and keep going, so every provider's status is shown."""
    try:
        return await coro
    except Exception as e:
        body = getattr(e, "body", None)  # provider SDK errors carry the useful part here
        detail = (body.get("detail", body) if isinstance(body, dict) else None) or e
        report(False, name, f"{type(e).__name__} {getattr(e, 'status_code', '')}: {detail}"[:400])


async def main() -> None:
    OUT_DIR.mkdir(exist_ok=True)
    await step("ElevenLabs", check_elevenlabs())
    await step("Local Whisper", check_local_whisper())
    if settings.brain == "local":
        await step("Local model", check_local_model())
    else:
        await step("Claude (API key)", check_claude("key"))
        await step("Claude (Max login)", check_claude("subscription"))
    await step("Hugging Face", asyncio.to_thread(check_huggingface))
