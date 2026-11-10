"""The live conversation in a Discord voice channel: the wire to the Node process, the audio conversions,
the owner's voice shaped like a microphone, and who speaks when (his voice has priority). No Discord, no
Node, no ElevenLabs: the bridge, the brain and the listening are fakes."""

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from jarvis import tools
from jarvis.channels import discord as chan
from jarvis.channels import discord_live as live
from jarvis.voice import tts


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- the wire

def test_frames_survive_any_chopping_of_the_pipe():
    stream = live.frame("J", b'{"event":"joined"}') + live.frame("O", b"\x01\x02\x03") + live.frame("O", b"")
    for cut in (1, 2, 5, 7, len(stream)):
        reader, got = live.FrameReader(), []
        for i in range(0, len(stream), cut):
            got += reader.feed(stream[i:i + cut])
        assert got == [("J", b'{"event":"joined"}'), ("O", b"\x01\x02\x03"), ("O", b"")]


def test_an_incomplete_frame_waits_for_its_end():
    reader = live.FrameReader()
    whole = live.frame("O", b"abcdef")
    assert reader.feed(whole[:8]) == []
    assert reader.feed(whole[8:]) == [("O", b"abcdef")]


# ---------------------------------------------------------------- audio

def test_his_voice_comes_down_to_16_khz_mono():
    packet = np.full(960 * 2, 1200, dtype=np.int16).tobytes()  # 20 ms at 48 kHz stereo
    samples = live.to_16k_mono(packet)
    assert len(samples) == 320 and samples.dtype == np.int16 and set(samples.tolist()) == {1200}


def test_the_two_channels_are_averaged():
    stereo = np.tile(np.array([1000, 3000], dtype=np.int16), 960).tobytes()
    assert set(live.to_16k_mono(stereo).tolist()) == {2000}


def test_the_assistant_s_voice_goes_up_to_48_khz_stereo_in_20_ms_frames():
    up = live.Upsampler()
    second = np.full(24000, 500, dtype=np.int16).tobytes()  # one second at 24 kHz mono
    frames = up.feed(second)
    assert len(frames) == 50 and all(len(f) == live.PCM_FRAME for f in frames)
    assert set(np.frombuffer(b"".join(frames), dtype=np.int16).tolist()) == {500}
    assert up.flush() == []


def test_upsampling_does_not_depend_on_how_the_stream_is_cut():
    voice = (np.sin(np.arange(4800) / 20) * 8000).astype(np.int16).tobytes()
    whole = live.Upsampler()
    expected = b"".join(whole.feed(voice) + whole.flush())
    pieces = live.Upsampler()
    got = b""
    for i in range(0, len(voice), 333):  # odd sizes: chunks end in the middle of a sample
        got += b"".join(pieces.feed(voice[i:i + 333]))
    got += b"".join(pieces.flush())
    assert got == expected and len(got) == len(voice) * 4


def test_the_last_partial_frame_is_completed_with_silence():
    up = live.Upsampler()
    assert up.feed(np.full(100, 7, dtype=np.int16).tobytes()) == []
    (last,) = up.flush()
    samples = np.frombuffer(last, dtype=np.int16)
    assert len(last) == live.PCM_FRAME and set(samples[:400].tolist()) == {7} and set(samples[400:].tolist()) == {0}


# ---------------------------------------------------------------- his voice as a microphone

class LoudIsSpeech:
    def is_speech(self, data: bytes, rate: int) -> bool:
        return any(data)


def mic_at(now: list[float]) -> live.CallMic:
    return live.CallMic(vad=LoudIsSpeech(), clock=lambda: now[0])


def speech(samples: int) -> np.ndarray:
    return np.full(samples, 900, dtype=np.int16)


def queued(mic: live.CallMic) -> list[np.ndarray]:
    out = []
    while not mic.frames.empty():
        out.append(mic.frames.get_nowait())
    return out


def test_his_packets_become_80_ms_frames():
    async def go():
        mic = mic_at([0.0])
        for _ in range(9):  # nine 20 ms packets: two frames and a bit
            mic.feed(speech(320))
        return queued(mic)
    frames = run(go())
    assert [len(f) for f in frames] == [1280, 1280]


