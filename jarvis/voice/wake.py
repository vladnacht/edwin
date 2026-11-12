"""Listening for his name on standby: a keyword spotter instead of Whisper.

Whisper reading every sentence of the room once a second just to notice the name held 650 MB to 880 MB and a
good part of a core with the television on. A keyword spotter (sherpa-onnx, open source) only knows one word:
measured on this Mac, about 60 MB and 1.6 % of one core while people talk. When it hears the name, the full
Whisper model (in its own process, see `ear.py`) is started and reads the whole sentence, the words said before
the name included; it also confirms the name, so the spotter alone never makes him answer.

Measured with six French voices of macOS: the name at the start or the end of a sentence was always found, after
« Dis » or « Bonjour » about half the time; no false alarm on 36 sentences of television. Two claps still work,
and `WAKE_WORD=whisper` brings back the Whisper reading of the room.

The model (the project's English GigaSpeech spotter, 16 MB to download, about 5 MB kept) is fetched from the
sherpa-onnx releases the first time, like the Whisper models.
"""

import asyncio
import importlib.util
import logging
import tarfile
import tempfile
from pathlib import Path

import numpy as np

from ..config import settings
from ..paths import DATA

log = logging.getLogger("jarvis.wake")

MODEL = "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/{MODEL}.tar.bz2"
FILES = {
    "tokens": "tokens.txt",
    "bpe": "bpe.model",
    "encoder": "encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx",
    "decoder": "decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx",
    "joiner": "joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx",
}
DIR = DATA / "models" / MODEL
THRESHOLD, BOOST = 0.05, 3.0  # the best of the settings tried on the voices above: 19 calls in 24, no false alarm
FLUSH = np.zeros(4800, dtype=np.float32)  # 0.3 s of silence: lets the spotter finish a name said last

_state: dict = {"spotter": None, "failed": False}


def wanted() -> bool:
    return settings.wake_word in ("auto", "detector")


def active() -> bool:
    """True when standby listens with the spotter (ready, and not turned off)."""
    return wanted() and _state["spotter"] is not None


def keywords(name: str, bpe_model: Path, tokens: Path) -> str | None:
    """The name as the spotter's tokens (« ▁ ED W IN @EDWIN »), or None if its vocabulary cannot spell it."""
    import sentencepiece as spm

    pieces = spm.SentencePieceProcessor(model_file=str(bpe_model)).encode(name.upper(), out_type=str)
    vocabulary = {line.split()[0] for line in tokens.read_text().splitlines() if line.strip()}
    if not pieces or any(p not in vocabulary for p in pieces):
        return None
    return " ".join(pieces) + " @" + name.upper().replace(" ", "_")


def extract(archive: Path, into: Path) -> None:
    """Copies the model's files out of the release archive, by their known names only (nothing else is written)."""
    into.mkdir(parents=True, exist_ok=True)
    found: set[str] = set()
    with tarfile.open(archive, "r:bz2") as tar:
        for member in tar:
            name = Path(member.name).name
            if member.isfile() and name in FILES.values() and (source := tar.extractfile(member)):
                (into / name).write_bytes(source.read())
                found.add(name)
    missing = set(FILES.values()) - found
    if missing:
        raise RuntimeError(f"archive sans {', '.join(sorted(missing))}")


def _download() -> None:
    import httpx

    DIR.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=DIR.parent, suffix=".tar.bz2", delete=False) as tmp:
        archive = Path(tmp.name)
        with httpx.stream("GET", URL, follow_redirects=True, timeout=60) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                tmp.write(chunk)
    try:
        extract(archive, DIR)
    finally:
        archive.unlink(missing_ok=True)


def _load() -> None:
    import sherpa_onnx

    if not all((DIR / f).exists() for f in FILES.values()):
        log.info("wake word: downloading the spotter (%s)", MODEL)
        _download()
    words = keywords(settings.assistant_name, DIR / FILES["bpe"], DIR / FILES["tokens"])
    if words is None:
        raise RuntimeError(f"le prénom « {settings.assistant_name} » ne s'écrit pas avec le vocabulaire du détecteur")
    keywords_file = DIR / "keywords.txt"
    keywords_file.write_text(words + "\n")
    _state["spotter"] = sherpa_onnx.KeywordSpotter(
        tokens=str(DIR / FILES["tokens"]), encoder=str(DIR / FILES["encoder"]), decoder=str(DIR / FILES["decoder"]),
        joiner=str(DIR / FILES["joiner"]), keywords_file=str(keywords_file), num_threads=1,
        keywords_threshold=THRESHOLD, keywords_score=BOOST,
    )


async def prepare() -> bool:
    """Loads the spotter (downloading it the first time). False, and Whisper listens instead, if it cannot."""
    if not wanted() or _state["failed"]:
        return False
    if _state["spotter"] is None:
        if not importlib.util.find_spec("sherpa_onnx"):
            log.warning("wake word: sherpa-onnx is not installed; Whisper listens for the name")
            _state["failed"] = True
            return False
        try:
            await asyncio.to_thread(_load)
        except Exception as e:
            log.warning("wake word: spotter unavailable (%s); Whisper listens for the name", e)
            _state["failed"] = True
            return False
    log.info("wake word: listening for « %s » with the spotter", settings.assistant_name)
    return True


class Detector:
    """Listens for the name in one utterance, fed with the audio recorded so far."""

    def __init__(self) -> None:
        self._spotter = _state["spotter"]
        self._stream = self._spotter.create_stream()
        self._fed = 0
        self.heard = False

    def feed(self, audio: np.ndarray, final: bool = False) -> bool:
        """`audio`: the utterance so far (16 kHz int16). True as soon as the name has been heard in it."""
        if self.heard:
            return True
        if len(audio) < self._fed:  # the recorder dropped a noise burst and started again
            self._stream, self._fed = self._spotter.create_stream(), 0
        fresh = audio[self._fed:].astype(np.float32) / 32768.0
        self._fed = len(audio)
        if len(fresh):
            self._stream.accept_waveform(16000, fresh)
        if final:
            self._stream.accept_waveform(16000, FLUSH)
        while self._spotter.is_ready(self._stream):
            self._spotter.decode_stream(self._stream)
            if self._spotter.get_result(self._stream):
                self.heard = True
                break
        return self.heard
