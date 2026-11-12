"""Whisper in a process of its own (no microphone, no real model)."""

import asyncio
import io
import json
import sys
import textwrap

import numpy as np
import pytest

from jarvis.voice import ear, hearing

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
            held = ["quick"] if ask["quick"] else ["full"]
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


def test_resting_ends_the_ear_and_starts_it_again_with_only_the_small_model(fake_ear):
    hearing._transcribe(np.zeros(160, dtype=np.int16))
    first = fake_ear._process.pid
    assert asyncio.run(hearing.rest()) is True
    assert fake_ear.alive() and fake_ear._process.pid != first  # a new process: the full model's memory is gone
    assert hearing.loaded() == ["quick"]
    assert asyncio.run(hearing.rest()) is False  # the small model listens for the name: nothing more to give back


def test_resting_everything_ends_the_ear(fake_ear):
    hearing._transcribe(np.zeros(160, dtype=np.int16))
    assert asyncio.run(hearing.rest(everything=True)) is True
    assert not fake_ear.alive() and hearing.loaded() == []
    hearing._transcribe(np.zeros(160, dtype=np.int16))  # the next sentence starts it again
    assert fake_ear.alive()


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
