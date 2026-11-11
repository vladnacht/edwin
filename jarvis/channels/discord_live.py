"""A real conversation in a Discord voice channel: the assistant hears the owner and answers aloud.

discord.py can speak in a voice channel but not listen (voice is end-to-end encrypted and its receiving
half is not there yet). So, for the length of a call only, a small Node process (discord_voice.mjs) holds
the voice connection and carries Opus packets both ways; everything else stays here:

    owner's packets → decoded to 16 kHz → same end-of-speech detection and Whisper as at the Mac
                    → the brain → ElevenLabs sentence by sentence → Opus packets → the channel

The owner's voice has priority: the moment he speaks while the assistant is thinking or talking, the
assistant goes quiet, drops what it was doing and listens.
"""

import asyncio
import json
import logging
import random
import shutil
import struct
import time
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

import numpy as np

from .. import tools
from ..config import settings
from ..paths import ROOT
from ..voice import tts
from ..voice.recorder import FRAME, RATE

log = logging.getLogger("jarvis.discord.live")

SCRIPT = Path(__file__).with_name("discord_voice.mjs")
OPUS_FRAME = 960  # samples per channel in a 20 ms Opus frame at 48 kHz
PCM_FRAME = OPUS_FRAME * 2 * 2  # the same 20 ms as 16-bit stereo bytes
JOIN_TIMEOUT = 40.0
END_SILENCE = 0.9  # seconds of quiet that end his sentence: more patient than at the Mac, a call has pauses
SILENCE_AFTER = 0.15  # no packet for this long means he stopped talking (Discord sends nothing during silence)
BARGE_IN = 3  # voiced 80 ms frames (of the last 4) that count as « he is speaking » while the assistant talks
HANG_UP_AFTER = 120.0  # seconds without a word from him before the assistant says goodbye and leaves
ACK_DELAY = 1.8  # a neutral « Un instant, Monsieur. » if the brain has not said a word by then
KEEP_ALIVE = 40.0  # during long work, « Toujours en cours » this often


def unavailable() -> str | None:
    """Why a live conversation cannot start on this machine, or None when it can."""
    if shutil.which("node") is None:
        return "Node.js est introuvable"
    if not (ROOT / "node_modules" / "@discordjs" / "voice").exists():
        return "les modules vocaux ne sont pas installés (npm install à la racine du projet)"
    return None


# ---------------------------------------------------------------- the wire to the Node process

def frame(kind: str, payload: bytes) -> bytes:
    return kind.encode("latin-1") + struct.pack(">I", len(payload)) + payload


class FrameReader:
    """Cuts the byte stream back into (kind, payload) frames, however the pipe chops it."""

    def __init__(self) -> None:
        self._pending = b""

    def feed(self, data: bytes) -> list[tuple[str, bytes]]:
        self._pending += data
        out = []
        while len(self._pending) >= 5:
            length = struct.unpack(">I", self._pending[1:5])[0]
            if len(self._pending) < 5 + length:
                break
            out.append((chr(self._pending[0]), self._pending[5:5 + length]))
            self._pending = self._pending[5 + length:]
        return out


# ---------------------------------------------------------------- audio between Discord (48 kHz stereo) and the rest

def to_16k_mono(pcm: bytes) -> np.ndarray:
    """48 kHz stereo → 16 kHz mono: average the two channels, then every three samples."""
    stereo = np.frombuffer(pcm[:len(pcm) - len(pcm) % 12], dtype=np.int16).astype(np.int32)
    return stereo.reshape(-1, 6).mean(axis=1).astype(np.int16)


