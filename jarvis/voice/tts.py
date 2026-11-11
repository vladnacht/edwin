"""ElevenLabs text-to-speech: live playback on the Mac, and audio files for iMessage."""

import asyncio
import hashlib
import logging
import random
import re

import numpy as np
import sounddevice as sd
from elevenlabs.client import AsyncElevenLabs
from elevenlabs.types import VoiceSettings

from ..config import DATA, settings
from ..web import events

log = logging.getLogger("jarvis.tts")

PCM_RATE = 24000
_clients: dict[str, AsyncElevenLabs] = {}


def _client_for_now() -> AsyncElevenLabs:
    """One client per API key, so a key changed in the web setup is picked up without a restart."""
    key = settings.elevenlabs_api_key
    if key not in _clients:
        _clients[key] = AsyncElevenLabs(api_key=key)
    return _clients[key]
_fetch_slots = asyncio.Semaphore(2)  # stay under ElevenLabs' per-plan concurrency limit
_speaking = asyncio.Lock()  # one voice at a time (a reminder never talks over a reply)

_TITLES_EN = {"monsieur": "Sir", "madame": "Madam", "mademoiselle": "Miss"}


def _title(language: str) -> str:
    t = settings.owner_title
    return (_TITLES_EN.get(t.lower(), t) if language == "en" else t) if t else ""


def _fixed_phrases() -> tuple[dict[str, tuple[str, ...]], dict[str, str]]:
    fr, en = _title("fr"), _title("en")
    # Only phrases that fit any context: they are a last resort when the answer is slow to start.
    acks = {
        "fr": (f"Un instant, {fr}." if fr else "Un instant.", "Hmm, laissez-moi réfléchir."),
        "en": (f"One moment, {en}." if en else "One moment.", "Hmm, let me think."),
    }
    call = {"fr": f"{fr} ?" if fr else "Oui ?", "en": f"{en}?" if en else "Yes?"}
    return acks, call


def _working_phrase(language: str) -> str:
    t = _title(language)
    return (f"Toujours en cours, {t}." if t else "Toujours en cours.") if language != "en" else (f"Still working on it, {t}." if t else "Still working on it.")


# Said instantly (pre-generated audio, no network): while Claude prepares the answer, and when called by name.
# Computed on demand so a title changed in the web setup is honoured.
_PHRASE_DIR = DATA / "voice_cache"
_phrases: dict[tuple[str, str], bytes] = {}

_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|\n+")
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_UNSPEAKABLE = re.compile(r"https?://\S+|[*_#`>|\[\]]")


def clean(text: str) -> str:
    return " ".join(_UNSPEAKABLE.sub("", _MD_LINK.sub(r"\1", text)).split())


# ElevenLabs voice settings: lower stability and higher style make the delivery more expressive.
VOICE_ENERGY = {
    "calm": dict(stability=0.7, similarity_boost=0.8, style=0.1, speed=1.0),
    "balanced": dict(stability=0.5, similarity_boost=0.8, style=0.3, speed=1.04),
    "lively": dict(stability=0.35, similarity_boost=0.85, style=0.5, speed=1.08),
}


def _voice_settings() -> VoiceSettings:
    preset = VOICE_ENERGY.get(settings.voice_energy, VOICE_ENERGY["lively"])
    return VoiceSettings(use_speaker_boost=True, **preset)


def _language(language: str | None) -> dict:
    """Force French or English pronunciation when known; otherwise let ElevenLabs detect it."""
    return {"language_code": language} if language in ("fr", "en") else {}


_FR_WORDS = {"le", "la", "les", "un", "une", "des", "et", "est", "vous", "je", "pas", "pour", "dans", "que", "qui",
             "avec", "sur", "ce", "cette", "monsieur", "oui", "non", "bien", "votre", "vos", "nous", "il", "elle", "à", "au"}
_EN_WORDS = {"the", "a", "an", "and", "is", "are", "you", "i", "not", "for", "in", "that", "which", "with", "on",
             "this", "sir", "yes", "no", "your", "we", "it", "he", "she", "to", "of", "have", "will"}


def guess_language(sentence: str, fallback: str | None) -> str | None:
    """French or English, from the words of one sentence; `fallback` when it cannot tell."""
    words = [w.strip(".,;:!?«»\"'()").lower() for w in sentence.split()]
    fr = sum(w in _FR_WORDS for w in words) + sum(any(c in w for c in "éèêàçùô") for w in words)
    en = sum(w in _EN_WORDS for w in words)
    if fr == en:
        return fallback
    return "fr" if fr > en else "en"


def voice_for(language: str | None) -> str:
    """A native voice per language sounds far more natural than one voice for both."""
    if language == "en":
        return settings.voice_id_en or settings.voice_id or settings.voice_id_fr
    return settings.voice_id_fr or settings.voice_id or settings.voice_id_en


async def synthesize(text: str, output_format: str = "mp3_44100_128", language: str | None = None) -> bytes:
    """Whole utterance as one audio file (used for iMessage voice notes and checks)."""
    chunks = _client_for_now().text_to_speech.convert(
        voice_for(language), text=clean(text), model_id=settings.tts_model, output_format=output_format,
        voice_settings=_voice_settings(), **_language(language),
    )
    return b"".join([c async for c in chunks])


