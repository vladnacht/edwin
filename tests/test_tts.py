"""Language guessing, voice choice, sentence splitting and the voice's lip cues (no ElevenLabs call, no speaker)."""

import asyncio
import base64
import struct
from types import SimpleNamespace

import numpy as np
import pytest

from jarvis.voice import tts
from jarvis.web import events


@pytest.mark.parametrize(("sentence", "language"), [
    ("Bonjour Monsieur, il fait très beau aujourd'hui.", "fr"),
    ("Je vous ai envoyé le message pour demain.", "fr"),
    ("Voilà, c'est fait.", "fr"),  # no common word, but accents count as French
    ("Good morning Sir, it is a beautiful day.", "en"),
    ("I have sent the message for you.", "en"),
    ("« Yes, that is the one you want »", "en"),  # quotes and punctuation are stripped before matching
])
def test_language_is_guessed_per_sentence(sentence, language):
    assert tts.guess_language(sentence, None) == language


@pytest.mark.parametrize("fallback", ["fr", "en", None])
def test_an_undecidable_sentence_gets_the_fallback(fallback):
    assert tts.guess_language("OK, 18 h 30.", fallback) == fallback


def test_a_conversation_can_mix_languages_sentence_by_sentence():
    reply = "Voici le résumé de la réunion. The next meeting is on Monday."
    first, second = tts._SENTENCE_END.split(reply)
    assert [tts.guess_language(first, "fr"), tts.guess_language(second, "fr")] == ["fr", "en"]


def test_each_language_prefers_its_own_voice(monkeypatch):
    monkeypatch.setattr(tts.settings, "voice_id", "any")
    monkeypatch.setattr(tts.settings, "voice_id_fr", "native-fr")
    monkeypatch.setattr(tts.settings, "voice_id_en", "native-en")
    assert tts.voice_for("fr") == "native-fr"
    assert tts.voice_for("en") == "native-en"
    assert tts.voice_for(None) == "native-fr"  # unknown language: French, the owner's


def test_the_bilingual_voice_is_used_when_there_is_no_native_one(monkeypatch):
    monkeypatch.setattr(tts.settings, "voice_id", "bilingual")
    monkeypatch.setattr(tts.settings, "voice_id_fr", "")
    monkeypatch.setattr(tts.settings, "voice_id_en", "")
    assert tts.voice_for("fr") == tts.voice_for("en") == "bilingual"


def test_a_single_native_voice_serves_both_languages(monkeypatch):
    monkeypatch.setattr(tts.settings, "voice_id", "")
    monkeypatch.setattr(tts.settings, "voice_id_fr", "only-fr")
    monkeypatch.setattr(tts.settings, "voice_id_en", "")
    assert tts.voice_for("en") == "only-fr"


def test_markdown_and_links_are_not_spoken():
    spoken = tts.clean("**Voici** le [lien](https://example.com/a?b=1) et `du code`\n\n# Titre > citation, https://example.com/x")
    assert spoken == "Voici le lien et du code Titre citation,"


@pytest.mark.parametrize(("text", "sentences"), [
    ("Bonjour Monsieur. Il fait beau ! Vraiment ? Oui…", ["Bonjour Monsieur.", "Il fait beau !", "Vraiment ?", "Oui…"]),
    ("Première ligne\nSeconde ligne", ["Première ligne", "Seconde ligne"]),
    ("Il est 18.30 environ", ["Il est 18.30 environ"]),  # a dot inside a number does not end the sentence
])
def test_replies_are_split_into_sentences(text, sentences):
    assert tts._SENTENCE_END.split(text) == sentences


def feed_deltas(deltas: list[str]) -> tuple[list[str], str]:
    """Streams text deltas through a Speaker whose audio side is cut off; returns (sentences handed over, left pending)."""

    async def scenario() -> tuple[list[str], str]:
        speaker = tts.Speaker("fr")
        handed: list[str] = []

        async def record(sentence: str) -> None:
            handed.append(sentence)

        speaker._enqueue = record
        for delta in deltas:
            await speaker.feed(delta)
        pending = speaker._pending
        speaker._player.cancel()
        return handed, pending

    return asyncio.run(scenario())