class Upsampler:
    """The assistant's voice (24 kHz mono, as ElevenLabs streams it) → 20 ms frames of 48 kHz stereo.

    Each sample is followed by the midpoint to the next one; chunks may be cut anywhere, even inside a sample."""

    def __init__(self) -> None:
        self._odd = b""  # half a sample left over from the previous chunk
        self._last: int | None = None  # last sample seen, to interpolate across chunks
        self._out = b""

    def feed(self, pcm: bytes) -> list[bytes]:
        data = self._odd + pcm
        even = len(data) - len(data) % 2
        self._odd = data[even:]
        samples = np.frombuffer(data[:even], dtype=np.int16).astype(np.int32)
        if len(samples):
            previous = np.concatenate(([samples[0] if self._last is None else self._last], samples[:-1]))
            doubled = np.empty(len(samples) * 2, dtype=np.int32)
            doubled[0::2], doubled[1::2] = (previous + samples) // 2, samples
            self._last = int(samples[-1])
            self._out += np.repeat(doubled.astype(np.int16), 2).tobytes()  # the same on both channels
        return self._frames()

    def flush(self) -> list[bytes]:
        """The end of what is being said: the last partial frame, completed with silence."""
        if self._out:
            self._out += b"\0" * (-len(self._out) % PCM_FRAME)
        self._odd, self._last = b"", None
        return self._frames()

    def _frames(self) -> list[bytes]:
        whole = len(self._out) - len(self._out) % PCM_FRAME
        frames = [self._out[i:i + PCM_FRAME] for i in range(0, whole, PCM_FRAME)]
        self._out = self._out[whole:]
        return frames


def _voiced(vad: Any, frame_: np.ndarray) -> bool:
    """The recorder's own rule: at least two of the four 20 ms slices of an 80 ms frame are speech."""
    return sum(vad.is_speech(frame_[i:i + 320].tobytes(), RATE) for i in range(0, FRAME - 319, 320)) >= 2