def test_silence_is_put_back_once_his_packets_stop():
    async def go():
        now = [10.0]
        mic = mic_at(now)
        mic.feed(speech(320))
        mic.tick()  # packets are still arriving: nothing yet
        early = queued(mic)
        now[0] += 0.2
        mic.tick()
        mic.tick()
        return early, queued(mic)
    early, frames = run(go())
    assert early == []
    assert [bool(f.any()) for f in frames] == [True, False, False]  # his last syllable completed, then silence
    assert all(len(f) == 1280 for f in frames)


def test_while_the_assistant_answers_nothing_is_queued_but_his_voice_is_noticed():
    async def go():
        mic = mic_at([0.0])
        mic.feed(speech(1280))  # said before the answer started: forgotten
        mic.hold()
        mic.feed(np.zeros(1280, dtype=np.int16))
        mic.feed(speech(1280 * 2))
        noticed_after_two = mic.speech.is_set()
        mic.feed(speech(1280))
        return noticed_after_two, mic.speech.is_set(), queued(mic), mic
    after_two, after_three, during, mic = run(go())
    assert (after_two, after_three, during) == (False, True, [])


def test_what_he_started_to_say_is_handed_back():
    async def go():
        mic = mic_at([0.0])
        mic.hold()
        for _ in range(6):
            mic.feed(np.zeros(1280, dtype=np.int16))
        mic.feed(speech(1280 * 3))
        mic.release(keep=True)
        return queued(mic), mic.speech.is_set()
    frames, still_set = run(go())
    assert [bool(f.any()) for f in frames] == [False, False, False, True, True, True]  # a little before, then his words
    assert still_set is False


def test_an_uninterrupted_answer_forgets_the_noise_heard_meanwhile():
    async def go():
        mic = mic_at([0.0])
        mic.hold()
        mic.feed(speech(1280))  # a cough: not enough to interrupt
        mic.release(keep=False)
        mic.feed(speech(1280))
        return len(queued(mic)), mic.speech.is_set()
    assert run(go()) == (1, False)


# ---------------------------------------------------------------- who speaks when

class FakeBridge:
    def __init__(self) -> None:
        self.idle, self.closed = asyncio.Event(), asyncio.Event()
        self.played, self.ends, self.stops = 0, 0, 0
        self.idle.set()

    def play(self, packet: bytes) -> None:
        self.played += 1

    def end_speech(self) -> None:
        self.ends += 1
        self.idle.set()

    def stop_speaking(self) -> None:
        self.stops += 1


class FakeBrain:
    """Says its reply word by word; `think` seconds pass before the first word."""

    def __init__(self, reply: str = "Il fait beau, Monsieur.", think: float = 0.0, on_ask=None) -> None:
        self.reply, self.think, self.on_ask = reply, think, on_ask
        self.asked: list[tuple[str, str]] = []
        self.interrupted = 0
        self._stop = asyncio.Event()

    async def ask(self, text, channel, on_text=None):
        self.asked.append((text, channel))
        if self.on_ask:
            self.on_ask()
        stop = asyncio.create_task(self._stop.wait())
        try:
            await asyncio.wait({stop}, timeout=self.think)
            if self._stop.is_set():
                return ""
            await on_text(self.reply)
            return self.reply
        finally:
            stop.cancel()

    async def interrupt(self):
        self.interrupted += 1
        self._stop.set()


@pytest.fixture
def voice(monkeypatch):
    """ElevenLabs replaced by 40 ms of sound per sentence; ready-made phrases by 20 ms."""
    spoken: list[str] = []

    async def fetch(self, sentence, previous, audio):
        spoken.append(sentence)
        await audio.put(np.full(960, 300, dtype=np.int16).tobytes())
        await audio.put(None)

    async def phrase(text, language):
        spoken.append(f"[{text}]")
        return np.full(480, 300, dtype=np.int16).tobytes()

    monkeypatch.setattr(tts.Speaker, "_fetch", fetch)
    monkeypatch.setattr(tts, "_phrase", phrase)
    monkeypatch.setattr(live.settings, "owner_title", "Monsieur")
    monkeypatch.setattr(tools, "conversation_over", False)
    return spoken