def test_streamed_text_is_spoken_sentence_by_sentence():
    handed, pending = feed_deltas(["Bonjour Mon", "sieur. Il fait ", "beau ! Et v"])
    assert handed == ["Bonjour Monsieur.", "Il fait beau !"]
    assert pending == "Et v"


def test_a_long_first_sentence_starts_at_its_first_comma():
    handed, pending = feed_deltas(["Voici une première phrase assez longue, qui continue encore"])
    assert handed == ["Voici une première phrase assez longue,"]
    assert pending == "qui continue encore"


def test_loudness_of_silence_and_of_a_loud_signal():
    assert tts._loudness(b"") == 0.0
    assert tts._loudness(struct.pack("<4h", 0, 0, 0, 0)) == 0.0
    assert tts._loudness(struct.pack("<4h", 6000, -6000, 6000, -6000)) == pytest.approx(1.0)


# ---------- the voice played with its lip cues (fake ElevenLabs, fake speakers) ----------



def sentence_audio(text: str) -> bytes:
    """A deterministic stand-in for a sentence's voice: 40 ms per character, a loud tone."""
    samples = int(tts.PCM_RATE * 0.04 * len(text))
    t = np.arange(samples) / tts.PCM_RATE
    return (6000 * np.sin(2 * np.pi * 180 * t)).astype(np.int16).tobytes()