class CallMic:
    """The owner's voice in the call, shaped like the Mac's microphone: 80 ms frames of 16 kHz audio in `frames`.

    Discord sends nothing while he is silent, so silence is put back in for the end-of-speech detection.
    While the assistant answers (`hold`), frames are kept aside and watched: `speech` is set the moment he
    talks, and `release(True)` hands back what he started to say."""

    def __init__(self, vad: Any = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.frames: asyncio.Queue[np.ndarray] = asyncio.Queue()
        self.speech = asyncio.Event()
        self._clock = clock
        self._vad = vad
        self._partial = np.zeros(0, dtype=np.int16)
        self._last_packet = 0.0
        self._silent = True  # nothing has been said since the last silence frame
        self._held: list[tuple[np.ndarray, bool]] | None = None
        self._recent: deque[bool] = deque(maxlen=4)

    def feed(self, samples: np.ndarray) -> None:
        """16 kHz mono samples decoded from one of his packets."""
        self._last_packet, self._silent = self._clock(), False
        self._partial = np.concatenate((self._partial, samples))
        while len(self._partial) >= FRAME:
            self._emit(self._partial[:FRAME])
            self._partial = self._partial[FRAME:]

    def tick(self) -> None:
        """Called every 80 ms: once his packets have stopped, complete the last frame and add silence."""
        if self._clock() - self._last_packet < SILENCE_AFTER:
            return
        if len(self._partial):
            self._emit(np.concatenate((self._partial, np.zeros(FRAME - len(self._partial), dtype=np.int16))))
            self._partial = np.zeros(0, dtype=np.int16)
        self._emit(np.zeros(FRAME, dtype=np.int16))

    def _emit(self, frame_: np.ndarray) -> None:
        if self._held is None:
            self.frames.put_nowait(frame_)
            return
        voiced = bool(frame_.any()) and self._vad is not None and _voiced(self._vad, frame_)
        self._held.append((frame_, voiced))
        self._recent.append(voiced)
        if sum(self._recent) >= BARGE_IN:
            self.speech.set()

    def hold(self) -> None:
        """The assistant is about to think and speak: stop queueing, watch for his voice instead."""
        self.drain()
        self._held, self._recent = [], deque(maxlen=4)
        self.speech.clear()

    def release(self, keep: bool) -> None:
        """Back to listening. With `keep`, what he started to say (and a little before) is heard, not lost."""
        held, self._held = self._held or [], None
        if keep:
            first = next((i for i, (_f, voiced) in enumerate(held) if voiced), len(held))
            for frame_, _voiced_ in held[max(0, first - 3):]:
                self.frames.put_nowait(frame_)
        self.speech.clear()

    def drain(self) -> None:
        while not self.frames.empty():
            self.frames.get_nowait()


class Bridge:
    """The Node process holding the voice connection, for one call."""

    def __init__(self) -> None:
        self.process: asyncio.subprocess.Process | None = None
        self.on_packet: Callable[[bytes], None] = lambda packet: None
        self.idle = asyncio.Event()  # nothing is being played in the channel
        self.closed = asyncio.Event()
        self.error = ""
        self._joined = asyncio.Event()
        self._reader: asyncio.Task | None = None
        self._errors: asyncio.Task | None = None
        self.idle.set()

    async def start(self, token: str, guild_id: int, channel_id: int, owner_id: int) -> None:
        """Start the process and join the voice channel; raises with the reason when it cannot."""
        self.process = await asyncio.create_subprocess_exec(
            shutil.which("node") or "node", str(SCRIPT), cwd=ROOT,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        self._reader = asyncio.create_task(self._read())
        self._errors = asyncio.create_task(self._log_stderr())
        self._send("J", _json({"op": "start", "token": token, "guildId": str(guild_id), "channelId": str(channel_id),
                               "ownerId": str(owner_id)}))
        joined, closed = asyncio.create_task(self._joined.wait()), asyncio.create_task(self.closed.wait())
        try:
            await asyncio.wait({joined, closed}, timeout=JOIN_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
        finally:
            joined.cancel()
            closed.cancel()
        if not self._joined.is_set():
            reason = self.error or ("le salon vocal ne répond pas" if not self.closed.is_set() else "la connexion vocale s'est fermée")
            await self.close()
            raise RuntimeError(reason)

    def _send(self, kind: str, payload: bytes) -> None:
        if self.process and self.process.stdin and not self.closed.is_set():
            with suppress(Exception):  # the process is going away: the reader notices and closes the call
                self.process.stdin.write(frame(kind, payload))

    def play(self, packet: bytes) -> None:
        self.idle.clear()
        self._send("O", packet)

    def end_speech(self) -> None:
        """Nothing more to say for now: `idle` is set once the channel has heard it all."""
        self._send("J", _json({"op": "end"}))

    def stop_speaking(self) -> None:
        self._send("J", _json({"op": "stop"}))
        self.idle.set()

    async def _read(self) -> None:
        reader = FrameReader()
        try:
            while chunk := await self.process.stdout.read(65536):
                for kind, payload in reader.feed(chunk):
                    if kind == "O":
                        self.on_packet(payload)
                        continue
                    event = _parse(payload)
                    name = event.get("event")
                    if name == "joined":
                        self._joined.set()
                    elif name == "idle":
                        self.idle.set()
                    elif name == "error":
                        self.error = str(event.get("message", ""))
                        log.warning("Discord live: %s", self.error)
        finally:
            self.closed.set()
            self.idle.set()

    async def _log_stderr(self) -> None:
        while line := await self.process.stderr.readline():
            log.debug("discord_voice: %s", line.decode(errors="replace").rstrip())

    async def close(self) -> None:
        if self.process is None:
            return
        self._send("J", _json({"op": "leave"}))
        try:
            await asyncio.wait_for(self.process.wait(), 5)
        except (TimeoutError, asyncio.CancelledError):
            with suppress(ProcessLookupError):
                self.process.kill()
        self.closed.set()
        self.idle.set()


def _json(value: dict) -> bytes:
    return json.dumps(value).encode()


def _parse(payload: bytes) -> dict:
    try:
        return json.loads(payload)
    except ValueError:
        return {}


class CallSpeaker(tts.Speaker):
    """The assistant's voice, sent into the call instead of the Mac's speakers."""

    def __init__(self, bridge: Bridge, encode: Callable[[bytes], bytes], language: str | None = None) -> None:
        self._bridge, self._encode = bridge, encode
        super().__init__(language)

    async def _play(self) -> None:
        first = await self._sentences.get()
        if first is not None:
            await self._play_all(first)

    async def _play_all(self, audio: asyncio.Queue[bytes | None] | None) -> None:
        up = Upsampler()
        while audio is not None:
            while (chunk := await audio.get()) is not None:
                for pcm in up.feed(chunk):
                    if self.first_sound_at is None:
                        self.first_sound_at = asyncio.get_running_loop().time()
                    self._bridge.play(self._encode(pcm))
            audio = await self._sentences.get()
        for pcm in up.flush():
            self._bridge.play(self._encode(pcm))
        self._bridge.end_speech()
        await self._bridge.idle.wait()  # « finished » means he has heard it, not that it was sent


class LiveCall:
    """One conversation in the voice channel, from the first word to the goodbye."""

    def __init__(self, brain: Any, bridge: Bridge, mic: CallMic, encode: Callable[[bytes], bytes],
                 listen: Callable[..., Any] | None = None) -> None:
        self.brain, self.bridge, self.mic, self._encode = brain, bridge, mic, encode
        self.over = asyncio.Event()  # he left the channel, said goodbye, or the connection dropped
        self.turns = 0
        self._listen = listen

    def hang_up(self) -> None:
        self.over.set()

    async def say(self, text: str, language: str = "fr") -> None:
        speaker = CallSpeaker(self.bridge, self._encode, language)
        await speaker.feed(text)
        await speaker.finish()

    async def play_pcm(self, pcm: bytes) -> None:
        """A ready-made phrase (24 kHz mono), such as « Un instant, Monsieur. »"""
        up = Upsampler()
        for piece in (*up.feed(pcm), *up.flush()):
            self.bridge.play(self._encode(piece))
        self.bridge.end_speech()

    async def converse(self, opening: str = "") -> None:
        """Speak the opening line, then listen and answer until the call is over."""
        listen = self._listen or _default_listen()
        ended = asyncio.create_task(self._watch_end())
        try:
            if opening:
                await self.open_with(opening)
            while not self.over.is_set():
                heard = await self._until_over(listen(self.mic, start_timeout=HANG_UP_AFTER, expect_address=True,
                                                      end_silence=END_SILENCE))
                if self.over.is_set():
                    break
                if heard is None:  # two minutes without a word
                    with suppress(Exception):
                        await self._until_over(self.say(f"Je raccroche, {_title()}. À tout à l'heure."))
                    break
                text, language = heard
                if not text.strip():
                    continue
                self.turns += 1
                log.info("Discord call ← %s", text[:80])
                await self.answer(text, language)
                if tools.conversation_over:
                    tools.conversation_over = False
                    break
        finally:
            ended.cancel()
            self.over.set()

    async def open_with(self, text: str, language: str = "fr") -> bool:
        """Say why the assistant is there. He may cut in; returns True when he did."""
        async def speak(speaker: CallSpeaker) -> None:
            await speaker.feed(text)
            await speaker.finish()

        return await self._with_priority(speak, language, thinking=False)

    async def answer(self, text: str, language: str) -> bool:
        """Think and speak; returns True when he interrupted (what he said is then waiting in the mic)."""
        return await self._with_priority(lambda speaker: self._reply(text, language, speaker), language, thinking=True)

    async def _with_priority(self, job: Callable[[CallSpeaker], Any], language: str, thinking: bool) -> bool:
        """Run `job` (which speaks through the speaker it is given) while watching for his voice, which wins."""
        speaker = CallSpeaker(self.bridge, self._encode, language)
        self.mic.hold()
        talk = asyncio.create_task(job(speaker))
        barge = asyncio.create_task(self.mic.speech.wait())
        over = asyncio.create_task(self.over.wait())
        try:
            await asyncio.wait({talk, barge, over}, return_when=asyncio.FIRST_COMPLETED)
            if talk.done():
                self.mic.release(keep=False)
                if talk.exception():
                    log.error("Discord call: the reply failed", exc_info=talk.exception())
                return False
            # His voice has priority: be quiet now, drop the thought, listen.
            speaker.cancel()
            self.bridge.stop_speaking()
            if thinking:
                with suppress(Exception):
                    await self.brain.interrupt()
                with suppress(TimeoutError, asyncio.CancelledError, Exception):
                    await asyncio.wait_for(talk, 8)
            self.mic.release(keep=barge.done())
            if barge.done():
                log.info("Discord call: the owner cut in")
            return True
        finally:
            for task in (barge, over):
                task.cancel()
            if not talk.done():
                talk.cancel()

    async def _reply(self, text: str, language: str, speaker: CallSpeaker) -> None:
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        last = [loop.time()]

        said = [0, None]  # characters spoken so far; how many had been when he closed the conversation

        async def on_text(delta: str) -> None:
            started.set()
            last[0] = loop.time()
            if tools.conversation_over and said[1] is None:
                said[1] = said[0]
            if said[1]:  # the goodbye was said before `end_conversation`: the model tends to say it again after
                return
            said[0] += len(delta)
            await speaker.feed(delta)

        async def fillers() -> None:
            with suppress(Exception):
                try:
                    await asyncio.wait_for(started.wait(), ACK_DELAY)
                except TimeoutError:
                    acks, _call = tts._fixed_phrases()
                    lang = language if language in acks else "fr"
                    await self.play_pcm(await tts._phrase(random.choice(acks[lang]), lang))
                    last[0] = loop.time()
                while True:  # a delegated task can take minutes: say so now and then
                    await asyncio.sleep(5)
                    if loop.time() - last[0] >= KEEP_ALIVE and self.bridge.idle.is_set():
                        last[0] = loop.time()
                        lang = language if language in ("fr", "en") else "fr"
                        await self.play_pcm(await tts._phrase(tts._working_phrase(lang), lang))

        filler = asyncio.create_task(fillers())
        try:
            await self.brain.ask(text, f"appel discord · langue: {language}", on_text)
        finally:
            started.set()
            filler.cancel()
        await speaker.finish()

    async def _watch_end(self) -> None:
        await self.bridge.closed.wait()
        self.over.set()

    async def _until_over(self, awaitable: Any) -> Any:
        """The result of `awaitable`, or None as soon as the call is over."""
        task = asyncio.ensure_future(awaitable)
        over = asyncio.create_task(self.over.wait())
        try:
            await asyncio.wait({task, over}, return_when=asyncio.FIRST_COMPLETED)
            return task.result() if task.done() else None
        finally:
            over.cancel()
            if not task.done():
                task.cancel()

def _title() -> str:
    return settings.owner_title or "Monsieur"


def _default_listen() -> Callable[..., Any]:
    from ..voice.loop import _listen  # imported late: the loop pulls in the microphone and the web events
    return _listen


async def open_call(brain: Any, token: str, guild_id: int, channel_id: int, owner_id: int) -> tuple[LiveCall, Callable[[], Any]]:
    """Join the voice channel and return the conversation and what to call to leave it."""
    import discord
    import webrtcvad

    encoder = discord.opus.Encoder(application="voip", bitrate=64)
    decoder = discord.opus.Decoder()
    mic = CallMic(vad=webrtcvad.Vad(2))
    bridge = Bridge()

    def heard(packet: bytes) -> None:
        try:
            mic.feed(to_16k_mono(decoder.decode(packet, fec=False)))
        except Exception as e:  # noqa: BLE001 — one unreadable packet is a click, not the end of the call
            log.debug("Discord live: packet dropped (%s)", e)

    bridge.on_packet = heard
    await bridge.start(token, guild_id, channel_id, owner_id)

    async def ticker() -> None:
        while True:
            await asyncio.sleep(FRAME / RATE)
            mic.tick()

    ticking = asyncio.create_task(ticker())
    call = LiveCall(brain, bridge, mic, lambda pcm: encoder.encode(pcm, OPUS_FRAME))

    async def close() -> None:
        ticking.cancel()
        call.hang_up()
        await bridge.close()

    return call, close
