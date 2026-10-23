"""Speech recognition and name detection.

Backends, chosen automatically unless HEARING is set:
- mlx: Whisper on Apple Silicon (fastest; nothing leaves the Mac)
- faster: Whisper via faster-whisper, CPU or NVIDIA GPU, any OS (nothing leaves the machine)
- elevenlabs: ElevenLabs Scribe in the cloud (any machine, needs the ElevenLabs key)
"""

import asyncio
import importlib.util
import io
import logging
import platform
import re
import unicodedata
import wave
from difflib import SequenceMatcher

import numpy as np

from ..config import settings

log = logging.getLogger("jarvis.hearing")

_busy = asyncio.Lock()  # one transcription at a time
_last_language = "fr"  # a short utterance (« OK », « oui ») keeps the language of the conversation

# Text Whisper tends to invent on noise or silence (subtitle credits from its training data).
_HALLUCINATIONS = ("amara.org", "sous-titres", "sous-titrage", "merci d'avoir regardé",
                   "thanks for watching", "thank you for watching")
_SILENCE_WORDS = ({"thank", "you"}, {"thanks"}, {"merci"}, {"you"}, {"bye"}, {"the", "end"})  # whole-text inventions
LANGUAGES = ("fr", "en")  # what the owner speaks; anything else detected is re-read as French
_ISO3 = {"fra": "fr", "fre": "fr", "eng": "en"}
# Words people put around a name when calling someone, in French and English.
_CALL_WORDS = {"hey", "he", "eh", "dis", "ok", "okay", "bonjour", "salut", "hello", "hi", "yo", "alors"}


def backend() -> str:
    if settings.hearing != "auto":
        return settings.hearing
    if platform.system() == "Darwin" and platform.machine() == "arm64" and importlib.util.find_spec("mlx_whisper"):
        return "mlx"
    if importlib.util.find_spec("faster_whisper"):
        return "faster"
    if settings.elevenlabs_api_key:
        return "elevenlabs"
    raise RuntimeError("Aucun moteur d'écoute : installez mlx-whisper (Apple Silicon) ou faster-whisper, ou renseignez une clé ElevenLabs.")


def is_local() -> bool:
    return backend() in ("mlx", "faster")


def _name_hint() -> str:
    """Tells Whisper how the name is spelled (rare names are otherwise heard as "Karis", "Kéros"…).

    A full phrase rather than the bare name: with the bare name, Whisper "hears" it in plain noise.
    """
    return f"{settings.assistant_name}, l'assistant."


# ---- backends: each returns {"text", "language", "segments": [{"text", "no_speech_prob"}]} ----

_mlx_paths: dict[str, str] = {}
_faster_models: dict[str, object] = {}


def _mlx(samples: np.ndarray, language: str | None, quick: bool = False) -> dict:
    import mlx_whisper
    from huggingface_hub import snapshot_download

    repo = settings.whisper_quick_model if quick else settings.whisper_model
    if repo not in _mlx_paths:
        try:  # local copy when already downloaded, so a slow connection never delays a start
            _mlx_paths[repo] = snapshot_download(repo, local_files_only=True)
        except Exception:
            _mlx_paths[repo] = repo
    return mlx_whisper.transcribe(
        samples.astype(np.float32) / 32768.0, path_or_hf_repo=_mlx_paths[repo],
        language=language, initial_prompt=_name_hint(), condition_on_previous_text=False, verbose=None,
    )


def _faster(samples: np.ndarray, language: str | None, quick: bool = False) -> dict:
    from faster_whisper import WhisperModel

    name = settings.faster_whisper_quick_model if quick else settings.faster_whisper_model
    if name not in _faster_models:
        _faster_models[name] = WhisperModel(name, device="auto", compute_type="int8")
    model: WhisperModel = _faster_models[name]  # type: ignore[assignment]
    segments, info = model.transcribe(
        samples.astype(np.float32) / 32768.0, language=language, initial_prompt=_name_hint(),
        condition_on_previous_text=False, vad_filter=False,
    )
    segs = [{"text": s.text, "no_speech_prob": s.no_speech_prob} for s in segments]
    return {"text": " ".join(s["text"] for s in segs), "language": info.language, "segments": segs}


