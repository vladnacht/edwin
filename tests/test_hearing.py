"""Whisper output filtering and name detection (no microphone, no model)."""

import asyncio

import numpy as np
import pytest

from jarvis.voice import hearing


def segment(text: str, no_speech_prob: float = 0.0) -> dict:
    return {"text": text, "no_speech_prob": no_speech_prob}


@pytest.fixture
def whisper(monkeypatch, name_edwin):
    """Runs `hearing.transcribe` against a canned Whisper result; returns the list of languages requested."""
    monkeypatch.setattr(hearing, "has_quick_model", lambda: False)
    monkeypatch.setattr(hearing, "_last_language", "fr")
    requested: list[str | None] = []
    canned: dict = {}

    def fake_transcribe(samples, language=None, quick=False):
        requested.append(language)
        return canned["result"]

    monkeypatch.setattr(hearing, "_transcribe", fake_transcribe)

    def run(segments: list[dict], language: str = "fr") -> tuple[str, str]:
        canned["result"] = {"text": " ".join(s["text"] for s in segments), "language": language, "segments": segments}
        return asyncio.run(hearing.transcribe(np.zeros(160, dtype=np.int16)))

    run.requested = requested
    return run


@pytest.mark.parametrize("invented", [
    "Sous-titres réalisés par la communauté d'Amara.org",
    "Sous-titrage ST' 501",
    "Merci d'avoir regardé cette vidéo !",
    "Thanks for watching!",
    "Thank you for watching.",
    "Thank you.",
    "Merci.",
    "Bye",
    "The end",
])
def test_whisper_inventions_are_dropped(whisper, invented):
    assert whisper([segment(invented)]) == ("", "fr")


def test_echo_of_the_name_hint_is_dropped(whisper):
    assert whisper([segment("Edwin, l'assistant.")])[0] == ""


def test_real_speech_is_kept(whisper):
    assert whisper([segment("Edwin, quelle heure est-il ?")]) == ("Edwin, quelle heure est-il ?", "fr")


def test_segments_that_are_probably_silence_are_ignored(whisper):
    text, _ = whisper([segment("Bonjour Edwin", 0.1), segment("sous-titres ?", 0.9)])
    assert text == "Bonjour Edwin"


@pytest.mark.parametrize("loop", [
    "Det bud que je ferai " + "par " * 40,  # heard at the Mac on 2026-11-12, with the television on
    "C'est... C'est... C'est... C'est... C'est...",
    "l'arrière, l'arrière, l'arrière, l'arrière, l'arrière, l'",
    "i, c'est un coi, c'est un coi, c'est un coi, c'est un coi, c'est un",
    "Je ne peux pas me dire. Je ne peux pas me dire. Je ne peux pas me dire.",
])
def test_a_segment_where_whisper_loops_is_dropped(whisper, loop):
    text, _ = whisper([segment("Edwin, il est quelle heure ?"), segment(loop)])
    assert text == "Edwin, il est quelle heure ?"


def test_a_segment_whisper_itself_found_unreliable_is_dropped(whisper):
    text, _ = whisper([segment("Edwin, ouvre Notes."),
                       {"text": "Fein des waves sur Le Red", "no_speech_prob": 0.1, "avg_logprob": -1.4},
                       {"text": "aaa aaa aaa", "no_speech_prob": 0.1, "compression_ratio": 2.9}])
    assert text == "Edwin, ouvre Notes."


@pytest.mark.parametrize("speech", [
    "Non, non, Edwin, pas celui-là.",
    "Edwin, ajoute du lait, du pain et du beurre à la liste, merci.",
    "Il est onze heures, onze heures cinq, onze heures dix.",
])
def test_ordinary_repetitions_in_real_speech_are_kept(whisper, speech):
    assert whisper([segment(speech)])[0] == speech


def test_a_short_utterance_keeps_the_language_of_the_conversation(whisper):
    assert whisper([segment("OK")], language="en") == ("OK", "fr")


def test_a_full_sentence_switches_language(whisper):
    text, language = whisper([segment("Could you tell me what time it is, please")], language="en")
    assert (text, language) == ("Could you tell me what time it is, please", "en")
    assert whisper([segment("Yes")], language="fr")[1] == "en"  # the next short answer stays in English


def test_an_unexpected_language_is_read_again_as_french(whisper):
    whisper([segment("Guten Morgen zusammen, wie geht es euch")], language="de")
    assert whisper.requested == [None, "fr"]


@pytest.mark.parametrize("heard", [
    "Edwin", "Hey Edwin, quelle heure est-il ?", "Bonjour Edwin", "dis Édwin", "Edwyn ?", "Eduin", "Hedwin", "Edwine",
])
def test_the_name_is_recognised(name_edwin, heard):
    assert hearing.addresses_me(heard)


@pytest.mark.parametrize("heard", ["Quelle heure est-il ?", "Bonjour tout le monde", "Pass me the salt", "Hello world", ""])
def test_the_name_is_absent(name_edwin, heard):
    assert not hearing.addresses_me(heard)


@pytest.mark.xfail(strict=True, reason="« Edouin » scores 0.73 against « Edwin », under the 0.8 threshold of _is_name")
def test_edouin_is_heard_as_the_name(name_edwin):
    assert hearing.addresses_me("Edouin, quelle heure est-il ?")


def test_the_name_follows_the_setting(monkeypatch):
    monkeypatch.setattr(hearing.settings, "assistant_name", "Kairos")
    assert hearing.addresses_me("Cairo, tu m'entends ?")  # phonetic key: c → k
    assert not hearing.addresses_me("Edwin, tu m'entends ?")


@pytest.mark.parametrize(("heard", "name_only"), [
    ("Edwin ?", True),
    ("Hey Edwin", True),
    ("Dis Edwin", True),
    ("Ok Edwin", True),
    ("Edwin, quelle heure est-il ?", False),
    ("Hey Edwin, ouvre Notes", False),
])
def test_a_bare_call_has_no_request_yet(name_edwin, heard, name_only):
    assert hearing.is_name_only(heard) is name_only


def test_words_ignore_accents_case_and_punctuation():
    assert hearing._words("Édouard, l'ÉTÉ à Paris !") == ["edouard", "lete", "a", "paris"]
