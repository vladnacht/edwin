"""ElevenLabs text-to-speech: live playback on the Mac, and audio files for iMessage."""

import asyncio
import base64
import hashlib
import logging
import random
import re
import time
from collections import deque
from dataclasses import dataclass

import numpy as np
import sounddevice as sd
from elevenlabs.client import AsyncElevenLabs
from elevenlabs.types import VoiceSettings

from ..config import DATA, settings
from ..web import events
from .lips import Lips

log = logging.getLogger("jarvis.tts")

PCM_RATE = 24000
WRITE_MAX = PCM_RATE * 2 // 10  # bytes per write at most (100 ms): cutting the voice short stays immediate
# ElevenLabs' timed stream (letters aligned with the audio) starts 250–600 ms later than the plain one (measured
# on 2026-11-12, eleven_flash_v2_5). A sentence asks for it only when that much audio will play before it anyway,
# so neither the first sound nor the gaps between sentences grow; the others move the lips from the audio alone.
TIMESTAMPS_SLACK = 1.5  # seconds of audio ahead of a sentence for it to be fetched with its letters
SECONDS_PER_CHAR = 0.04  # speaking pace, rounded down (measured 0.042 s a character at the lively speed)


@dataclass
class Letters:
    """ElevenLabs' alignment of a sentence's characters, in seconds from its first sample."""
    chars: list[str]
    starts: list[float]
    ends: list[float]


class Sentence(asyncio.Queue):
    """One sentence's audio as it arrives (bytes, with its Letters when timed), then None."""

    def __init__(self, chars: int = 0, timed: bool = False) -> None:
        super().__init__()
        self.chars, self.timed = chars, timed


