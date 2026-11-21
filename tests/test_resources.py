"""Resource discipline: budgets with a tenth of tolerance, what is trimmed and what is stopped, and standby.

The governor is driven with invented measures; only the last tests look at real processes (this one and a
child), which works on any machine."""

import asyncio
import subprocess
import sys
import time

import pytest

from jarvis import resources
from jarvis.brain import Brain
from jarvis.config import settings
from jarvis.resources import Governor, Part
from jarvis.voice import hearing, loop


class FakeMeter:
    """Hands the governor the figures a test wants, in MB by part."""

    root_part = "assistant"

    def __init__(self, **mb: float) -> None:
        self.mb = dict(mb)
        self.terminated: list[str] = []

    def measure(self) -> dict[str, Part]:
        return {name: Part(name, mb=value, processes=1, budget=resources.BUDGETS.get(name, 0)) for name, value in self.mb.items()}

    def processes(self, part: str) -> list:
        meter = self

        class Process:
            def terminate(self) -> None:
                meter.terminated.append(part)

        return [Process()]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def governed(monkeypatch):
    """A governor over invented figures, with a clock the test moves and a journal kept in memory."""
    journal: list[dict] = []
    monkeypatch.setattr(resources, "_journal", journal.append)
    monkeypatch.setattr(resources, "BUDGETS", {"assistant": 1400, "cerveau": 450, "navigateur": 1000, "appel": 250})
    monkeypatch.setattr(resources, "PERSIST", 0.0)  # these tests act at the first measure; the lasting rule has its own

    def make(budget_mb: int = 8000, **mb: float) -> tuple[Governor, FakeMeter, Clock, list[str]]:
        meter, clock, calls = FakeMeter(**mb), Clock(), []
        governor = Governor(meter, budget_mb=budget_mb, clock=clock)

        def handler(name: str, answer: object = None):
            async def act() -> object:
                calls.append(name)
                return answer
            return act

        governor.handler = handler
        return governor, meter, clock, calls

    make.journal = journal
    return make


def check(governor: Governor) -> list[str]:
    return asyncio.run(governor.check())


# ---- budgets

def test_the_overall_budget_is_three_tenths_of_the_machine_within_bounds(monkeypatch):
    monkeypatch.setattr(settings, "resource_budget_mb", 0)
    assert resources.overall_budget(8192) == 2457  # an 8 GB machine
    assert resources.overall_budget(4096) == 1536  # never under what speech recognition needs
    assert resources.overall_budget(65536) == 6144  # never more than is useful
    monkeypatch.setattr(settings, "resource_budget_mb", 1000)
    assert resources.overall_budget(8192) == 1000  # the owner's figure wins


def test_a_part_is_fine_under_its_budget_tight_at_it_and_over_past_a_tenth():
    assert Part("navigateur", mb=999, budget=1000).state == "ok"
    assert Part("navigateur", mb=1000, budget=1000).state == "tight"
    assert Part("navigateur", mb=1099, budget=1000).state == "tight"
    assert Part("navigateur", mb=1100, budget=1000).state == "over"
    assert Part("inconnu", mb=5000).state == "ok"  # no budget of its own: only the whole counts


# ---- what the governor does

def test_nothing_is_touched_under_the_budgets(governed):
    governor, meter, _, calls = governed(assistant=800, cerveau=260, navigateur=600)
    governor.manage("navigateur", trim=governor.handler("trim"), stop=governor.handler("stop"))
    assert check(governor) == [] and calls == [] and governor.notes == []


def test_at_its_budget_a_part_is_asked_to_trim_once_then_left_time_to_come_down(governed):
    governor, meter, clock, calls = governed(navigateur=1040)
    governor.manage("navigateur", trim=governor.handler("trim"), stop=governor.handler("stop"))
    assert check(governor) == ["trim navigateur (1040 MB, au budget de 1000)"]
    clock.now += 5
    assert check(governor) == [] and calls == ["trim"]
    clock.now += resources.COOLDOWN
    check(governor)
    assert calls == ["trim", "trim"]


