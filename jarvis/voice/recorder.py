"""Microphone input and end-of-speech detection."""

import asyncio
from collections import deque
from collections.abc import Callable

import numpy as np
import sounddevice as sd
import webrtcvad

from ..config import settings

RATE = 16000
FRAME = 1280  # 80 ms
_VAD_SLICE = 320  # 20 ms slices for webrtcvad (4 per frame)


class Mic:
    """Delivers 80 ms microphone frames (16 kHz mono int16) to an asyncio queue."""

    def __init__(self) -> None:
        self.frames: asyncio.Queue[np.ndarray] = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def on_audio(indata, frames, time, status) -> None:
            loop.call_soon_threadsafe(self.frames.put_nowait, indata[:, 0].copy())

        self._stream = sd.InputStream(
            samplerate=RATE, channels=1, dtype="int16", blocksize=FRAME, callback=on_audio
        )

    def __enter__(self) -> "Mic":
        self._stream.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stream.stop()
        self._stream.close()

    def drain(self) -> None:
        """Drop audio captured while the assistant was busy or speaking."""
        while not self.frames.empty():
            self.frames.get_nowait()


# Called every 0.16 s while recording with (audio so far, sample index where speech last ended).
OnProgress = Callable[[np.ndarray, int], None]

CLAP = "clap"  # returned by record_utterance instead of audio when two hand claps were heard


class ClapDetector:
    """Two hand claps: two isolated, very loud, very short bursts 0.15–0.8 s apart.

    A burst counts only if the next frame is quiet again, which is what separates
    a clap from the first syllable of a loud word.
    """

    def __init__(self) -> None:
        self._peaks: deque[int] = deque(maxlen=8)  # recent frame peaks, ~0.6 s of background
        self._pending: tuple[int, float] | None = None  # candidate burst awaiting its quiet frame
        self._claps: deque[float] = deque(maxlen=2)

    def feed(self, frame: np.ndarray, now: float) -> bool:
        threshold = settings.clap_threshold
        if threshold <= 0:
            return False
        peak = int(np.abs(frame).max())
        heard_two = False
        if self._pending is not None:
            burst_peak, burst_at = self._pending
            self._pending = None
            if peak < burst_peak / 3:  # over at once: a clap, not speech
                self._claps.append(burst_at)
                if len(self._claps) == 2 and 0.15 <= self._claps[1] - self._claps[0] <= 0.8:
                    self._claps.clear()
                    heard_two = True
        background = sorted(self._peaks)[len(self._peaks) // 2] if self._peaks else 0
        if peak >= threshold and peak > 5 * max(background, 400):
            self._pending = (peak, now)
        self._peaks.append(peak)
        return heard_two


async def record_utterance(
    mic: Mic, start_timeout: float = 5.0, end_silence: float = 0.6, max_length: float = 20.0,
    on_progress: OnProgress | None = None, claps: bool = False,
) -> np.ndarray | str | None:
    """Record from the first speech until `end_silence` seconds of quiet.

    Returns None if nobody speaks within `start_timeout`, or CLAP when `claps` is
    set and two hand claps are heard before any real speech. Bursts shorter than
    0.35 s (the chime, a click, a cough) don't count as speech.
    """
    vad = webrtcvad.Vad(2)
    clap_detector = ClapDetector() if claps else None
    frame_s = FRAME / RATE
    elapsed = 0.0
    preroll: deque[np.ndarray] = deque(maxlen=4)  # keep the first syllable
    chunks: list[np.ndarray] = []
    voiced_s = silent_s = waited_s = 0.0
    voiced_until = 0

    while True:
        frame = await mic.frames.get()
        elapsed += frame_s
        slices = range(0, FRAME - _VAD_SLICE + 1, _VAD_SLICE)
        voiced = sum(vad.is_speech(frame[i:i + _VAD_SLICE].tobytes(), RATE) for i in slices) >= 2
        # Independent of the voice detector (which can mistake room noise for speech):
        # a clap must stand 5× above the recent background, which continuous speech never allows.
        if clap_detector and clap_detector.feed(frame, elapsed):
            return CLAP

        if not chunks:
            preroll.append(frame)
            if voiced:
                chunks, voiced_s, silent_s = list(preroll), frame_s, 0.0
                voiced_until = len(chunks) * FRAME
            else:
                waited_s += frame_s
                if waited_s >= start_timeout:
                    return None
            continue

        chunks.append(frame)
        if voiced:
            voiced_s += frame_s
            silent_s = 0.0
            voiced_until = len(chunks) * FRAME
        else:
            silent_s += frame_s
        if on_progress and len(chunks) % 2 == 0:
            on_progress(np.concatenate(chunks), voiced_until)
        if silent_s >= end_silence:
            if voiced_s >= 0.35:
                return np.concatenate(chunks)
            chunks, preroll = [], deque(maxlen=4)  # just a noise burst; keep waiting
        elif len(chunks) * frame_s >= max_length:
            return np.concatenate(chunks)