def a_call(brain, heard=()):
    """A call whose listening returns `heard` in turn, then waits for ever."""
    bridge, mic = FakeBridge(), live.CallMic(vad=LoudIsSpeech())
    lines = list(heard)

    async def listen(mic, **how):
        listen.how = how
        if lines:
            return lines.pop(0)
        await asyncio.Event().wait()

    return live.LiveCall(brain, bridge, mic, encode=lambda pcm: b"opus", listen=listen), bridge, mic, listen


def test_an_answer_is_spoken_into_the_call(voice):
    async def go():
        brain = FakeBrain()
        call, bridge, _mic, _ = a_call(brain)
        interrupted = await call.answer("Quel temps fait-il ?", "fr")
        return interrupted, brain, bridge
    interrupted, brain, bridge = run(go())
    assert interrupted is False and voice == ["Il fait beau, Monsieur."]
    assert brain.asked == [("Quel temps fait-il ?", "appel discord · langue: fr")]
    assert bridge.played == 2 and bridge.ends == 1 and bridge.stops == 0  # 40 ms of voice = two Opus frames


def test_his_voice_cuts_the_assistant_short(voice):
    async def go():
        brain = FakeBrain(think=5)
        call, bridge, mic, _ = a_call(brain)
        answering = asyncio.create_task(call.answer("Raconte-moi ta journée en détail.", "fr"))
        await asyncio.sleep(0.01)
        mic.feed(np.zeros(1280, dtype=np.int16))
        mic.feed(speech(1280 * 3))  # he starts talking while the assistant is still thinking
        interrupted = await asyncio.wait_for(answering, 2)
        waiting = []
        while not mic.frames.empty():
            waiting.append(bool(mic.frames.get_nowait().any()))
        return interrupted, brain, bridge, waiting
    interrupted, brain, bridge, waiting = run(go())
    assert interrupted is True
    assert brain.interrupted == 1 and bridge.stops == 1  # the thought is dropped and the channel goes quiet
    assert waiting == [False, True, True, True]  # and what he said is there to be heard


def test_he_can_cut_in_on_the_opening_line_too(voice, monkeypatch):
    async def slow(self, sentence, previous, audio):  # a voice that takes its time, so there is something to cut
        await asyncio.sleep(5)
    monkeypatch.setattr(tts.Speaker, "_fetch", slow)

    async def go():
        brain = FakeBrain()
        call, bridge, mic, _ = a_call(brain)
        opening = asyncio.create_task(call.open_with("Monsieur, voici un long point sur vos messages de la nuit."))
        await asyncio.sleep(0.01)
        mic.feed(speech(1280 * 3))
        return await asyncio.wait_for(opening, 2), brain, bridge, mic.frames.qsize()
    cut, brain, bridge, waiting = run(go())
    assert cut is True and bridge.stops == 1 and waiting == 3
    assert brain.interrupted == 0  # nothing was being thought: only the voice stops


def test_a_slow_answer_starts_with_one_moment(voice, monkeypatch):
    monkeypatch.setattr(live, "ACK_DELAY", 0.01)

    async def go():
        call, bridge, _mic, _ = a_call(FakeBrain(think=0.05))
        await call.answer("Cherche dans mes mails.", "fr")
        return bridge
    run(go())
    assert voice[0].startswith("[") and voice[1] == "Il fait beau, Monsieur."


def test_a_conversation_opens_listens_answers_and_ends_on_his_goodbye(voice):
    async def go():
        def goodbye():
            tools.conversation_over = len(brain.asked) == 2  # the brain calls end_conversation on the second turn
        brain = FakeBrain(on_ask=goodbye)
        call, bridge, _mic, listen = a_call(brain, heard=[("Quel temps fait-il ?", "fr"), ("", "fr"), ("Merci, à tout à l'heure.", "fr")])
        await asyncio.wait_for(call.converse("Monsieur, le serveur de production est tombé."), 2)
        return call, brain, listen
    call, brain, listen = run(go())
    assert voice[0] == "Monsieur, le serveur de production est tombé."
    assert [text for text, _ in brain.asked] == ["Quel temps fait-il ?", "Merci, à tout à l'heure."]  # the empty hearing is skipped
    assert call.turns == 2 and call.over.is_set() and tools.conversation_over is False
    assert listen.how["end_silence"] == live.END_SILENCE and listen.how["expect_address"] is True