class FakeTTS:
    """ElevenLabs' two streams: plain chunks of 1024 bytes, or timed parts of half a second with their letters."""

    def __init__(self, timed_fails: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self.timed_fails = timed_fails

    async def stream(self, voice, *, text, **options):
        self.calls.append(("plain", text))
        audio = sentence_audio(text)
        for i in range(0, len(audio), 1024):
            yield audio[i:i + 1024]

    async def stream_with_timestamps(self, voice, *, text, **options):
        self.calls.append(("timed", text))
        if self.timed_fails:
            raise ConnectionError("timed stream refused")
        audio, step = sentence_audio(text), tts.PCM_RATE  # 0.5 s of int16 audio per part
        for k, i in enumerate(range(0, len(audio), step)):
            aligned = None
            if k == 0:
                aligned = SimpleNamespace(characters=list(text), character_start_times_seconds=[0.04 * j for j in range(len(text))],
                                          character_end_times_seconds=[0.04 * (j + 1) for j in range(len(text))])
            yield SimpleNamespace(audio_base_64=base64.b64encode(audio[i:i + step]).decode(), alignment=aligned)


class FakeOutput:
    def __init__(self, **_options) -> None:
        self.latency = 0.03
        self.written = b""
        self.writes: list[bytes] = []
        self.ended = ""

    def start(self) -> None: ...
    def write(self, data: bytes) -> None:
        self.written += data
        self.writes.append(data)

    def stop(self) -> None: self.ended = "stop"
    def abort(self) -> None: self.ended = "abort"
    def close(self) -> None: ...


@pytest.fixture
def voice_rig(monkeypatch):
    """Fake ElevenLabs and speakers; records the outputs, the status events and the lip cues."""
    fake = FakeTTS()
    outputs: list[FakeOutput] = []
    fired: list[str] = []
    cues: list[dict] = []

    def output(**options) -> FakeOutput:
        outputs.append(FakeOutput(**options))
        return outputs[-1]

    monkeypatch.setattr(tts, "sd", SimpleNamespace(RawOutputStream=output), raising=False)
    monkeypatch.setattr(tts, "_client_for_now", lambda: SimpleNamespace(text_to_speech=fake))
    monkeypatch.setattr(tts, "voice_for", lambda language: "voice")
    monkeypatch.setattr(events, "fire", lambda kind, **data: fired.append(kind))
    monkeypatch.setattr(events, "level", lambda value: None)
    monkeypatch.setattr(events, "voice", lambda **cue: cues.append(cue))
    return SimpleNamespace(fake=fake, outputs=outputs, fired=fired, cues=cues)


def speak(text_deltas: list[str]) -> None:
    async def scenario() -> None:
        speaker = tts.Speaker("fr")
        for delta in text_deltas:
            await speaker.feed(delta)
        await speaker.finish()

    asyncio.run(scenario())


FIRST = "Bonjour Monsieur, votre premier rendez-vous est à dix heures."  # 61 characters, about 2.4 s


def test_the_first_sentence_never_waits_for_the_timed_stream(voice_rig):
    speak([FIRST + " Le second suit."])
    assert voice_rig.fake.calls[0] == ("plain", FIRST)


def test_a_sentence_with_enough_voice_before_it_comes_with_its_letters(voice_rig):
    speak([FIRST + " Le second suit."])
    assert voice_rig.fake.calls[1] == ("timed", "Le second suit.")
    marks = [m for cue in voice_rig.cues for m in cue.get("marks", [])]
    assert [text for text, _ in marks] == ["Le second suit."]
    first_frame = marks[0][1][0]
    assert first_frame == pytest.approx(len(sentence_audio(FIRST)) / 2 / tts.PCM_RATE * 50, abs=1)  # right after the first


def test_a_sentence_right_after_a_short_one_stays_plain(voice_rig):
    speak(["Oui. D'accord, Monsieur."])
    assert [mode for mode, _ in voice_rig.fake.calls] == ["plain", "plain"]


def test_the_voice_written_is_exactly_the_voice_received(voice_rig):
    speak([FIRST + " Le second suit."])
    (out,) = voice_rig.outputs
    assert out.written == sentence_audio(FIRST) + sentence_audio("Le second suit.")
    assert out.ended == "stop"
    assert voice_rig.fired == ["speaking"]


def test_the_cues_cover_the_whole_voice_in_a_few_events(voice_rig):
    speak([FIRST + " Le second suit."])
    frames = [cue for cue in voice_rig.cues if "env" in cue]
    total = sum(len(cue["env"]) for cue in frames)
    assert total == pytest.approx((len(sentence_audio(FIRST)) + len(sentence_audio("Le second suit."))) / 2 / tts.PCM_RATE * 50, abs=2)
    assert [cue["f0"] for cue in frames] == sorted(cue["f0"] for cue in frames)
    assert len(voice_rig.cues) < 12  # about 3 s of voice, written in 100 ms slices: far fewer events than writes


def test_a_failing_timed_stream_falls_back_to_the_plain_one(voice_rig):
    voice_rig.fake.timed_fails = True
    speak([FIRST + " Le second suit."])
    assert voice_rig.fake.calls[1:] == [("timed", "Le second suit."), ("plain", "Le second suit.")]
    assert voice_rig.outputs[0].written.endswith(sentence_audio("Le second suit."))


def test_a_voice_cut_short_tells_the_face_to_close_its_mouth(voice_rig):
    async def scenario() -> None:
        speaker = tts.Speaker("fr")
        await speaker.feed(FIRST + " ")
        while not voice_rig.outputs or not voice_rig.outputs[0].written:
            await asyncio.sleep(0.001)
        speaker.cancel()
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    assert "stop" in voice_rig.cues[-1]
    assert voice_rig.outputs[0].ended == "abort"


def test_a_fixed_phrase_sends_all_its_cues_with_its_first_slice(voice_rig):
    asyncio.run(tts._play_pcm(sentence_audio("Un instant, Monsieur.")))
    frames = [cue for cue in voice_rig.cues if "env" in cue]
    assert len(frames) == 1 and len(frames[0]["env"]) == pytest.approx(0.04 * 21 * 50, abs=1)


def test_a_player_that_takes_audio_only_never_gets_letters(voice_rig):
    """The Discord call plays the voice itself and reads bytes only: its sentences stay plain."""

    class AudioOnly(tts.Speaker):
        async def _play_all(self, audio) -> None:
            while audio is not None:
                while (item := await audio.get()) is not None:
                    assert isinstance(item, bytes)
                audio = await self._sentences.get()

    async def scenario() -> None:
        speaker = AudioOnly("fr")
        await speaker.feed(FIRST + " Le second suit. ")
        await speaker.finish()

    asyncio.run(scenario())
    assert [mode for mode, _ in voice_rig.fake.calls] == ["plain", "plain"]


def test_the_timed_stream_s_half_seconds_are_written_in_short_slices(voice_rig):
    speak([FIRST + " Le second suit."])
    sizes = [len(chunk) for chunk in voice_rig.outputs[0].writes]
    assert max(sizes) <= tts.WRITE_MAX
