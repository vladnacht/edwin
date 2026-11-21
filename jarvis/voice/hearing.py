"""Speech recognition and name detection.

Backends, chosen automatically unless HEARING is set:
- mlx: Whisper on Apple Silicon (fastest; nothing leaves the Mac)
- faster: Whisper via faster-whisper, CPU or NVIDIA GPU, any OS (nothing leaves the machine)
- elevenlabs: ElevenLabs Scribe in the cloud (any machine, needs the ElevenLabs key)

Local models are held by the ear, a process of its own (see ear.py): the worker never loads them, and ending
that process is the only way MLX gives its memory back.
"""

import asyncio
import atexit
import gc
import importlib.util
import io
import json
import logging
import platform
import re
import subprocess
import sys
import time
import types
import unicodedata
import wave
import zlib
from difflib import SequenceMatcher

import numpy as np

from ..config import settings
from ..paths import DATA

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
_full_used = 0.0  # when the full model last read something (time.monotonic), 0 while it is not loaded
MLX_CACHE_MB = 64  # MLX keeps freed buffers for reuse, by default over a gigabyte of them: measured, 64 MB is as fast
# What MLX may allocate while it reads: past it, it waits for finished work to free memory. Measured on a 20 s
# utterance with the full model: the process peaks at 1.25 GB instead of 1.8, in the same 0.84 s (600 MB: 1.15 GB, 10 % slower).
MLX_MEMORY_MB = 700


def _stand_in_word_timing() -> None:
    """mlx_whisper imports scipy and numba for word timestamps, which are never asked for here: measured, 1.6 s and
    70 MB at each start of the ear. A stand-in takes the place of that one module, before mlx_whisper is imported."""
    if "mlx_whisper" in sys.modules or "mlx_whisper.timing" in sys.modules:
        return
    stand_in = types.ModuleType("mlx_whisper.timing")

    def add_word_timestamps(*args, **kwargs):
        raise RuntimeError("word timestamps are not loaded")

    stand_in.add_word_timestamps = add_word_timestamps
    sys.modules["mlx_whisper.timing"] = stand_in


def _mlx(samples: np.ndarray, language: str | None, quick: bool = False) -> dict:
    _stand_in_word_timing()
    import mlx.core as mx
    import mlx_whisper
    from huggingface_hub import snapshot_download

    repo = settings.whisper_quick_model if quick else settings.whisper_model
    if not _mlx_paths:
        mx.set_cache_limit(MLX_CACHE_MB * 1024 * 1024)
        mx.set_memory_limit(MLX_MEMORY_MB * 1024 * 1024)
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
    segs = [{"text": s.text, "no_speech_prob": s.no_speech_prob, "avg_logprob": s.avg_logprob,
             "compression_ratio": s.compression_ratio} for s in segments]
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


# ---- the ear: local models live in a process of their own (see ear.py) ----

_IN_EAR = False  # True inside the ear process, where the models are held
EAR_COMMAND = [sys.executable, "-m", "jarvis.voice.ear"]


def _here() -> bool:
    """Whether the models are held in this process: inside the ear, or with a cloud engine (nothing to hold)."""
    return _IN_EAR or not is_local()


class _Ear:
    """The ear process, started on the first transcription and ended to give its memory back."""

    def __init__(self) -> None:
        self._process: subprocess.Popen | None = None
        self.loaded: list[str] = []

    def alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def ask(self, request: dict, payload: bytes = b"") -> dict:
        if not self.alive():
            self._start()
        process = self._process
        try:
            process.stdin.write(json.dumps(request).encode() + b"\n" + payload)
            process.stdin.flush()
            line = process.stdout.readline()
        except OSError:
            line = b""
        if not line:
            self.stop()
            raise RuntimeError("le processus d'écoute s'est arrêté (voir data/logs/ear.log)")
        reply = json.loads(line)
        self.loaded = reply.get("loaded", [])
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply

    def _start(self) -> None:
        logs = DATA / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        with open(logs / "ear.log", "ab") as errors:
            self._process = subprocess.Popen(EAR_COMMAND, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors)
        self.loaded = []
        log.info("ear started (pid %d)", self._process.pid)

    def stop(self) -> None:
        """Ends the process: it leaves when its input closes, and is terminated if it does not."""
        process, self._process, self.loaded = self._process, None, []
        if process is None:
            return
        try:
            process.stdin.close()
            process.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
            process.wait()
        log.info("ear stopped")


_ear = _Ear()
atexit.register(_ear.stop)