def test_the_goodbye_is_said_once(voice):
    class SaysItTwice(FakeBrain):
        async def ask(self, text, channel, on_text=None):
            await on_text("Très bien, Monsieur, à tout à l'heure. ")
            tools.conversation_over = True  # end_conversation is called here…
            await on_text("Très bien, Monsieur, à tout à l'heure.")  # …and the model repeats itself
            return ""

    async def go():
        call, _bridge, _mic, _ = a_call(SaysItTwice())
        await call.answer("Merci, à tout à l'heure.", "fr")
    run(go())
    assert voice == ["Très bien, Monsieur, à tout à l'heure."]


def test_a_goodbye_that_comes_after_the_tool_is_still_said(voice):
    class ToolFirst(FakeBrain):
        async def ask(self, text, channel, on_text=None):
            tools.conversation_over = True
            await on_text("À tout à l'heure, Monsieur.")
            return ""

    async def go():
        call, _bridge, _mic, _ = a_call(ToolFirst())
        await call.answer("C'est tout, merci.", "fr")
    run(go())
    assert voice == ["À tout à l'heure, Monsieur."]


def test_long_silence_ends_the_call_politely(voice):
    async def go():
        call, _bridge, _mic, _ = a_call(FakeBrain(), heard=[None])
        await asyncio.wait_for(call.converse(), 2)
        return call
    call = run(go())
    assert voice == ["Je raccroche, Monsieur.", "À tout à l'heure."] and call.over.is_set()


def test_when_he_leaves_the_channel_the_conversation_stops_at_once(voice):
    async def go():
        brain = FakeBrain()
        call, _bridge, _mic, _ = a_call(brain)
        talking = asyncio.create_task(call.converse("Je vous écoute, Monsieur."))
        await asyncio.sleep(0.05)
        call.hang_up()
        await asyncio.wait_for(talking, 2)
        return brain
    assert run(go()).asked == []


def test_a_dropped_connection_ends_the_conversation(voice):
    async def go():
        call, bridge, _mic, _ = a_call(FakeBrain())
        talking = asyncio.create_task(call.converse())
        await asyncio.sleep(0.01)
        bridge.closed.set()
        await asyncio.wait_for(talking, 2)
        return call.over.is_set()
    assert run(go()) is True


# ---------------------------------------------------------------- the channel: calling him, joining him

OWNER = 111


@pytest.mark.parametrize(("before", "after", "moved"), [(None, 77, "joined"), (5, 77, "joined"), (77, None, "left"), (77, 5, "left"),
                                                        (77, 77, None), (None, 5, None), (5, None, None)])
def test_only_entering_or_leaving_the_voice_channel_counts(before, after, moved):
    assert chan.owner_moved(before, after, 77) == moved


class FakeDM:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, content=None, file=None):
        self.sent.append(content)


class FakeCall:
    def __init__(self) -> None:
        self.opening, self.turns, self.hung_up = None, 3, False

    async def converse(self, opening=""):
        self.opening = opening

    def hang_up(self) -> None:
        self.hung_up = True


@pytest.fixture
def bot(monkeypatch):
    monkeypatch.setattr(chan.settings, "discord_owner_id", OWNER)
    monkeypatch.setattr(chan.settings, "discord_bot_token", "secret-token")
    monkeypatch.setattr(chan.settings, "owner_title", "Monsieur")
    monkeypatch.setattr(chan, "load_opus", lambda: "test")
    monkeypatch.setattr(chan, "CALL_WAIT", 0.05)
    monkeypatch.setattr(chan, "JOIN_SETTLE", 0)
    monkeypatch.setattr(chan.discord_live, "unavailable", lambda: None)
    channel = chan.Discord(brain=object())
    channel.dm, channel.call, channel.closed, channel.opened = FakeDM(), FakeCall(), 0, []

    async def owner_dm():
        return channel.dm

    async def open_call(brain, token, guild_id, channel_id, owner_id):
        channel.opened.append((token, guild_id, channel_id, owner_id))

        async def close():
            channel.closed += 1
        return channel.call, close

    async def left(dm, text, speech, reason):
        return f"message laissé ({reason})"

    monkeypatch.setattr(channel, "_owner_dm", owner_dm)
    monkeypatch.setattr(channel, "_leave_message", left)
    monkeypatch.setattr(chan.discord_live, "open_call", open_call)
    return channel


