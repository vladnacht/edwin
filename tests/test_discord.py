"""The Discord channel without Discord: who is answered, voice memos, the voice-bubble fallback, the call, the card's survey."""

import asyncio
import base64
import io
import json
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

from jarvis.channels import discord as chan

OWNER = 111111111111111111
STRANGER = 222222222222222222


class FakeBrain:
    def __init__(self, reply: str = "Bien reçu, Monsieur.") -> None:
        self.reply, self.asked = reply, []

    async def ask(self, text: str, channel: str) -> str:
        self.asked.append((text, channel))
        return self.reply


class FakeChannel:
    """A private conversation that records what the bot sends there."""

    id = 333

    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, content=None, file=None):
        self.sent.append({"content": content, "file": file.filename if file else None})

    def typing(self):
        class Typing:
            async def __aenter__(self):
                return None

            async def __aexit__(self, *exc):
                return False

        return Typing()


class FakeAttachment:
    def __init__(self, filename: str = "voice-message.ogg", content_type: str | None = "audio/ogg", data: bytes = b"ogg") -> None:
        self.filename, self.content_type, self.data = filename, content_type, data

    async def read(self) -> bytes:
        return self.data


def message(author: int = OWNER, text: str = "", bot: bool = False, guild=None, attachments=(), voice: bool = False):
    return SimpleNamespace(author=SimpleNamespace(id=author, bot=bot), content=text, guild=guild, channel=FakeChannel(),
                           attachments=list(attachments), flags=SimpleNamespace(voice=voice))


@pytest.fixture
def bot(monkeypatch):
    """A Discord channel owned by OWNER whose speech and transcription are fakes (no ElevenLabs, no Whisper)."""
    monkeypatch.setattr(chan.settings, "discord_owner_id", OWNER)
    monkeypatch.setattr(chan.settings, "owner_title", "Monsieur")
    heard: list[bytes] = []

    async def transcribe(samples):
        return "Quel temps fait-il ?", "fr"

    async def synthesize(text, language=None):
        return b"mp3:" + text.encode()

    def samples(data):
        heard.append(data)
        return np.zeros(16000, dtype=np.int16)

    monkeypatch.setattr(chan.hearing, "transcribe", transcribe)
    monkeypatch.setattr(chan.tts, "synthesize", synthesize)
    monkeypatch.setattr(chan, "speech_samples", samples)
    channel = chan.Discord(FakeBrain())
    channel.heard = heard
    return channel


def run(coro):
    return asyncio.run(coro)


# ---------- who is answered ----------

def test_only_private_messages_from_the_owner_are_accepted():
    assert chan.is_owner_dm(message(OWNER), OWNER)
    assert not chan.is_owner_dm(message(STRANGER), OWNER)
    assert not chan.is_owner_dm(message(OWNER, guild=SimpleNamespace(id=5)), OWNER)  # the owner, but in a server
    assert not chan.is_owner_dm(message(OWNER, bot=True), OWNER)
    assert not chan.is_owner_dm(message(OWNER), 0)  # no owner configured: nobody is answered


def test_a_stranger_gets_no_answer(bot):
    msg = message(STRANGER, "Salut le bot")
    run(bot.on_message(msg))
    assert bot.brain.asked == []
    assert msg.channel.sent == []


def test_a_message_in_a_server_is_ignored_even_from_the_owner(bot):
    msg = message(OWNER, "Edwin, tu es là ?", guild=SimpleNamespace(id=5))
    run(bot.on_message(msg))
    assert bot.brain.asked == []


def test_the_owner_is_answered_in_text_in_the_same_conversation(bot):
    msg = message(OWNER, "  Quelle heure est-il ?  ")
    run(bot.on_message(msg))
    assert bot.brain.asked == [("Quelle heure est-il ?", "discord")]
    assert msg.channel.sent == [{"content": "Bien reçu, Monsieur.", "file": None}]


def test_a_failure_while_answering_never_reaches_discord_py(bot):
    async def broken(text, channel):
        raise RuntimeError("Claude is unreachable")

    bot.brain.ask = broken
    run(bot.on_message(message(OWNER, "Bonjour")))  # logged, not raised (the Gateway connection must survive)


# ---------- voice memos ----------

