"""Standby with the keyword spotter, and Whisper in a process of its own (no microphone, no real model)."""

import asyncio
import io
import json
import sys
import tarfile
import textwrap
from pathlib import Path

import numpy as np
import pytest

from jarvis.config import settings
from jarvis.voice import ear, hearing, loop, wake


class FakeDetector:
    """Hears the name once the utterance reaches `at` samples (never if None)."""

    at: int | None = None

    def __init__(self) -> None:
        self.heard = False
        self.flushed = False

    def feed(self, audio: np.ndarray, final: bool = False) -> bool:
        self.flushed |= final
        self.heard = self.heard or (self.at is not None and len(audio) >= self.at)
        return self.heard


@pytest.fixture
def standby(monkeypatch, name_edwin):
    """The spotter listens; Whisper calls are recorded and answer with a canned sentence."""
    monkeypatch.setattr(wake, "active", lambda: True)
    monkeypatch.setattr(wake, "Detector", FakeDetector)
    monkeypatch.setattr(loop.wake_word, "active", lambda: True)
    monkeypatch.setattr(loop.wake_word, "Detector", FakeDetector)
    monkeypatch.setattr(loop, "room", loop.Room())
    monkeypatch.setattr(loop.events, "text", lambda *a, **k: None)
    monkeypatch.setattr(hearing, "is_local", lambda: True)
    FakeDetector.at = None
    calls: list[int] = []

    async def transcribe(samples, quick=False):
        calls.append(len(samples))
        return "Quelle heure est-il, Edwin ?", "fr"

    monkeypatch.setattr(hearing, "transcribe", transcribe)
    return calls


def speak(live: loop.LiveTranscript, seconds: float, step: float = 0.16) -> np.ndarray:
    """Feeds the transcript as the recorder does, every 0.16 s; returns the whole utterance."""
    audio = np.zeros(int(seconds * 16000), dtype=np.int16)

    async def go() -> None:
        for end in range(int(step * 16000), len(audio) + 1, int(step * 16000)):
            live.update(audio[:end], end)
            await asyncio.sleep(0)

    asyncio.run(go())
    return audio


def test_on_standby_ambient_speech_is_never_transcribed_and_marks_the_room_as_talking(standby):
    names: list[bool] = []
    live = loop.LiveTranscript(on_name=lambda: names.append(True))
    audio = speak(live, 3.0)
    assert asyncio.run(live.final(audio, len(audio))) == ("", "fr")
    assert standby == [] and names == []  # not one Whisper pass, nothing woken
    assert loop.room.busy()


def test_a_short_noise_does_not_count_as_people_talking(standby):
    live = loop.LiveTranscript()
    audio = np.zeros(int(0.5 * 16000), dtype=np.int16)
    asyncio.run(live.final(audio, len(audio)))
    assert not loop.room.busy()


def test_the_name_wakes_him_once_and_the_whole_utterance_is_read(standby):
    FakeDetector.at = int(1.0 * 16000)  # « Quelle heure est-il, Edwin » : heard a second in
    names: list[bool] = []
    live = loop.LiveTranscript(on_name=lambda: names.append(True))

    async def scenario() -> tuple[str, str]:
        audio = np.zeros(int(2.0 * 16000), dtype=np.int16)
        for end in range(2560, len(audio) + 1, 2560):
            live.update(audio[:end], end)
            await asyncio.sleep(0)
        return await live.final(audio, len(audio))

    assert asyncio.run(scenario()) == ("Quelle heure est-il, Edwin ?", "fr")
    assert names == [True]
    assert standby and standby[-1] == 32000  # the last reading covers the whole sentence, from its first word
    assert not loop.room.busy()


def test_a_name_said_last_is_caught_when_the_utterance_ends(standby):
    FakeDetector.at = int(2.0 * 16000)  # only reached with the final audio
    names: list[bool] = []
    live = loop.LiveTranscript(on_name=lambda: names.append(True))
    audio = speak(live, 1.9)
    whole = np.concatenate([audio, np.zeros(1600, dtype=np.int16)])
    assert asyncio.run(live.final(whole, len(whole)))[0] == "Quelle heure est-il, Edwin ?"
    assert names == [True]