def room(present: bool):
    return SimpleNamespace(id=77, guild=SimpleNamespace(id=10), voice_states={OWNER: object()} if present else {})


def test_a_call_he_answers_becomes_a_conversation(bot, monkeypatch):
    monkeypatch.setattr(bot, "_voice_channel", lambda: room(present=True))
    outcome = run(bot.call_owner("Un message de votre banque ne peut pas attendre."))
    assert outcome.startswith("Conversation terminée sur Discord : 3 échange(s)")
    assert bot.dm.sent == ["Monsieur, je vous appelle : https://discord.com/channels/10/77"]
    assert bot.opened == [("secret-token", 10, 77, OWNER)]
    assert bot.call.opening == "Un message de votre banque ne peut pas attendre."  # he is told why, then they talk
    assert bot.closed == 1 and bot._live is None


def test_a_call_he_does_not_answer_leaves_the_message(bot, monkeypatch):
    monkeypatch.setattr(bot, "_voice_channel", lambda: room(present=False))
    outcome = run(bot.call_owner("Urgent."))
    assert outcome == "message laissé (pas de réponse en 0.05 secondes)"
    assert bot.call.opening is None and bot.closed == 1  # the bot does not stay alone in the channel


def test_a_voice_channel_that_cannot_be_joined_leaves_the_message(bot, monkeypatch):
    async def refused(*_a):
        raise RuntimeError("le salon vocal ne répond pas")
    monkeypatch.setattr(chan.discord_live, "open_call", refused)
    monkeypatch.setattr(bot, "_voice_channel", lambda: room(present=True))
    assert run(bot.call_owner("Urgent.")) == "message laissé (impossible de rejoindre le salon vocal (le salon vocal ne répond pas))"
    assert bot.dm.sent == []  # no « je vous appelle » for a call that cannot happen


def test_without_the_voice_modules_the_call_stays_one_way(bot, monkeypatch):
    monkeypatch.setattr(chan.discord_live, "unavailable", lambda: "Node.js est introuvable")
    one_way = []

    async def call_one_way(dm, room_, text):
        one_way.append(text)
        return "Appel passé"
    monkeypatch.setattr(bot, "_call_one_way", call_one_way)
    monkeypatch.setattr(bot, "_voice_channel", lambda: room(present=True))
    assert run(bot.call_owner("Urgent.")) == "Appel passé" and one_way == ["Urgent."] and bot.opened == []


def state(channel_id):
    return SimpleNamespace(channel=SimpleNamespace(id=channel_id) if channel_id else None)


def test_when_he_enters_the_voice_channel_the_assistant_joins_and_listens(bot, monkeypatch):
    monkeypatch.setattr(bot, "_voice_channel", lambda: room(present=True))

    async def go():
        await bot.on_voice_state(SimpleNamespace(id=OWNER), state(None), state(77))
        await asyncio.gather(*bot._calls)
    run(go())
    assert bot.call.opening == "Je vous écoute, Monsieur." and bot.closed == 1


def test_someone_else_entering_changes_nothing(bot, monkeypatch):
    monkeypatch.setattr(bot, "_voice_channel", lambda: room(present=True))
    run(bot.on_voice_state(SimpleNamespace(id=999), state(None), state(77)))
    assert bot.opened == [] and not bot._calls


def test_when_he_leaves_the_assistant_hangs_up(bot, monkeypatch):
    monkeypatch.setattr(bot, "_voice_channel", lambda: room(present=True))
    bot._live = bot.call
    run(bot.on_voice_state(SimpleNamespace(id=OWNER), state(77), state(None)))
    assert bot.call.hung_up is True


def test_he_is_told_when_the_assistant_cannot_join_him(bot, monkeypatch):
    monkeypatch.setattr(chan.discord_live, "unavailable", lambda: "Node.js est introuvable")
    assert run(bot.join_owner(room(present=True))) == "Conversation impossible : Node.js est introuvable."
    assert bot.dm.sent == ["Je ne peux pas vous rejoindre dans le salon vocal, Monsieur : Node.js est introuvable."]
