"""The ear: Whisper in a process of its own.

MLX gives memory back to macOS only when its process ends: measured, 430 to 520 MB stayed in the worker after the
models were unloaded. So the speech models live here. When the full model is put down (standby, a few idle
minutes, the resource governor), this process ends, and its memory with it; it starts again at once with only the
small model, which listens for the name.

One request at a time on stdin: a JSON line, followed for a transcription by the raw 16 kHz int16 samples.
One JSON line back on stdout, with the models now held.
"""

import json
import logging
import os
import sys
from typing import BinaryIO

import numpy as np


def _plain(result: dict) -> dict:
    """What the caller uses of a Whisper result, as plain JSON."""
    return {
        "text": str(result.get("text", "")),
        "language": str(result.get("language") or ""),
        "segments": [{"text": str(s.get("text", "")), **{k: float(s[k]) for k in ("no_speech_prob", "avg_logprob", "compression_ratio") if k in s}}
                     for s in result.get("segments", [])],
    }


def serve(requests: BinaryIO, replies: BinaryIO) -> None:
    from . import hearing

    hearing._IN_EAR = True  # the models are held here
    while line := requests.readline():
        try:
            ask = json.loads(line)
            if ask["op"] == "transcribe":
                samples = np.frombuffer(requests.read(ask["bytes"]), dtype=np.int16)
                reply = {"result": _plain(hearing._transcribe(samples, ask.get("language"), bool(ask.get("quick"))))}
            elif ask["op"] == "rest":
                reply = {"freed": hearing._release(bool(ask.get("everything")))}
            else:
                reply = {"error": f"unknown request {ask['op']!r}"}
        except Exception as e:
            logging.getLogger("jarvis.ear").exception("request failed")
            reply = {"error": f"{type(e).__name__}: {e}"}
        reply["loaded"] = hearing.loaded()
        replies.write(json.dumps(reply).encode() + b"\n")
        replies.flush()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    replies = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # whatever a library prints goes to the log, never into the replies
    serve(sys.stdin.buffer, replies)


if __name__ == "__main__":
    main()