@pytest.mark.parametrize(("attachment", "voice", "found"), [
    (FakeAttachment(), True, True),                                         # a Discord voice memo
    (FakeAttachment("note.m4a", None), False, True),                        # an audio file by its extension
    (FakeAttachment("enregistrement", "audio/mpeg"), False, True),          # by its type
    (FakeAttachment("photo.jpg", "image/jpeg"), False, False),
])
def test_audio_attachments_are_recognised(attachment, voice, found):
    assert (chan.audio_attachment(message(attachments=[attachment], voice=voice)) is attachment) is found


def test_a_voice_memo_is_transcribed_and_answered_in_text_and_voice(bot, monkeypatch):
    sent_voice = []

    async def send_voice(channel, audio):
        sent_voice.append(audio)
        return "bulle vocale"

    monkeypatch.setattr(bot, "send_voice", send_voice)
    msg = message(OWNER, attachments=[FakeAttachment(data=b"OggS-memo")], voice=True)
    run(bot.on_message(msg))
    assert bot.heard == [b"OggS-memo"]
    assert bot.brain.asked == [("Quel temps fait-il ?", "discord")]
    assert msg.channel.sent == [{"content": "Bien reçu, Monsieur.", "file": None}]
    assert sent_voice == ["mp3:Bien reçu, Monsieur.".encode()]


def test_a_text_typed_with_the_memo_is_kept(bot, monkeypatch):
    monkeypatch.setattr(bot, "send_voice", lambda channel, audio: asyncio.sleep(0, ""))
    run(bot.on_message(message(OWNER, "Pour demain :", attachments=[FakeAttachment()], voice=True)))
    assert bot.brain.asked == [("Pour demain :\nQuel temps fait-il ?", "discord")]


def test_a_silent_memo_gets_a_polite_word_and_no_brain_call(bot, monkeypatch):
    async def nothing(samples):
        return "", "fr"

    monkeypatch.setattr(chan.hearing, "transcribe", nothing)
    msg = message(OWNER, attachments=[FakeAttachment()], voice=True)
    run(bot.on_message(msg))
    assert bot.brain.asked == []
    assert msg.channel.sent == [{"content": "Je n'ai rien entendu dans ce mémo vocal, Monsieur.", "file": None}]


def test_without_a_voice_bubble_the_audio_goes_as_an_mp3_and_is_not_retried(bot, monkeypatch):
    tries = []

    async def refused(channel_id, audio):
        tries.append(channel_id)
        raise RuntimeError("400 Bad Request (error code: 50161)")

    monkeypatch.setattr(bot, "_voice_bubble", refused)
    dm = FakeChannel()
    assert run(bot.send_voice(dm, b"mp3")) == "fichier audio"
    assert run(bot.send_voice(dm, b"mp3")) == "fichier audio"
    assert tries == [333]  # tried once, then straight to the attachment
    assert [m["file"] for m in dm.sent] == ["edwin.mp3", "edwin.mp3"]


def test_once_a_voice_bubble_worked_a_later_failure_does_not_disable_them(bot, monkeypatch):
    results = iter([None, RuntimeError("network blip"), None])

    async def bubble(channel_id, audio):
        outcome = next(results)
        if outcome:
            raise outcome

    monkeypatch.setattr(bot, "_voice_bubble", bubble)
    dm = FakeChannel()
    assert [run(bot.send_voice(dm, b"mp3")) for _ in range(3)] == ["bulle vocale", "fichier audio", "bulle vocale"]


# ---------- audio conversions (PyAV) ----------

def tone_wav(seconds: float = 1.0, rate: int = 48000) -> bytes:
    import av

    t = np.arange(int(seconds * rate)) / rate
    samples = (np.sin(2 * np.pi * 440 * t) * 12000).astype(np.int16)
    buffer = io.BytesIO()
    with av.open(buffer, "w", format="wav") as out:
        stream = out.add_stream("pcm_s16le", rate=rate, layout="mono")
        frame = av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="s16", layout="mono")
        frame.rate = rate
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            out.mux(packet)
    return buffer.getvalue()


def has_opus_encoder() -> bool:
    import av

    try:
        av.codec.Codec("libopus", "w")
        return True
    except Exception:
        return False


@pytest.mark.skipif(not has_opus_encoder(), reason="this PyAV build has no Opus encoder")
def test_a_voice_message_is_ogg_opus_with_its_duration_and_waveform_and_whisper_can_read_it():
    ogg, duration, wave = chan.voice_message(tone_wav(1.0))
    assert ogg[:4] == b"OggS"
    assert duration == pytest.approx(1.0)
    assert len(base64.b64decode(wave)) == 256
    samples = chan.speech_samples(ogg)  # the same path as a memo recorded by the Discord app
    assert samples.dtype == np.int16 and len(samples) == pytest.approx(16000, abs=400)