def test_past_a_tenth_over_it_is_stopped_even_right_after_a_trim(governed):
    governor, meter, clock, calls = governed(navigateur=1040)
    governor.manage("navigateur", trim=governor.handler("trim"), stop=governor.handler("stop"))
    check(governor)
    meter.mb["navigateur"] = 1101
    clock.now += 0.5
    assert check(governor) == ["stop navigateur (1101 MB pour un budget de 1000)"]
    assert calls == ["trim", "stop"]
    assert governor.take_notes() == ["Navigateur arrêté pour tenir le budget mémoire (1101 MB pour un budget de 1000) ; "
                                     "il repart à la prochaine demande."]
    assert governor.take_notes() == []  # told once


def test_a_part_that_is_busy_declines_and_is_asked_again_at_the_next_round(governed):
    governor, meter, clock, calls = governed(cerveau=600)
    governor.manage("cerveau", stop=governor.handler("stop", answer=False))  # a turn is running
    assert check(governor) == [] and governor.notes == []
    clock.now += 0.5
    check(governor)
    assert calls == ["stop", "stop"]


def test_a_separate_program_without_a_gentler_way_is_terminated_but_never_the_assistant_itself(governed):
    governor, meter, _, _ = governed(navigateur=1200, assistant=2000)
    done = check(governor)
    assert meter.terminated == ["navigateur"]
    assert done == ["stop navigateur (1200 MB pour un budget de 1000)"]


def test_when_the_whole_is_over_one_part_at_a_time_gives_back_the_browser_first(governed):
    governor, meter, clock, calls = governed(budget_mb=2000, assistant=1100, cerveau=300, navigateur=900)  # 2 300 in all
    governor.manage("navigateur", stop=governor.handler("navigateur"))
    governor.manage("assistant", trim=governor.handler("assistant-trim"), stop=governor.handler("assistant"))
    governor.manage("cerveau", stop=governor.handler("cerveau"))
    assert check(governor) == ["stop navigateur (l'ensemble est à 2300 MB pour un budget de 2000)"]
    clock.now += 2
    assert check(governor) == [] and calls == ["navigateur"]  # its memory is still coming back: nothing more is stopped
    del meter.mb["navigateur"]
    clock.now += resources.SETTLE
    assert check(governor) == [] and calls == ["navigateur"]  # 1 400: back under


def test_at_the_overall_budget_parts_are_trimmed_not_stopped(governed):
    governor, meter, _, calls = governed(budget_mb=2000, assistant=1200, cerveau=300, navigateur=600)  # 2 100: within the tenth
    governor.manage("navigateur", stop=governor.handler("navigateur"))
    governor.manage("assistant", trim=governor.handler("assistant-trim"))
    check(governor)
    assert calls == ["assistant-trim"]  # the browser has nothing to trim; the speech model does


def test_every_action_is_journalled_and_a_sample_is_kept_now_and_then(governed):
    governor, meter, clock, _ = governed(navigateur=1200)
    check(governor)
    assert governed.journal[-1]["done"] == ["stop navigateur (1200 MB pour un budget de 1000)"]
    meter.mb["navigateur"] = 100
    clock.now += 60
    check(governor)
    assert len(governed.journal) == 1  # nothing happened, and the last line is recent
    clock.now += resources.SAMPLE_EVERY
    check(governor)
    assert governed.journal[-1] == {"total_mb": 100, "budget_mb": 8000, "done": [], "parts": {"navigateur": 100}}


def test_near_a_ceiling_it_is_watched_closely(governed):
    governor, meter, _, _ = governed(navigateur=700)
    check(governor)
    assert not governor.near_a_ceiling()
    meter.mb["navigateur"] = 820
    check(governor)
    assert governor.near_a_ceiling()


