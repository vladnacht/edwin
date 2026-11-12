"""Voice conversation at the Mac: hear a sentence with the assistant's name → think → speak.

Speech near the Mac is transcribed locally, live, while it is being spoken; only
sentences that contain the assistant's name are sent to Claude — except during the
few seconds after a reply, when the conversation simply continues (unless the room is
already talking: a television's next line is not the owner's answer).

At rest he is on standby: the microphone and the keyword spotter (see wake.py), nothing else. Hearing his name
wakes the rest (the speech process, the Claude session) while the owner is still speaking; a closing phrase
(« merci, à tout à l'heure ») or a few idle minutes put it down again.
"""

import asyncio
import logging
import math
import shutil
import time
from collections.abc import Callable

import numpy as np

from .. import tools
from ..brain import Brain
from ..config import settings
from ..web import events
from . import hearing, tts
from . import wake as wake_word  # not `wake`: that is what hearing the name sets off, below
from .recorder import CLAP, RATE, Mic, record_utterance
from .tts import Speaker

log = logging.getLogger("jarvis.voice")

FOLLOW_UP_WINDOW = 5.0  # seconds after a reply during which the owner may continue without the name
ROOM_MEMORY = 30.0  # speech near the Mac that was not for him, this recently: the room is talking (television, guests)
TALK = 1.0  # seconds of speech in an utterance without his name for it to count as people talking
ACK_DELAY = 1.8  # last resort: a neutral « Un instant, Monsieur. » if Claude has not said a word by then
KEEP_ALIVE = 40.0  # during long work (a delegated task), say « Toujours en cours » this often
CALL_WAIT = 6.0  # after « Monsieur ? », how long to wait for the actual request
VIGIL_EVERY = 20.0  # how often the idle timer of the full speech model is checked


_conversing_until = 0.0  # time.monotonic() until which he is in a conversation


def _conversing(seconds: float = math.inf) -> None:
    """He is being spoken to (by default until told otherwise), or for `seconds` more."""
    global _conversing_until
    _conversing_until = time.monotonic() + seconds


def in_conversation() -> bool:
    return time.monotonic() < _conversing_until


async def give_back(everything: bool = False) -> bool:
    """How the voice gives memory back when the governor asks: never during a conversation. The model put down
    there was loaded again a second later, peaked again, and was put down again (2026-11-12, every 10 s)."""
    if in_conversation():
        return False  # declined: the governor asks again at its next round
    return await hearing.rest(everything)


class Room:
    """Whether people are already talking near the Mac. Then a reply opens no follow-up window and every sentence
    for him needs his name: on 2026-11-12 each line of a race commentary was taken for the owner's next one."""

    def __init__(self) -> None:
        self._talked_at = -math.inf

    def heard_talk(self) -> None:
        self._talked_at = time.monotonic()

    def busy(self) -> bool:
        return time.monotonic() - self._talked_at < ROOM_MEMORY


room = Room()


def _show_live(text: str) -> None:
    """Rewrite one dim terminal line with what is being heard right now."""
    width = shutil.get_terminal_size().columns - 4
    print(f"\r\033[2K\033[2m… {text[-width:]}\033[0m", end="", flush=True)


def _looks_like_speech(text: str, language: str) -> bool:
    """Hide what Whisper invents on background noise: lone words, other languages or scripts."""
    latin = all(ord(c) < 0x250 or not c.isalpha() for c in text)
    return language in hearing.LANGUAGES and latin and len(text.split()) > 1


