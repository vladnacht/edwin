"""Discord through an official bot of the developer portal (never a self-bot: Discord forbids them).

The bot opens an outgoing Gateway connection; nothing listens on the Mac. It answers private messages from
DISCORD_OWNER_ID only and ignores everything else (servers, other people, other bots). A bot can only write to
someone it shares a server with, hence the owner's small private server.

- Text → `brain.ask(text, "discord")` → reply in the same private conversation.
- Voice memo (OGG/Opus) → decoded with PyAV → local Whisper → reply in text plus the assistant's voice: a real
  voice bubble when Discord accepts it from the bot, otherwise an mp3 attachment.
- A bot cannot ring anyone. A « call » is: the bot joins the voice channel of the private server, sends
  « Monsieur, je vous appelle » with the channel's link (a push notification on the phone) and waits about a
  minute. When the owner joins, the assistant says what it called for and the two of them talk: it hears him
  and answers aloud, and he can cut in at any moment (discord_live.py). If nobody comes, the message is left
  in the conversation as text and audio.
- The owner can start the conversation himself: he enters the voice channel and the assistant joins him.
- Without Node and its voice modules the call falls back to one way: the message is read aloud, then the bot leaves.
"""

import asyncio
import base64
import ctypes.util
import io
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import discord
import httpx
import numpy as np
from discord.http import Route

from ..config import settings
from ..voice import hearing, tts
from . import discord_live

log = logging.getLogger("jarvis.discord")

API = "https://discord.com/api/v10"
# View Channels, Send Messages, Attach Files, Read Message History, Connect, Speak: all the bot ever needs.
PERMISSIONS = (1 << 10) | (1 << 11) | (1 << 15) | (1 << 16) | (1 << 20) | (1 << 21)
VOICE_MESSAGE = 1 << 13  # message flag IS_VOICE_MESSAGE
GUILD_VOICE = 2  # channel type
MAX_LENGTH = 2000  # characters per Discord message
AUDIO_EXT = (".ogg", ".opus", ".mp3", ".m4a", ".wav", ".aac", ".caf")
CALL_WAIT = 60  # seconds the bot waits in the voice channel for the owner
JOIN_SETTLE = 1.5  # seconds after he joins before speaking: his app finishes the end-to-end encryption handshake
HANG_UP = 1.0  # seconds of silence after the message, before leaving
PCM_RATE = 48000  # what Discord voice expects: 48 kHz, stereo, 16-bit
SILENCE = b"\0" * (PCM_RATE * 2 * 2 * 3 // 10)  # 0.3 s before the voice, so the first syllable is not clipped


def _title() -> str:
    return settings.owner_title or "Monsieur"


# ---------- who and what is accepted ----------

def is_owner_dm(message: Any, owner_id: int) -> bool:
    """Only a private message from the owner himself; servers, other people and bots are ignored."""
    author = message.author
    return bool(owner_id) and author.id == owner_id and not author.bot and message.guild is None


def audio_attachment(message: Any) -> Any | None:
    """The voice memo (or any audio file) attached to a message, if there is one."""
    voice = message.flags.voice
    for attachment in message.attachments:
        if voice or (attachment.content_type or "").startswith("audio/") or attachment.filename.lower().endswith(AUDIO_EXT):
            return attachment
    return None


def chunks(text: str, limit: int = MAX_LENGTH) -> list[str]:
    """Split a long reply into Discord-sized messages, at line breaks when possible."""
    parts, current = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:  # a single line longer than a message
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit:
            parts.append(current)
            current = ""
        current += line
    if current.strip():
        parts.append(current)
    return [p.strip() for p in parts if p.strip()]


def choose_guild(guild_ids: list[int], configured: int) -> int | None:
    """The private server: the configured one if the bot is on it, otherwise the only server the bot is on."""
    if configured:
        return configured if configured in guild_ids else None
    return guild_ids[0] if len(guild_ids) == 1 else None


def choose_voice_channel(channel_ids: list[int], configured: int) -> int | None:
    """The voice channel for calls: the configured one if it exists, otherwise the server's first (ids by position)."""
    if configured:
        return configured if configured in channel_ids else None
    return channel_ids[0] if channel_ids else None


def channel_link(guild_id: int, channel_id: int) -> str:
    return f"https://discord.com/channels/{guild_id}/{channel_id}"


def invite_url(application_id: int | str) -> str:
    return f"https://discord.com/oauth2/authorize?client_id={application_id}&scope=bot&permissions={PERMISSIONS}&integration_type=0"


# ---------- audio ----------

def decode(data: bytes, rate: int, layout: str = "mono") -> np.ndarray:
    """Any audio file (OGG/Opus voice memo, mp3 from ElevenLabs) → interleaved 16-bit samples at `rate`."""
    import av

    out: list[np.ndarray] = []
    with av.open(io.BytesIO(data)) as container:
        resampler = av.AudioResampler(format="s16", layout=layout, rate=rate)
        for frame in container.decode(audio=0):
            out += [f.to_ndarray().reshape(-1) for f in resampler.resample(frame)]
        out += [f.to_ndarray().reshape(-1) for f in resampler.resample(None)]
    return np.concatenate(out).astype(np.int16) if out else np.zeros(0, dtype=np.int16)


def speech_samples(data: bytes) -> np.ndarray:
    """What Whisper takes: 16 kHz mono."""
    return decode(data, 16000, "mono")


def waveform(samples: np.ndarray, points: int = 256) -> str:
    """The bars Discord draws on a voice bubble: up to 256 amplitudes from 0 to 255, base64."""
    if not len(samples):
        return base64.b64encode(bytes(1)).decode()
    peaks = np.array([np.abs(c.astype(np.int32)).max() for c in np.array_split(samples, min(points, len(samples)))], dtype=np.float64)
    top = peaks.max() or 1.0
    return base64.b64encode((peaks / top * 255).astype(np.uint8).tobytes()).decode()


def voice_message(audio: bytes) -> tuple[bytes, float, str]:
    """Audio → (OGG/Opus mono 48 kHz like the Discord apps record, duration in seconds, waveform)."""
    import av

    samples = decode(audio, PCM_RATE, "mono")
    buffer = io.BytesIO()
    with av.open(buffer, "w", format="ogg") as out:
        stream = out.add_stream("libopus", rate=PCM_RATE, layout="mono")
        stream.bit_rate = 32000
        frame = av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="s16", layout="mono")
        frame.rate = PCM_RATE
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            out.mux(packet)
    return buffer.getvalue(), len(samples) / PCM_RATE, waveform(samples)