def test_a_peak_shorter_than_the_lasting_rule_is_ignored_and_a_lasting_overrun_is_not(governed, monkeypatch):
    monkeypatch.setattr(resources, "PERSIST", 2.0)
    governor, meter, clock, calls = governed(assistant=1850)  # a speech model loading: 1.8 GB for a fraction of a second
    governor.manage("assistant", trim=governor.handler("trim"), stop=governor.handler("stop"))
    assert check(governor) == []
    meter.mb["assistant"] = 980
    clock.now += 0.5
    assert check(governor) == []
    meter.mb["assistant"] = 1850  # a new peak starts the count again
    clock.now += 0.5
    assert check(governor) == []
    clock.now += 1.5
    assert check(governor) == [] and calls == []
    clock.now += 0.5  # past its ceiling at every measure for two seconds: a real overrun
    assert check(governor) == ["stop assistant (1850 MB pour un budget de 1400)"] and calls == ["stop"]


def test_the_whole_over_its_budget_also_has_to_last(governed, monkeypatch):
    monkeypatch.setattr(resources, "PERSIST", 2.0)
    governor, meter, clock, calls = governed(budget_mb=2000, assistant=1300, navigateur=900)
    governor.manage("navigateur", stop=governor.handler("navigateur"))
    assert check(governor) == []
    clock.now += 2
    assert check(governor) == ["stop navigateur (l'ensemble est à 2200 MB pour un budget de 2000)"]


def test_stopping_the_voice_is_not_told_to_the_brain(governed):
    governor, meter, _, _ = governed(assistant=1600)
    governor.manage("assistant", stop=governor.handler("stop"))
    assert check(governor) == ["stop assistant (1600 MB pour un budget de 1400)"]
    assert governor.take_notes() == []  # the speech model comes back by itself in a second: nothing to tell the owner


def test_a_failing_handler_does_not_stop_the_governor(governed):
    governor, meter, _, _ = governed(navigateur=1200)

    async def broken() -> None:
        raise RuntimeError("le navigateur ne répond plus")

    governor.manage("navigateur", stop=broken)
    assert check(governor) == []


# ---- what the brain and the interface are told

def test_the_report_reads_in_plain_figures(governed, monkeypatch):
    monkeypatch.setattr(resources, "machine", lambda: {"ram_mb": 8192, "available_mb": 3000, "cores": 2})
    governor, _, _, _ = governed(budget_mb=2457, assistant=760, cerveau=262)
    governor.extra = lambda: {"mode": "awake", "loaded": "full"}
    check(governor)
    report = governor.report()
    assert (report["total_mb"], report["budget_mb"], report["mode"]) == (1022, 2457, "awake")
    assert [(p["id"], p["label"], p["mb"], p["budget_mb"], p["state"]) for p in report["parts"]] == [
        ("assistant", "Voix et écoute", 760, 1400, "ok"), ("cerveau", "Cerveau", 262, 450, "ok")]
    text = resources.describe(report)
    assert "Total: 1022 MB of a 2457 MB budget" in text and "8192 MB of memory, 3000 MB available, 2 cores" in text
    assert "- Voix et écoute: 760 MB of 1400" in text and "Speech models loaded: full" in text and "Mode: awake" in text


@pytest.mark.parametrize("name, argv, parent, part", [
    ("claude", ["/x/claude", "--mcp-config", '{"playwright": {"command": "mcp-server-playwright"}}'], "assistant", "cerveau"),
    ("node", ["node", "/x/node_modules/.bin/mcp-server-playwright"], "cerveau", "navigateur"),
    ("Google Chrome Helper", ["/Applications/Google Chrome.app/Contents/Helper", "--type=renderer"], "navigateur", "navigateur"),
    ("chrome", ["/opt/google/chrome/chrome", "--headless"], "cerveau", "navigateur"),
    ("node", ["node", "/x/jarvis/channels/discord_voice.mjs"], "assistant", "appel"),
    ("python3.13", ["/x/.venv/bin/python", "-m", "jarvis", "voice"], "serveur", "assistant"),
    ("zsh", ["zsh", "-c", "git status"], "cerveau", "cerveau"),
    ("python.exe", [], "assistant", "assistant"),
])
def test_each_process_is_counted_in_the_right_part(name, argv, parent, part):
    assert resources.part_of(name, argv, parent) == part


# ---- real processes