class Speaker:
    """Speaks streamed reply text sentence by sentence, fetching ahead while playing."""

    def __init__(self, language: str | None = None) -> None:
        self.language = language
        self._pending = ""
        self._started = False
        self._previous = ""  # the sentence before, so each one is voiced as a continuation, not a closing line
        self._sentences: asyncio.Queue[asyncio.Queue[bytes | None] | None] = asyncio.Queue()
        self._fetches: set[asyncio.Task] = set()
        self.cancelled = False
        self._player = asyncio.create_task(self._play())
        self.first_sound_at: float | None = None  # loop time of the first audio played, for latency logs

    def cancel(self) -> None:
        """Be quiet now (the owner started to talk): nothing more is fetched, queued or played."""
        self.cancelled = True
        self._player.cancel()
        for task in self._fetches:
            task.cancel()

    async def feed(self, delta: str) -> None:
        if self.cancelled:
            return
        self._pending += delta
        *complete, self._pending = _SENTENCE_END.split(self._pending)
        if not complete and not self._started and len(self._pending) > 40:
            # Don't wait for the end of a long first sentence: start speaking at its first pause.
            head, comma, tail = self._pending.partition(", ")
            if comma and len(head) > 15:
                complete, self._pending = [head + ","], tail
        for sentence in complete:
            await self._enqueue(sentence)

    async def finish(self) -> None:
        """Flush the last partial sentence and wait until everything has been played."""
        if self.cancelled:
            return
        await self._enqueue(self._pending)
        self._pending = ""
        await self._sentences.put(None)
        await self._player

    async def _enqueue(self, sentence: str) -> None:
        sentence = clean(sentence)
        if sentence:
            self._started = True
            audio: asyncio.Queue[bytes | None] = asyncio.Queue()
            fetch = asyncio.create_task(self._fetch(sentence, self._previous, audio))
            self._fetches.add(fetch)
            fetch.add_done_callback(self._fetches.discard)
            self._previous = sentence
            await self._sentences.put(audio)

    async def _fetch(self, sentence: str, previous: str, audio: asyncio.Queue[bytes | None]) -> None:
        try:
            async with _fetch_slots:
                language = guess_language(sentence, self.language)
                async for chunk in _client_for_now().text_to_speech.stream(
                    voice_for(language), text=sentence, model_id=settings.tts_model,
                    output_format=f"pcm_{PCM_RATE}", voice_settings=_voice_settings(),
                    **({"previous_text": previous} if previous else {}), **_language(language),
                ):
                    await audio.put(chunk)
        except Exception:
            log.exception("ElevenLabs failed to speak: %r", sentence)
        finally:
            await audio.put(None)

    async def _play(self) -> None:
        first = await self._sentences.get()  # take the voice only once there is something to say
        if first is None:
            return
        async with _speaking:
            await self._play_all(first)

    async def _play_all(self, audio: asyncio.Queue[bytes | None]) -> None:
        out = sd.RawOutputStream(samplerate=PCM_RATE, channels=1, dtype="int16")
        out.start()
        try:
            while audio is not None:
                carry = b""
                while (chunk := await audio.get()) is not None:
                    data = carry + chunk
                    even = len(data) - len(data) % 2  # int16 frames need whole byte pairs
                    carry = data[even:]
                    if even:
                        if self.first_sound_at is None:
                            self.first_sound_at = asyncio.get_running_loop().time()
                            events.fire("speaking")
                        events.level(_loudness(data[:even]))
                        await asyncio.to_thread(out.write, data[:even])
                audio = await self._sentences.get()
        finally:
            # `stop` waits for queued audio to finish playing; cut short, `abort` drops it at once
            await asyncio.to_thread(out.abort if self.cancelled else out.stop)
            out.close()


async def _phrase(text: str, language: str) -> bytes:
    """PCM audio for a fixed phrase, generated once per voice and kept on disk."""
    if (text, language, voice_for(language)) not in _phrases:
        voice = voice_for(language)
        digest = hashlib.sha1(f"{settings.tts_model}|{language}|{text}".encode()).hexdigest()[:16]
        path = _PHRASE_DIR / voice / f"{digest}.pcm"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            chunks = _client_for_now().text_to_speech.convert(
                voice, text=text, voice_settings=_voice_settings(), model_id=settings.tts_model,
                output_format=f"pcm_{PCM_RATE}", **_language(language),
            )
            path.write_bytes(b"".join([c async for c in chunks]))
        _phrases[text, language, voice] = path.read_bytes()
    return _phrases[text, language, voice_for(language)]


def _loudness(pcm: bytes) -> float:
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(samples * samples)) / 6000) if len(samples) else 0.0


async def prepare_phrases() -> None:
    """Generate (first run only) and load the instant phrases, so they play without any network wait."""
    acks, call = _fixed_phrases()
    for language, phrases in acks.items():
        for text in (*phrases, call[language], _working_phrase(language)):
            await _phrase(text, language)


async def _play_pcm(pcm: bytes) -> None:
    async with _speaking:
        events.fire("speaking")
        out = sd.RawOutputStream(samplerate=PCM_RATE, channels=1, dtype="int16")
        out.start()
        try:
            step = PCM_RATE * 2 // 10  # 100 ms slices, so the globe follows the voice
            for i in range(0, len(pcm) - len(pcm) % 2, step):
                chunk = pcm[i:i + step]
                events.level(_loudness(chunk))
                await asyncio.to_thread(out.write, chunk)
        finally:
            await asyncio.to_thread(out.stop)
            out.close()


async def acknowledge(language: str) -> None:
    acks, _ = _fixed_phrases()
    language = language if language in acks else "fr"
    await _play_pcm(await _phrase(random.choice(acks[language]), language))


async def still_working(language: str) -> None:
    language = language if language in ("fr", "en") else "fr"
    await _play_pcm(await _phrase(_working_phrase(language), language))


async def answer_call(language: str) -> None:
    _, call = _fixed_phrases()
    language = language if language in call else "fr"
    await _play_pcm(await _phrase(call[language], language))


async def say(text: str, language: str | None = "fr") -> None:
    speaker = Speaker(language)
    await speaker.feed(text)
    await speaker.finish()