def test_voice_is_played_as_48_khz_stereo_pcm():
    assert len(chan.pcm48(tone_wav(0.5))) == 48000 * 2 * 2 // 2


def test_the_waveform_is_scaled_to_255_at_the_loudest_point():
    samples = np.concatenate([np.zeros(1000, np.int16), np.full(1000, 8000, np.int16)])
    bars = base64.b64decode(chan.waveform(samples))
    assert len(bars) == 256 and max(bars) == 255 and bars[0] == 0
    assert base64.b64decode(chan.waveform(np.zeros(0, np.int16))) == b"\0"


# ---------- long replies, server and channel choice, links ----------

def test_long_replies_are_split_into_discord_sized_messages_at_line_breaks():
    text = "\n".join(f"ligne {i} " + "x" * 90 for i in range(50))
    parts = chan.chunks(text)
    assert all(len(p) <= 2000 for p in parts) and len(parts) == 3
    assert "\n".join(parts) == text
    assert [len(p) for p in chan.chunks("y" * 4500)] == [2000, 2000, 500]
    assert chan.chunks("  \n ") == []


@pytest.mark.parametrize(("guilds", "configured", "chosen"), [
    ([10], 0, 10),          # the bot is on one server: that is the private one
    ([10, 20], 0, None),    # several: the owner must say which
    ([10, 20], 20, 20),
    ([10], 30, None),       # configured, but the bot is not on it
    ([], 0, None),
])
def test_the_private_server_is_found_when_the_bot_is_only_on_one(guilds, configured, chosen):
    assert chan.choose_guild(guilds, configured) == chosen


@pytest.mark.parametrize(("rooms", "configured", "chosen"), [
    ([7, 8], 0, 7), ([7, 8], 8, 8), ([7, 8], 9, None), ([], 0, None),
])
def test_the_voice_channel_is_the_configured_one_or_the_first(rooms, configured, chosen):
    assert chan.choose_voice_channel(rooms, configured) == chosen


def test_links():
    assert chan.channel_link(1, 2) == "https://discord.com/channels/1/2"
    url = chan.invite_url(42)
    assert "client_id=42" in url and "scope=bot" in url and f"permissions={chan.PERMISSIONS}" in url
    assert chan.PERMISSIONS == 3247104  # view, send, attach, history, connect, speak — nothing administrative


# ---------- the call ----------

class FakeRoom:
    def __init__(self, joins_after: int | None) -> None:
        self.id, self.guild = 77, SimpleNamespace(id=10)
        self.polls, self.joins_after, self.voice = 0, joins_after, None

    @property
    def voice_states(self) -> dict:
        self.polls += 1
        return {OWNER: object()} if self.joins_after is not None and self.polls > self.joins_after else {}

    async def connect(self, **kwargs):
        self.voice = FakeVoice()
        return self.voice


class FakeVoice:
    def __init__(self) -> None:
        self.played, self.left = [], False

    def play(self, source, after):
        self.played.append(source)
        after(None)

    async def disconnect(self, force=False):
        self.left = True


@pytest.fixture
def calling(bot, monkeypatch):
    dm = FakeChannel()

    async def owner_dm():
        return dm

    monkeypatch.setattr(bot, "_owner_dm", owner_dm)
    monkeypatch.setattr(chan, "load_opus", lambda: "test")
    monkeypatch.setattr(chan.discord_live, "unavailable", lambda: "Node.js est introuvable")  # the one-way call, as before
    monkeypatch.setattr(chan, "pcm48", lambda audio: b"\0" * 3840)
    monkeypatch.setattr(chan, "CALL_WAIT", 0.05)
    monkeypatch.setattr(chan, "JOIN_SETTLE", 0)
    monkeypatch.setattr(chan, "HANG_UP", 0)

    def with_room(room):
        monkeypatch.setattr(bot, "_voice_channel", lambda: room)
        return dm

    return with_room


def test_wait_for_member_sees_him_arrive_and_gives_up_after_the_timeout():
    assert run(chan.wait_for_member(FakeRoom(joins_after=2), OWNER, timeout=1, poll=0.001))
    assert not run(chan.wait_for_member(FakeRoom(joins_after=None), OWNER, timeout=0.01, poll=0.001))