def _elevenlabs(samples: np.ndarray, language: str | None, quick: bool = False) -> dict:
    from elevenlabs.client import ElevenLabs

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(samples.astype(np.int16).tobytes())
    client = ElevenLabs(api_key=settings.elevenlabs_api_key)
    result = client.speech_to_text.convert(
        model_id="scribe_v1", file=("speech.wav", buf.getvalue()), **({"language_code": language} if language else {}),
    )
    text = getattr(result, "text", "") or ""
    code = (getattr(result, "language_code", "") or "").lower()
    return {"text": text, "language": _ISO3.get(code, code[:2]), "segments": [{"text": text, "no_speech_prob": 0.0}]}


_BACKENDS = {"mlx": _mlx, "faster": _faster, "elevenlabs": _elevenlabs}


def _transcribe(samples: np.ndarray, language: str | None = None, quick: bool = False) -> dict:
    return _BACKENDS[backend()](samples, language, quick)


def has_quick_model() -> bool:
    """A cheap model for the first pass on ambient speech; the cloud engine has none."""
    return is_local()


async def warm_up() -> None:
    """Load the models (and download them the first time) before anyone speaks."""
    log.info("hearing backend: %s", backend())
    if is_local():
        await transcribe(np.zeros(16000, dtype=np.int16))
        await transcribe(np.zeros(16000, dtype=np.int16), quick=True)


async def transcribe(samples: np.ndarray, quick: bool = False) -> tuple[str, str]:
    """16 kHz int16 mono audio → (text, language). Language is auto-detected, French when unsure.

    `quick` uses the small model: enough to notice the assistant's name in ambient speech at a
    fraction of the cost; the full model is for what is actually addressed to him.
    """
    quick = quick and has_quick_model()
    async with _busy:
        result = await asyncio.to_thread(_transcribe, samples, None, quick)
        if result.get("language") not in LANGUAGES:  # short clips are often misdetected
            result = await asyncio.to_thread(_transcribe, samples, LANGUAGES[0], quick)
    text = " ".join(
        s["text"].strip() for s in result.get("segments", []) if s.get("no_speech_prob", 0) < 0.6
    ).strip()
    if (any(h in text.lower() for h in _HALLUCINATIONS) or _words(text) == _words(_name_hint())
            or set(_words(text)) in _SILENCE_WORDS):
        text = ""  # invented on noise or silence, or the name hint echoed back
    global _last_language
    language = result.get("language") or LANGUAGES[0]
    if len(_words(text)) <= 3 and language != _last_language:
        language = _last_language  # too short to tell: stay in the current language
    if text:
        _last_language = language
    return text, language


def _plain(word: str) -> str:
    decomposed = unicodedata.normalize("NFKD", word.lower())
    return "".join(c for c in decomposed if c.isalpha())


def _words(text: str) -> list[str]:
    return [w for w in map(_plain, re.findall(r"[\w'-]+", text)) if w]


def _sound(word: str) -> str:
    """Rough phonetic key, so "Kairos", "Cairo", "Kyros" and "Chaïros" all compare alike."""
    for spelling, sound in (("ch", "k"), ("qu", "k"), ("ph", "f"), ("c", "k"), ("y", "i"), ("ae", "ai"), ("ei", "ai")):
        word = word.replace(spelling, sound)
    return word.rstrip("s")


def _is_name(word: str) -> bool:
    return SequenceMatcher(None, _sound(word), _sound(_plain(settings.assistant_name))).ratio() >= 0.8


def addresses_me(text: str) -> bool:
    """True if the assistant's name was said anywhere in the sentence."""
    return any(_is_name(w) for w in _words(text))


def is_name_only(text: str) -> bool:
    """True for a bare call such as "Kairos ?" or "Dis Kairos", with no request yet."""
    return all(_is_name(w) or w in _CALL_WORDS for w in _words(text))