def test_this_process_and_a_child_are_really_measured():
    child = subprocess.Popen([sys.executable, "-c", "import time; held = b'x' * (30 * 1024 * 1024); time.sleep(30)",
                              "discord_voice.mjs"])
    try:
        meter = resources.Meter()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:  # the child needs a moment to start and take its memory
            parts = meter.measure()
            if parts.get("appel") and parts["appel"].mb >= 30:
                break
            time.sleep(0.1)
        assert parts["assistant"].processes == 1 and parts["assistant"].mb > 10
        assert parts["appel"].processes == 1 and 30 <= parts["appel"].mb < 200
        assert [p.pid for p in meter.processes("appel")] == [child.pid]
    finally:
        child.kill()
        child.wait()


def test_a_real_program_past_its_budget_is_ended(monkeypatch):
    monkeypatch.setattr(resources, "_journal", lambda entry: None)
    monkeypatch.setattr(resources, "BUDGETS", {"navigateur": 20})
    child = subprocess.Popen([sys.executable, "-c", "import time; held = b'x' * (60 * 1024 * 1024); time.sleep(30)",
                              "mcp-server-playwright"])
    try:
        governor = Governor(resources.Meter(), budget_mb=100000)
        deadline = time.monotonic() + 10
        while child.poll() is None and time.monotonic() < deadline:
            asyncio.run(governor.check())
            time.sleep(0.1)
        assert child.poll() is not None  # stopped by the governor, not by the test
        assert governor.notes and governor.notes[0].startswith("Navigateur arrêté pour tenir le budget mémoire")
    finally:
        if child.poll() is None:
            child.kill()
        child.wait()


# ---- standby: the speech models

@pytest.fixture
def faster(monkeypatch):
    """The portable speech backend with both models « loaded » (two plain objects), as the ear process holds them."""
    monkeypatch.setattr(hearing, "_IN_EAR", True)
    monkeypatch.setattr(hearing, "backend", lambda: "faster")
    models = {settings.faster_whisper_quick_model: object(), settings.faster_whisper_model: object()}
    monkeypatch.setattr(hearing, "_faster_models", models)
    monkeypatch.setattr(hearing, "_full_used", time.monotonic() - 400)
    return models


def test_resting_gives_back_the_full_model_and_keeps_the_one_that_listens_for_the_name(faster):
    assert hearing.loaded() == ["quick", "full"] and hearing.full_idle_for() >= 400
    assert asyncio.run(hearing.rest()) is True
    assert hearing.loaded() == ["quick"] and hearing.full_idle_for() == 0.0
    assert asyncio.run(hearing.rest()) is False  # nothing left to give back
    assert asyncio.run(hearing.rest(everything=True)) is True and hearing.loaded() == []  # the last resort: the small one too


def test_the_voice_keeps_its_models_during_a_conversation_and_gives_them_back_after(faster, monkeypatch):
    monkeypatch.setattr(loop, "_conversing_until", 0.0)
    loop._conversing()  # his name was just heard
    assert asyncio.run(loop.give_back(everything=True)) is False  # declined: the governor asks again later
    assert hearing.loaded() == ["quick", "full"]
    loop._conversing(0)  # the conversation is over
    assert asyncio.run(loop.give_back()) is True and hearing.loaded() == ["quick"]


def test_a_cloud_engine_holds_nothing_to_give_back(monkeypatch):
    monkeypatch.setattr(hearing, "backend", lambda: "elevenlabs")
    assert hearing.loaded() == [] and asyncio.run(hearing.rest()) is False


def test_the_idle_full_model_is_put_down_by_the_vigil(faster, monkeypatch):
    monkeypatch.setattr(settings, "standby_after", 300)
    monkeypatch.setattr(loop, "VIGIL_EVERY", 0.01)

    async def a_moment() -> None:
        vigil = asyncio.create_task(loop._vigil())
        await asyncio.sleep(0.1)
        vigil.cancel()

    asyncio.run(a_moment())
    assert hearing.loaded() == ["quick"]


# ---- standby: the Claude session