def test_when_he_expects_an_answer_the_full_model_reads_without_waiting_for_the_name(standby):
    live = loop.LiveTranscript(expect_address=True)
    audio = speak(live, 1.0)
    assert asyncio.run(live.final(audio, len(audio)))[0] == "Quelle heure est-il, Edwin ?"
    assert standby  # read live, no spotter involved


# ---- the spotter itself

def test_without_sherpa_onnx_whisper_listens_for_the_name(monkeypatch):
    monkeypatch.setattr(settings, "wake_word", "auto")
    monkeypatch.setitem(wake._state, "spotter", None)
    monkeypatch.setitem(wake._state, "failed", False)
    monkeypatch.setattr(wake.importlib.util, "find_spec", lambda name: None)
    assert asyncio.run(wake.prepare()) is False and not wake.active()


def test_the_spotter_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(settings, "wake_word", "whisper")
    monkeypatch.setitem(wake._state, "spotter", object())
    assert not wake.active()
    assert asyncio.run(wake.prepare()) is False


def test_only_the_models_files_are_taken_from_the_archive(tmp_path):
    archive = tmp_path / "model.tar.bz2"
    with tarfile.open(archive, "w:bz2") as tar:
        for name in [*wake.FILES.values(), "../../evil.sh", "test_wavs/0.wav"]:
            data = f"contenu de {name}".encode()
            info = tarfile.TarInfo(f"{wake.MODEL}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    into = tmp_path / "model"
    wake.extract(archive, into)
    assert sorted(p.name for p in into.iterdir()) == sorted(wake.FILES.values())
    assert not (tmp_path / "evil.sh").exists() and not (tmp_path.parent / "evil.sh").exists()


def test_an_archive_without_the_model_is_refused(tmp_path):
    archive = tmp_path / "empty.tar.bz2"
    with tarfile.open(archive, "w:bz2"):
        pass
    with pytest.raises(RuntimeError, match="archive sans"):
        wake.extract(archive, tmp_path / "model")


MODEL_HERE = Path(__file__).resolve().parent.parent / "data" / "models" / wake.MODEL  # the real data folder, not the tests'


@pytest.mark.skipif(not (MODEL_HERE / wake.FILES["bpe"]).exists(), reason="the spotter model is not downloaded here")
def test_the_name_is_spelled_with_the_spotters_vocabulary():
    assert wake.keywords("Edwin", MODEL_HERE / wake.FILES["bpe"], MODEL_HERE / wake.FILES["tokens"]) == "▁ ED W IN @EDWIN"
    assert wake.keywords("Kairos", MODEL_HERE / wake.FILES["bpe"], MODEL_HERE / wake.FILES["tokens"]) == "▁K A IR O S @KAIROS"


# ---- the ear: Whisper in its own process

def test_the_ear_answers_one_request_at_a_time(monkeypatch):
    monkeypatch.setattr(hearing, "_IN_EAR", False)
    monkeypatch.setattr(hearing, "backend", lambda: "faster")
    monkeypatch.setitem(hearing._BACKENDS, "faster", lambda samples, language, quick: {
        "text": f"{len(samples)} échantillons", "language": language or "fr",
        "segments": [{"text": f"{len(samples)} échantillons", "no_speech_prob": np.float32(0.1), "tokens": [1, 2]}]})
    monkeypatch.setattr(hearing, "_faster_models", {})
    samples = np.arange(320, dtype=np.int16)
    requests = io.BytesIO(json.dumps({"op": "transcribe", "language": None, "quick": False, "bytes": samples.nbytes}).encode()
                          + b"\n" + samples.tobytes() + json.dumps({"op": "voler"}).encode() + b"\n")
    replies = io.BytesIO()
    ear.serve(requests, replies)
    first, second = (json.loads(line) for line in replies.getvalue().splitlines())
    assert first["result"] == {"text": "320 échantillons", "language": "fr",
                               "segments": [{"text": "320 échantillons", "no_speech_prob": pytest.approx(0.1)}]}
    assert "error" in second and hearing._IN_EAR is True  # the ear holds the models itself (put back by monkeypatch)


FAKE_EAR = textwrap.dedent('''
    import json, sys
    held = []
    for line in sys.stdin.buffer:
        ask = json.loads(line)
        if ask["op"] == "transcribe":
            data = sys.stdin.buffer.read(ask["bytes"])
            if data[:2] == b"\\xff\\xff":
                sys.exit(3)  # dies in the middle of a request
            held = ["full"]
            reply = {"result": {"text": f"{len(data) // 2} échantillons", "language": "fr",
                                "segments": [{"text": f"{len(data) // 2} échantillons", "no_speech_prob": 0.0}]}}
        else:
            held = []
            reply = {"freed": True}
        reply["loaded"] = held
        sys.stdout.write(json.dumps(reply) + "\\n")
        sys.stdout.flush()
''')


@pytest.fixture
def fake_ear(monkeypatch, tmp_path):
    script = tmp_path / "ear.py"
    script.write_text(FAKE_EAR)
    monkeypatch.setattr(hearing, "EAR_COMMAND", [sys.executable, str(script)])
    monkeypatch.setattr(hearing, "_IN_EAR", False)
    monkeypatch.setattr(hearing, "backend", lambda: "mlx")
    monkeypatch.setattr(hearing, "_ear", hearing._Ear())
    yield hearing._ear
    hearing._ear.stop()


def test_whisper_runs_in_the_ear_process_and_the_worker_holds_no_model(fake_ear, name_edwin):
    assert hearing.loaded() == [] and not fake_ear.alive()
    result = hearing._transcribe(np.zeros(1600, dtype=np.int16))
    assert result["text"] == "1600 échantillons" and fake_ear.alive()
    assert hearing.loaded() == ["full"]


def test_with_the_spotter_on_standby_resting_ends_the_ear_and_its_memory(fake_ear, monkeypatch):
    monkeypatch.setattr(wake, "active", lambda: True)
    hearing._transcribe(np.zeros(160, dtype=np.int16))
    assert asyncio.run(hearing.rest()) is True
    assert not fake_ear.alive() and hearing.loaded() == []
    assert asyncio.run(hearing.rest()) is False  # nothing left to give back
    hearing._transcribe(np.zeros(160, dtype=np.int16))  # the next sentence starts it again
    assert fake_ear.alive()


def test_without_the_spotter_resting_keeps_the_ear_for_the_small_model(fake_ear, monkeypatch):
    monkeypatch.setattr(wake, "active", lambda: False)
    hearing._transcribe(np.zeros(160, dtype=np.int16))
    assert asyncio.run(hearing.rest()) is True
    assert fake_ear.alive() and hearing.loaded() == []  # the full model went, the process stays
    assert asyncio.run(hearing.rest(everything=True)) is False  # holds nothing any more


def test_an_ear_that_dies_is_reported_and_started_again(fake_ear):
    with pytest.raises(RuntimeError, match="processus d'écoute"):
        hearing._transcribe(np.full(160, -1, dtype=np.int16))
    assert not fake_ear.alive()
    assert hearing._transcribe(np.zeros(160, dtype=np.int16))["text"] == "160 échantillons"


def test_word_timestamps_are_not_loaded_into_the_ear(monkeypatch):
    for name in ("mlx_whisper", "mlx_whisper.timing"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    hearing._stand_in_word_timing()
    stand_in = sys.modules["mlx_whisper.timing"]
    with pytest.raises(RuntimeError, match="not loaded"):
        stand_in.add_word_timestamps()
    monkeypatch.setitem(sys.modules, "mlx_whisper.timing", "the real one")
    hearing._stand_in_word_timing()  # already there: left alone
    assert sys.modules["mlx_whisper.timing"] == "the real one"