def test_an_answered_call_notifies_him_with_the_link_speaks_and_leaves(bot, calling):
    room = FakeRoom(joins_after=0)
    dm = calling(room)
    outcome = run(bot.call_owner("Le serveur de production est tombé."))
    assert outcome.startswith("Appel passé")
    assert dm.sent == [{"content": "Monsieur, je vous appelle : https://discord.com/channels/10/77", "file": None}]
    assert len(room.voice.played) == 1 and room.voice.left


def test_an_unanswered_call_leaves_the_message_in_text_and_audio(bot, calling, monkeypatch):
    monkeypatch.setattr(bot, "send_voice", lambda channel, audio: asyncio.sleep(0, "bulle vocale"))
    room = FakeRoom(joins_after=None)
    dm = calling(room)
    outcome = run(bot.call_owner("Le serveur de production est tombé."))
    assert "sans réponse" in outcome and "bulle vocale" in outcome
    assert [m["content"] for m in dm.sent] == ["Monsieur, je vous appelle : https://discord.com/channels/10/77",
                                               "Le serveur de production est tombé."]
    assert room.voice.played == [] and room.voice.left


def test_without_a_voice_channel_the_message_is_left_at_once(bot, calling, monkeypatch):
    monkeypatch.setattr(bot, "send_voice", lambda channel, audio: asyncio.sleep(0, "fichier audio"))
    dm = calling(None)
    outcome = run(bot.call_owner("Urgent."))
    assert "aucun salon vocal" in outcome
    assert [m["content"] for m in dm.sent] == ["Urgent."]


# ---------- the Connexions card's survey (REST, mocked) ----------

def discord_api(guilds: list[dict], token_ok: bool = True, owner_member: bool = True) -> httpx.MockTransport:
    channels = [{"id": "900", "type": 0, "name": "général", "position": 0},
                {"id": "902", "type": 2, "name": "Salon 2", "position": 1},
                {"id": "901", "type": 2, "name": "Général", "position": 0}]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bot secret-token"
        path = request.url.path.removeprefix("/api/v10")
        if not token_ok:
            return httpx.Response(401, json={"message": "401: Unauthorized"})
        routes = {
            ("GET", "/users/@me"): (200, {"id": "555", "username": "Edwin"}),
            ("GET", "/oauth2/applications/@me"): (200, {"id": "555"}),
            ("GET", "/users/@me/guilds"): (200, guilds),
            ("GET", f"/guilds/10/members/{OWNER}"): (200, {"user": {"id": str(OWNER), "username": "vladnacht", "global_name": "Kamal"}})
            if owner_member else (404, {"message": "Unknown Member"}),
            ("POST", "/users/@me/channels"): (200, {"id": "4242"}),
            ("GET", "/guilds/10/channels"): (200, channels),
        }
        if request.method == "POST" and path == "/users/@me/channels":
            assert json.loads(request.content) == {"recipient_id": str(OWNER)}
        status, body = routes.get((request.method, path), (404, {"message": "not mocked"}))
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handler)


def test_the_survey_finds_the_bot_the_server_the_owner_and_the_first_voice_channel():
    info = run(chan.survey("secret-token", OWNER, transport=discord_api([{"id": "10", "name": "Edwin"}])))
    assert info["bot"]["username"] == "Edwin" and info["application_id"] == "555"
    assert info["guild"]["name"] == "Edwin" and info["owner_member"] and info["dm_channel"] == "4242"
    assert info["owner"]["global_name"] == "Kamal"  # the card shows who will receive the messages
    assert info["voice_channel"]["name"] == "Général" and info["voice_channels"] == 2


def test_the_survey_says_when_the_token_is_refused():
    info = run(chan.survey("secret-token", OWNER, transport=discord_api([], token_ok=False)))
    assert info["bot"] is None and "jeton refusé" in info["error"]


def test_the_survey_does_not_guess_between_several_servers():
    info = run(chan.survey("secret-token", OWNER, transport=discord_api([{"id": "10", "name": "A"}, {"id": "11", "name": "B"}])))
    assert info["guild"] is None and info["voice_channel"] is None and info["dm_channel"] == "4242"


def test_the_survey_notices_the_owner_is_not_on_the_server():
    info = run(chan.survey("secret-token", OWNER, transport=discord_api([{"id": "10", "name": "Edwin"}], owner_member=False)))
    assert info["owner_member"] is False and info["owner"] is None