class LiveTranscript:
    """Transcribes an utterance while it is spoken, so the text is ready when the speaker stops.

    On standby the keyword spotter listens for the name (or, without it, the small Whisper model reads the
    room); the moment the name shows up — or when he is expected to be addressed — the full model takes over
    and reads the whole utterance, the words said before the name included.
    """

    def __init__(self, expect_address: bool = False, on_name: Callable[[], None] | None = None) -> None:
        self._on_name = on_name  # called once, as soon as the name is heard: time to wake what is asleep
        self._task: asyncio.Task | None = None
        self._covered = 0  # samples of speech already transcribed
        self._last_pass = 0.0
        self._detector = wake_word.Detector() if wake_word.active() and not expect_address else None
        self._quick = self._detector is None and hearing.has_quick_model() and not expect_address
        self.text, self.language = "", "fr"

    def _named(self) -> None:
        if self._on_name:
            self._on_name()

    def update(self, audio: np.ndarray, voiced_until: int) -> None:
        if self._detector is not None and not self._detector.heard:
            if not self._detector.feed(audio):
                return  # nobody called him: nothing is transcribed
            self._named()
        if not hearing.is_local():  # a cloud engine is transcribed once, at the end
            return
        # Ambient speech is re-read at most once a second and only after half a second of new speech:
        # enough to catch the name early, cheap enough to stay cool. Once addressed, every 0.16 s.
        now = asyncio.get_running_loop().time()
        interval, fresh = (1.0, 8000) if self._quick else (0.16, 1)
        if (voiced_until - self._covered >= fresh and now - self._last_pass >= interval
                and (self._task is None or self._task.done())):
            self._last_pass = now
            self._task = asyncio.create_task(self._run(audio, voiced_until))

    async def _run(self, audio: np.ndarray, voiced_until: int) -> None:
        self.text, self.language = await hearing.transcribe(audio, quick=self._quick)
        self._covered = voiced_until
        if self._quick and hearing.addresses_me(self.text):
            # The small model thinks it heard the name: one full pass confirms before the expensive mode starts.
            self.text, self.language = await hearing.transcribe(audio)
            self._quick = not hearing.addresses_me(self.text)
            if not self._quick:
                self._named()
        if _looks_like_speech(self.text, self.language):
            _show_live(self.text)
            events.text("hearing", self.text)

    async def final(self, audio: np.ndarray, voiced_until: int) -> tuple[str, str]:
        if self._task:
            await self._task
        if self._detector is not None and not self._detector.heard:
            if not self._detector.feed(audio, final=True):  # the name may be the last word
                if voiced_until >= TALK * RATE:
                    room.heard_talk()  # people are talking, and not to him
                return "", "fr"
            self._named()
        if self._quick and not hearing.addresses_me(self.text):
            pass  # nobody called him: the cheap reading is all that is needed
        elif self._quick or self._covered < voiced_until:  # name heard, or speech went on after the last pass
            self.text, self.language = await hearing.transcribe(audio)
        print("\r\033[2K", end="", flush=True)
        return self.text, self.language


async def _listen(mic: Mic, start_timeout: float, claps: bool = False, expect_address: bool = False,
                  end_silence: float = 0.6, on_name: Callable[[], None] | None = None) -> tuple[str, str] | str | None:
    """Record one utterance, transcribing it live; return (text, language), or CLAP after two claps."""
    live = LiveTranscript(expect_address, on_name)
    voiced_until = 0

    def on_progress(audio: np.ndarray, until: int) -> None:
        nonlocal voiced_until
        voiced_until = until
        live.update(audio, until)
        tail = audio[-1280:].astype(np.float32)
        events.level(float(np.sqrt(np.mean(tail * tail)) / 4000))

    audio = await record_utterance(mic, start_timeout=start_timeout, end_silence=end_silence, on_progress=on_progress, claps=claps)
    if audio is None or audio is CLAP:
        return audio
    return await live.final(audio, voiced_until or len(audio))


async def _late_acknowledgement(language: str, started: asyncio.Event) -> None:
    """A person says « un instant » only when the answer takes a while; so does Kairos."""
    try:
        await asyncio.wait_for(started.wait(), ACK_DELAY)
    except TimeoutError:
        await tts.acknowledge(language)


async def _keep_alive(language: str, last_activity: list[float]) -> None:
    """A delegated task can take minutes: say so now and then instead of staying silent."""
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(5)
        if loop.time() - last_activity[0] >= KEEP_ALIVE:
            last_activity[0] = loop.time()
            await tts.still_working(language)


async def _answer(brain: Brain, text: str, language: str) -> tuple[str, Speaker]:
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    speaker = Speaker(language)
    filler = asyncio.create_task(_late_acknowledgement(language, started))
    last_activity = [loop.time()]
    keep_alive = asyncio.create_task(_keep_alive(language, last_activity))

    reply_so_far = ""

    async def on_text(delta: str) -> None:
        nonlocal reply_so_far
        started.set()
        last_activity[0] = loop.time()
        reply_so_far += delta
        events.text("answering", reply_so_far)
        await speaker.feed(delta)

    try:
        reply = await brain.ask(text, f"voix · langue: {language}", on_text)
    finally:
        started.set()
        keep_alive.cancel()
    await filler
    await speaker.finish()
    return reply, speaker


def waker(brain: Brain) -> Callable[[], None]:
    """What hearing the name sets off: the Claude session starts connecting while the owner is still speaking
    (the full speech model was just loaded by the pass that confirmed the name)."""
    pending: list[asyncio.Task] = []

    def wake() -> None:
        _conversing()
        if brain.connected or any(not t.done() for t in pending):
            return

        async def connect() -> None:
            try:
                await brain.connect()
            except Exception as e:  # the turn itself will try again and report
                log.warning("could not wake the Claude session: %s", e)

        pending[:] = [asyncio.create_task(connect())]

    return wake