def pcm48(audio: bytes) -> bytes:
    """Audio → raw PCM for the voice connection (discord.PCMAudio reads it 20 ms at a time)."""
    return decode(audio, PCM_RATE, "stereo").tobytes()


_opus_source = ""


def _opus_candidates() -> list[tuple[str, str]]:
    found = []
    if system := ctypes.util.find_library("opus"):
        found.append(("système", system))
    found += [("Homebrew", p) for p in ("/opt/homebrew/lib/libopus.0.dylib", "/usr/local/lib/libopus.0.dylib") if Path(p).exists()]
    try:  # PyAV ships its own libopus: voice works even without Homebrew's
        import av
        base = Path(av.__file__).parent
        found += [("PyAV", str(p)) for p in sorted([*(base / ".dylibs").glob("libopus*.dylib"), *(base.parent / "av.libs").glob("libopus*.so*")])]
    except ImportError:
        pass
    return found


def load_opus() -> str:
    """Loads libopus, which voice needs to encode what the bot says; returns where it came from ('' if nowhere)."""
    global _opus_source
    if discord.opus.is_loaded():
        return _opus_source or "chargée"
    for label, path in _opus_candidates():
        try:
            discord.opus.load_opus(path)
        except Exception:  # noqa: BLE001 — try the next copy
            continue
        _opus_source = f"{label} ({path})"
        return _opus_source
    return ""


# ---------- REST: what the Connexions card checks, without a Gateway connection ----------

def _rest(token: str, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=API, headers={"Authorization": f"Bot {token}"}, timeout=10, transport=transport)