def _latency(out) -> float:
    """The output latency PortAudio reports (28 ms on a MacBook), the delay between a write and the speakers."""
    value = getattr(out, "latency", 0.03)
    return float(value[-1] if isinstance(value, (tuple, list)) else value or 0.03)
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
        self._sentences: asyncio.Queue[Sentence | None] = asyncio.Queue()
        self._fetches: set[asyncio.Task] = set()
        self._waiting_chars = 0  # characters of the sentences queued but not yet playing
        self._lips: Lips | None = None  # the cues of the voice being played, for the face on the web page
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

    def _ahead(self) -> float:
        """Seconds of voice that will play before a sentence queued now: written audio, then the queued sentences."""
        written = self._lips.ahead(time.time()) if self._lips else 0.0
        return written + self._waiting_chars * SECONDS_PER_CHAR

    async def _enqueue(self, sentence: str) -> None:
        sentence = clean(sentence)
        if sentence:
            self._started = True
            # Only the Mac's player reads letters (the Discord call has its own player, which takes audio only).
            timed = type(self)._play_all is Speaker._play_all and self._ahead() >= TIMESTAMPS_SLACK
            audio = Sentence(len(sentence), timed)
            fetch = asyncio.create_task(self._fetch(sentence, self._previous, audio))
            self._fetches.add(fetch)
            fetch.add_done_callback(self._fetches.discard)
            self._previous = sentence
            self._waiting_chars += len(sentence)
            await self._sentences.put(audio)

    async def _fetch(self, sentence: str, previous: str, audio: asyncio.Queue[bytes | Letters | None]) -> None:
        try:
            async with _fetch_slots:
                language = guess_language(sentence, self.language)
                voice = voice_for(language)
                options = dict(text=sentence, model_id=settings.tts_model, output_format=f"pcm_{PCM_RATE}",
                               voice_settings=_voice_settings(), **({"previous_text": previous} if previous else {}),
                               **_language(language))
                if getattr(audio, "timed", False) and await self._fetch_timed(voice, options, audio):
                    return
                async for chunk in _client_for_now().text_to_speech.stream(voice, **options):
                    await audio.put(chunk)
        except Exception:
            log.exception("ElevenLabs failed to speak: %r", sentence)
        finally:
            await audio.put(None)

    async def _fetch_timed(self, voice: str, options: dict, audio: asyncio.Queue[bytes | Letters | None]) -> bool:
        """The sentence with its letters aligned on the audio; False if that stream failed before any sound
        (the plain stream is then asked instead). A failure after the first sound is raised."""
        sounded = False
        try:
            async for part in _client_for_now().text_to_speech.stream_with_timestamps(voice, **options):
                aligned = part.alignment
                if aligned and aligned.characters:
                    await audio.put(Letters(list(aligned.characters), list(aligned.character_start_times_seconds),
                                            list(aligned.character_end_times_seconds)))
                if part.audio_base_64:
                    sounded = True
                    await audio.put(base64.b64decode(part.audio_base_64))
        except Exception:
            if sounded:
                raise
            log.warning("the timed voice failed, the plain one speaks instead", exc_info=True)
            return False
        return True

    async def _play(self) -> None:
        first = await self._sentences.get()  # take the voice only once there is something to say
        if first is None:
            return
        async with _speaking:
            await self._play_all(first)

    async def _play_all(self, audio: asyncio.Queue[bytes | Letters | None] | None) -> None:
        out = sd.RawOutputStream(samplerate=PCM_RATE, channels=1, dtype="int16")
        out.start()
        lips = self._lips = Lips(PCM_RATE, _latency(out))
        pending: deque[bytes] = deque()  # audio received and measured, not yet written
        finished = False
        try:
            while audio is not None:
                chars = getattr(audio, "chars", 0)
                lips.sentence()
                carry = b""

                def take(item: bytes | Letters | None) -> bool:
                    """One item from the sentence's stream; False at its end."""
                    nonlocal carry
                    if item is None:
                        return False
                    if isinstance(item, Letters):
                        lips.letters(item.chars, item.starts, item.ends)
                        return True
                    data = carry + item
                    even = len(data) - len(data) % 2  # int16 frames need whole byte pairs
                    carry = data[even:]
                    if even:
                        pending.append(data[:even])
                        lips.heard(data[:even])
                    return True

                streaming = True
                while streaming or pending:
                    if not pending:
                        streaming = take(await audio.get())
                    while streaming and not audio.empty():  # what already arrived is measured before it plays
                        streaming = take(audio.get_nowait())
                    if not pending:
                        continue
                    data = pending.popleft()
                    while pending and len(data) + len(pending[0]) <= WRITE_MAX:
                        data += pending.popleft()
                    if len(data) > WRITE_MAX:  # the timed stream comes in half seconds
                        pending.appendleft(data[WRITE_MAX:])
                        data = data[:WRITE_MAX]
                    if self.first_sound_at is None:
                        self.first_sound_at = asyncio.get_running_loop().time()
                        events.fire("speaking")
                    self._waiting_chars -= chars  # from its first sound, a sentence is counted by the clock
                    chars = 0
                    events.level(_loudness(data))
                    lips.before_write(len(data) // 2, time.time())
                    await asyncio.to_thread(out.write, data)
                self._waiting_chars -= chars  # a sentence that never sounded (ElevenLabs failed)
                audio = await self._sentences.get()
            lips.flush()
            finished = True
        finally:
            if not finished:
                lips.stop()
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
        lips = Lips(PCM_RATE, _latency(out))
        finished = False
        try:
            pcm = pcm[:len(pcm) - len(pcm) % 2]
            lips.heard(pcm)  # the whole phrase is known: its cues go out in one event, with the first slice
            for i in range(0, len(pcm), WRITE_MAX):  # 100 ms slices, so the face follows the voice
                chunk = pcm[i:i + WRITE_MAX]
                events.level(_loudness(chunk))
                lips.before_write(len(chunk) // 2, time.time())
                await asyncio.to_thread(out.write, chunk)
            lips.flush()
            finished = True
        finally:
            if not finished:
                lips.stop()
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