class FakeClient:
    made = 0

    def __init__(self, options=None) -> None:
        FakeClient.made += 1
        self.connected = self.disconnected = False

    async def connect(self) -> None:
        await asyncio.sleep(0.01)
        self.connected = True

    async def disconnect(self) -> None:
        self.disconnected = True

    async def toggle_mcp_server(self, name: str, on: bool) -> None:
        pass


@pytest.fixture
def brain(monkeypatch):
    from jarvis import brain as brain_module

    FakeClient.made = 0
    monkeypatch.setattr(brain_module, "ClaudeSDKClient", FakeClient)
    monkeypatch.setattr(Brain, "_options", lambda self: None)
    return Brain()


def test_hearing_the_name_and_the_turn_that_follows_start_one_session_not_two(brain):
    async def both() -> None:
        wake = loop.waker(brain)
        wake()
        wake()
        await asyncio.gather(brain.connect(), brain.connect())
        await brain.close()

    asyncio.run(both())
    assert FakeClient.made == 1


def test_the_session_is_put_down_when_idle_and_never_in_the_middle_of_a_turn(brain):
    async def scenario() -> list:
        seen = [await brain.rest()]  # nothing to put down yet
        await brain.connect()
        client = brain._client
        async with brain._lock:  # a turn is running
            seen.append(await brain.rest())
        seen.append(await brain.rest())
        seen += [client.disconnected, brain.connected]
        return seen

    assert asyncio.run(scenario()) == [False, False, True, True, False]


def test_the_idle_session_puts_itself_down_and_a_recent_one_stays(brain, monkeypatch):
    from jarvis import brain as brain_module

    monkeypatch.setattr(brain_module, "BROWSER_CHECK", 0.01)
    monkeypatch.setattr(settings, "standby_after", 300)

    async def scenario() -> tuple[bool, bool]:
        await brain.connect()
        await asyncio.sleep(0.05)
        recent = brain.connected
        brain._used = time.monotonic() - 301
        await asyncio.sleep(0.05)
        return recent, brain.connected

    assert asyncio.run(scenario()) == (True, False)


def test_what_the_governor_stopped_is_told_to_the_brain_with_the_next_message(brain, monkeypatch):
    sent: list[str] = []

    async def turn(self, prompt, on_text):
        sent.append(prompt)
        return "Bien, Monsieur."

    monkeypatch.setattr(Brain, "_turn", turn)
    governor = Governor(FakeMeter(), budget_mb=8000)
    governor.notes.append("Navigateur arrêté pour tenir le budget mémoire (1101 MB pour un budget de 1000) ; il repart à la prochaine demande.")
    monkeypatch.setattr(resources, "governor", governor)
    asyncio.run(brain.ask("Où en est la recherche ?", "voix"))
    asyncio.run(brain.ask("Merci.", "voix"))
    assert sent[0].startswith("[ressources: Navigateur arrêté pour tenir le budget mémoire")
    assert sent[0].endswith("Où en est la recherche ?") and not sent[1].startswith("[ressources")


def test_standby_puts_down_the_session_and_the_full_model(brain, faster):
    async def scenario() -> bool:
        await brain.connect()
        await loop.standby(brain)
        return brain.connected

    assert asyncio.run(scenario()) is False
    assert hearing.loaded() == ["quick"]


# ---- a room that is already talking: only his name counts

class Heard(Exception):
    """Raised by the fake microphone when the scripted sentences are exhausted."""


@pytest.fixture
def conversation(monkeypatch, name_edwin):
    """Runs the real conversation loop over scripted sentences; returns (what he answered, how each listen was made)."""
    monkeypatch.setattr(loop.events, "fire", lambda *a, **k: None)
    monkeypatch.setattr(loop.events, "text", lambda *a, **k: None)
    monkeypatch.setattr(loop, "_conversing_until", 0.0)
    monkeypatch.setattr(loop, "room", loop.Room())

    def run(*sentences: str, silent: tuple[str, ...] = ()) -> tuple[list[str], list[bool]]:
        script, answered, follow_ups = list(sentences), [], []

        async def listen(mic, start_timeout, claps=False, expect_address=False, end_silence=0.6, on_name=None):
            follow_ups.append(start_timeout != float("inf"))
            if not script:
                raise Heard
            return script.pop(0), "fr"

        async def answer(brain, text, language):
            answered.append(text)
            return "" if text in silent else "Bien, Monsieur.", type("S", (), {"first_sound_at": None})()

        monkeypatch.setattr(loop, "_listen", listen)
        monkeypatch.setattr(loop, "_answer", answer)
        mic = type("Mic", (), {"drain": lambda self: None})()
        with pytest.raises(Heard):
            asyncio.run(loop._converse(object(), mic, lambda: None))
        return answered, follow_ups

    return run


