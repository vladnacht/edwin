"""iMessage through the owner's own Messages account on this Mac, in the « to myself » thread.

Reading goes through `imsg watch` (Messages database, needs Full Disk Access); sending through
`imsg send` (Messages.app automation). Both directions of that thread are « from me », so the
assistant signs his own messages with an invisible character and skips them when they come back.
"""

import asyncio
import json
import logging
import shutil
import subprocess
import tempfile
import time
import wave
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .. import tools
from ..brain import Brain
from ..config import DATA, settings
from ..voice import hearing, tts

log = logging.getLogger("jarvis.imessage")

MARK = "​"  # zero-width space: the assistant's signature, invisible on the phone
STATE_FILE = DATA / "imessage_state.json"
OUTBOX = DATA / "outbox"
AUDIO_EXT = (".caf", ".m4a", ".mp3", ".wav", ".amr", ".aac", ".ogg", ".opus")


def available() -> bool:
    return shutil.which("imsg") is not None


def _normalize(handle: str) -> str:
    h = handle.strip().lower()
    return "".join(c for c in h if c.isdigit() or c == "+") if any(c.isdigit() for c in h) and "@" not in h else h


def list_chats(limit: int = 100) -> list[dict]:
    r = subprocess.run(["imsg", "chats", "--limit", str(limit), "--json", "--no-contacts"], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-200:] or "imsg chats failed")
    return [json.loads(line) for line in r.stdout.splitlines() if line.strip().startswith("{")]


def find_self_chat(handles: tuple[str, ...]) -> dict | None:
    """The « to myself » thread: a direct chat whose only participant is one of the owner's own handles."""
    wanted = {_normalize(h) for h in handles}
    for chat in list_chats():
        participants = [_normalize(p) for p in chat.get("participants") or []]
        if len(participants) == 1 and participants[0] in wanted:
            return chat
    return None


async def send(text: str, chat_id: int, file: Path | None = None) -> None:
    cmd = ["imsg", "send", "--chat-id", str(chat_id), "--text", MARK + text, "--service", "imessage"]
    if file:
        cmd += ["--file", str(file)]
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    _, err = await asyncio.wait_for(proc.communicate(), 60)
    if proc.returncode != 0:
        raise RuntimeError(err.decode(errors="replace").strip()[-200:] or "imsg send failed")


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state))


def _audio_to_samples(path: Path) -> np.ndarray:
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "in.wav"
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(path), str(wav)], check=True, capture_output=True)
        with wave.open(str(wav)) as w:
            return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


class IMessage:
    """Watches the owner's self-thread and answers there; also the outbox for `message_owner` and reminders."""

    def __init__(self, brain: Brain) -> None:
        self.brain = brain
        self.chat_id = settings.imessage_chat_id
        self._state = _load_state()

    async def message_owner(self, text: str, voice: bool = False) -> str:
        file = await self._voice_file(text) if voice else None
        await send(text, self.chat_id, file)
        return "Message envoyé sur le téléphone." + (" (avec la version audio)" if file else "")

    async def _voice_file(self, text: str) -> Path | None:
        try:
            OUTBOX.mkdir(exist_ok=True)
            path = OUTBOX / f"edwin-{int(time.time())}.mp3"
            path.write_bytes(await tts.synthesize(text, language=tts.guess_language(text, "fr")))
            return path
        except Exception:
            log.exception("voice reply failed")
            return None

    async def run(self) -> None:
        if not available() or not self.chat_id:
            log.warning("iMessage not configured (imsg missing or no chat detected)")
            return
        tools.outbox = self.message_owner
        log.info("iMessage: watching chat %s", self.chat_id)
        while True:
            cmd = ["imsg", "watch", "--chat-id", str(self.chat_id), "--attachments", "--convert-attachments", "--json"]
            if self._state.get("last_id"):
                cmd += ["--since-rowid", str(self._state["last_id"])]
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                assert proc.stdout
                async for raw in proc.stdout:
                    line = raw.decode(errors="replace").strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        await self._handle(json.loads(line))
                    except Exception:
                        log.exception("iMessage: failed to handle %s", line[:200])
            finally:
                if proc.returncode is None:
                    proc.kill()
            err = (await proc.stderr.read()).decode(errors="replace").strip()[-200:] if proc.stderr else ""
            log.warning("imsg watch ended (%s); restarting in 5 s", err or proc.returncode)
            await asyncio.sleep(5)

    async def _handle(self, msg: dict) -> None:
        if msg.get("type") in ("edited", "unsent"):
            return
        if msg.get("id"):
            self._state["last_id"] = max(int(msg["id"]), int(self._state.get("last_id") or 0))
            _save_state(self._state)
        text = (msg.get("text") or "").strip()
        if text.startswith(MARK):
            return  # one of his own
        attachments = msg.get("attachments") or []
        audio = [a for a in attachments if (a.get("mime_type") or "").startswith("audio")
                 or (a.get("filename") or "").lower().endswith(AUDIO_EXT)]
        if audio:
            path = Path(audio[0].get("converted_path") or audio[0].get("original_path") or "")
            if path.exists():
                heard, _ = await hearing.transcribe(await asyncio.to_thread(_audio_to_samples, path))
                text = f"{text}\n{heard}".strip() if heard else text
        if not text:
            return
        log.info("iMessage ← %s", text[:80])
        reply = await self.brain.ask(text, "imessage")
        if reply:
            await send(reply, self.chat_id, await self._voice_file(reply) if audio else None)


async def morning_briefing(brain: Brain, channel: IMessage) -> None:
    """The day's briefing, written by the brain and sent to the phone."""
    today = datetime.now().strftime("%A %d %B")
    prompt = (f"[point du matin, {today}] Rédige le point du jour pour le propriétaire, à envoyer sur son téléphone : "
              "une salutation, la date, les rappels en attente (list_reminders), la météo locale du jour (WebSearch), "
              "et ce qui mérite son attention. Six à dix lignes, ton vif, pas de titres.")
    text = await brain.ask(prompt, "imessage")
    if text:
        await send(text, channel.chat_id)
        log.info("morning briefing sent")