def _transcribe(samples: np.ndarray, language: str | None = None, quick: bool = False) -> dict:
    global _full_used
    if _here():
        result = _BACKENDS[backend()](samples, language, quick)
    else:
        samples = np.ascontiguousarray(samples, dtype=np.int16)
        result = _ear.ask({"op": "transcribe", "language": language, "quick": quick, "bytes": samples.nbytes},
                          samples.tobytes())["result"]
    if not quick and is_local():
        _full_used = time.monotonic()
    return result


def loaded() -> list[str]:
    """Which local models hold memory right now: "quick", "full"."""
    if not _here():
        return list(_ear.loaded) if _ear.alive() else []
    if backend() == "mlx":
        holder = getattr(sys.modules.get("mlx_whisper.transcribe"), "ModelHolder", None)
        path = getattr(holder, "model_path", None) if getattr(holder, "model", None) is not None else None
        if path is None:
            return []
        return ["quick" if path == _mlx_paths.get(settings.whisper_quick_model) else "full"]  # MLX holds one at a time
    if backend() == "faster":
        return [kind for kind, name in (("quick", settings.faster_whisper_quick_model), ("full", settings.faster_whisper_model))
                if name in _faster_models]
    return []


def full_idle_for() -> float:
    """Seconds since the full model last read something; 0 when it is not loaded."""
    return time.monotonic() - _full_used if _full_used and "full" in loaded() else 0.0


def _release(everything: bool) -> bool:
    global _full_used
    held = loaded()
    if not _here():
        if not held or not (everything or "full" in held):
            return False
        _ear.stop()  # unloading a model inside the process would keep its memory: the whole process goes
        if not everything:  # and comes back at once with the small model, which listens for the name
            quiet = np.zeros(16000, dtype=np.int16)
            _ear.ask({"op": "transcribe", "language": None, "quick": True, "bytes": quiet.nbytes}, quiet.tobytes())
        _full_used = 0.0
        return True
    if backend() == "mlx":
        import mlx.core as mx

        if held and (everything or held == ["full"]):
            holder = sys.modules["mlx_whisper.transcribe"].ModelHolder
            holder.model, holder.model_path = None, None
        gc.collect()
        mx.clear_cache()
    elif backend() == "faster":
        for name in ([settings.faster_whisper_model] + ([settings.faster_whisper_quick_model] if everything else [])):
            _faster_models.pop(name, None)
        gc.collect()
    _full_used = 0.0
    return bool(held) and (everything or "full" in held)


async def rest(everything: bool = False) -> bool:
    """Give the full model's memory back (it reloads the next time the name is heard); with `everything`, the
    small one too. The ear process ends, and starts again with the small model unless `everything`. Never in
    the middle of a transcription.
    True if something was freed."""
    if not is_local():
        return False
    async with _busy:
        return await asyncio.to_thread(_release, everything)


def has_quick_model() -> bool:
    """A cheap model for the first pass on ambient speech; the cloud engine has none."""
    return is_local()


async def warm_up(full: bool = False) -> None:
    """Get ready to hear the name before anyone speaks: the small Whisper model is loaded. The full model is
    loaded when the name is heard, not before — unless `full`."""
    log.info("hearing backend: %s", backend())
    if is_local():
        if full:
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
    text = " ".join(s["text"].strip() for s in result.get("segments", []) if _reliable(s)).strip()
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


LOOP_RATIO = 2.4  # Whisper's own limits: text that compresses this well is a loop,
LOW_LOGPROB = -1.0  # and a segment it is this unsure of is a guess


def _reliable(segment: dict) -> bool:
    """A segment worth keeping: probably speech, read with some confidence, and not one of the loops Whisper
    falls into on noise (« par par par… », « C'est... C'est... »)."""
    text = segment.get("text", "")
    return (segment.get("no_speech_prob", 0) < 0.6 and segment.get("avg_logprob", 0) >= LOW_LOGPROB
            and segment.get("compression_ratio", 0) <= LOOP_RATIO and not _loops(text))


def _loops(text: str) -> bool:
    """The same word four times in a row, or the same short phrase three times: people do not speak like that,
    Whisper does when it hears noise. Long text is also judged the way Whisper judges it, by how well it compresses."""
    words = _words(text)
    for size in range(1, 7):
        needed = 4 if size == 1 else 3
        for start in range(len(words) - size * needed + 1):
            unit = words[start:start + size]
            if all(words[start + k * size:start + (k + 1) * size] == unit for k in range(1, needed)):
                return True
    data = text.encode()
    return len(data) > 60 and len(data) / len(zlib.compress(data)) > LOOP_RATIO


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