async def standby(brain: Brain) -> None:
    """Back to listening for the name only: the Claude session (and the browser with it) and the full speech
    model are put down. Both come back by themselves the next time he is called."""
    _conversing(0)
    await brain.rest()
    await hearing.rest()
    log.info("standby")


async def _vigil() -> None:
    """The full speech model does not stay loaded when nobody has spoken to him for a while. (The Claude
    session has its own idle timer, which also covers messages from the phone.)"""
    while True:
        await asyncio.sleep(VIGIL_EVERY)
        try:
            if hearing.full_idle_for() > settings.standby_after:
                await hearing.rest()
                log.info("full speech model put down after %d idle seconds", settings.standby_after)
        except Exception as e:
            log.warning("vigil: %s", e)


async def run(brain: Brain) -> None:
    print("Préparation : écoute du nom, phrases instantanées…")
    await asyncio.gather(hearing.warm_up(), tts.prepare_phrases())  # standby: Claude and the full model wait to be called
    name = settings.assistant_name
    wake = waker(brain)
    vigil = asyncio.create_task(_vigil())
    try:
        with Mic() as mic:
            print(f"🎙️  En veille — dites « {name} » dans votre phrase, ou frappez deux fois dans vos mains.")
            await _converse(brain, mic, wake)
    finally:
        vigil.cancel()


async def _converse(brain: Brain, mic: Mic, wake: Callable[[], None]) -> None:
    loop = asyncio.get_running_loop()
    name = settings.assistant_name
    follow_up_until = 0.0
    while True:
        remaining = follow_up_until - loop.time()
        in_follow_up = remaining > 0
        events.fire("listening" if in_follow_up else "idle")
        heard = await _listen(mic, start_timeout=remaining if in_follow_up else float("inf"), claps=True,
                              expect_address=in_follow_up, on_name=wake)
        heard_at = loop.time()
        if heard is None:  # the follow-up window closed quietly
            continue
        if heard is CLAP:
            text, language, called = "", "fr", True
            wake()
        else:
            text, language = heard
            addressed = hearing.addresses_me(text) or (in_follow_up and _looks_like_speech(text, language))
            if not addressed:
                log.debug("ignored: %r", text)
                if _looks_like_speech(text, language):
                    room.heard_talk()
                _conversing(max(follow_up_until - loop.time(), 0))  # the name the small model thought it heard was not there
                continue
            _conversing()
            called = hearing.is_name_only(text)
        silent = False  # Claude chose to say nothing: the sentence was for someone else in the room
        try:
            if called:  # « Kairos ? », « Bonjour Kairos » or two claps: answer « Monsieur ? » and wait
                await tts.answer_call(language)
                mic.drain()
                events.fire("listening")
                heard = await _listen(mic, start_timeout=CALL_WAIT, expect_address=True)
                if not heard or not heard[0]:
                    _conversing(0)  # called, then nothing: not a conversation
                    continue
                text, language = heard
                heard_at = loop.time()
            print(f"vous › {text}")
            events.fire("thinking", text=text)
            reply, speaker = await _answer(brain, text, language)
            silent = not reply.strip()
            print(f"\033[2m{name.lower()} › (se tait : ce n'était pas pour lui)\033[0m" if silent else f"{name.lower()} › {reply}")
            events.fire("idle", reply=reply)
            if speaker.first_sound_at:
                log.info("latency: first sound %.2fs after recording ended", speaker.first_sound_at - heard_at)
        except Exception:
            log.exception("Voice turn failed")
            print("⚠️  Un problème est survenu ; détails dans data/logs/jarvis.log")

        if tools.stop_requested:
            print(f"{name} s'éteint. À bientôt.")
            return
        await asyncio.sleep(0.3)  # let the speakers' last echo die out
        mic.drain()  # forget what the mic picked up while the assistant was busy or speaking
        if tools.conversation_over:  # « merci, à tout à l'heure »: no follow-up window, back to standby now
            tools.conversation_over = False
            follow_up_until = 0.0
            await standby(brain)
            print("😴 En veille.")
        elif silent:  # no new window: people are talking near him, and the next sentence for him needs his name
            room.heard_talk()
            follow_up_until = 0.0
            _conversing(0)
        else:
            follow_up_until = 0.0 if room.busy() else loop.time() + FOLLOW_UP_WINDOW
            _conversing(FOLLOW_UP_WINDOW)