async def survey(token: str, owner_id: int, guild_id: int = 0, voice_id: int = 0,
                 transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """The bot's identity, its servers, the owner's membership, a private channel with him and the voice channel."""
    info: dict[str, Any] = {"bot": None, "application_id": None, "guilds": [], "guild": None, "owner_member": False, "owner": None,
                            "dm_channel": None, "voice_channel": None, "voice_channels": 0, "error": ""}
    async with _rest(token, transport) as http:
        me = await http.get("/users/@me")
        if me.status_code == 401:
            info["error"] = "jeton refusé par Discord (réinitialisez-le dans le portail et recollez-le)"
            return info
        me.raise_for_status()
        info["bot"] = me.json()
        app = await http.get("/oauth2/applications/@me")
        info["application_id"] = app.json()["id"] if app.status_code == 200 else info["bot"]["id"]
        guilds = (await http.get("/users/@me/guilds")).json()
        info["guilds"] = guilds
        gid = choose_guild([int(g["id"]) for g in guilds], guild_id)
        info["guild"] = next((g for g in guilds if int(g["id"]) == gid), None)
        if gid and owner_id:
            member = await http.get(f"/guilds/{gid}/members/{owner_id}")
            info["owner_member"] = member.status_code == 200
            if info["owner_member"]:
                info["owner"] = member.json().get("user")  # shown on the card: the account that will get the messages
        if owner_id:
            dm = await http.post("/users/@me/channels", json={"recipient_id": str(owner_id)})
            info["dm_channel"] = dm.json()["id"] if dm.status_code == 200 else None
        if gid:
            channels = (await http.get(f"/guilds/{gid}/channels")).json()
            voice = sorted((c for c in channels if c.get("type") == GUILD_VOICE), key=lambda c: (c.get("position", 0), int(c["id"])))
            info["voice_channels"] = len(voice)
            vid = choose_voice_channel([int(c["id"]) for c in voice], voice_id)
            info["voice_channel"] = next((c for c in voice if int(c["id"]) == vid), None)
    return info


async def send_rest(text: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
    """One private message to the owner through the REST API (`edwin alerts --send`, outside the worker)."""
    async with _rest(settings.discord_bot_token, transport) as http:
        dm = await http.post("/users/@me/channels", json={"recipient_id": str(settings.discord_owner_id)})
        dm.raise_for_status()
        for part in chunks(text):
            (await http.post(f"/channels/{dm.json()['id']}/messages", json={"content": part})).raise_for_status()


# ---------- the bot ----------

class _Client(discord.Client):
    def __init__(self, channel: "Discord", listen: bool) -> None:
        super().__init__(intents=discord.Intents(guilds=True, voice_states=True, dm_messages=listen))
        self.channel, self.listen = channel, listen

    async def on_ready(self) -> None:
        log.info("Discord: connected as %s, on %d server(s)", self.user, len(self.guilds))

    async def on_message(self, message: discord.Message) -> None:
        if self.listen:
            await self.channel.on_message(message)

    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState) -> None:
        if self.listen:
            await self.channel.on_voice_state(member, before, after)


def owner_moved(before: int | None, after: int | None, room: int) -> str | None:
    """« joined » when he enters the voice channel, « left » when he leaves it; None for the rest (muting, other channels)."""
    if after == room and before != room:
        return "joined"
    if before == room and after != room:
        return "left"
    return None


async def wait_for_member(room: Any, member_id: int, timeout: float, poll: float = 1.0) -> bool:
    """Whether `member_id` shows up in the voice channel within `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while True:
        if member_id in room.voice_states:
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(poll)


class Discord:
    """The owner's private conversation with the bot, `message_owner`, and live conversations in the voice channel."""

    def __init__(self, brain: Any = None, listen: bool = True) -> None:
        self.brain = brain
        self.client = _Client(self, listen)
        self._bubbles: bool | None = None  # whether Discord accepts voice bubbles from the bot (None: not tried yet)
        self._call_lock = asyncio.Lock()
        self._calls: set[asyncio.Task] = set()
        self._live: discord_live.LiveCall | None = None  # the conversation going on in the voice channel

    @property
    def owner_id(self) -> int:
        return settings.discord_owner_id

    async def run(self) -> None:
        if not settings.discord_bot_token or not self.owner_id:
            log.warning("Discord not configured (bot token or owner id missing)")
            return
        log.info("Discord: libopus %s", load_opus() or "MISSING (no voice for calls)")
        try:
            await self.client.start(settings.discord_bot_token)  # reconnects by itself after network drops
        except discord.LoginFailure:
            log.error("Discord: the bot token was refused; paste a fresh one in Réglages → Connexions → Discord")
        finally:
            if not self.client.is_closed():
                await self.client.close()

    # ---- incoming

    async def on_message(self, message: Any) -> None:
        if not is_owner_dm(message, self.owner_id):
            return
        try:
            await self.handle(message)
        except Exception:
            log.exception("Discord: failed to handle a message")

    async def handle(self, message: Any) -> None:
        text = (message.content or "").strip()
        audio = audio_attachment(message)
        if audio:
            heard, _ = await hearing.transcribe(await asyncio.to_thread(speech_samples, await audio.read()))
            text = f"{text}\n{heard}".strip() if heard else text
            if not text:
                await message.channel.send(f"Je n'ai rien entendu dans ce mémo vocal, {_title()}.")
                return
        if not text:
            return
        log.info("Discord ← %s", text[:80])
        async with message.channel.typing():
            reply = await self.brain.ask(text, "discord")
        if reply:
            await self.deliver(message.channel, reply, voice=audio is not None)

    # ---- outgoing

    async def deliver(self, channel: Any, text: str, voice: bool = False, audio: bytes | None = None) -> str:
        """Text (split if long), then the spoken version when asked; returns how the audio went out ('' if none)."""
        for part in chunks(text):
            await channel.send(part)
        if voice and (audio := audio or await self._speech(text)):
            return await self.send_voice(channel, audio)
        return ""

    async def _speech(self, text: str) -> bytes | None:
        try:
            return await tts.synthesize(text, language=tts.guess_language(text, "fr"))
        except Exception:
            log.exception("Discord: voice synthesis failed")
            return None

    async def send_voice(self, channel: Any, audio: bytes) -> str:
        """A real voice bubble when Discord takes it from the bot, otherwise the mp3 as an attachment."""
        if self._bubbles is not False:
            try:
                await self._voice_bubble(channel.id, audio)
                self._bubbles = True
                return "bulle vocale"
            except Exception as e:  # noqa: BLE001
                log.warning("Discord: voice message refused (%s); sending an mp3 instead", e)
                if self._bubbles is None:
                    self._bubbles = False  # never worked: stop trying until the next start
        await channel.send(file=discord.File(io.BytesIO(audio), filename=f"{settings.assistant_name.lower()}.mp3"))
        return "fichier audio"

    async def _voice_bubble(self, channel_id: int, audio: bytes) -> None:
        """Discord's voice message protocol: ask for an upload slot, upload the OGG there, post it with flag 8192."""
        ogg, duration, wave = await asyncio.to_thread(voice_message, audio)
        http = self.client.http
        slot = await http.request(Route("POST", "/channels/{channel_id}/attachments", channel_id=channel_id),
                                  json={"files": [{"id": "0", "filename": "voice-message.ogg", "file_size": len(ogg)}]})
        upload = slot["attachments"][0]
        async with httpx.AsyncClient(timeout=60) as web:
            (await web.put(upload["upload_url"], content=ogg, headers={"Content-Type": "audio/ogg"})).raise_for_status()
        await http.request(Route("POST", "/channels/{channel_id}/messages", channel_id=channel_id), json={
            "flags": VOICE_MESSAGE,
            "attachments": [{"id": "0", "filename": "voice-message.ogg", "uploaded_filename": upload["upload_filename"],
                             "duration_secs": round(duration, 2), "waveform": wave}],
        })

    async def _ready(self) -> None:
        try:
            await asyncio.wait_for(self.client.wait_until_ready(), 60)
        except (RuntimeError, TimeoutError) as e:
            raise RuntimeError("Discord n'est pas connecté (jeton ou réseau).") from e

    async def _owner_dm(self) -> Any:
        await self._ready()
        user = self.client.get_user(self.owner_id) or await self.client.fetch_user(self.owner_id)
        return user.dm_channel or await user.create_dm()

    async def message_owner(self, text: str, voice: bool = False) -> str:
        how = await self.deliver(await self._owner_dm(), text, voice)
        return "Message envoyé sur Discord." + (f" (avec la version audio : {how})" if how else "")

    # ---- calls

    def _voice_channel(self) -> Any | None:
        guilds = sorted(self.client.guilds, key=lambda g: g.id)
        gid = choose_guild([g.id for g in guilds], settings.discord_guild_id)
        guild = self.client.get_guild(gid) if gid else None
        if guild is None:
            return None
        rooms = sorted(guild.voice_channels, key=lambda c: (c.position, c.id))
        cid = choose_voice_channel([c.id for c in rooms], settings.discord_voice_channel_id)
        return guild.get_channel(cid) if cid else None

    async def call_owner(self, text: str) -> str:
        """Join the voice channel, notify him with the link, and when he joins (about a minute) tell him and talk
        with him; without the live voice modules, read the message aloud and leave."""
        async with self._call_lock:
            dm = await self._owner_dm()
            room = self._voice_channel()
            if room is None:
                return await self._leave_message(dm, text, None, "aucun salon vocal trouvé sur votre serveur privé")
            if not load_opus():
                return await self._leave_message(dm, text, None, "libopus est introuvable sur le Mac")
            if self.brain is not None and discord_live.unavailable() is None:
                return await self._call_live(dm, room, text)
            return await self._call_one_way(dm, room, text)  # no voice modules, or the card's « Appel test » (no brain there)

    async def _call_live(self, dm: Any, room: Any, text: str) -> str:
        try:
            call, close = await discord_live.open_call(self.brain, settings.discord_bot_token, room.guild.id, room.id, self.owner_id)
        except Exception as e:  # noqa: BLE001 — missing permission, encryption handshake, Node failing…
            log.warning("Discord: could not join %s: %s", room, e)
            return await self._leave_message(dm, text, None, f"impossible de rejoindre le salon vocal ({e or type(e).__name__})")
        try:
            await dm.send(f"{_title()}, je vous appelle : {channel_link(room.guild.id, room.id)}")
            if await wait_for_member(room, self.owner_id, CALL_WAIT):
                await asyncio.sleep(JOIN_SETTLE)
                return await self._converse(call, text)
        finally:
            await close()
        return await self._leave_message(dm, text, None, f"pas de réponse en {CALL_WAIT} secondes")

    async def _converse(self, call: "discord_live.LiveCall", opening: str) -> str:
        self._live, started = call, time.monotonic()
        try:
            await call.converse(opening)
        finally:
            self._live = None
        return f"Conversation terminée sur Discord : {call.turns} échange(s) en {max(1, round((time.monotonic() - started) / 60))} min."

    async def on_voice_state(self, member: Any, before: Any, after: Any) -> None:
        """He enters the voice channel: join him and listen. He leaves it: hang up."""
        if member.id != self.owner_id:
            return
        room = self._voice_channel()
        if room is None:
            return
        moved = owner_moved(getattr(before.channel, "id", None), getattr(after.channel, "id", None), room.id)
        if moved == "left" and self._live is not None:
            self._live.hang_up()
        elif moved == "joined" and self._live is None and not self._call_lock.locked():
            self._track(asyncio.create_task(self.join_owner(room)))

    async def join_owner(self, room: Any) -> str:
        """The owner is in the voice channel and nobody called: join him and talk."""
        reason = discord_live.unavailable() or (None if load_opus() else "libopus est introuvable sur le Mac")
        if reason:
            await (await self._owner_dm()).send(f"Je ne peux pas vous rejoindre dans le salon vocal, {_title()} : {reason}.")
            return f"Conversation impossible : {reason}."
        async with self._call_lock:
            try:
                call, close = await discord_live.open_call(self.brain, settings.discord_bot_token, room.guild.id, room.id, self.owner_id)
            except Exception as e:  # noqa: BLE001
                log.warning("Discord: could not join %s: %s", room, e)
                await (await self._owner_dm()).send(f"Je n'ai pas pu vous rejoindre dans le salon vocal, {_title()} : {e or type(e).__name__}.")
                return f"Conversation impossible : {e}."
            try:
                await asyncio.sleep(JOIN_SETTLE)
                return await self._converse(call, f"Je vous écoute, {_title()}.")
            finally:
                await close()

    async def _call_one_way(self, dm: Any, room: Any, text: str) -> str:
        speech = asyncio.create_task(self._speech(text))
        try:
            voice = await room.connect(timeout=30, reconnect=False, self_deaf=True)
        except Exception as e:  # noqa: BLE001 — missing permission, encryption handshake…
            log.warning("Discord: could not join %s: %s", room, e)
            return await self._leave_message(dm, text, speech, f"impossible de rejoindre le salon vocal ({e or type(e).__name__})")
        try:
            await dm.send(f"{_title()}, je vous appelle : {channel_link(room.guild.id, room.id)}")
            joined = await wait_for_member(room, self.owner_id, CALL_WAIT)
            audio = await speech
            if joined and audio:
                await asyncio.sleep(JOIN_SETTLE)
                await self._play(voice, audio)
                await asyncio.sleep(HANG_UP)
                return f"Appel passé : {_title()} a rejoint le salon et a entendu le message."
        finally:
            await voice.disconnect(force=True)
        return await self._leave_message(dm, text, speech, f"pas de réponse en {CALL_WAIT} secondes" if not joined
                                         else "la voix n'a pas pu être générée")

    async def _play(self, voice: Any, audio: bytes) -> None:
        pcm = SILENCE + await asyncio.to_thread(pcm48, audio)
        done = asyncio.Event()
        loop = asyncio.get_running_loop()
        voice.play(discord.PCMAudio(io.BytesIO(pcm)), after=lambda error: loop.call_soon_threadsafe(done.set))
        await asyncio.wait_for(done.wait(), len(pcm) / (PCM_RATE * 4) + 15)

    async def _leave_message(self, dm: Any, text: str, speech: asyncio.Task | None, reason: str) -> str:
        how = await self.deliver(dm, text, voice=True, audio=await speech if speech else None)
        return f"Appel sans réponse ({reason}) : message laissé sur Discord en texte" + (f" et en audio ({how})." if how else ".")

    def _track(self, task: asyncio.Task) -> None:
        """Keep a background call alive until it ends, and log how it went."""
        self._calls.add(task)

        def finished(t: asyncio.Task) -> None:
            self._calls.discard(t)
            if not t.cancelled():
                log.info("Discord call: %s", t.exception() or t.result())

        task.add_done_callback(finished)

    def call_in_background(self, text: str) -> str:
        """For the brain's tool: a call lasts minutes, the conversation that asked for it must not wait for it."""
        self._track(asyncio.create_task(self.call_owner(text)))
        if discord_live.unavailable() is None:
            return (f"Appel lancé sur Discord : il reçoit une notification avec le lien du salon vocal ; j'attends {CALL_WAIT} secondes. "
                    "S'il rejoint, je lui dis le message puis la conversation continue de vive voix (canal « appel discord ») ; "
                    "sinon je le laisse en texte et en audio.")
        return (f"Appel lancé sur Discord : il reçoit une notification avec le lien du salon vocal ; j'attends {CALL_WAIT} secondes, "
                "je lui lis le message s'il rejoint (sans pouvoir l'entendre), sinon je le laisse en texte et en audio.")


@asynccontextmanager
async def session() -> AsyncIterator[Discord]:
    """A short-lived connection for the Connexions card's tests (the worker keeps its own, which answers messages)."""
    channel = Discord(listen=False)
    client = channel.client
    await client.login(settings.discord_bot_token)
    runner = asyncio.create_task(client.connect(reconnect=False))
    ready = asyncio.create_task(client.wait_until_ready())
    try:
        await asyncio.wait({runner, ready}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
        if runner.done():
            runner.result()  # raises the connection error
            raise RuntimeError("La connexion à Discord s'est fermée.")
        if not ready.done():
            raise RuntimeError("Discord ne répond pas (30 s).")
        yield channel
    finally:
        ready.cancel()
        await client.close()
        runner.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await runner
