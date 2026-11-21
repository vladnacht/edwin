"""Lip cues for the face: what each 20 ms of voice looks like, and when the page is told about it (no speaker)."""

import numpy as np
import pytest

from jarvis.voice import lips
from jarvis.voice.lips import FPS, Clock, Lips, measure

RATE = 24000
HOP = RATE // FPS


def tone(seconds: float, freq: float = 220.0, amp: float = 9000.0) -> bytes:
    t = np.arange(int(RATE * seconds)) / RATE
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.int16).tobytes()


def hiss(seconds: float, amp: float = 3000.0) -> bytes:
    noise = np.random.default_rng(1).standard_normal(int(RATE * seconds))
    high = np.diff(noise, prepend=0)  # differencing keeps the high frequencies: an « s »
    return (amp * high / np.abs(high).max()).astype(np.int16).tobytes()


def silence(seconds: float) -> bytes:
    return bytes(int(RATE * seconds) * 2)


class Sent(list):
    def __call__(self, **cue):
        self.append(cue)


@pytest.fixture
def sent() -> Sent:
    return Sent()


def test_each_frame_says_how_loud_and_how_hissing_it_is():
    loud, hissing = measure(np.frombuffer(tone(0.1) + silence(0.1) + hiss(0.1), np.int16), RATE)
    assert len(loud) == len(hissing) == 15  # 0.3 s at 50 frames a second
    assert min(loud[:5]) > 60 and max(hissing[:5]) < 10  # a vowel: the jaw opens, no hiss
    assert loud[5:10] == [0] * 5 and hissing[5:10] == [0] * 5  # silence: closed
    assert min(hissing[11:15]) > 60  # an « s »: the teeth show


def test_a_partial_frame_waits_for_the_rest_of_its_samples(sent):
    voice = Lips(RATE, 0.03, sent)
    pcm = tone(0.05)  # two frames and a half
    voice.heard(pcm[: HOP * 2 + 100])
    voice.heard(pcm[HOP * 2 + 100:])
    assert len(voice._env) == 2 and voice._tail.size == HOP // 2
    voice.flush()  # the end of the voice: the last half frame is completed with silence
    assert len(sent[0]["env"]) == 3


def test_the_clock_places_writes_back_to_back_or_after_a_dry_spell():
    clock = Clock(RATE, latency=0.03)
    assert clock.place(2400, now=100.0) == (pytest.approx(100.03), False)  # first write: after the latency
    assert clock.place(2400, now=100.01) == (pytest.approx(100.13), False)  # right after the first 100 ms
    start, slipped = clock.place(2400, now=100.5)  # nothing written for a while: the stream ran dry
    assert start == pytest.approx(100.53) and slipped


def test_received_audio_is_announced_in_one_batch_before_it_is_heard(sent):
    voice = Lips(RATE, 0.03, sent)
    voice.heard(tone(3.0))  # the network delivers far faster than the voice plays
    now = 100.0
    for _ in range(25):  # the first second, written 40 ms at a time as the speakers take it
        voice.before_write(960, now)
        now += 0.04
    assert len(sent) == 1  # one event for three seconds of voice, not one per write
    cue = sent[0]
    assert cue["f0"] == 0 and len(cue["env"]) == 150
    assert cue["at"] == pytest.approx(100.03)  # the first frame comes out after the output latency
    assert cue["stream"] == voice.stream


def test_more_audio_is_announced_before_the_announced_audio_runs_out(sent):
    voice = Lips(RATE, 0.03, sent)
    voice.heard(tone(0.5))
    voice.before_write(HOP, 100.0)
    voice.heard(tone(0.5))  # arrives while the first half second plays
    now = 100.0
    for _ in range(24):
        now += 0.02
        voice.before_write(HOP, now)
    assert len(sent) == 2
    second = sent[1]
    assert second["f0"] == 25  # it continues where the first batch stopped
    assert second["at"] - now < lips.LEAD  # and goes out before its first frame is heard
    assert second["at"] == pytest.approx(sent[0]["at"] + 25 / FPS)


def test_a_dry_spell_moves_what_was_already_announced(sent):
    voice = Lips(RATE, 0.03, sent)
    voice.heard(tone(1.0))
    voice.before_write(HOP * 10, 100.0)  # 200 ms written, the whole second announced
    voice.before_write(HOP * 10, 100.9)  # the next write comes late: the speakers were silent
    anchor = sent[1]
    assert anchor == {"stream": voice.stream, "f0": 10, "at": pytest.approx(100.93)}


def test_letters_are_timed_from_the_start_of_their_sentence(sent):
    voice = Lips(RATE, 0.03, sent)
    voice.heard(tone(1.0))  # a first sentence of one second
    voice.sentence()
    voice.letters(["O", "u", "i"], [0.0, 0.1, 0.2], [0.1, 0.2, 0.3])
    voice.heard(tone(0.3))
    voice.before_write(HOP, 100.0)
    marks = sent[0]["marks"]
    assert marks == [("Oui", [50.0, 55.0, 55.0, 60.0, 60.0, 65.0])]  # frames, on the voice's own timeline


def test_a_voice_cut_short_says_when_it_stopped(sent):
    voice = Lips(RATE, 0.03, sent)
    voice.stop(123.5)
    assert sent == [{"stream": voice.stream, "stop": 123.5}]


def test_every_voice_has_its_own_stream_number(sent):
    assert Lips(RATE, 0.03, sent).stream != Lips(RATE, 0.03, sent).stream
