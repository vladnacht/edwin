"""What the face on the web page needs to move its lips with the voice played on the Mac's speakers.

The voice is played here, by Python, so the page cannot listen to it: it gets cues instead. For every 20 ms of
audio, how loud it is and how much it hisses; when ElevenLabs aligned the letters, which letter is said when; and
for each, the moment it comes out of the speakers. The cues of the audio already received go out in batches,
before that audio is heard: a reply costs a few events, not one per network chunk, and the first sound is not
held back by any of it (measuring a 21 ms chunk takes microseconds).
"""

import itertools
import time
from collections.abc import Callable, Sequence

import numpy as np

from ..web import events

FPS = 50  # cue frames per second: one per 20 ms
LEAD = 0.15  # cues go out at the latest this long before their audio is heard
SLIP = 0.015  # the speakers ran dry for longer than this: what follows is heard later than announced
LOUD = 9000.0  # RMS of the loudest vowels in ElevenLabs' PCM (measured: median 2200, 99th percentile 8950)
_streams = itertools.count(int(time.time() * 1000) % 2**31)  # unique across restarts of the worker, for the page


class Clock:
    """When the audio written to one output stream comes out of the speakers, in `time.time()` seconds.

    A write is heard right after the audio before it, or after the output latency when the stream has run dry.
    """

    def __init__(self, rate: int, latency: float) -> None:
        self.rate, self.latency = rate, latency
        self.until = 0.0  # when the audio written so far stops playing

    def place(self, samples: int, now: float) -> tuple[float, bool]:
        """Where `samples` written now start; and whether the stream ran dry since the last write."""
        start = max(self.until, now + self.latency)
        slipped = self.until > 0 and start > self.until + SLIP
        self.until = start + samples / self.rate
        return start, slipped


def measure(samples: np.ndarray, rate: int) -> tuple[list[int], list[int]]:
    """Loudness and hiss (0–99) of each whole 20 ms frame: how far the jaw opens, and whether the teeth show."""
    hop = rate // FPS
    n = len(samples) // hop
    if not n:
        return [], []
    frames = samples[: n * hop].reshape(n, hop).astype(np.float32)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    power = np.abs(np.fft.rfft(frames * np.hanning(hop), 512, axis=1)) ** 2
    freqs = np.fft.rfftfreq(512, 1 / rate)
    voiced = power[:, (freqs >= 150) & (freqs < 3500)].sum(axis=1)
    hissing = power[:, (freqs >= 3500) & (freqs < 10000)].sum(axis=1)
    loud = np.minimum(1.0, rms / LOUD) ** 0.75
    hiss = np.clip((hissing / (voiced + hissing + 1e-9) - 0.12) / 0.4, 0, 1) * (rms > 150)
    return np.rint(loud * 99).astype(int).tolist(), np.rint(hiss * 99).astype(int).tolist()


class Lips:
    """The cues of one output stream. Call `heard` for audio as it arrives, `before_write` just before each write,
    `flush` once everything is written, `stop` when the voice is cut short."""

    def __init__(self, rate: int, latency: float, send: Callable[..., None] | None = None) -> None:
        self.stream = next(_streams)
        self.rate, self.hop = rate, rate // FPS
        self.clock = Clock(rate, latency)
        self._send = send if send is not None else events.voice
        self._env: list[int] = []  # every whole frame received so far
        self._hiss: list[int] = []
        self._tail = np.empty(0, np.int16)  # samples waiting for the rest of their frame
        self._received = 0  # samples received (written or waiting)
        self._written = 0  # samples written to the output
        self._cued = 0  # frames whose cues went out
        self._sentence = 0  # first sample of the sentence being received
        self._letters: list[tuple[str, list[float]]] = []  # alignments waiting to go out

    def ahead(self, now: float) -> float:
        """Seconds of written audio still to be heard."""
        return max(0.0, self.clock.until - now)

    def sentence(self) -> None:
        """The audio received from now on is a new sentence: its letters are timed from its first sample."""
        self._sentence = self._received

    def letters(self, chars: Sequence[str], starts: Sequence[float], ends: Sequence[float]) -> None:
        """ElevenLabs' alignment for the current sentence, in seconds from its first sample."""
        base = self._sentence / self.hop
        times = [round(base + t * FPS, 1) for pair in zip(starts, ends) for t in pair]
        if chars:
            self._letters.append(("".join(chars), times))

    def heard(self, pcm: bytes) -> None:
        """Audio received, not yet written: measured now, while it waits for its turn."""
        samples = np.frombuffer(pcm, dtype=np.int16)
        self._received += len(samples)
        data = np.concatenate([self._tail, samples])
        env, hiss = measure(data, self.rate)
        self._env += env
        self._hiss += hiss
        self._tail = data[len(env) * self.hop:]

    def _at(self, frame: int) -> float:
        """When a frame is heard, the audio received being written without a gap."""
        return self.clock.until + (frame * self.hop - self._written) / self.rate

    def before_write(self, samples: int, now: float) -> None:
        """`samples` are about to be written: place them on the clock and send what must go out now."""
        first = self._written // self.hop
        _, slipped = self.clock.place(samples, now)
        self._written += samples
        if slipped and first < self._cued:  # the frames already announced from here on are heard later
            self._send(stream=self.stream, f0=first, at=round(self._at(first), 4))
        if self._letters or (self._cued < len(self._env) and self._at(self._cued) - now < LEAD):
            self._cue()

    def flush(self) -> None:
        """Everything is written: the cues still held go out."""
        if self._tail.size:  # the last partial frame, completed with silence
            env, hiss = measure(np.concatenate([self._tail, np.zeros(self.hop - self._tail.size, np.int16)]), self.rate)
            self._env += env
            self._hiss += hiss
            self._tail = self._tail[:0]
        if self._letters or self._cued < len(self._env):
            self._cue()

    def stop(self, now: float | None = None) -> None:
        """The voice was cut: nothing announced after this moment is heard."""
        self._send(stream=self.stream, stop=round(time.time() if now is None else now, 4))

    def _cue(self) -> None:
        start, end = self._cued, len(self._env)
        cue: dict = {"stream": self.stream, "f0": start, "at": round(self._at(start), 4),
                     "env": self._env[start:end], "hiss": self._hiss[start:end]}
        if self._letters:
            cue["marks"], self._letters = self._letters, []
        self._cued = end
        self._send(**cue)
