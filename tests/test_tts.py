"""Language guessing, voice choice and sentence splitting for the voice (no ElevenLabs call, no speaker)."""

import asyncio
import struct

import pytest

from jarvis.voice import tts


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