def test_in_a_quiet_room_the_conversation_goes_on_without_the_name(conversation):
    answered, follow_ups = conversation("Edwin, quelle heure est-il ?", "Et à Paris ?")
    assert answered == ["Edwin, quelle heure est-il ?", "Et à Paris ?"]
    assert follow_ups == [False, True, True]


def test_when_the_room_is_already_talking_every_sentence_needs_the_name(conversation):
    answered, follow_ups = conversation(
        "Les pilotes attaquent dans le virage, toujours rien à l'arrière.",  # the television, before he is called
        "Edwin, quelle heure est-il ?",
        "Il est italien je crois, et il y a plusieurs Français.",  # the television again, right after his reply
        "Edwin, et à Paris ?",
    )
    assert answered == ["Edwin, quelle heure est-il ?", "Edwin, et à Paris ?"]
    assert follow_ups == [False, False, False, False, False]  # no window opened for the next line of the television


def test_when_he_keeps_quiet_the_window_closes_and_the_room_counts_as_talking(conversation):
    # 2026-11-12: the owner turned to a friend after a reply; each sentence came within the window, Claude rightly
    # said nothing, yet every empty reply opened a new window: he listened to the whole conversation.
    friend = "Regarde, ça c'est son interface actuelle."
    answered, follow_ups = conversation(
        "Edwin, quelle heure est-il ?",
        friend,  # in the window, to someone else: he stays silent
        "Je ne te parle pas.",
        "Tu as déjà joué au billard ?",
        silent=(friend,),
    )
    assert answered == ["Edwin, quelle heure est-il ?", friend]
    assert follow_ups == [False, True, False, False, False]
    assert loop.room.busy() and not loop.in_conversation()


# ---------- a local model: its server is measured, and left alone ----------

def test_the_program_serving_the_local_model_is_found_by_its_port_and_measured():
    import os
    import socket

    with socket.socket() as listening:
        listening.bind(("127.0.0.1", 0))
        listening.listen()
        port = listening.getsockname()[1]
        assert resources.listening_on(port).pid == os.getpid()
        assert resources.local_server_mb(f"http://localhost:{port}") > 5
    assert resources.local_server_mb(f"http://localhost:{port}") is None  # stopped: nothing to show


def test_a_local_model_on_another_machine_is_not_measured():
    assert resources.local_server_mb("http://192.168.1.20:1234") is None


def test_the_local_model_is_shown_beside_the_budget_not_in_it(governed, monkeypatch):
    monkeypatch.setattr(resources, "machine", lambda: {"ram_mb": 65536, "available_mb": 30000, "cores": 16})
    monkeypatch.setattr(settings, "brain", "local")
    monkeypatch.setattr(resources, "local_server_mb", lambda url: 18200)
    governor, _, _, _ = governed(budget_mb=6144, assistant=760, cerveau=262)
    check(governor)
    report = governor.report()
    assert (report["total_mb"], report["local_model_mb"]) == (1022, 18200)  # his own ceiling stays about his own parts
    assert "Local model server: 18200 MB, outside the budget" in resources.describe(report)


def test_with_claude_no_local_server_is_looked_for(governed, monkeypatch):
    monkeypatch.setattr(settings, "brain", "claude")
    monkeypatch.setattr(resources, "local_server_mb", lambda url: pytest.fail("looked for a local server"))
    governor, _, _, _ = governed(budget_mb=2457, assistant=760)
    check(governor)
    assert "local_model_mb" not in governor.report()
